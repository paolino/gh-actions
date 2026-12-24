#!/usr/bin/env bash
# The record of what the install test was run on, and the check that what is
# published is that and nothing else. The workflow runs the script tested here.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
script="$here/../workflow/tested.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

wrong=0
bad() {
  wrong=$((wrong + 1))
  echo "tested: $*" >&2
}
base=two-1.2.3-x86_64-linux

# fresh: a build of a product of two commands, as mkLinuxArtifacts lays it out
fresh() {
  rm -rf "$tmp/built" "$tmp/record"
  mkdir -p "$tmp/built"
  for file in "$base.deb" "$base.rpm" "$base.AppImage" "two-node-1.2.3-x86_64-linux.AppImage" \
    "$base-musl.tar.gz"; do
    echo "bytes of $file" >"$tmp/built/$file"
  done
  (cd "$tmp/built" && sha256sum -- * >"../sums" && mv ../sums "$base.SHA256SUMS")
}
run() {
  NAME=two COMMANDS=two,two-node SYSTEM=x86_64-linux bash "$script" "$@" >"$tmp/log" 2>&1
}

fresh
run version "$tmp/built" || bad "no version: $(cat "$tmp/log")"
[ "$(cat "$tmp/log")" = 1.2.3 ] || bad "the version is [$(cat "$tmp/log")]"
run record "$tmp/built" "$tmp/record" || bad "a good build is not recorded: $(cat "$tmp/log")"
[ "$(wc -l <"$tmp/record" 2>/dev/null || echo 0)" -eq 6 ] || bad "not every file is recorded"
run verify "$tmp/built" "$tmp/record" || bad "the recorded build does not verify: $(cat "$tmp/log")"

refused() {
  local label=$1
  shift
  if "$@"; then
    bad "$label passes"
  elif ! grep -q '^tested: ' "$tmp/log"; then
    bad "$label fails without saying why: $(cat "$tmp/log")"
  fi
}
# a file with a fixed name, a copy of a tested one, goes along; another does not
fresh
cp "$tmp/built/$base.AppImage" "$tmp/built/two.AppImage"
run record "$tmp/built" "$tmp/record" || bad "a copy of a tested AppImage is refused: $(cat "$tmp/log")"
[ "$(grep -c 'two\.AppImage$' "$tmp/record" 2>/dev/null)" = 1 ] || bad "the copy is not recorded"
for untested in two.AppImage other.deb "two-1.2.3-aarch64-linux.rpm"; do
  fresh
  echo untested >"$tmp/built/$untested"
  refused "an untested $untested" run record "$tmp/built" "$tmp/record"
  [ ! -s "$tmp/record" ] || bad "an untested $untested leaves a record"
done
# a build holds what is known and nothing else, even if its checksum file names
# the rest: a package by another spelling, or a file of another kind
listed() {
  (cd "$tmp/built" && sha256sum -- "$1" >>"$base.SHA256SUMS")
}
for unknown in extra.DEB extra.deb. extra.RPM notes.txt two.tar.gz "two-1.2.4-x86_64-linux-musl.tar.gz"; do
  fresh
  echo untested >"$tmp/built/$unknown"
  listed "$unknown"
  refused "a file called $unknown" run record "$tmp/built" "$tmp/record"
  [ ! -s "$tmp/record" ] || bad "a file called $unknown leaves a record"
done
# a copy of a tested file keeps its ending
for copy in extra.DEB extra.deb. copy.tar.gz; do
  fresh
  cp "$tmp/built/$base.deb" "$tmp/built/$copy"
  refused "a copy of the DEB called $copy" run record "$tmp/built" "$tmp/record"
done
fresh
cp "$tmp/built/$base.deb" "$tmp/built/two.AppImage"
refused "a copy of the DEB called as an AppImage" run record "$tmp/built" "$tmp/record"
fresh
cp "$tmp/built/$base.deb" "$tmp/built/two.deb"
cp "$tmp/built/$base.rpm" "$tmp/built/two.rpm"
(cd "$tmp/built" && sha256sum -- "$base.deb" >SHA256SUMS)
run record "$tmp/built" "$tmp/record" ||
  bad "fixed-name copies and a file called SHA256SUMS are refused: $(cat "$tmp/log")"
echo "$(printf 0%.0s {1..64})  $base.deb" >"$tmp/built/SHA256SUMS"
refused "a SHA256SUMS that names other bytes" run record "$tmp/built" "$tmp/record"
fresh
rm "$tmp/built/$base.rpm"
refused "a build without an RPM" run record "$tmp/built" "$tmp/record"
fresh
rm "$tmp/built/$base.deb"
refused "a build without a DEB" run record "$tmp/built" "$tmp/record"
fresh
rm "$tmp/built/two-node-1.2.3-x86_64-linux.AppImage"
refused "a build without the AppImage of a command" run record "$tmp/built" "$tmp/record"
fresh
cp "$tmp/built/$base.deb" "$tmp/built/two-1.2.4-x86_64-linux.deb"
refused "two DEB files of the program" run record "$tmp/built" "$tmp/record"
fresh
echo changed >>"$tmp/built/$base-musl.tar.gz"
refused "a file that is not the one its checksum file names" run record "$tmp/built" "$tmp/record"
fresh
mkdir "$tmp/built/folder"
refused "a folder among the files" run record "$tmp/built" "$tmp/record"
fresh
ln -s "$base.deb" "$tmp/built/link"
refused "a link among the files" run record "$tmp/built" "$tmp/record"
fresh
echo x >"$tmp/built/a#label"
refused "a file name gh reads another way" run record "$tmp/built" "$tmp/record"
rm -rf "$tmp/built"
mkdir "$tmp/built"
refused "an empty build" run record "$tmp/built" "$tmp/record"

# after the record
changed() {
  fresh
  run record "$tmp/built" "$tmp/record" || bad "setup: not recorded"
}
changed
echo x >>"$tmp/built/$base.deb"
refused "a DEB changed after the test" run verify "$tmp/built" "$tmp/record"
changed
echo x >"$tmp/built/added"
refused "a file added after the test" run verify "$tmp/built" "$tmp/record"
changed
rm "$tmp/built/$base-musl.tar.gz"
refused "a file gone after the test" run verify "$tmp/built" "$tmp/record"
changed
: >"$tmp/record"
refused "an empty record" run verify "$tmp/built" "$tmp/record"
changed
rm -f "$tmp/record"
refused "no record" run verify "$tmp/built" "$tmp/record"

[ "$wrong" -eq 0 ] || {
  echo "tested: FAIL $wrong wrong answers" >&2
  exit 1
}
echo "tested: OK"
