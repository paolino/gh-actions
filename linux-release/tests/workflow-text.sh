#!/usr/bin/env bash
# The workflow as it is written. These are readings of the file, not runs of it.
# Needs yq (github.com/mikefarah/yq).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
workflow="${1:-$root/.github/workflows/linux-packages.yml}"
action="$root/linux-release/action.yaml"

wrong=0
bad() {
  wrong=$((wrong + 1))
  echo "workflow-text: $*" >&2
}
[ -f "$workflow" ] || {
  echo "workflow-text: FAIL no $workflow" >&2
  exit 1
}

# inputs and matrix values reach the shell through the environment only
for file in "$workflow" "$action"; do
  runs=$(yq '[.. | select(tag == "!!map" and has("run")) | .run] | length' "$file")
  [ "$runs" -gt 0 ] || bad "no run block found in $file"
  if yq '.. | select(tag == "!!map" and has("run")) | .run' "$file" | grep -n -F '${{'; then
    bad "$file writes an expression into a script"
  fi
done

is() {
  local got
  got=$(yq -o=json -I=0 "$1" "$workflow")
  [ "$got" = "$2" ] || bad "$3: $got"
}
is '.on | keys' '["workflow_call"]' "it is started another way than by a call"
is '.permissions' '{"contents":"read"}' "the default token is not read-only"
is '[.jobs | to_entries | .[] | select(.value.permissions.contents == "write") | .key]' '["publish"]' \
  "not only Publish may write"
is '[.jobs.publish.needs | .[]] | sort' '["build","check","install"]' "Publish does not need every job before it"
is '.jobs.publish.if' '"needs.check.outputs.publish == '\''yes'\''"' "Publish is started by another condition"
is '.jobs.build.if // "none"' '"none"' "Build can be skipped"
is '.jobs.install.if // "none"' '"none"' "Install can be skipped"
is '[.jobs[] | .continue-on-error, .steps[].continue-on-error] | map(select(. != null))' '[]' \
  "a failure is let through"
is '.jobs.verdict.name' '"Linux packages"' "the last job has another name"
is '.jobs.verdict.if' '"always()"' "the last job can be skipped"
is '[.jobs.verdict.needs | .[]] | sort' '["build","check","install","publish"]' \
  "the last job does not wait for all"
# the install test: from the workflow's own commit, every package, no condition
test_step='.jobs.install.steps[] | select(.uses == "./.dev-assets/linux-install-test")'
is "$test_step | .with.artifacts" '"deb,rpm,appimage"' "a package can be left out of the install test"
is "$test_step | [.if, .with.nix-cases] | map(select(. != null))" '[]' "the install test can be turned off"
is '.jobs.install.steps[] | select(.with.path == ".dev-assets") | [.with.repository, .with.ref]' \
  '["${{ job.workflow_repository }}","${{ job.workflow_sha }}"]' \
  "the install test is not the one of the workflow's commit"

# a setting that does not reach its script would be accepted and do nothing
for script in check-call publish; do
  is ".jobs[].steps[] | select(.run // \"\" | test(\"workflow/${script}[.]sh\$\")) | .env.INPUT_MAKE_LATEST" \
    '"${{ inputs.make-latest }}"' "make-latest does not reach $script.sh"
done
is '.on.workflow_call.inputs.make-latest | [.type, .default, .required]' '["string","yes",false]' \
  "make-latest is not an optional string that says yes"

[ "$wrong" -eq 0 ] || {
  echo "workflow-text: FAIL $wrong findings" >&2
  exit 1
}
echo "workflow-text: OK"
