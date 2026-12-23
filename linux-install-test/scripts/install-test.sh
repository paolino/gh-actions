#!/usr/bin/env bash
# The artifacts as a user meets them. Each DEB and RPM is installed in clean
# containers of Debian, Ubuntu and Fedora that have no /nix, or a Nix of their
# own, and checked there by in-container.sh; each AppImage is run as a file.
# An extraction smoke runs a program on a machine that already holds its store
# paths; this does not.
set -euo pipefail

fail() {
  echo "linux-install-test: FAIL $*" >&2
  exit 1
}
command -v docker >/dev/null 2>&1 || fail "needs docker on the runner"
for name in INPUT_ARTIFACTS_DIR INPUT_ARTIFACT_VERSION INPUT_EXECUTABLE_NAME; do
  [ -n "${!name:-}" ] || fail "needs $name"
done

here="$(cd "$(dirname "$0")" && pwd -P)"
dir="$(cd "$INPUT_ARTIFACTS_DIR" && pwd -P)"
exe="$INPUT_EXECUTABLE_NAME"
system="${INPUT_SYSTEM_SUFFIX:-x86_64-linux}"
base="$exe-$INPUT_ARTIFACT_VERSION-$system"
commands="${INPUT_COMMANDS:-}"
[ -n "$commands" ] || commands="$exe"
debian="${INPUT_DEBIAN_IMAGE:-debian@sha256:09afc6087a444deec19abd798c3329eb75ced50e45e37455e4fe638ef4bc84db}"
ubuntu="${INPUT_UBUNTU_IMAGE:-ubuntu:24.04}"
fedora="${INPUT_FEDORA_IMAGE:-fedora:41}"
nix_cases="${INPUT_NIX_CASES:-true}"
artifacts="${INPUT_ARTIFACTS:-appimage,deb,rpm}"
IFS=',' read -ra wanted <<<"$artifacts"
IFS=',' read -ra wanted_commands <<<"$commands"

beside_dir="" beside_commands="" beside_base=""
if [ -n "${INPUT_BESIDE_ARTIFACTS_DIR:-}" ]; then
  [ -n "${INPUT_BESIDE_ARTIFACT_VERSION:-}" ] &&
    [ -n "${INPUT_BESIDE_EXECUTABLE_NAME:-}" ] ||
    fail "a package beside needs beside-artifact-version and beside-executable-name"
  beside_dir="$(cd "$INPUT_BESIDE_ARTIFACTS_DIR" && pwd -P)"
  beside_commands="${INPUT_BESIDE_COMMANDS:-$INPUT_BESIDE_EXECUTABLE_NAME}"
  beside_base="$INPUT_BESIDE_EXECUTABLE_NAME-$INPUT_BESIDE_ARTIFACT_VERSION-$system"
fi
later_dir="" later_base=""
if [ -n "${INPUT_LATER_ARTIFACTS_DIR:-}" ]; then
  [ -n "${INPUT_LATER_ARTIFACT_VERSION:-}" ] ||
    fail "a later package needs later-artifact-version"
  later_dir="$(cd "$INPUT_LATER_ARTIFACTS_DIR" && pwd -P)"
  later_base="$exe-$INPUT_LATER_ARTIFACT_VERSION-$system"
fi
if [ "$nix_cases" = true ]; then
  command -v nix >/dev/null 2>&1 ||
    fail "the upgrade cases and the cases beside Nix need nix on the runner; nix-cases: false leaves them out"
fi

work="$(mktemp -d)"
# no set-group-ID bit is inherited by what is made under it
chmod g-s "$work"
: >"$work/containers"
cleanup() {
  while read -r name; do
    docker rm -f "$name" >/dev/null 2>&1 || true
  done <"$work/containers"
  chmod -R u+w "$work"
  rm -rf "$work"
}
trap cleanup EXIT

failures=0

nix_run() {
  nix --extra-experimental-features 'nix-command flakes' "$@"
}

with_packagers() {
  nix_run shell --inputs-from "$here/../.." \
    nixpkgs#fpm nixpkgs#rpm nixpkgs#binutils nixpkgs#dpkg --command "$@"
}

