# Nix Library

`paolino/dev-assets` exposes shared Nix helpers through its flake `lib` output:

```nix
# a commit of main from 4f1bd82c535b1f4d74c61ee83bad064d2f851e30 on; the older tags make DEB and RPM
# files that others than root can write
inputs.dev-assets.url = "github:paolino/dev-assets/<commit>";
```

Current exports:

- `lib.mkLinuxArtifacts` — AppImage + DEB + RPM (glibc) + optional musl tarball, per executable
- `lib.mkLinuxBundle` — the glibc AppImage/DEB/RPM half
- `lib.mkMuslTarball` — the static musl tarball half
- `lib.mkLinuxArtifactSmoke` — runs each built artifact and greps a usage string
- `lib.mkClosurePackages` — one DEB and one RPM of a package's closure with several commands on the path

The composite action [`linux-install-test`](../../linux-install-test/README.md) installs those
artifacts on Ubuntu and Fedora machines without Nix and runs every command. The shared workflow
[`linux-packages.yml`](../../README.md#releasing-linux-packages) runs it before anything is published.
- `lib.mkDarwinHomebrewBundle` — Darwin tarball + generated Homebrew formula

The library is intentionally small. It provides deterministic artifact builders
that project flakes can call, while CI workflows or GitHub Actions handle
networked release side effects. The top-level
[`README.md`](../../README.md) documents the full artifact matrix and the
per-repo wiring recipe.

## Linux helpers

`mkLinuxArtifacts` is the composite entry point — apply it per executable:

```nix
<exe>-linux-release-artifacts = inputs.dev-assets.lib.mkLinuxArtifacts {
  inherit pkgs system;
  executableName = "<exe>";
  version = packageVersion;
  glibcPackage = <exe-glibc>;   # produces AppImage + DEB + RPM
  muslPackage  = <exe-musl>;    # produces the static musl tarball; pass null to skip
  bundlers = inputs.bundlers;   # github:NixOS/bundlers, nixpkgs following yours
};
```

It composes `mkLinuxBundle` (glibc AppImage via the NixOS bundlers, DEB and RPM via `mkClosurePackages`) and
`mkMuslTarball` (the static tarball). The default artifact set is symmetric:
`[ "appimage" "deb" "rpm" "musl" ]`. Output names follow
`<exe>-<version>-<system>.<ext>` plus a per-exe/system `SHA256SUMS`.

`mkLinuxArtifactSmoke { inherit pkgs system; }` builds a check that runs each
AppImage and tarball and greps a usage string, and checks that each command of a
DEB or an RPM leads to an executable in the package (they run only installed,
their libraries being under `/opt`; the install test below does that); override `--usage-grep` when the executable
does not print the default `Usage:` token (e.g. an optparse-applicative tool
that prints `Missing:` on no args, or needs `--help`).

### Where the DEB and the RPM put their files

`mkClosurePackages` makes every DEB and RPM, of one command or several. The
whole runtime closure is installed under `/opt/<executableName>`, root's and
writable by root alone, and `/nix` is left to Nix. The store's path is replaced,
in every file and link, by one of the same length, so that no offset moves:

| name | folder | in the files |
|---|---|---|
| five characters (`ckeri`) | `/opt/ckeri` | `/opt/ckeri/<hash>-…` |
| fewer (`cwt`, `sckw`) | `/opt/cwt` | `/opt/./cwt/<hash>-…`, `/opt//sckw/<hash>-…` |
| 6 to 25 (`tx-view`) | `/opt/tx-view` | `/opt/tx-view/<first 30 of the hash>-…` |

From six characters on, `37 - length` characters of the 32 of the store hash
stay: 17 for a name of 20, 12 (60 bits) for one of 25. A longer name is
refused. Each package has its own folder, so two packages share no file.

An address is rewritten where it begins a path of its own. One that goes on
from a longer path or from a URL is left as it is when a folder of the package
laid out like the store says what it is, or when a URL stands before it and its
hash is not one of the closure; else the build refuses it.

The build refuses: a store path left in any file, compressed and archive files
included, among them one that goes on from a path nothing accounts for; two
store paths that become one name; an address, rewritten path or link that
named something in the package and no longer does; an archive that does not
read back, or that begins with compressed data. It lists, and lets pass, the
files that name `/nix/store` with no hash after it (in its log and in
`<package name>.store-named-alone` of `closurePackages`). Archives (zip, jar, wherever their first header sits) are
read and never rewritten. A file read as a ZIP that begins with compressed data
(gzip, xz, bzip2, zstd) is refused whatever it holds, because what it begins
with is not looked into: name the file to the maintainers of this packaging.

Known limit: a gzip whose contents carry a checksum of themselves no longer
matches it once a path inside was rewritten.

Known limit: a compressed file that is not a ZIP and opens with a zstd
skippable frame, as `pzstd` writes them, is not unpacked: a store path inside
it is neither rewritten nor refused.

The commands are linked into `/usr/bin`. With one command the installed package
is called as the program's store folder is (`cwt-stamped` for a derivation of
that name); with several it is called `executableName`. The installed version is
`artifactVersion`. Where a package published earlier
carries a version that sorts above the releases (the `1.0` of a derivation with
no version in its name), pass `versionEpoch = 1` and say there why: apt and
`rpm -U` otherwise refuse the release as older. An epoch can never be dropped
again.

