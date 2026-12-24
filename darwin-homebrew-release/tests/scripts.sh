#!/usr/bin/env bash
# The action's tarball smoke and published-asset check, on synthetic inputs:
# both tarball layouts pass, a missing command fails, and a published asset
# that is not the built tarball fails. Runs anywhere bash, tar and shasum do.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
scripts="$repo_root/darwin-homebrew-release/scripts"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

command_in() {
  mkdir -p "$1"
  printf '#!/bin/sh\necho "foo ran from $0"\n' >"$1/foo"
  chmod +x "$1/foo"
}
expect_fail() {
  local label="$1"
  shift
  if "$@" >"$tmp/$label.out" 2>&1; then
    echo "$label: expected a failure" >&2
    cat "$tmp/$label.out" >&2
    exit 1
  fi
}

# commands at the top of the tarball (the helper's own layout)
command_in "$tmp/flat/bin"
tar -czf "$tmp/flat.tar.gz" -C "$tmp/flat" .
INPUT_TARBALL="$tmp/flat.tar.gz" INPUT_INSTALLED_COMMANDS=foo \
  INPUT_TARBALL_SMOKE_SCRIPT='foo | grep -q "foo ran"' bash "$scripts/smoke-tarball.sh"

# commands in bin/ of one top directory (a caller-assembled bundle)
command_in "$tmp/nested/product-1.0/bin"
tar -czf "$tmp/nested.tar.gz" -C "$tmp/nested" product-1.0
INPUT_TARBALL="$tmp/nested.tar.gz" INPUT_INSTALLED_COMMANDS=foo \
  INPUT_TARBALL_SMOKE_SCRIPT='[ "$(basename "$DARWIN_BUNDLE_DIR")" = product-1.0 ] && foo | grep -q "foo ran"' \
  bash "$scripts/smoke-tarball.sh"

# a command the tarball does not carry
expect_fail missing-command env INPUT_TARBALL="$tmp/nested.tar.gz" INPUT_INSTALLED_COMMANDS="foo bar" \
  bash "$scripts/smoke-tarball.sh"

# the published asset: a gh that "downloads" a chosen file
mkdir -p "$tmp/shim"
cat >"$tmp/shim/gh" <<'SHIM'
#!/usr/bin/env bash
set -euo pipefail
dir=""
pattern=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --dir) dir="$2"; shift 2 ;;
    --pattern) pattern="$2"; shift 2 ;;
    *) shift ;;
  esac
done
cp "$PUBLISHED" "$dir/$pattern"
SHIM
chmod +x "$tmp/shim/gh"
PATH="$tmp/shim:$PATH" PUBLISHED="$tmp/nested.tar.gz" INPUT_TAG=v1.0 \
  INPUT_TARBALL="$tmp/nested.tar.gz" INPUT_ASSET=product-1.0.tar.gz bash "$scripts/check-published-asset.sh"
expect_fail other-bytes env PATH="$tmp/shim:$PATH" PUBLISHED="$tmp/flat.tar.gz" INPUT_TAG=v1.0 \
  INPUT_TARBALL="$tmp/nested.tar.gz" INPUT_ASSET=product-1.0.tar.gz bash "$scripts/check-published-asset.sh"
expect_fail no-tag env PATH="$tmp/shim:$PATH" PUBLISHED="$tmp/nested.tar.gz" INPUT_TAG= \
  INPUT_TARBALL="$tmp/nested.tar.gz" INPUT_ASSET=product-1.0.tar.gz bash "$scripts/check-published-asset.sh"
# the release: a gh that has no release unless RELEASE_EXISTS, and notes calls
cat >"$tmp/shim/gh" <<'SHIM'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$CALLS"
[ "$1 $2" != "release view" ] || [ -n "${RELEASE_EXISTS:-}" ]
SHIM
publish_release() {
  : >"$tmp/calls"
  env PATH="$tmp/shim:$PATH" CALLS="$tmp/calls" INPUT_TAG=v1.0 INPUT_TARBALL="$tmp/nested.tar.gz" \
    GITHUB_REPOSITORY_NAME=product "$@" bash "$scripts/publish-release.sh"
}
created() {
  grep '^release create ' "$tmp/calls" || true
}
for said in INPUT_MAKE_LATEST= INPUT_MAKE_LATEST=yes; do
  publish_release "$said"
  created | grep -q -E '^release create v1\.0 --title product v1\.0 --notes-file [^ ]+$' || {
    echo "$said: the release is made by another command than before: $(created)" >&2
    exit 1
  }
