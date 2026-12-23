#!/usr/bin/env bash
# One case of one DEB or RPM, inside a clean container that install-test.sh made.
#
# usage: in-container.sh deb|rpm CASE [TOOL]
#
# /work holds pkg/ (the package), and as the case needs them beside/ (another
# package), earlier/ (the one the package is an upgrade of, its files under
# /nix/store), later/ (a newer one). The environment holds COMMANDS,
# BESIDE_COMMANDS, BESIDE_USAGE_GREP, COMMANDS_ARGS, USAGE_GREP and
# EXPECT_FILES.
#
#   fresh             everything the package brings is root's and writable by
#                     root alone, leads nowhere into /nix, runs for root and for
#                     an ordinary user, and goes away on removal. An ordinary
#                     user tries to write to all of it. Removal of a DEB leaves
#                     a marker folder it did not make. Installing it closes an
#                     empty /bin.usr-is-merged and leaves one that holds a file.
#   beside            two packages installed together both run; with the first
#                     removed the second still does.
#   upgrade TOOL      over the earlier package, whose name it has and whose
#                     version it sorts above, with dpkg, apt or rpm: as fresh,
#                     and nothing is left under /nix; then over that with the
#                     later package, the same way.
#   beside-nix        with a real Nix store: installs, runs, is removed; Nix's
#                     files stay as they were and its store verifies.
#   beside-nix-earlier the earlier package installed where Nix is: the new one
#                     does not install and prints commands; run, they leave
#                     nothing an ordinary user writes, delete no file, drop the
#                     record, and Nix's store verifies.
set -euo pipefail
export LC_ALL=C

format=$1
case_name=$2
tool=${3:-}
failed=0

fail() {
  echo "linux-install-test: FAIL [$format $case_name${tool:+ $tool}]: $*" >&2
  failed=1
}

# report LIST MESSAGE: one failure naming the first entries of a list that is
# not empty
report() {
  local count
  count=$(wc -l <"$1")
  [ "$count" -eq 0 ] || fail "$2 ($count): $(head -n 5 "$1" | tr '\n' ' ')"
}

# snapshot OUT: path, type, mode, owner and link target of everything on the
# system, but for the package manager's own records and scratch folders
snapshot() {
  find / -xdev \( -path /proc -o -path /sys -o -path /dev -o -path /tmp \
    -o -path /run -o -path /work -o -path /var/tmp -o -path /var/log \
    -o -path /var/cache -o -path /var/lib/dpkg -o -path /var/lib/apt \
    -o -path /var/lib/rpm -o -path /var/lib/dnf -o -path /usr/lib/sysimage \) \
    -prune -o -printf '%p\t%y\t%m\t%U:%G\t%l\n' |
    sort -t "$(printf '\t')" -k1,1 >"$1"
}

new_entries() {
  awk -F '\t' 'NR == FNR { seen[$1] = 1; next } !($1 in seen)' "$1" "$2"
}

# unchanged BEFORE AFTER WHEN: everything the system had is still there, of the
# same type, mode, owner and link target
unchanged() {
  awk -F '\t' 'NR == FNR { now[$1] = $2 " " $3 " " $4 " " $5; next }
    !($1 in now) { print $1 " is gone;"; next }
    now[$1] != $2 " " $3 " " $4 " " $5 { print $1 " was " $2 " " $3 " " $4 ";" }' \
    "$2" "$1" >/tmp/changed
  report /tmp/changed "$3 changed what the system already had"
}

outside_nix() {
  awk -F '\t' '$1 !~ /^\/nix(\/|$)/'
}

as_ordinary() {
  chroot --userspec=65534:65534 --groups=65534 / "$@"
}

# written: of the "path<TAB>f|d" rows on standard input, the paths an ordinary
# user wrote to (a file opened for appending, a new file in a folder)
written() {
  # shellcheck disable=SC2016
  as_ordinary bash -c '
    while IFS=$(printf "\t") read -r path kind _; do
      case $kind in
        f) { : >>"$path"; } 2>/dev/null && printf "%s\n" "$path" ;;
        d) { : >"$path/.install-test-trial"; } 2>/dev/null &&
          { rm -f "$path/.install-test-trial"; printf "%s\n" "$path"; } ;;
      esac
    done
    true'
}

writable_under_nix() {
  [ ! -e /nix ] ||
    find /nix -xdev \( -type f -o -type d \) -printf '%p\t%y\n' | written
}

