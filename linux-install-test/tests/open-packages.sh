#!/usr/bin/env bash
# A made-up DEB and RPM with a file and a folder that anybody can write are
# refused by the install test, for that and for nothing else. The same packages
# without the write bits pass, so the refusal is not of the way they are made.
#
# Needs dpkg-deb, rpmbuild and docker.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
for tool in dpkg-deb rpmbuild docker; do
  command -v "$tool" >/dev/null || {
    echo "open-packages: needs $tool" >&2
    exit 1
  }
done
tmp="$(mktemp -d)"
chmod g-s "$tmp"
trap 'rm -rf "$tmp"' EXIT
base=made-2.0-x86_64-linux

# make VARIANT FILE-MODE FOLDER-MODE
make() {
  local dir="$tmp/$1" file_mode=$2 folder_mode=$3 tree="$tmp/$1/tree"
  mkdir -p "$dir/packages" "$tree/opt/made/bin" "$tree/opt/made/share" "$tree/opt/made/spool" \
    "$tree/usr/bin"
  printf '#!/bin/sh\necho made-up program\n' >"$tree/opt/made/bin/made"
  echo data >"$tree/opt/made/share/data"
  ln -s /opt/made/bin/made "$tree/usr/bin/made"
  chmod -R u=rwX,go=rX "$tree"
  chmod 755 "$tree/opt/made/bin/made"
  chmod "$file_mode" "$tree/opt/made/share/data"
  chmod "$folder_mode" "$tree/opt/made/spool"

  cp -a "$tree" "$dir/deb"
  mkdir -m 755 "$dir/deb/DEBIAN"
  cat >"$dir/deb/DEBIAN/control" <<CONTROL
Package: made
Version: 2.0
Architecture: all
Maintainer: nobody <nobody@example.invalid>
Description: made-up package
CONTROL
  # the install test expects of a DEB what the scripts of the packaging do: they
  # keep /opt at removal, among other things
  for script in postinst prerm postrm; do
    sed "s/@name@/made/g" "$here/../../nix/lib/package-$script.sh" >"$dir/deb/DEBIAN/$script"
    chmod 755 "$dir/deb/DEBIAN/$script"
  done
  dpkg-deb --root-owner-group -b "$dir/deb" "$dir/packages/$base.deb" >/dev/null

  cat >"$dir/made.spec" <<SPEC
%define __os_install_post %{nil}
Name: made
Version: 2.0
Release: 1
Summary: made-up package
License: MIT
BuildArch: noarch
AutoReqProv: no

%description
made-up package

%install
cp -a $tree/. %{buildroot}/

%files
%dir %attr(0755,root,root) /opt/made
%dir %attr(0755,root,root) /opt/made/bin
%attr(0755,root,root) /opt/made/bin/made
%dir %attr(0755,root,root) /opt/made/share
%attr($file_mode,root,root) /opt/made/share/data
%dir %attr($folder_mode,root,root) /opt/made/spool
/usr/bin/made
SPEC
  rpmbuild --define "_topdir $dir/rpm" --define "_tmppath $dir" -bb "$dir/made.spec" \
    >"$dir/rpmbuild.log" 2>&1 || {
    cat "$dir/rpmbuild.log" >&2
    exit 1
  }
  cp "$dir"/rpm/RPMS/noarch/*.rpm "$dir/packages/$base.rpm"
}

install_test() {
  env INPUT_ARTIFACTS_DIR="$tmp/$1/packages" INPUT_ARTIFACT_VERSION=2.0 INPUT_EXECUTABLE_NAME=made \
    INPUT_ARTIFACTS=deb,rpm INPUT_NIX_CASES=false INPUT_USAGE_GREP=made-up \
    INPUT_SYSTEM_SUFFIX=x86_64-linux bash "$here/../scripts/install-test.sh" >"$tmp/$1.log" 2>&1
}

make closed 0644 0755
make open 0666 0777

install_test closed || {
  cat "$tmp/closed.log" >&2
  echo "open-packages: FAIL the closed packages are refused" >&2
  exit 1
}
if install_test open; then
  cat "$tmp/open.log" >&2
  echo "open-packages: FAIL the open packages pass" >&2
  exit 1
fi

# every failure the install test reported, and no other: the DEB on Debian and
# on Ubuntu, the RPM on Fedora
refusals() {
  local format=$1
  printf 'linux-install-test: FAIL [%s fresh]: writable by more than root (2): /opt/made/share/data (666); /opt/made/spool (777);\n' "$format"
  printf 'linux-install-test: FAIL [%s fresh]: an ordinary user wrote to what the package installed (2): /opt/made/share/data /opt/made/spool\n' "$format"
}
{
  refusals deb
  refusals deb
  refusals rpm
  echo "linux-install-test: FAIL 3 cases did not hold"
} >"$tmp/expected"
{ grep -E '^linux-install-test: FAIL' "$tmp/open.log" || true; } | sed 's/ *$//' >"$tmp/got"
diff -u "$tmp/expected" "$tmp/got" || {
  cat "$tmp/open.log" >&2
  echo "open-packages: FAIL the open packages are not refused for being open, and only that" >&2
  exit 1
}
sed -n 's/^linux-install-test: FAIL /refused: /p' "$tmp/open.log"
echo "open-packages: OK"