On a machine with Nix where an earlier package of the same name has files under
`/nix/store`, the DEB and the RPM stop before unpacking anything and print the
commands to run, because removing that package would delete files Nix uses.

Ubuntu keeps a `/bin` folder a package brings as `/bin.usr-is-merged`. Once
installed, the DEB takes the write bits of group and others from that folder,
when it is a real folder, root's and empty.

### A product of several commands

A product whose commands are installed together passes them all:

```nix
linux-release-artifacts = inputs.dev-assets.lib.mkLinuxArtifacts {
  inherit pkgs system;
  executableName = "singular";                    # names the DEB and RPM
  commands = [ "singular" "open-datum" "devnet" ]; # every one on the path
  version = packageVersion;
  glibcPackage = product;                         # bin/ holds every command
  bundlers = inputs.bundlers;
};
```

Each command gets its own AppImage (`<command>-<version>-<system>.AppImage`);
the product gets one DEB and one RPM (`<executableName>-<version>-<system>`)
with every command linked into `/usr/bin`. `commandPackages` names, per command, the package
its AppImage is built from (by default the whole product), so a command that
needs less than the product ships less. `packageLinks` adds links to the DEB and the RPM, a
path under the package root to a path in the closure, for the data users read
beside the commands (for example `{ "usr/share/<name>" = "${product}/share/<name>"; }`).

The smoke harness takes `--commands a,b,c` for such a product, and
`--smoke-args "ARGS"` to run each command with arguments (for example
`--version`) instead of none, for a program whose no-argument run starts
something rather than printing its usage. The program it takes is the one the
artifact names (the AppImage's `entrypoint`, the package's `usr/bin` or `bin`
link), followed inside the extracted tree.

## mkDarwinHomebrewBundle

`mkDarwinHomebrewBundle` packages macOS command-line executables into a
deterministic Darwin tarball and generates the matching Homebrew formula.

It is designed for release workflows that need:

- a relocatable tarball containing `bin/` executables
- bundled non-system dynamic libraries under `libexec/lib/`
- Mach-O load paths rewritten to the bundled dylibs
- a generated Homebrew formula with the correct tarball SHA256
- `SHA256SUMS` and machine-readable release metadata

The helper must be applied to a Darwin `pkgs` set. A Linux machine can still
evaluate metadata for `packages.aarch64-darwin`, but the derivation can only
build on Darwin because it uses Apple Mach-O tooling.

## Usage Pattern

Import the helper by first applying repository-local `pkgs`, then passing
package-specific metadata:

