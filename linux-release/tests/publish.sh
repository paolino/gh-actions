#!/usr/bin/env bash
# The publishing of tested files, against a made-up GitHub: a `gh` that keeps
# releases, their files and the tags in a folder and writes down every call.
# The workflow runs the script tested here. Needs jq.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
script="$here/../workflow/publish.sh"
record="$here/../workflow/tested.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"

mkdir -p "$tmp/bin"
cat >"$tmp/bin/gh" <<'GH'
#!/usr/bin/env bash
set -euo pipefail
state=$FAKE_GITHUB
printf '%s\n' "$*" >>"$state/calls"
unknown() {
  echo "made-up gh: no such call: $*" >&2
  exit 97
}
releases() {
  jq -Rn '[inputs | split("\t") | {id: (.[0] | tonumber), tag_name: .[1]}]' <"$state/releases"
}
case "$1 $2" in
  "api --paginate")
    case $3 in
      "repos/$GITHUB_REPOSITORY/releases?per_page=100")
        # two releases a page, as gh prints the pages one after another
        releases | jq -c '.[0:2], (.[2:] | select(length > 0))'
        ;;
      "repos/$GITHUB_REPOSITORY/releases/"*"/assets?per_page=100")
        id=${3#"repos/$GITHUB_REPOSITORY/releases/"}
        id=${id%%/*}
        for file in "$state/assets/$id"/*; do
          [ -e "$file" ] || continue
          name=${file##*/}
          digest="\"sha256:$(sha256sum <"$file" | cut -d' ' -f1)\""
          [ "$name" != "${FAKE_WRONG_DIGEST:-}" ] || digest="\"sha256:$(sha256sum </dev/null | cut -d' ' -f1)\""
          [ "$name" != "${FAKE_NO_DIGEST:-}" ] || digest=null
          [ "$name" != "${FAKE_NOT_LISTED:-}" ] || continue
          printf '{"name":"%s","digest":%s,"state":"uploaded"}\n' "$name" "$digest"
        done | jq -s -c .
        ;;
      *) unknown "$@" ;;
    esac
    ;;
  "api repos/$GITHUB_REPOSITORY/git/ref/tags/"*)
    tag=${2#"repos/$GITHUB_REPOSITORY/git/ref/tags/"}
    [ -e "$state/refs/$tag" ] || {
      echo "gh: Not Found (HTTP 404)" >&2
      exit 1
    }
    cat "$state/refs/$tag"
    ;;
  "api -X")
    sha=""
    for word in "$@"; do
      case $word in sha=*) sha=${word#sha=} ;; esac
    done
    case "$3 $4" in
      "PATCH repos/$GITHUB_REPOSITORY/git/refs/tags/"*)
        tag=${4#"repos/$GITHUB_REPOSITORY/git/refs/tags/"}
        [ -e "$state/refs/$tag" ] || exit 1
        echo "$sha" >"$state/refs/$tag"
        ;;
      "POST repos/$GITHUB_REPOSITORY/git/refs")
        for word in "$@"; do
          case $word in ref=refs/tags/*) echo "$sha" >"$state/refs/${word#ref=refs/tags/}" ;; esac
        done
        ;;
      *) unknown "$@" ;;
    esac
    ;;
  "release create" | "release edit" | "release upload")
    verb=$2
    tag=$3
    shift 3
    files=()
    while [ $# -gt 0 ]; do
      case $1 in
        --repo) [ "$2" = "$GITHUB_REPOSITORY" ] || unknown "repository $2"; shift 2 ;;
        --title) printf '%s\n' "$2" >"$state/title-$tag"; shift 2 ;;
        --notes-file) cp "$2" "$state/notes-$tag"; shift 2 ;;
        --prerelease) : >"$state/prerelease-$tag"; shift ;;
        --latest=false) : >"$state/not-latest-$tag"; shift ;;
        --verify-tag) [ -e "$state/refs/$tag" ] || { echo "gh: no tag $tag" >&2; exit 1; }; shift ;;
        --clobber) shift ;;
        -*) unknown "$verb $1" ;;
        *) files+=("$1"); shift ;;
      esac
    done
    case $verb in
      create)
        id=$((100 + $(wc -l <"$state/releases")))
        printf '%s\t%s\n' "$id" "$tag" >>"$state/releases"
        mkdir -p "$state/assets/$id"
        ;;
      upload)
        id=$(awk -F '\t' -v tag="$tag" '$2 == tag { print $1; exit }' "$state/releases")
        [ -n "$id" ] || { echo "gh: release not found" >&2; exit 1; }
        cp "${files[@]}" "$state/assets/$id/"
        ;;
    esac
    ;;
  *) unknown "$@" ;;
esac
GH
chmod +x "$tmp/bin/gh"

wrong=0
bad() {
  wrong=$((wrong + 1))
  echo "publish: $*" >&2
}

# build PROGRAM SYSTEM: what a build and an install job hand over
build() {
  local name=$1 system=$2 built tested
  built="$tmp/files/linux-packages-built-$name-$system"
  tested="$tmp/files/linux-packages-tested-$name-$system"
  mkdir -p "$built" "$tested"
  for kind in deb rpm AppImage; do
    echo "$name $system $kind" >"$built/$name-1.2.3-$system.$kind"
  done
  NAME=$name COMMANDS="" SYSTEM=$system bash "$record" record "$built" "$tested/tested.sha256" >/dev/null 2>&1 ||
    bad "setup: no record for $name $system"
}
builds='[{"name":"one","system":"x86_64-linux","commands":"","dev-tag":"dev-linux-one"},
 {"name":"one","system":"aarch64-linux","commands":"","dev-tag":"dev-linux-one"},
 {"name":"two","system":"x86_64-linux","commands":"","dev-tag":"dev-linux-two"}]'
# fresh: three builds, a GitHub that has the tag v1.2.3 and no release
fresh() {
  rm -rf "$tmp/files" "$tmp/github"
  mkdir -p "$tmp/files" "$tmp/github/assets" "$tmp/github/refs"
  : >"$tmp/github/releases"
  : >"$tmp/github/calls"
  echo 0000 >"$tmp/github/refs/v1.2.3"
  build one x86_64-linux
  build one aarch64-linux
  build two x86_64-linux
  echo "the notes" >"$tmp/notes"
}
release_with() {
  local id=$1 tag=$2
  printf '%s\t%s\n' "$id" "$tag" >>"$tmp/github/releases"
  mkdir -p "$tmp/github/assets/$id"
}
publish() {
  env PATH="$tmp/bin:$PATH" FAKE_GITHUB="$tmp/github" GITHUB_REPOSITORY=owner/tool GITHUB_SHA=abcd \
    GITHUB_REF=refs/heads/main GH_TOKEN=none SETTLE_SECONDS=0 INPUT_MODE=release INPUT_TAG=v1.2.3 \
    INPUT_TITLE="" BUILDS="$builds" FILES="$tmp/files" NOTES="$tmp/notes" "$@" \
    bash "$script" >"$tmp/log" 2>&1
}
writes() {
  grep -E '^(release (create|edit|upload)|api -X) ' "$tmp/github/calls" || true
}
count_of() {
  grep -c "^$1 " "$tmp/github/calls" || true
}
uploaded() {
  ls "$tmp/github/assets/$1" 2>/dev/null | wc -l
}

fresh
publish || bad "a release is not published: $(cat "$tmp/log")"
[ "$(wc -l <"$tmp/github/releases")" -eq 1 ] || bad "not exactly one release"
[ "$(uploaded 100)" -eq 9 ] || bad "not the nine files of the three builds"
[ "$(count_of 'release create')" -eq 1 ] || bad "the release is not made once"
[ "$(cat "$tmp/github/notes-v1.2.3" 2>/dev/null)" = "the notes" ] || bad "not the notes handed over"
[ "$(cat "$tmp/github/title-v1.2.3" 2>/dev/null)" = "tool v1.2.3" ] || bad "not the default title"

# "latest": nothing is said to GitHub unless the caller says no
for said in "" INPUT_MAKE_LATEST=yes; do
  fresh
  # shellcheck disable=SC2086
  publish $said || bad "a release is not published [$said]: $(cat "$tmp/log")"
  grep -q -E '^release create v1\.2\.3 --repo owner/tool --title tool v1\.2\.3 --notes-file [^ ]+ --verify-tag$' "$tmp/github/calls" ||
    bad "the release is made by another command than before [$said]: $(grep '^release create' "$tmp/github/calls")"
done
fresh
publish INPUT_MAKE_LATEST=no || bad "a release that must not be latest is not published: $(cat "$tmp/log")"
[ -e "$tmp/github/not-latest-v1.2.3" ] || bad "make-latest no: the release is made without --latest=false"
fresh
release_with 7 v1.2.3
publish INPUT_MAKE_LATEST=no || bad "files are not attached with make-latest no: $(cat "$tmp/log")"
! grep -q -E '^release (create|edit) ' "$tmp/github/calls" || bad "make-latest no edits a release that exists"

# shellcheck disable=SC2016
fresh
publish INPUT_TITLE='$(touch pwned) "v1"' || bad "a title of any text is refused: $(cat "$tmp/log")"
# shellcheck disable=SC2016
[ "$(cat "$tmp/github/title-v1.2.3")" = '$(touch pwned) "v1"' ] || bad "the title is changed on the way"
[ ! -e "$tmp/pwned" ] || bad "the title ran as a command"

fresh
release_with 7 v0.1
release_with 8 v0.2
release_with 9 v1.2.3
publish || bad "files are not attached to a release that exists: $(cat "$tmp/log")"
[ "$(count_of 'release create')" -eq 0 ] || bad "a release that exists is made again"
[ "$(uploaded 9)" -eq 9 ] || bad "the files are not on the release that exists"

# stopped before anything is written
untouched() {
  local label=$1
  shift
  if publish "$@"; then
    bad "$label is published"
  elif [ -n "$(writes)" ]; then
    bad "$label writes before it stops: $(writes)"
  elif ! grep -q -E '^(publish|tested): ' "$tmp/log"; then
    bad "$label fails without saying why: $(cat "$tmp/log")"
  fi
}
fresh
release_with 7 v1.2.3
release_with 8 v0.2
release_with 9 v1.2.3
untouched "a tag with two releases"
grep -q 'more than one release' "$tmp/log" || bad "two releases of a tag are not named as the reason"
fresh
echo other >>"$tmp/files/linux-packages-built-two-x86_64-linux/two-1.2.3-x86_64-linux.deb"
untouched "a file changed after its test"
fresh
echo other >"$tmp/files/linux-packages-built-two-x86_64-linux/added"
untouched "a file added after the test"
fresh
rm -r "$tmp/files/linux-packages-tested-two-x86_64-linux"
untouched "a build that no install test recorded"
fresh
rm -r "$tmp/files/linux-packages-built-one-aarch64-linux"
untouched "a build that is missing"
fresh
untouched "no build at all" BUILDS='[]'
fresh
for name in one-x86_64-linux one-aarch64-linux; do
  cp "$tmp/files/linux-packages-built-$name"/*.AppImage "$tmp/files/linux-packages-built-$name/one.AppImage"
  NAME=one COMMANDS="" SYSTEM=${name#one-} bash "$record" record "$tmp/files/linux-packages-built-$name" \
    "$tmp/files/linux-packages-tested-$name/tested.sha256" >/dev/null
done
untouched "two files of one name"

# what GitHub shows has to be what was tested
for fault in FAKE_WRONG_DIGEST FAKE_NO_DIGEST FAKE_NOT_LISTED; do
  fresh
  if publish "$fault=two-1.2.3-x86_64-linux.rpm"; then
    bad "$fault: passes"
  elif ! grep -q '^publish: .*two-1.2.3-x86_64-linux.rpm' "$tmp/log"; then
    bad "$fault: does not name the file: $(cat "$tmp/log")"
  fi
done

# development releases: one for each program, at the commit that was built
fresh
echo 1111 >"$tmp/github/refs/dev-linux-one"
release_with 7 dev-linux-one
publish INPUT_MODE=dev-linux INPUT_TAG= || bad "development releases are not published: $(cat "$tmp/log")"
[ "$(cat "$tmp/github/refs/dev-linux-one" 2>/dev/null)" = abcd ] || bad "a development tag is not moved"
[ "$(cat "$tmp/github/refs/dev-linux-two" 2>/dev/null)" = abcd ] || bad "a development tag is not made"
[ "$(uploaded 7)" -eq 6 ] || bad "not the six files of the first program"
[ "$(uploaded 101)" -eq 3 ] || bad "not the three files of the second program"
[ -e "$tmp/github/prerelease-dev-linux-one" ] && [ -e "$tmp/github/prerelease-dev-linux-two" ] ||
  bad "a development release is not a prerelease"
grep -q 'abcd' "$tmp/github/notes-dev-linux-two" || bad "the development notes do not name the commit"
[ "$(cat "$tmp/github/title-dev-linux-two")" = "two dev Linux bundles" ] || bad "not the development title"
fresh
release_with 7 dev-linux-two
release_with 8 dev-linux-two
untouched "a development tag with two releases" INPUT_MODE=dev-linux INPUT_TAG=
fresh
echo other >>"$tmp/files/linux-packages-built-two-x86_64-linux/two-1.2.3-x86_64-linux.rpm"
untouched "a development file changed after its test" INPUT_MODE=dev-linux INPUT_TAG=

[ "$wrong" -eq 0 ] || {
  echo "publish: FAIL $wrong wrong answers" >&2
  exit 1
}
echo "publish: OK"
