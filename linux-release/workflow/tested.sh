#!/usr/bin/env bash
# The files of one build, as the install test takes them and as Publish gets
# them.
#
# usage: tested.sh version DIR        the version in the name of the DEB
#        tested.sh record DIR RECORD  checksums of every file of DIR, refused if
#                                     the install test would not run one of the
#                                     DEB, RPM and AppImage files in it
#        tested.sh verify DIR RECORD  DIR holds the recorded files, the same
#                                     bytes, and no other
#
# version and record read NAME (the program), COMMANDS (comma-separated; default
# NAME) and SYSTEM.
set -euo pipefail
export LC_ALL=C
shopt -s nullglob dotglob

fail() {
  echo "tested: $*" >&2
  exit 1
}

# files DIR: the names in DIR, all of them plain files whose names gh and the
# checksum list read as they are
files() {
  local dir=$1 path name
  [ -d "$dir" ] || fail "no folder $dir"
  for path in "$dir"/*; do
    name=${path##*/}
    [ -f "$path" ] && [ ! -L "$path" ] || fail "not a plain file: $name"
    [[ $name =~ ^[A-Za-z0-9][A-Za-z0-9._+~-]*$ ]] || fail "a file name that is not plain: $name"
    printf '%s\n' "$name"
  done
}

sum_of() {
  sha256sum <"$1" | cut -d ' ' -f 1
}

version_in() {
  local dir=$1 file
  local -a debs
  : "${NAME:?}" "${SYSTEM:?}"
  debs=("$dir/$NAME"-*-"$SYSTEM.deb")
  [ "${#debs[@]}" -eq 1 ] || fail "not one DEB of $NAME for $SYSTEM but ${#debs[@]}"
  file=${debs[0]##*/}
  file=${file#"$NAME-"}
  printf '%s\n' "${file%"-$SYSTEM.deb"}"
}

# record_of DIR: "checksum  name" of every file
record_of() {
  local dir=$1 names name
  names=$(files "$dir")
  [ -n "$names" ] || fail "no file in $dir"
  while IFS= read -r name; do
    printf '%s  %s\n' "$(sum_of "$dir/$name")" "$name"
  done <<<"$names"
}

record() {
  local dir=$1 out=$2 version command name sums file
  local -a commands run
  rm -f "$out"
  files "$dir" >/dev/null
  version=$(version_in "$dir")
  IFS=, read -ra commands <<<"${COMMANDS:-$NAME}"
  # what the install test installs or runs
  run=("$NAME-$version-$SYSTEM.deb" "$NAME-$version-$SYSTEM.rpm")
  for command in "${commands[@]}"; do
    run+=("$command-$version-$SYSTEM.AppImage")
  done
  sums=""
  for name in "${run[@]}"; do
    [ -f "$dir/$name" ] || fail "no $name in the build"
    sums+=" $(sum_of "$dir/$name")"
  done
  # any other package or AppImage has to be a copy of one of those
  for file in "$dir"/*.deb "$dir"/*.rpm "$dir"/*.AppImage; do
    case "$sums " in
      *" $(sum_of "$file") "*) ;;
      *) fail "${file##*/} is not one of the files the install test runs, nor a copy of one" ;;
    esac
  done
  for file in "$dir"/*.SHA256SUMS; do
    (cd "$dir" && sha256sum --quiet --check --strict "${file##*/}") >/dev/null 2>&1 ||
      fail "the files are not the ones ${file##*/} names"
  done
  sums=$(record_of "$dir")
  printf '%s\n' "$sums" >"$out"
}

verify() {
  local dir=$1 record=$2 now
  [ -s "$record" ] || fail "no record of what was tested for $dir"
  now=$(record_of "$dir")
  [ "$now" = "$(cat "$record")" ] ||
    fail "the files of ${dir##*/} are not the ones that were tested:
$(diff <(cat "$record") <(printf '%s\n' "$now") | grep '^[<>]' || true)"
}

case "${1:-},$#" in
  version,2) version_in "$2" ;;
  record,3) record "$2" "$3" ;;
  verify,3) verify "$2" "$3" ;;
  *) fail "usage: tested.sh version DIR | record DIR RECORD | verify DIR RECORD" ;;
esac
