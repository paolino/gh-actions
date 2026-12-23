# DEB and RPM of one package's whole runtime closure, with commands of it
# linked onto the path.
#
# The closure is installed under /opt/<folder>, root's and writable by root
# alone, and /nix is left to Nix: relocate.py replaces the store's path, in
# every file and link, with one of the same length, and refuses the build where
# it cannot. Each package owns its own folder, so two packages share no file
# and removing one leaves the other whole.
#
# `links` adds further links into the package, a path under the package root
# (for example `usr/share/<name>`) to an absolute path inside the closure: the
# data a product's users read beside its commands, at a path they can name.
{ pkgs
, lib ? pkgs.lib
  # the installed package's name
, name
, version
, package
, commands
, formats ? [ "deb" "rpm" ]
, links ? { }
  # the folder under /opt, up to 25 characters
, folder ? name
  # where the commands are linked
, binDir ? "usr/bin"
  # An epoch of the installed version, for a package whose published version
  # sorts above its releases. It can never be dropped again, so the caller
  # names it and says why; nothing here guesses it.
, versionEpoch ? null
}:
let
  closure = pkgs.closureInfo { rootPaths = [ package ]; };
  want = format: builtins.elem format formats;
  linkPaths = map (command: "/${binDir}/${command}") commands
    ++ map (path: "/${path}") (builtins.attrNames links);

  linkCommands = lib.concatMapStringsSep "\n"
    (command: ''
      [ -x ${lib.escapeShellArg "${package}/bin/${command}"} ] || {
        echo ${lib.escapeShellArg "mk-closure-packages: ${package} has no bin/${command}"} >&2
        exit 1
      }
      ln -s ${lib.escapeShellArg "${package}/bin/${command}"} root/${binDir}/${lib.escapeShellArg command}
    '')
    commands;
  linkData = lib.concatStringsSep "\n" (lib.mapAttrsToList
    (path: target: ''
      [ -e root/opt/${folder}/${lib.escapeShellArg (lib.removePrefix "${builtins.storeDir}/" "${target}")} ] || {
        echo ${lib.escapeShellArg "mk-closure-packages: the link target ${target} of ${path} is not in the package closure"} >&2
        exit 1
      }
      mkdir -p "root/$(dirname ${lib.escapeShellArg path})"
      ln -s ${lib.escapeShellArg target} root/${lib.escapeShellArg path}
    '')
    links);

  script = file: replacements:
    pkgs.writeText (baseNameOf file) (builtins.replaceStrings
      (map (key: "@${key}@") (builtins.attrNames replacements))
      (builtins.attrValues replacements)
      (builtins.readFile file));
  preinstall = { list, dropRecord }: script ./package-preinstall.sh {
    inherit name list;
    drop_record = dropRecord;
  };
  removed = lib.concatStringsSep " " linkPaths;
  debScripts = {
    preinstall = preinstall {
      list = "dpkg -L ${name}";
      dropRecord = "sudo rm -f ${removed} && sudo sh -c ': > /var/lib/dpkg/info/${name}.list' && sudo dpkg --remove ${name}";
    };
    prerm = script ./package-prerm.sh { inherit name; };
    postrm = script ./package-postrm.sh { inherit name; };
  };
  rpmScripts.preinstall = preinstall {
    list = "rpm -ql ${name}";
    dropRecord = "sudo rm -f ${removed} && sudo rpm -e --justdb ${name}";
  };

  build = format: scripts: options: ''
    rm -rf scripts
    mkdir scripts
    ${lib.concatStringsSep "\n" (lib.mapAttrsToList
      (kind: file: "install -m 644 ${file} scripts/${kind}") scripts)}
    shellcheck scripts/*
    ${lib.optionalString (format == "rpm") ''
      # rpm expands macros in its scripts
      sed -i 's/%/%%/g' scripts/*
    ''}
    fpm -s dir -t ${format} -n ${lib.escapeShellArg name} \
      -v ${lib.escapeShellArg version} \
      ${lib.optionalString (versionEpoch != null) "--epoch ${toString versionEpoch}"} \
      -C root -p "$out/${name}.${format}" ${options} $(ls root)
  '';
in
assert commands != [ ];
pkgs.runCommand "${name}-${version}-closure-packages"
  {
    nativeBuildInputs = [
      pkgs.fpm
      pkgs.rpm
      pkgs.binutils
      pkgs.coreutils
      pkgs.findutils
      pkgs.gnutar
      pkgs.gzip
      pkgs.python3
      pkgs.zstd
      pkgs.shellcheck
    ];
    passthru = { inherit closure commands links folder; };
  } ''
  set -euo pipefail
  export HOME="$TMPDIR" LC_ALL=C
  mkdir -p root/opt/${folder} root/${binDir} "$out"
  # symbolic links stay links; hard links are not kept: the store links equal
  # files of different paths together, and dpkg refuses an archive whose hard
  # links point into another package path it has not unpacked yet
  while IFS= read -r path; do
    cp -R -P --preserve=mode,timestamps "$path" root/opt/${folder}/
  done < ${closure}/store-paths
  # the store is read-only; installed, root writes it and nobody else, and what
  # is executable stays so
  chmod -R u+w,go-w root
  ${linkCommands}
  ${linkData}
  python3 -B ${./relocate.py} --root root --folder ${lib.escapeShellArg folder} \
    --closure ${closure}/store-paths --bare-list "$out/${name}.store-named-alone"
  # the store gives every file the same time, and compiled Python files are
  # checked against it
  find root -exec touch -h -d @1 {} +
  ${lib.optionalString (want "deb") (build "deb" debScripts
    "--deb-no-default-config-files --before-install scripts/preinstall --before-remove scripts/prerm --after-remove scripts/postrm")}
  ${lib.optionalString (want "rpm") (build "rpm" rpmScripts
    # the RPM owns every folder it brings below /opt, so that removing it takes
    # them away; the system's folders stay the system's
    "--rpm-os linux --before-install scripts/preinstall --rpm-auto-add-directories --rpm-auto-add-exclude-directories /opt --rpm-auto-add-exclude-directories /bin --rpm-auto-add-exclude-directories /usr --rpm-auto-add-exclude-directories /usr/bin --rpm-auto-add-exclude-directories /usr/share")}
  ls -l "$out"
''
