#!/usr/bin/env bash
# When the shared workflow may publish, as a table of cases. The workflow runs
# the script tested here.
#
# Every event, mode, publish input and result of the jobs before is tried. The
# cases that may publish are listed below; every other one must not.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
script="$here/../workflow/decide.sh"
# shellcheck source=/dev/null
. "$script"

# event mode publish
allowed=" push,release,true workflow_dispatch,release,true workflow_dispatch,dev-linux,true "

events=(push workflow_dispatch pull_request pull_request_target merge_group schedule release '')
modes=(release dev-linux other '')
inputs=(true false TRUE yes '')
results=(success failure cancelled skipped '')

wrong=0
bad() {
  wrong=$((wrong + 1))
  [ "$wrong" -gt 10 ] || echo "decide: $*" >&2
}

tried=0 publishing=0 green=0
for event in "${events[@]}"; do
  for mode in "${modes[@]}"; do
    for input in "${inputs[@]}"; do
      may=no
      case "$allowed" in *" $event,$mode,$input "*) may=yes ;; esac
      got=no
      if wanted "$event" "$mode" "$input"; then got=yes; fi
      [ "$got" = "$may" ] || bad "wanted [$event] [$mode] [$input] is $got, not $may"
      for check in "${results[@]}"; do
        for build in "${results[@]}"; do
          for install in "${results[@]}"; do
            expect=no
            [ "$may,$check,$build,$install" != yes,success,success,success ] || expect=yes
            got=no
            if may_publish "$event" "$mode" "$input" "$check" "$build" "$install"; then
              got=yes
              publishing=$((publishing + 1))
            fi
            [ "$got" = "$expect" ] ||
              bad "may_publish [$event] [$mode] [$input] [$check] [$build] [$install] is $got"
            for publish in "${results[@]}"; do
              tried=$((tried + 1))
              expect=red
              case "$may,$check,$build,$install,$publish" in
                yes,success,success,success,success) expect=green ;;
                no,success,success,success,skipped) expect=green ;;
              esac
              got=red
              if verdict "$event" "$mode" "$input" "$check" "$build" "$install" "$publish" \
                2>/dev/null; then
                got=green
                green=$((green + 1))
              fi
              [ "$got" = "$expect" ] ||
                bad "verdict [$event] [$mode] [$input] [$check] [$build] [$install] [$publish] is $got"
            done
          done
        done
      done
    done
  done
done

# the counts, so that a loop that tries nothing cannot pass
[ "$tried" -eq $((8 * 4 * 5 * 625)) ] || bad "tried $tried cases"
[ "$publishing" -eq 3 ] || bad "$publishing cases publish, not 3"
[ "$green" -eq $((8 * 4 * 5)) ] || bad "$green cases are green, not $((8 * 4 * 5))"

# the command line, as the workflow calls it
says() {
  local want=$1 got
  shift
  got=$(bash "$script" "$@" 2>/dev/null) || got="exit $?"
  [ "$got" = "$want" ] || bad "decide.sh $* says [$got], not [$want]"
}
says yes wanted push release true
says no wanted pull_request release true
says yes publish workflow_dispatch dev-linux true success success success
says no publish workflow_dispatch dev-linux true success skipped success
exits() {
  local want=$1 got=0
  shift
  bash "$script" "$@" >/dev/null 2>&1 || got=$?
  [ "$got" = "$want" ] || bad "decide.sh $* exits $got, not $want"
}
exits 0 verdict push release true success success success success
exits 1 verdict push release true success success success skipped
exits 0 verdict pull_request release true success success success skipped
exits 1 verdict pull_request release true success success success success
# too few words and unknown questions are never an answer
exits 2 wanted push release
exits 2 verdict push release true success success success
exits 2 anything

[ "$wrong" -eq 0 ] || {
  echo "decide: FAIL $wrong wrong answers" >&2
  exit 1
}
echo "decide: OK ($tried cases)"
