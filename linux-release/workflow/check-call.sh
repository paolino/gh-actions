#!/usr/bin/env bash
# What a project gave the shared workflow, checked before anything is built.
# Writes to GITHUB_OUTPUT:
#   builds   one entry for each program and system, the matrix of Build and Install
#   publish  yes or no, as decide.sh says
#
# Reads INPUT_PROGRAMS, INPUT_SYSTEMS, INPUT_MODE, INPUT_TAG, INPUT_PUBLISH,
# INPUT_VERSION_COMMAND, INPUT_MAKE_LATEST and EVENT_NAME. Needs jq.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd -P)"

fail() {
  echo "check-call: $*" >&2
  exit 1
}

mode="${INPUT_MODE:-}"
tag="${INPUT_TAG:-}"
case "$mode" in
  release)
    [ -n "$tag" ] || fail "release mode needs a tag"
    [[ $tag =~ ^[A-Za-z0-9][A-Za-z0-9._+/-]*$ ]] || fail "not a tag name: $tag"
    output_key=release-output
    ;;
  dev-linux) output_key=dev-output ;;
  *) fail "mode is release or dev-linux, not [$mode]" ;;
esac
[ -n "${INPUT_VERSION_COMMAND:-}" ] || fail "no version-command"
case "${INPUT_MAKE_LATEST-yes}" in
  yes | no) ;;
  *) fail "make-latest is yes or no, not [$INPUT_MAKE_LATEST]" ;;
esac

publish=$(bash "$here/decide.sh" wanted "${EVENT_NAME:-}" "$mode" "${INPUT_PUBLISH:-}")

# one JSON list that holds something
list() {
  jq -e -s 'length == 1 and (.[0] | type == "array" and length > 0 and all(type == "object"))' \
    >/dev/null 2>&1 <<<"$1" || fail "$2 is not a list of objects with at least one: [$1]"
}
list "${INPUT_PROGRAMS:-}" programs
list "${INPUT_SYSTEMS:-}" systems

# holds FILTER JSON MESSAGE
holds() {
  jq -e "$1" >/dev/null <<<"$2" || fail "$3"
}

programs=$INPUT_PROGRAMS
holds 'all(.[] | keys[]; . as $key | ["name", "commands", "release-output", "dev-output", "usage-grep",
  "smoke-args", "expect-files", "earlier-name", "earlier-version", "dev-tag"] | index($key) != null)' \
  "$programs" "a program has a key that is not known"
holds 'all(.[][]; type == "string")' "$programs" "every value of a program is a string"
holds 'def word: "[A-Za-z0-9][A-Za-z0-9._+-]*";
  all(.[]; (.name // "" | test("\\A" + word + "\\z")) and
    (.commands // "" | . == "" or test("\\A" + word + "(," + word + ")*\\z")))' \
  "$programs" "every program has a name, and commands are names separated by commas"
holds 'all(.[]; (."usage-grep" // "") != "")' "$programs" "every program has a usage-grep"
holds "all(.[]; .\"$output_key\" // \"\" | test(\"\\\\A[A-Za-z0-9._-]+\\\\z\"))" \
  "$programs" "every program has a $output_key, the name of a flake package"
holds 'map(.name) | length == (unique | length)' "$programs" "two programs have one name"
# a development tag is moved by force: the prefix keeps it off the release tags
if [ "$mode" = dev-linux ]; then
  holds 'all(.[]; ."dev-tag" // "dev-" | test("\\Adev-[A-Za-z0-9._-]*\\z"))' \
    "$programs" "a dev-tag starts with dev-"
  [ "$publish" != yes ] ||
    holds 'all(.[]; ."dev-tag" // "" | test("\\Adev-."))' "$programs" \
      "to publish, every program needs a dev-tag"
fi

systems=$INPUT_SYSTEMS
holds 'all(.[]; (keys - ["system", "runner"] == []) and
  (.system == "x86_64-linux" or .system == "aarch64-linux") and
  (.runner | (type == "string" and . != "") or
    (type == "array" and length > 0 and all(type == "string" and . != ""))))' \
  "$systems" "a system is x86_64-linux or aarch64-linux, with the runner that builds it"
holds 'map(.system) | length == (unique | length)' "$systems" "one system is given twice"

# every program on every system; the first of them makes the release notes
builds=$(jq -c -n --argjson programs "$programs" --argjson systems "$systems" '
  {"x86_64-linux": "ubuntu-latest", "aarch64-linux": "ubuntu-24.04-arm"} as $github
  | [$programs[] as $program | $systems[] | {
      "name": $program.name,
      "system": .system,
      "runner": .runner,
      "install-runner": $github[.system]
    } + ($program | {
      "commands": (.commands // ""),
      "release-output": (."release-output" // ""),
      "dev-output": (."dev-output" // ""),
      "usage-grep": ."usage-grep",
      "smoke-args": (."smoke-args" // ""),
      "expect-files": (."expect-files" // ""),
      "earlier-name": (."earlier-name" // ""),
      "earlier-version": (."earlier-version" // ""),
      "dev-tag": (."dev-tag" // "")
    })]
  | to_entries | map(.value + {"notes": (.key == 0)})')

{
  printf 'builds=%s\n' "$builds"
  printf 'publish=%s\n' "$publish"
} >>"$GITHUB_OUTPUT"