done
publish_release INPUT_MAKE_LATEST=no
created | grep -q -E ' --latest=false$' || {
  echo "make-latest no: the release is made without --latest=false: $(created)" >&2
  exit 1
}
publish_release INPUT_MAKE_LATEST=no RELEASE_EXISTS=1
if grep -q -E '^release (create|edit) ' "$tmp/calls"; then
  echo "make-latest no: a release that exists is made again or edited" >&2
  exit 1
fi

# a value that is neither yes nor no stops before the build
cat >"$tmp/shim/nix" <<'SHIM'
#!/usr/bin/env bash
: >"$NIX_STARTED"
exit 1
SHIM
chmod +x "$tmp/shim/nix"
for said in false No ""; do
  rm -f "$tmp/nix-started"
  expect_fail "make-latest-$said" env PATH="$tmp/shim:$PATH" NIX_STARTED="$tmp/nix-started" INPUT_MODE=release \
    INPUT_TAG=v1.0 INPUT_MAKE_LATEST="$said" INPUT_RELEASE_PACKAGE=p INPUT_DEV_PACKAGE=p \
    INPUT_RELEASE_FORMULA=f.rb INPUT_DEV_FORMULA=f.rb INPUT_RELEASE_ARTIFACT_NAME=a INPUT_DEV_ARTIFACT_NAME=a \
    INPUT_TARBALL_PATTERN='*' GITHUB_OUTPUT="$tmp/output" bash "$scripts/build.sh"
  if [ -e "$tmp/nix-started" ] || ! grep -q 'make-latest' "$tmp/make-latest-$said.out"; then
    echo "make-latest [$said]: not refused before the build" >&2
    exit 1
  fi
done

# the setting reaches both scripts of the action
passed=$(grep -c -F 'INPUT_MAKE_LATEST: ${{ inputs.make-latest }}' "$repo_root/darwin-homebrew-release/action.yaml" || true)
[ "$passed" -eq 2 ] || {
  echo "make-latest reaches $passed of the two scripts of the action" >&2
  exit 1
}
# the tap: each step's own condition, worked out for the values of the inputs
action="$repo_root/darwin-homebrew-release/action.yaml"
condition() {
  awk -v name="    - name: $1" '$0 == name { found = 1; next }
    found && sub(/^      if: \$\{\{ /, "") { sub(/ \}\}$/, ""); print; exit }
    found && /^    - / { exit }' "$action"
}
default_latest="$(awk '/^  make-latest:$/ { found = 1; next }
  found && /^    default: / { gsub(/^    default: |"/, ""); print; exit }' "$action")"
# runs STEP MODE PUBLISH MAKE_LATEST
runs() {
  local text
  text="$(condition "$1")"
  [ -n "$text" ] || {
    echo "no condition found for the step: $1" >&2
    exit 1
  }
  text="${text//inputs.mode/\'$2\'}"
  text="${text//inputs.publish/\'$3\'}"
  text="${text//inputs.make-latest/\'$4\'}"
  case "$text" in *inputs.* | *github.*)
    echo "$1: the condition reads something this test does not set: $text" >&2
    exit 1
    ;;
  esac
  eval "[[ $text ]]"
}
for step in "Update homebrew tap" "Test brew install"; do
  for publish in yes true; do
    runs "$step" release "$publish" "$default_latest" || {
      echo "$step: does not run by default (publish $publish)" >&2
      exit 1
    }
    runs "$step" release "$publish" yes || {
      echo "$step: does not run with make-latest yes" >&2
      exit 1
    }
    ! runs "$step" release "$publish" no || {
      echo "$step: runs with make-latest no" >&2
      exit 1
    }
  done
  ! runs "$step" release no yes || {
    echo "$step: runs without publishing" >&2
    exit 1
  }
  ! runs "$step" dev-homebrew yes yes || {
    echo "$step: runs in dev mode" >&2
    exit 1
  }
done
echo "darwin-homebrew-release scripts: OK"
