# Build a configurable set of glibc Linux artifacts (AppImage / DEB / RPM) for
# one package on one system, via NixOS/bundlers. Generalized from the
# linux-release.nix that consumers used to copy. aarch64 callers typically pass
# `artifacts = [ "appimage" ]` (DEB/RPM are x86_64-only in our matrix).
#
# The AppImages are the NixOS bundlers'. The DEB and the RPM are
# mk-closure-packages.nix's: the closure under /opt/<executableName>, root's
# and writable by root alone.
#
# `commands` lists the package's commands a user installs. The DEB and the RPM
# link every command into /usr/bin: a package that brings /bin itself leaves a
# stray /bin.usr-is-merged behind on Ubuntu. With one command (the default,
# `executableName`) the link is to the package's main program and the installed
# package is called as the program's store folder is (`cwt-stamped` for a
# derivation of that name). With several, every command gets its own AppImage
# (`<command>-<version>-<system>`) and the product gets one DEB and one RPM,
# called `executableName`.
{ pkgs
, system
, executableName
, version
, artifactVersion ? version
, package
, bundlers
, artifacts ? [ "appimage" "deb" "rpm" ]
, commands ? [ executableName ]
  # per command, the package its AppImage is built from (default: the whole
  # product); a command that needs less than the product ships less
, commandPackages ? { }
  # further links in the DEB and RPM (mk-closure-packages.nix links), for
  # example the data its users read beside the commands
, packageLinks ? { }
  # an epoch of the installed version (mk-closure-packages.nix versionEpoch)
, versionEpoch ? null
}:
let
  lib = pkgs.lib;
  want = name: builtins.elem name artifacts;
  multi = commands != [ executableName ];
  base = "${executableName}-${artifactVersion}-${system}";
  # one command as the main program of its package, for the AppImage of it
  withMain = command: pkgs.symlinkJoin {
    name = "${command}-${artifactVersion}";
    paths = [ (commandPackages.${command} or package) ];
    meta.mainProgram = command;
  };
  appImageOf = command: bundlers.bundlers.${system}.toAppImage (withMain command);
  appImage = bundlers.bundlers.${system}.toAppImage package;
  # the single command: the main program, and the name its store folder gives
  program = builtins.unsafeDiscardStringContext (lib.getExe package);
  programFolder = baseNameOf (dirOf (dirOf program));
  installedName =
    if multi then executableName
    else (builtins.parseDrvName (builtins.substring 33 (-1) programFolder)).name;
  closurePackages = import ./mk-closure-packages.nix ({
    inherit pkgs versionEpoch;
    name = installedName;
    folder = executableName;
    version = artifactVersion;
    links = packageLinks;
    formats = builtins.filter want [ "deb" "rpm" ];
  } // (if multi then { inherit package commands; } else {
    package = lib.getBin package;
    commands = [ (baseNameOf program) ];
  }));
  appImages = if multi then
    lib.concatMapStringsSep "\n"
      (command: ''cp -L ${appImageOf command} "$out/${command}-${artifactVersion}-${system}.AppImage"'')
      commands
  else ''cp -L ${appImage} "$out/${base}.AppImage"'';
in
pkgs.runCommand "${executableName}-${artifactVersion}-${system}-glibc-artifacts"
  {
    nativeBuildInputs = [ pkgs.coreutils pkgs.findutils ];
    passthru = {
      inherit appImage commands closurePackages;
      deb = closurePackages;
      rpm = closurePackages;
    };
  } ''
  mkdir -p "$out"
  ${lib.optionalString (want "appimage") appImages}
  ${lib.optionalString (want "deb") ''
    cp ${closurePackages}/${installedName}.deb "$out/${base}.deb"
  ''}
  ${lib.optionalString (want "rpm") ''
    cp ${closurePackages}/${installedName}.rpm "$out/${base}.rpm"
  ''}
''