```nix
let
  mkDarwinHomebrewBundle =
    inputs.dev-assets.lib.mkDarwinHomebrewBundle { inherit pkgs; };
in
{
  packages.aarch64-darwin.my-release-artifacts =
    mkDarwinHomebrewBundle {
      pname = "my-tool";
      version = "1.2.3";
      owner = "example";
      desc = "Example command-line tools";
      formulaClass = "MyTool";
      executables = {
        "my-tool" = myTool;
        "helper-tool" = helperTool;
      };
      executableNames = [ "my-tool" "helper-tool" ];
      formulaTest = ''
        assert_predicate bin/"helper-tool", :executable?
        system "#{bin}/my-tool", "--help"
      '';
      smokeCommands = [
        "my-tool --help >/dev/null"
        "helper-tool --help >/dev/null"
      ];
    };
}
```

The values in `executables` must be derivations that expose each command at
`${drv}/bin/<name>`. The names in `executableNames` define both the copied
commands and the Homebrew `bin.install` list.

## Output Layout

The derivation output directory contains:

```text
result/
|-- SHA256SUMS
|-- <formulaName>.rb
|-- <artifactName>
`-- release-metadata.json
```

By default, `<artifactName>` is:

```text
<pname>-<artifactVersion>-<system>.tar.gz
```

For `aarch64-darwin`, that usually means:

```text
my-tool-1.2.3-aarch64-darwin.tar.gz
```

The tarball unpacks to:

```text
./
|-- bin/
|   |-- my-tool
|   `-- helper-tool
`-- libexec/
    `-- lib/
        `-- <copied non-system dylibs>
```

`release-metadata.json` contains:

```json
{
  "pname": "my-tool",
  "version": "1.2.3",
  "artifactVersion": "1.2.3",
  "system": "aarch64-darwin",
  "artifact": "my-tool-1.2.3-aarch64-darwin.tar.gz",
  "formula": "my-tool.rb",
  "releaseTag": "v1.2.3",
  "url": "https://github.com/example/my-tool/releases/download/v1.2.3/my-tool-1.2.3-aarch64-darwin.tar.gz",
  "sha256": "<hex sha256>"
}
```

## Parameters

| Parameter | Default | Required | Description |
| --- | --- | --- | --- |
| `pname` | none | yes | Package name used in default artifact names and default repository name. |
| `version` | none | yes | Upstream package version. |
| `executables` | none | yes | Attribute set mapping command names to derivations. Each command must exist at `${drv}/bin/<name>`. |
| `owner` | none | yes | GitHub owner used in the generated release URL. |
| `repo` | `pname` | no | GitHub repository used in the generated release URL. |
| `executableNames` | `builtins.attrNames executables` | no | Ordered list of commands to copy and install. |
| `artifactVersion` | `version` | no | Version string embedded in the tarball name and derivation name. Useful for dev builds with commit suffixes. |
| `releaseTag` | `v${version}` | no | GitHub release tag used in the formula URL. |
| `artifactName` | `<pname>-<artifactVersion>-<system>.tar.gz` | no | Tarball filename. Override only when a repository has an existing release naming contract. |
| `desc` | none | yes | Homebrew formula description. |
| `homepage` | `https://github.com/${owner}/${repo}` | no | Homebrew formula homepage. |
| `formulaName` | `pname` | no | Homebrew formula filename without `.rb`. |
| `formulaClass` | none | yes | Ruby class name for the generated formula. |
| `formulaVersion` | `artifactVersion` | no | Homebrew formula `version`. |
| `formulaExtraLines` | empty | no | Extra Ruby lines inserted after the `version` line, for example `conflicts_with`. |
| `formulaTest` | executable assertions | no | Ruby body inserted inside `test do`. |
| `smokeCommands` | first executable `--help` | no | Shell commands run against the bundled `bin/` before the tarball is created. |
| `bundleTarball` | `null` | no | An already assembled, relocatable tarball with one top directory holding `bin/<name>` for every entry of `executableNames` (launchers, libraries and data as the product needs). It is smoke-tested unpacked and shipped byte for byte as the release tarball; the formula installs the whole folder under `libexec` and links the commands into `bin`. `executables` is then not needed. |

## Release and Development Outputs

Most repositories should expose two packages: one for immutable releases and one
for a moving development Homebrew build.

