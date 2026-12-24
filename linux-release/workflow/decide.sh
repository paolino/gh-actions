#!/usr/bin/env bash
# When the shared workflow may publish, and when it ends green. The workflow and
# its tests (../tests/decide.sh) both run this file.
#
# usage: decide.sh wanted  EVENT MODE PUBLISH
#        decide.sh publish EVENT MODE PUBLISH CHECK BUILD INSTALL
#        decide.sh verdict EVENT MODE PUBLISH CHECK BUILD INSTALL PUBLISH_RESULT
#
# EVENT is the caller's event, MODE release or dev-linux, PUBLISH the input, the
# rest the results of the jobs as GitHub names them. wanted and publish print
# yes or no; verdict exits 0 or 1.

# wanted EVENT MODE PUBLISH: the call asks to publish, and may
wanted() {
  [ "$3" = true ] || return 1
  # the events that may publish, and no other: a pull request is none of them
  case "$2,$1" in
    release,push | release,workflow_dispatch | dev-linux,workflow_dispatch) return 0 ;;
    *) return 1 ;;
  esac
}

# may_publish EVENT MODE PUBLISH CHECK BUILD INSTALL: and every job before did
# what it had to
may_publish() {
  wanted "$1" "$2" "$3" &&
    [ "$4" = success ] && [ "$5" = success ] && [ "$6" = success ]
}

# verdict EVENT MODE PUBLISH CHECK BUILD INSTALL PUBLISH_RESULT: nothing was
# left out: Publish ran if it was wanted and only then
verdict() {
  local expected=skipped
  if wanted "$1" "$2" "$3"; then expected=success; fi
  if [ "$4" = success ] && [ "$5" = success ] && [ "$6" = success ] && [ "$7" = "$expected" ]; then
    return 0
  fi
  echo "not green: check $4, build $5, install $6, publish $7 (expected: success, success, success, $expected)" >&2
  return 1
}

decide_main() {
  set -euo pipefail
  case "${1:-},$#" in
    wanted,4)
      if wanted "${@:2}"; then echo yes; else echo no; fi
      ;;
    publish,7)
      if may_publish "${@:2}"; then echo yes; else echo no; fi
      ;;
    verdict,8)
      verdict "${@:2}"
      ;;
    *)
      echo "usage: decide.sh wanted|publish|verdict EVENT MODE PUBLISH [RESULT...]" >&2
      exit 2
      ;;
  esac
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  decide_main "$@"
fi