# controls: the write trial writes where the ordinary user may, and is refused
# on what belongs to the system
controls() {
  mkdir -p /tmp/own/folder
  : >/tmp/own/file
  chmod 711 /tmp/own
  chown 65534:65534 /tmp/own/folder /tmp/own/file
  printf '/tmp/own/file\tf\n/tmp/own/folder\td\n' | written >/tmp/control-own
  [ "$(wc -l </tmp/control-own)" -eq 2 ] ||
    fail "the write trial does not write where the ordinary user may"
  printf '/usr/bin/env\tf\n/usr/bin\td\n' | written >/tmp/control-system
  report /tmp/control-system "the control did not refuse"
}

package_in() {
  local files=("$1"/*."$format")
  [ -f "${files[0]}" ] || {
    echo "linux-install-test: no .$format in $1" >&2
    exit 1
  }
  echo "${files[0]}"
}

name_of() {
  case $format in
    deb) dpkg-deb -f "$1" Package ;;
    rpm) rpm -qp --nosignature --qf '%{NAME}' "$1" ;;
  esac
}

# install FILE [TOOL]: as a person would
install_file() {
  case ${2:-$format} in
    deb | apt) apt-get install -y -q "$1" ;;
    dpkg) dpkg -i "$1" ;;
    rpm) rpm -U --nosignature "$1" ;;
  esac
}

remove() {
  case $format in
    deb) dpkg -r "$1" ;;
    rpm) rpm -e "$1" ;;
  esac
}

installed_record() {
  case $format in
    deb) dpkg-query -W -f '${Status} ${Version}' "$1" ;;
    rpm) rpm -q "$1" ;;
  esac 2>/dev/null
}

# install_or_fail FILE [TOOL]
install_or_fail() {
  install_file "$@" >/tmp/install.log 2>&1 || {
    fail "$(basename "$1") does not install: $(tail -n 5 /tmp/install.log | tr '\n' ' ')"
    return 1
  }
}

# run_commands "a,b" [GREP]: every command runs for root and for an ordinary
# user with an empty HOME, and prints what is asked (GREP, else USAGE_GREP)
run_commands() {
  local commands command user home output args status wanted=${2-${USAGE_GREP:-}}
  IFS=',' read -ra commands <<<"$1"
  read -ra args <<<"${COMMANDS_ARGS:-}"
  for command in "${commands[@]}"; do
    for user in root ordinary; do
      home=$(mktemp -d)
      chown 65534:65534 "$home"
      status=0
      if [ "$user" = root ]; then
        output=$(env -i HOME="$home" PATH=/usr/bin:/bin \
          "/usr/bin/$command" ${args[@]+"${args[@]}"} 2>&1) || status=$?
      else
        output=$(as_ordinary /usr/bin/env -i HOME="$home" PATH=/usr/bin:/bin \
          "/usr/bin/$command" ${args[@]+"${args[@]}"} 2>&1) || status=$?
      fi
      # 126 and 127: the program, its interpreter or a library is not there
      if [ "$status" -ge 126 ]; then
        fail "$command does not run for the $user user ($status): $(head -n 3 <<<"$output" | tr '\n' ' ')"
      elif [ -n "$wanted" ] && ! grep -qF -- "$wanted" <<<"$output"; then
        fail "$command run by the $user user printed no [$wanted]: $(head -n 3 <<<"$output" | tr '\n' ' ')"
      fi
    done
  done
}

# installed_as_required: what the install left outside /nix, against
# /tmp/before; BROUGHT is left in /tmp/brought
installed_as_required() {
  snapshot /tmp/after
  new_entries /tmp/before /tmp/after | outside_nix >/tmp/brought
  unchanged /tmp/before /tmp/after "installing"
  [ -s /tmp/brought ] || fail "the package brought nothing"

  awk -F '\t' '$1 !~ /^\/(opt|usr\/bin|usr\/share)(\/|$)/ { print $1 ";" }' \
    /tmp/brought >/tmp/bad
  report /tmp/bad "brought outside /opt, the commands and /usr/share"
  awk -F '\t' '$4 != "0:0" { print $1 " is " $4 ";" }' /tmp/brought >/tmp/bad
  report /tmp/bad "brought by the package and not root's"
  awk -F '\t' '$2 != "l" && $3 ~ /([2367][0-7]|[2367])$/ { print $1 " (" $3 ");" }' \
    /tmp/brought >/tmp/bad
  report /tmp/bad "writable by more than root"
  awk -F '\t' '$2 != "l" && length($3) > 3 { print $1 " (" $3 ");" }' \
    /tmp/brought >/tmp/bad
  report /tmp/bad "setuid, setgid or sticky"
  written </tmp/brought >/tmp/bad
  report /tmp/bad "an ordinary user wrote to what the package installed"
  # the programs behind the command links, wherever the links lead
  awk -F '\t' '$2 == "l" && $1 ~ /^\/(usr\/)?bin\// { print $1 }' /tmp/brought |
    while IFS= read -r link; do printf '%s\tf\n' "$(readlink -f "$link")"; done |
    written >/tmp/bad
  report /tmp/bad "an ordinary user wrote an installed program"
  # /nix/store with no hash after it names no file, and may stay
  { grep -rlE '/nix/store/([0-9a-df-np-sv-z]{32}|e{32})' /opt 2>/dev/null || true
    find /opt /bin/ /usr/bin/ -type l -lname '/nix/*' 2>/dev/null || true
  } >/tmp/bad
  report /tmp/bad "names a store path"

  local path
  for path in ${EXPECT_FILES:-}; do
    [ -e "$path" ] || fail "missing after the install: $path"
  done
}

removed_entirely() {
  local name=$1
  remove "$name" >/tmp/remove.log 2>&1 ||
    fail "removal failed: $(tail -n 5 /tmp/remove.log | tr '\n' ' ')"
  snapshot /tmp/removed
  new_entries /tmp/before /tmp/removed | outside_nix | cut -f1 >/tmp/bad
  report /tmp/bad "left behind after removal"
  unchanged /tmp/before /tmp/removed "removing"
}

case_fresh() {
  local package name
  package=$(package_in /work/pkg)
  name=$(name_of "$package")
  controls
  snapshot /tmp/before
  install_or_fail "$package" || return 0
  installed_as_required
  [ ! -e /nix ] || fail "the package made /nix on a system that had none"
  run_commands "$COMMANDS"
  removed_entirely "$name"
  [ "$format" = deb ] || return 0
  # a folder with the name of the DEB's removal marker that was there before
  mkdir "/opt/.$name-removal"
  install_or_fail "$package" || return 0
  remove "$name" >/tmp/remove.log 2>&1 ||
    fail "removal failed: $(tail -n 5 /tmp/remove.log | tr '\n' ' ')"
  [ -d "/opt/.$name-removal" ] ||
    fail "removal took away a folder it did not make: /opt/.$name-removal"
  local left=/bin.usr-is-merged holds mode want
  [ ! -e "$left" ] || {
    fail "setup: $left is there already"
    return 0
  }
  for holds in "nothing" "a file"; do
    mkdir "$left"
    chmod 775 "$left"
    want=755
    if [ "$holds" != nothing ]; then
      # a name that a command substitution reads as no output
      : >"$left/"$'\n'
      want=775
    fi
    install_or_fail "$package" || return 0
    mode=$(stat -c %a "$left")
    [ "$mode" = "$want" ] ||
      fail "with $holds in it, $left is $mode after the install, not $want"
    remove "$name" >/tmp/remove.log 2>&1 ||
      fail "removal failed: $(tail -n 5 /tmp/remove.log | tr '\n' ' ')"
    rm -f "$left/"$'\n'
    rmdir "$left"
  done
}

case_beside() {
  local first second name other
  first=$(package_in /work/pkg)
  second=$(package_in /work/beside)
  name=$(name_of "$first")
  other=$(name_of "$second")
  [ "$name" != "$other" ] || fail "setup: both packages are called $name"
  snapshot /tmp/before
  install_or_fail "$first" || return 0
  install_or_fail "$second" || return 0
  run_commands "$COMMANDS"
  run_commands "$BESIDE_COMMANDS" "$BESIDE_USAGE_GREP"
  remove "$name" >/tmp/remove.log 2>&1 ||
    fail "removal of $name failed: $(tail -n 5 /tmp/remove.log | tr '\n' ' ')"
  run_commands "$BESIDE_COMMANDS" "$BESIDE_USAGE_GREP"
  removed_entirely "$other"
}

# as_fresh WHEN: after an upgrade, what a fresh install would leave
as_fresh() {
  installed_as_required
  run_commands "$COMMANDS"
  if [ -e /nix ]; then
    find /nix -xdev ! -type d >/tmp/bad
    report /tmp/bad "$1 left files or links under /nix"
    writable_under_nix >/tmp/bad
    report /tmp/bad "after $1 an ordinary user still writes under /nix"
  fi
}

case_upgrade() {
  local package earlier name later left=/bin.usr-is-merged diverted=false
  package=$(package_in /work/pkg)
  earlier=$(package_in /work/earlier)
  name=$(name_of "$package")
  [ "$name" = "$(name_of "$earlier")" ] || {
    fail "the package is called $name, the one it is an upgrade of $(name_of "$earlier")"
    return 0
  }
  # rpm -U refuses an older version itself; dpkg -i would take it
  [ "$format" != deb ] ||
    dpkg --compare-versions "$(dpkg-deb -f "$package" Version)" gt "$(dpkg-deb -f "$earlier" Version)" || {
    fail "version $(dpkg-deb -f "$package" Version) does not sort above $(dpkg-deb -f "$earlier" Version)"
    return 0
  }
  controls
  snapshot /tmp/before
  install_or_fail "$earlier" "$tool" || return 0
  [ -n "$(writable_under_nix)" ] ||
    fail "setup: the earlier package gives the write trial nothing to find"
  # Ubuntu keeps a /bin folder a package brings under another name
  if grep -q "$left" <<<"$(dpkg-divert --list /bin 2>/dev/null)"; then
    diverted=true
    [ "$(stat -c '%a %u' "$left")" = "775 0" ] ||
      fail "setup: the earlier package left no group-writable folder"
  fi
  install_or_fail "$package" "$tool" || return 0
  if "$diverted" && [ -e "$left" ]; then
    [ "$(stat -c '%a %u' "$left")" = "755 0" ] ||
      fail "after the upgrade $left is $(stat -c '%a, owner %u' "$left")"
    rmdir "$left" || fail "$left is not empty after the upgrade"
  fi
  as_fresh "the upgrade"
  if [ -d /work/later ]; then
    later=$(package_in /work/later)
    local was
    was=$(installed_record "$name")
    install_or_fail "$later" "$tool" || return 0
    [ "$(installed_record "$name")" != "$was" ] ||
      fail "the later package did not replace the installed one: $was"
    as_fresh "the upgrade to the later package"
  fi
  removed_entirely "$name"
}

# a Nix store as an installation leaves it
start_nix() {
  chgrp 30000 /nix/store
  chmod 1775 /nix/store
  mkdir -p /etc/nix /nix/var/nix
  printf 'build-users-group =\nsubstituters = file:///work/cache\nrequire-sigs = false\n' \
    >/etc/nix/nix.conf
  ln -s "$(cat /work/nixpkg)/bin/nix-store" /usr/local/bin/nix-store
  nix-store --load-db </work/nix.db
  modified >/tmp/bad
  report /tmp/bad "setup: Nix's store does not verify before anything is installed"
}

# modified: what Nix's own verification finds
modified() {
  local out status=0
  out=$(nix-store --verify --check-contents 2>&1) || status=$?
  grep -E "was modified|is missing|disappeared" <<<"$out" || true
  [ "$status" -eq 0 ] ||
    echo "nix-store --verify exits $status: $(tail -n 2 <<<"$out" | tr '\n' ' ')"
}

# every entry under /nix and every file's content, but for Nix's database
nix_on_disk() {
  { find /nix -xdev -path /nix/var/nix -prune -o \
    -printf '%p %y %m %U:%G %s %T@ %l\n' &&
    find /nix -xdev -path /nix/var/nix -prune -o -type f -exec sha256sum {} +; } |
    sort >"$1"
}

install_beside_nix() {
  local package name
  package=$(package_in /work/pkg)
  name=$(name_of "$package")
  snapshot /tmp/before
  nix_on_disk /tmp/nix-before
  install_or_fail "$package" || return 0
  run_commands "$COMMANDS"
  nix_on_disk /tmp/nix-installed
  comm -3 /tmp/nix-before /tmp/nix-installed >/tmp/bad
  report /tmp/bad "$1, installing changed what is under /nix"
  modified >/tmp/bad
  report /tmp/bad "$1, with the package installed Nix's store does not verify"
  remove "$name" >/tmp/remove.log 2>&1 || fail "$1, removal failed"
  nix_on_disk /tmp/nix-removed
  comm -3 /tmp/nix-before /tmp/nix-removed >/tmp/bad
  report /tmp/bad "$1, removing changed what is under /nix"
  modified >/tmp/bad
  report /tmp/bad "$1, after removal Nix's store does not verify"
  [ "$(stat -c '%a %g' /nix/store)" = "1775 30000" ] ||
    fail "$1, /nix/store is $(stat -c '%a %g' /nix/store)"
}

case_beside_nix() {
  start_nix
  install_beside_nix "beside Nix"
}

case_beside_nix_earlier() {
  local shared sample was record package name folder line
  package=$(package_in /work/pkg)
  name=$(name_of "$package")
  shared=$(cat /work/shared)
  start_nix
  controls
  sample=$(find "$shared" -type f | sort | sed -n 1p)
  was=$(stat -c '%a %i' "$sample")
  snapshot /tmp/before
  install_or_fail "$(package_in /work/earlier)" || return 0
  [ "$(stat -c '%a %i' "$sample")" != "$was" ] ||
    fail "setup: the earlier package did not write over $sample, which Nix has"
  [ -n "$(modified)" ] ||
    fail "setup: Nix's verification does not see what the earlier package wrote"
  # a link of an ordinary user in a folder the earlier package brought, to a
  # file outside it
  mkdir -p /tmp/own
  echo outside >/tmp/own/outside
  chown 65534:65534 /tmp/own/outside
  chmod 666 /tmp/own/outside
  folder=$(echo /nix/store/*-earlier-"$name"/trial)
  as_ordinary ln -s /tmp/own/outside "$folder/planted" ||
    fail "setup: the ordinary user could not plant a link in $folder"
  snapshot /tmp/with-earlier
  record=$(installed_record "$name")

  if install_file "$package" >/tmp/refusal.log 2>&1; then
    fail "the package installed over the earlier one with Nix there"
    return 0
  fi
  grep -qF "$name: not installed: this machine has Nix" /tmp/refusal.log ||
    fail "the refusal does not say why: $(tail -n 8 /tmp/refusal.log | tr '\n' ' ')"
  [ "$(installed_record "$name")" = "$record" ] ||
    fail "the stopped installation changed the installed package"
  # apt runs dpkg on a terminal of its own, which ends each line it prints with
  # a carriage return; a person copying the lines does not get it
  grep -E '^ *sudo ' /tmp/refusal.log | tr -d '\r' >/tmp/remedy || true
  [ -s /tmp/remedy ] || fail "the refusal prints no command"
  bash -eu /tmp/remedy >/tmp/remedy.log 2>&1 ||
    fail "a printed command failed: $(tail -n 5 /tmp/remedy.log | tr '\n' ' ')"
  writable_under_nix >/tmp/bad
  report /tmp/bad "after the printed commands an ordinary user still writes under /nix"
  [ "$(stat -c '%a %u:%g' /tmp/own/outside)" = "666 65534:65534" ] ||
    fail "the printed commands changed a file a planted link points at"
  awk -F '\t' '$1 ~ /^\/nix\// { print $1 }' /tmp/with-earlier |
    while IFS= read -r line; do
      [ -e "$line" ] || [ -L "$line" ] || echo "$line"
    done >/tmp/bad
  report /tmp/bad "the printed commands deleted files"
  # dpkg says "... ok installed", rpm the full name; a package that is gone is
  # "not-installed" or "is not installed"
  ! grep -qE " ok installed |^$name-[0-9]" <<<"$(installed_record "$name")" ||
    fail "the printed commands kept the record: $(installed_record "$name")"
  modified >/tmp/bad
  report /tmp/bad "after the printed commands Nix's store does not verify"
  install_beside_nix "after the printed commands"
}

# the printed commands write `sudo`; a system without it gets one that runs the
# command, the case being root already
if ! command -v sudo >/dev/null; then
  printf '#!/bin/sh\nexec "$@"\n' >/usr/local/bin/sudo
  chmod 755 /usr/local/bin/sudo
fi

"case_${case_name//-/_}"
[ "$failed" -eq 0 ] &&
  echo "linux-install-test: $format $case_name${tool:+ $tool} holds"
exit "$failed"