```nix
let
  sourceRevision = self.shortRev or (self.dirtyShortRev or "dirty");
  devArtifactVersion = "${packageVersion}-${sourceRevision}";

  mkDarwinHomebrewBundle =
    inputs.dev-assets.lib.mkDarwinHomebrewBundle { inherit pkgs; };

  mkToolBundle = args:
    mkDarwinHomebrewBundle ({
      pname = "my-tool";
      version = packageVersion;
      owner = "example";
      desc = "Example command-line tools";
      formulaClass = "MyTool";
      executables = {
        "my-tool" = myTool;
        "helper-tool" = helperTool;
      };
      executableNames = [ "my-tool" "helper-tool" ];
      smokeCommands = [ "my-tool --help >/dev/null" ];
    } // args);
in
{
  packages.aarch64-darwin.darwin-release-artifacts =
    mkToolBundle { };

  packages.aarch64-darwin.darwin-dev-homebrew-artifacts =
    mkToolBundle {
      artifactVersion = devArtifactVersion;
      releaseTag = "dev-homebrew";
      formulaName = "my-tool-dev";
      formulaClass = "MyToolDev";
      formulaVersion = devArtifactVersion;
      formulaExtraLines =
        "\n  conflicts_with \"my-tool\", because: \"both install the same command-line tools\"";
    };
}
```

This keeps project-specific metadata in the project flake while the bundling
mechanics remain shared.

## How the Bundle Is Built

The derivation performs these steps:

1. Copy each selected executable into `bundle/bin`.
2. Use `otool -L` to find dynamic library dependencies.
3. Ignore system libraries under `/usr/lib`, `/System`, and existing `@...`
   install names.
4. Copy non-system dylibs into `bundle/libexec/lib`.
5. Rewrite executable load paths to `@executable_path/../libexec/lib/<dylib>`.
6. Rewrite bundled dylib IDs to `@loader_path/<dylib>`.
7. Recursively inspect copied dylibs until the non-system dependency queue is
   empty.
8. Run `smokeCommands` with the bundle `bin/` on `PATH`.
9. Create a deterministic tarball with stable ordering, owner, group, and mtime.
10. Compute the tarball SHA256.
11. Write `SHA256SUMS`, `release-metadata.json`, and the Homebrew formula.

## Relationship to the GitHub Action

`mkDarwinHomebrewBundle` builds files. It does not upload them or mutate any
external repository.

Use the `darwin-homebrew-release` composite action for CI-side behavior:

- invoke `nix build`
- smoke-test the tarball on a GitHub macOS runner
- rewrite the generated formula to a local `file://` tarball URL on pull
  requests
- run `brew install` and `brew test`
- upload workflow artifacts
- optionally publish GitHub release assets
- optionally update the Homebrew tap

That boundary keeps Nix builds deterministic and keeps secrets/network access in
GitHub Actions.

## Verification Commands

Useful local checks:

```bash
# Confirm the helper is exported.
nix eval .#lib --apply 'lib: builtins.hasAttr "mkDarwinHomebrewBundle" lib'

# Check a consumer can evaluate Darwin package metadata from Linux.
nix eval .#packages.aarch64-darwin.darwin-release-artifacts.passthru.artifactName
nix eval .#packages.aarch64-darwin.darwin-release-artifacts.passthru.formulaFile

# Build on a Darwin machine.
nix build .#darwin-release-artifacts
nix build .#darwin-dev-homebrew-artifacts
```

The build itself must run on Darwin because it uses `otool` and
`install_name_tool` and asserts `pkgs.stdenv.isDarwin`.

## Limitations

- The helper targets command-line tools, not `.app` bundles or signed/notarized
  macOS applications.
- It does not codesign or notarize binaries.
- It only follows non-system dylibs visible through `otool -L`.
- It expects formulae that install files from the tarball, not formulae that
  build from source.
- It does not publish GitHub releases or update Homebrew taps. Use a workflow or
  composite action for those side effects.

## Amaru Reference

`lambdasistemi/amaru-treasury-tx` is the reference consumer for this helper. It
uses the helper to expose:

- `.#packages.aarch64-darwin.darwin-release-artifacts`
- `.#packages.aarch64-darwin.darwin-dev-homebrew-artifacts`

Those outputs are then consumed by the Darwin release workflow and the shared
Homebrew release action.