# earlier FORMAT PACKAGE DIR: an older package of the same name, of version 1.0
# where the new one has an epoch and 0 otherwise, its files under /nix/store and
# open to everyone, holding one store path that Nix has too
earlier() {
  local format=$1 package=$2 out=$3 name epoch version own root command link
  local -a options
  case $format in
    deb)
      name=$(with_packagers dpkg-deb -f "$package" Package)
      epoch=$(with_packagers dpkg-deb -f "$package" Version | grep -c : || true)
      with_packagers dpkg-deb -c "$package" | awk '{ print substr($6, 2) }' >"$out.paths"
      options=(--deb-no-default-config-files)
      ;;
    rpm)
      name=$(with_packagers rpm -qp --nosignature --qf '%{NAME}' "$package")
      epoch=$(with_packagers rpm -qp --nosignature --qf '%{EPOCH}' "$package" |
        grep -vc none || true)
      with_packagers rpm -qpl --nosignature "$package" >"$out.paths"
      # folders of the system stay the system's: rpm would rewrite the mode of
      # one that is there
      options=(--rpm-auto-add-directories --rpm-defattrdir 777
        --rpm-auto-add-exclude-directories /bin
        --rpm-auto-add-exclude-directories /usr
        --rpm-auto-add-exclude-directories /usr/bin
        --rpm-auto-add-exclude-directories /nix
        --rpm-auto-add-exclude-directories /nix/store)
      ;;
  esac
  [ "$epoch" = 0 ] && version=0 || version=1.0
  root=$out/root
  own=/nix/store/00000000000000000000000000000000-earlier-$name
  mkdir -p "$root/nix/store" "$root$own/bin"
  cp -R --preserve=mode "$shared" "$root/nix/store/"
  for command in "${wanted_commands[@]}"; do
    link=$(grep -E -m 1 "^(/usr)?/bin/$command\$" "$out.paths") ||
      fail "setup: $(basename "$package") has no link for $command"
    printf '#!/bin/sh\necho earlier\n' >"$root$own/bin/$command"
    mkdir -p "$root$(dirname "$link")"
    ln -s "$own/bin/$command" "$root$link"
  done
  chmod -R a+rwx "$root"
  local -a top=(nix)
  [ -d "$root/bin" ] && top+=(bin)
  [ -d "$root/usr" ] && top+=(usr)
  with_packagers fpm -s dir -t "$format" -n "$name" -v "$version" -C "$root" \
    --workdir "$out" -p "$out/" "${options[@]}" "${top[@]}" >"$out/fpm.log" 2>&1 ||
    fail "setup: no earlier package: $(tail -n 3 "$out/fpm.log" | tr '\n' ' ')"
}

# a Nix store for the cases beside Nix: Nix itself and one store path the
# earlier package holds too, with its database and a cache to repair from
prepare_nix() {
  local nixpkg
  local -a closure
  nixpkg=$(dirname "$(dirname "$(readlink -f "$(command -v nix-store)")")")
  mkdir -p "$work/nix/work"
  mapfile -t closure < <(nix-store -qR "$nixpkg" "$shared" | sort -u)
  nix-store --dump-db "${closure[@]}" >"$work/nix/work/nix.db"
  nix_run copy --to "file://$work/nix/work/cache?compression=none" "${closure[@]}" ||
    fail "setup: the cache for Nix could not be written"
  echo "$shared" >"$work/nix/work/shared"
  echo "$nixpkg" >"$work/nix/work/nixpkg"
  tar -C / --hard-dereference -cf "$work/nix.tar" "${closure[@]#/}"
}

