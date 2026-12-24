# Linux install test composite action

Install the artifacts of `lib.mkLinuxArtifacts` the way a user does, and check
what they leave. Each case of each package runs in its own container with no
network, on Debian for the DEB and on Fedora for the RPM:

- **fresh** (the DEB on Ubuntu too): everything the package brought is root's
  and writable by root alone, names no store path, runs for root and for an
  ordinary user with an empty HOME, and goes away on removal. An ordinary user
  tries to write to all of it; the same trial is refused on a file of the
  system and succeeds on the user's own. Removal of the DEB leaves a folder
  with the name of its removal marker that was there before. Installing it takes
  the write bits of group and others from an empty `/bin.usr-is-merged`, and
  leaves one that holds a file as it is.
- **beside** (with `beside-artifacts-dir`): two packages installed together both
  run; with the first removed the second still does.
- **upgrade** with `dpkg -i`, `apt-get install ./file` and `rpm -U`: over a
  package made for the run, with its files under `/nix/store`, named by `earlier-name` (default: `executable-name`) and
  versioned by `earlier-version` (default: `1.0`). The package has to have that
  name and to sort above that version, and after the upgrade nothing is left
  under `/nix`. Then, with `later-artifacts-dir`, over that with the later
  build. The DEB is upgraded on Ubuntu too, where a `/bin.usr-is-merged` that
  stays has to be writable by root alone.
- **beside Nix**: on a container with a Nix store, install, run and remove
  leave Nix's files as they were and its store verifying.
- **beside Nix with the earlier package**: the new one does not install, prints
  commands, and after them it does.

Each AppImage is run as a file on Ubuntu, in a privileged container, because an
AppImage mounts itself (FUSE) and maps its store (user namespaces), as a
desktop allows and a default container does not.

The upgrade cases and the cases beside Nix make their packages and their Nix
store with the runner's `nix`; `nix-cases: false` leaves them out and says so.

The extraction smoke (`lib.mkLinuxArtifactSmoke`) does not run the programs of
a DEB or an RPM, which only run installed. This action does.

## Use

The shared release workflow
([`linux-packages.yml`](../README.md#releasing-linux-packages)) runs this action
on every package before publishing it. `tests/open-packages.sh` shows that a
made-up DEB and RPM that anybody can write are refused, for that reason.

The runner needs Docker (GitHub's hosted Ubuntu runners have it):

```yaml
- uses: paolino/dev-assets/linux-install-test@<commit>
  with:
    artifacts-dir: artifacts                  # holds <exe>-<version>-<system>.deb etc.
    artifact-version: 1.2.3
    executable-name: my-tool
    commands: my-tool,my-helper               # default: executable-name
    smoke-args: --version                     # default: none
    usage-grep: "my-tool 1.2.3"
    earlier-name: my-tool                     # the published package's name
    earlier-version: "1.0"                    # and its version
```

`expect-files` lists absolute paths that must exist after the DEB and the RPM
are installed, for the data a product ships beside its commands.

`artifacts` takes a subset of `appimage,deb,rpm`; `system-suffix`,
`debian-image`, `ubuntu-image` and `fedora-image` override the defaults.
