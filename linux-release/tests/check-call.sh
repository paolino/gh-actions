#!/usr/bin/env bash
# What the shared workflow accepts from a project, and what it makes of it. The
# workflow runs the script tested here. Needs jq.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
script="$here/../workflow/check-call.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"

programs='[{"name":"one","release-output":"one-release","dev-output":"one-dev","usage-grep":"Usage:","dev-tag":"dev-linux-one"},
 {"name":"two","commands":"two,two-node","release-output":"two-release","dev-output":"two-dev",
  "usage-grep":"$(touch pwned)","smoke-args":"--version","expect-files":"/usr/share/two/a",
  "earlier-name":"two-old","earlier-version":"2.0","dev-tag":"dev-linux-two"}]'
systems='[{"system":"x86_64-linux","runner":"nixos"},{"system":"aarch64-linux","runner":"ubuntu-24.04-arm"}]'

wrong=0
bad() {
  wrong=$((wrong + 1))
  echo "check-call: $*" >&2
}

# call NAME=VALUE...: the script with a good call, those values changed
call() {
  : >"$tmp/out"
  env INPUT_PROGRAMS="$programs" INPUT_SYSTEMS="$systems" INPUT_MODE=release \
    INPUT_TAG=v1.2.3 INPUT_PUBLISH=true INPUT_VERSION_COMMAND='echo 1.2.3' \
    EVENT_NAME=push GITHUB_OUTPUT="$tmp/out" "$@" bash "$script" >"$tmp/log" 2>&1
}
output() {
  sed -n "s/^$1=//p" "$tmp/out"
}
holds() {
  output builds | jq -e "$1" >/dev/null 2>&1 || bad "$2"
}

call || bad "a good call is refused: $(cat "$tmp/log")"
holds 'length == 4' "not one build for each program and system"
holds '[.[] | [.name, .system]] == [["one","x86_64-linux"],["one","aarch64-linux"],["two","x86_64-linux"],["two","aarch64-linux"]]' \
  "the builds are not every program on every system"
holds '[.[] | .runner] == ["nixos","ubuntu-24.04-arm","nixos","ubuntu-24.04-arm"]' "the build runner is not the given one"
holds '[.[] | ."install-runner"] == ["ubuntu-latest","ubuntu-24.04-arm","ubuntu-latest","ubuntu-24.04-arm"]' \
  "the install runner is not GitHub's runner of the system"
holds '[.[] | .notes] == [true,false,false,false]' "not exactly one build makes the notes"
holds '.[2] | .commands == "two,two-node" and ."usage-grep" == "$(touch pwned)" and ."smoke-args" == "--version"
  and ."expect-files" == "/usr/share/two/a" and ."earlier-name" == "two-old" and ."earlier-version" == "2.0"
  and ."dev-tag" == "dev-linux-two" and ."release-output" == "two-release" and ."dev-output" == "two-dev"' \
  "the fields of a program are not handed on as given"
holds '.[0] | .commands == "" and ."smoke-args" == "" and ."expect-files" == "" and ."earlier-name" == ""' \
  "a field left out is not empty"
[ ! -e "$tmp/pwned" ] || bad "a value of a program ran as a command"
[ "$(output publish)" = yes ] || bad "a release from a tag push does not publish"
for said in yes no; do
  call INPUT_MAKE_LATEST=$said || bad "make-latest $said is refused: $(cat "$tmp/log")"
done
call EVENT_NAME=pull_request || bad "a pull request call is refused"
[ "$(output publish)" = no ] || bad "a pull request publishes"
call INPUT_PUBLISH=false || bad "a call without publishing is refused"
[ "$(output publish)" = no ] || bad "publish false publishes"
call INPUT_MODE=dev-linux INPUT_TAG= EVENT_NAME=workflow_dispatch ||
  bad "a development call is refused: $(cat "$tmp/log")"
[ "$(output publish)" = yes ] || bad "a development release started by hand does not publish"

refused() {
  local label=$1
  shift
  if call "$@"; then
    bad "$label is accepted"
  elif [ -n "$(output builds)" ]; then
    bad "$label is refused but hands builds on"
  elif ! grep -q '^check-call: ' "$tmp/log"; then
    bad "$label fails without saying why: $(cat "$tmp/log")"
  fi
}
one() {
  jq -c ".[0] | $1 | [.]" <<<"$programs"
}
refused "no programs" INPUT_PROGRAMS=
refused "an empty list of programs" INPUT_PROGRAMS='[]'
refused "programs that are no list" INPUT_PROGRAMS='{}'
refused "programs that are no JSON" INPUT_PROGRAMS='one two'
refused "two lists of programs" INPUT_PROGRAMS="$programs []"
refused "a program that is no object" INPUT_PROGRAMS='["one"]'
refused "a program without a name" INPUT_PROGRAMS="$(one 'del(.name)')"
refused "a program without a text to find" INPUT_PROGRAMS="$(one 'del(."usage-grep")')"
refused "a program without a release output" INPUT_PROGRAMS="$(one 'del(."release-output")')"
refused "a key that is not known" INPUT_PROGRAMS="$(one '."expect-file" = "/a"')"
refused "a value that is no string" INPUT_PROGRAMS="$(one '."smoke-args" = 1')"
refused "a name that is a path" INPUT_PROGRAMS="$(one '.name = "../one"')"
refused "a name with a space" INPUT_PROGRAMS="$(one '.name = "one two"')"
refused "a command that is a path" INPUT_PROGRAMS="$(one '.commands = "one,/bin/sh"')"
refused "one program twice" INPUT_PROGRAMS="$(jq -c '[.[0], .[0]]' <<<"$programs")"
refused "no systems" INPUT_SYSTEMS=
refused "an empty list of systems" INPUT_SYSTEMS='[]'
refused "a system that is not known" INPUT_SYSTEMS='[{"system":"riscv64-linux","runner":"a"}]'
refused "a system without a runner" INPUT_SYSTEMS='[{"system":"x86_64-linux"}]'
refused "one system twice" INPUT_SYSTEMS='[{"system":"x86_64-linux","runner":"a"},{"system":"x86_64-linux","runner":"b"}]'
refused "an unknown mode" INPUT_MODE=other
refused "a release without a tag" INPUT_TAG=
refused "a tag with a space" INPUT_TAG='v1 2'
for said in "" false true No "no "; do
  refused "make-latest [$said]" INPUT_MAKE_LATEST="$said"
done
refused "no version command" INPUT_VERSION_COMMAND=
refused "a development call without a development output" INPUT_MODE=dev-linux \
  INPUT_PROGRAMS="$(one 'del(."dev-output")')"
refused "a development release without a tag to publish to" INPUT_MODE=dev-linux \
  EVENT_NAME=workflow_dispatch INPUT_PROGRAMS="$(one 'del(."dev-tag")')"
# a development tag is moved by force: it must not be able to name a release
refused "a development tag that names a version" INPUT_MODE=dev-linux \
  EVENT_NAME=workflow_dispatch INPUT_PROGRAMS="$(one '."dev-tag" = "v1.2.3"')"

[ "$wrong" -eq 0 ] || {
  echo "check-call: FAIL $wrong wrong answers" >&2
  exit 1
}
echo "check-call: OK"