# case_in FORMAT IMAGE CASE [TOOL]
case_in() {
  local format=$1 image=$2 case_name=$3 tool=${4:-} stage name
  stage=$work/stage
  name=linux-install-test-$$-$((++counter))
  rm -rf "$stage"
  mkdir -p "$stage/work/pkg"
  cp "$here/in-container.sh" "$stage/work/"
  cp "$dir/$base.$format" "$stage/work/pkg/"
  case $case_name in
    beside)
      mkdir -p "$stage/work/beside"
      cp "$beside_dir/$beside_base.$format" "$stage/work/beside/"
      ;;
    upgrade)
      mkdir -p "$stage/work/earlier"
      cp "$work/earlier-$format"/*."$format" "$stage/work/earlier/"
      if [ -n "$later_dir" ]; then
        mkdir -p "$stage/work/later"
        cp "$later_dir/$later_base.$format" "$stage/work/later/"
      fi
      ;;
    beside-nix*)
      cp -R "$work/nix/work/." "$stage/work/"
      mkdir -p "$stage/work/earlier"
      cp "$work/earlier-$format"/*."$format" "$stage/work/earlier/"
      ;;
  esac
  docker create --name "$name" --network none \
    -e COMMANDS="$commands" -e BESIDE_COMMANDS="$beside_commands" \
    -e COMMANDS_ARGS="${INPUT_SMOKE_ARGS:-}" \
    -e USAGE_GREP="${INPUT_USAGE_GREP:-}" \
    -e BESIDE_USAGE_GREP="${INPUT_BESIDE_USAGE_GREP:-}" \
    -e EXPECT_FILES="${INPUT_EXPECT_FILES:-}" \
    "$image" bash /work/in-container.sh "$format" "$case_name" ${tool:+"$tool"} >/dev/null
  # recorded only now: the cleanup removes containers this run created, never one
  # that already had the name
  echo "$name" >>"$work/containers"
  docker cp "$stage/work" "$name:/work"
  case $case_name in
    beside-nix*) docker cp - "$name:/" <"$work/nix.tar" ;;
  esac
  echo "--- $format on ${image%@*}: $case_name $tool"
  docker start --attach "$name" || failures=$((failures + 1))
  docker rm -f "$name" >/dev/null
}
counter=0

packages=()
for artifact in "${wanted[@]}"; do
  case "$artifact" in
    deb | rpm)
      [ -f "$dir/$base.$artifact" ] || fail "no $base.$artifact in $dir"
      packages+=("$artifact")
      ;;
    appimage) ;;
    *) fail "unknown artifact $artifact" ;;
  esac
done

if [ "$nix_cases" = true ] && [ "${#packages[@]}" -gt 0 ]; then
  nixpkg=$(dirname "$(dirname "$(readlink -f "$(command -v nix-store)")")")
  shared=$(nix-store -qR "$nixpkg" | grep -E -m 1 -- '-(zlib|bzip2|xz)-[0-9.]+$') ||
    fail "setup: no small library in Nix's own closure to share"
  prepare_nix
  for format in "${packages[@]}"; do
    mkdir -p "$work/earlier-$format"
    earlier "$format" "$dir/$base.$format" "$work/earlier-$format"
  done
elif [ "${#packages[@]}" -gt 0 ]; then
  echo "linux-install-test: nix-cases is $nix_cases: the upgrade cases and the cases beside Nix did not run"
fi

for format in "${packages[@]}"; do
  case $format in
    deb) image=$debian tools=(dpkg apt) ;;
    rpm) image=$fedora tools=(rpm) ;;
  esac
  case_in "$format" "$image" fresh
  [ "$format" != deb ] || case_in deb "$ubuntu" fresh
  if [ -n "$beside_dir" ]; then
    [ -f "$beside_dir/$beside_base.$format" ] || fail "no $beside_base.$format in $beside_dir"
    case_in "$format" "$image" beside
  fi
  if [ "$nix_cases" = true ]; then
    for tool in "${tools[@]}"; do
      case_in "$format" "$image" upgrade "$tool"
    done
    case_in "$format" "$image" beside-nix
    case_in "$format" "$image" beside-nix-earlier
  fi
done

# an AppImage mounts itself (FUSE) and maps its store (user namespaces), which a
# desktop allows and a default container does not
for artifact in "${wanted[@]}"; do
  [ "$artifact" = appimage ] || continue
  for command in "${wanted_commands[@]}"; do
    image="$command-$INPUT_ARTIFACT_VERSION-$system.AppImage"
    [ -f "$dir/$image" ] || fail "no $image in $dir"
    docker run --rm --privileged \
      -e COMMANDS_ARGS="${INPUT_SMOKE_ARGS:-}" -e USAGE_GREP="${INPUT_USAGE_GREP:-}" \
      -v "$dir:/artifacts:ro" "$ubuntu" bash -c "
        set -euo pipefail
        [ ! -e /nix ] || { echo 'the image already has /nix' >&2; exit 1; }
        cp /artifacts/$image /tmp/$command
        chmod +x /tmp/$command
        read -ra args <<<\"\${COMMANDS_ARGS:-}\"
        output=\$(/tmp/$command \${args[@]+\"\${args[@]}\"} 2>&1 || true)
        printf '%s: %s\n' $command \"\$(printf '%s' \"\$output\" | head -n 1)\"
        [ -z \"\$USAGE_GREP\" ] || grep -qF -- \"\$USAGE_GREP\" <<<\"\$output\"
      " || fail "the AppImage $image does not run on $ubuntu"
  done
  echo "linux-install-test: AppImages of ${commands} run on $ubuntu"
done

[ "$failures" -eq 0 ] || fail "$failures cases did not hold"
echo "linux-install-test: OK ($artifacts; $commands)"
