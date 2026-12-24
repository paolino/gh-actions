# dev-assets

Shared release infrastructure for the executable repos: one source of truth for
the artifact matrix, the Cachix wiring, and the per-repo recipe a new tool
copies. Consumers pin a commit of `main`, from
`4f1bd82c535b1f4d74c61ee83bad064d2f851e30` on.

**Do not use the tags `v0.0.1` and `v0.1.0` for DEB or RPM packages.** Both are
older than the repair of that packaging, and their packages hold files that
others than root can write.

```nix
inputs.dev-assets.url = "github:paolino/dev-assets/<commit>";
```

```yaml
- uses: paolino/dev-assets/setup-nix@<commit>
```

## Artifact matrix (the standard)

Every executable ships the full symmetric matrix:

| Platform        | Runner             | Artifacts                                              |
| --------------- | ------------------ | ------------------------------------------------------ |
| linux x86_64    | `ubuntu-latest` or self-hosted `nixos` | AppImage · DEB · RPM (glibc) · musl static tarball |
| linux aarch64   | `ubuntu-24.04-arm` (native, no QEMU)   | AppImage · DEB · RPM (glibc) · musl static tarball |
| darwin aarch64  | `macos-15`         | relocatable tarball + generated Homebrew formula       |

Plus `<exe>-<version>-<system>.SHA256SUMS` per executable/system. Docker images
are repo-specific and orthogonal to this matrix.

**Hard gate:** no job may compile GHC from source. `setup-nix` declares
`cache.iog.io` + `paolino.cachix.org` as read substituters; the
`aarch64-linux evaluates (GHC cached)` CI job fails closed if the arm GHC would
be built. A repo whose GHC derivation isn't pre-cached self-warms paolino on its
first arm build (one-time), after which it's served from cache.

## Composite actions

- **`setup-nix`** — installs Nix, configures the IOHK + paolino read caches
  (paolino declared as an explicit substituter so fork PRs read it without
  cold-compiling), and optionally pushes newly-built paths to paolino.
  Inputs: `cachix-auth-token` (omit on forks for read-only), `push` (default
  `true`; degrades to read-only when the token is absent).
- **`linux-release`** — builds + smokes the Linux artifacts for one executable
  on the current runner arch; it publishes nothing. It takes `commands` and
  `smoke-args` for a product of several commands (one AppImage each, one DEB and
  RPM with all of them). Releases go through the shared workflow below.
- **`linux-install-test`** — installs the DEB on Ubuntu and the RPM on Fedora and
  runs each AppImage, on machines without Nix, and runs every command.
- **`darwin-homebrew-release`** — builds the Darwin tarball + Homebrew formula
  and, on a tag, uploads to the release and updates the tap.
  With `upload-assets: no` it publishes the formula of a tarball the release
  already carries, after checking the published asset is that tarball.

## Releasing Linux packages

A project publishes its AppImage, DEB and RPM by calling one workflow of this
repository, at a fixed commit, and has no publishing step of its own. The
workflow builds each program on each system, installs the packages on GitHub's
runners in containers without Nix, and publishes only if every build and every
install succeeded. A package in which anybody but root can write a file or a
folder is refused. Copy this as `.github/workflows/linux-release.yml`:

```yaml
name: Linux packages

on:
  pull_request:
  push:
    tags: ["v*"]
  workflow_dispatch:
    inputs:
      mode: { type: choice, options: [release, dev-linux], default: release }
      tag: { type: string, description: "Release tag, for example v1.2.3" }
      publish: { type: boolean, default: false }

jobs:
  linux:
    name: linux
    # this job, and no other, grants contents: write
    permissions:
      contents: write
    uses: paolino/dev-assets/.github/workflows/linux-packages.yml@<commit>
    with:
      programs: |
        [{"name": "my-tool",
          "release-output": "linux-release-artifacts",
          "dev-output": "linux-dev-release-artifacts",
          "usage-grep": "Usage:",
          "dev-tag": "dev-linux"}]
      systems: |
        [{"system": "x86_64-linux", "runner": "ubuntu-latest"},
         {"system": "aarch64-linux", "runner": "ubuntu-24.04-arm"}]
      mode: ${{ github.event_name == 'pull_request' && 'dev-linux' || inputs.mode || 'release' }}
      tag: ${{ github.ref_type == 'tag' && github.ref_name || inputs.tag }}
      publish: ${{ github.event_name == 'push' || inputs.publish == true }}
      version-command: scripts/release/version
      check-command: 'scripts/release/check-version-consistency "$TAG"'
      notes-command: 'scripts/release/extract-notes "$TAG"'
    secrets:
      CACHIX_AUTH_TOKEN: ${{ secrets.CACHIX_AUTH_TOKEN }}
```

The flake needs the two package outputs and the `linux-artifact-smoke` app
([`linux-release/README.md`](./linux-release/README.md)).

**Make `linux / Linux packages` the required check.** It runs after everything
else and is red unless every job did what it had to. Do not filter the trigger
by paths or put an `if:` on the job, or the check is missing or skipped.

Each entry of `programs`:

| key | meaning |
|---|---|
| `name` | the program; names the DEB, the RPM and the files |
| `release-output`, `dev-output` | flake package of a release and of a development build |
| `usage-grep` | text the program's output must contain |
| `commands` | `a,b,c` for a product of several commands; default: `name` |
| `smoke-args` | arguments each command runs with, for example `--version` |
| `expect-files` | paths that must exist once installed, space-separated |
| `earlier-name`, `earlier-version` | the package published before, which this one has to upgrade; default: `name`, `1.0` |
| `dev-tag` | tag of the development release; starts with `dev-` |

Other inputs: `systems` (default: `x86_64-linux` on `ubuntu-latest`),
`release-title` (default: repository name and tag), `make-latest` (`yes` or
`no`, default `yes`).

A repository that also releases an older line sets `make-latest: "no"` there,
so that release is created with `--latest=false`. A release that exists is not
edited, so set it in the macOS action of the same tag too.

When files are published:

- never on a pull request, whatever the inputs say;
- in `release` mode with `publish: true`, on a push or a start by hand, to the
  release of `tag`, which is made if it is missing; if two releases carry the
  tag, the run stops and says so;
- in `dev-linux` mode with `publish: true`, on a start by hand, to the
  prerelease of each `dev-tag`, which moves to the commit that was built.

Each uploaded file's checksum on GitHub is compared with the tested one. A
second run for the same tag waits for the first; a third cancels the one that is
waiting. A release made by release-please in the same run works too: the job
`needs:` the release job and takes `tag` and `publish` from its outputs.

## Nix library (`inputs.dev-assets.lib`)

Deterministic artifact builders project flakes call; networked side effects stay
in the workflows. See [`nix/lib/README.md`](./nix/lib/README.md) for signatures.

- `mkLinuxArtifacts` — AppImage + DEB + RPM (from `glibcPackage`) + optional
  musl tarball (from `muslPackage`), per executable.
- `mkLinuxBundle` / `mkMuslTarball` — the glibc-bundle and musl-tarball halves.
- `mkLinuxArtifactSmoke` — runs each built AppImage and tarball and greps a
  usage string (configurable `--usage-grep` over combined stdout+stderr), and
  checks that the commands of a DEB and an RPM lead to a program in them.

The DEB and the RPM install under `/opt/<executableName>`, writable by root
alone (`nix/lib/README.md`); they run only installed, which the
`linux-install-test` action does.
- `mkDarwinHomebrewBundle` — Darwin tarball + Homebrew formula.

## Graph rendering

Render a small graph directly from this flake, without creating a Nix shell:

```sh
printf '[ A ] -> [ B ]\n' | nix run github:paolino/dev-assets#graph-easy
```

`graph-easy` turns concise node-and-edge descriptions into readable text graphs.

## Wiring recipe (new executable repo)

1. **Flake inputs** — add `bundlers` and pin `dev-assets` to a commit:

   ```nix
   bundlers.url = "github:NixOS/bundlers";
   bundlers.inputs.nixpkgs.follows = "nixpkgs";
   dev-assets.url = "github:paolino/dev-assets/<commit>";
   ```

2. **Systems** — include `x86_64-linux`, `aarch64-linux`, `aarch64-darwin`.
   GHC must be `ghc9123` (one GHC keeps warmup + aarch64 + releases coherent).

3. **musl cross** — factor `mkProject = extraModules: cabalProject' { ... }`;
   use `muslProject.projectCross.{musl64,aarch64-multiplatform-musl}` for the
   musl exe. If a static-musl link fails on missing libs, scope the fix in a
   dedicated `muslProject = mkProject [ fixModule ]` using `pkgs.pkgsStatic.<lib>`
   (+ grouped `-optl-Wl,--start-group … --end-group`). NEVER gate that module on
   `pkgs.stdenv.hostPlatform.*` (infinite recursion) and NEVER put a
   `--start-group` link mod in the shared modules list (breaks darwin ld64).

4. **Linux artifacts** — per executable:

   ```nix
   <exe>-linux-release-artifacts = inputs.dev-assets.lib.mkLinuxArtifacts {
     inherit pkgs system;
     executableName = "<exe>";
     version = packageVersion;
     glibcPackage = <exe-glibc>;
     muslPackage  = <exe-musl>;   # or null to skip the musl tarball
     bundlers = inputs.bundlers;
   };
   linux-artifact-smoke = inputs.dev-assets.lib.mkLinuxArtifactSmoke { inherit pkgs system; };
   ```

5. **Darwin/Homebrew** — `mkDarwinHomebrewBundle { inherit pkgs; } { … }` for
   `packages.aarch64-darwin.<exe>-release-artifacts` (see lib README).

6. **Release workflows** — for Linux, the file under
   [Releasing Linux packages](#releasing-linux-packages), pinned to a commit.
   `darwin-release.yml` uses `darwin-homebrew-release`, pinned to a commit.

7. **CI gate** — copy the `aarch64-linux evaluates (GHC cached)` dry-run job
   onto `ubuntu-24.04-arm`.

## Live examples

- [`lambdasistemi/cardano-tx-tools`](https://github.com/lambdasistemi/cardano-tx-tools) — 7 exes, full matrix + Homebrew + docker (released v0.2.3.0).
- [`lambdasistemi/cardano-ledger-rdf`](https://github.com/lambdasistemi/cardano-ledger-rdf) — 3 exes, no rocksdb (clean musl).
- [`cardano-foundation/moog`](https://github.com/cardano-foundation/moog) — 3 exes on GitHub-hosted runners (no self-hosted nixos access).

## Published packages

Every week the **Published packages** workflow reads the DEB and RPM files
published in the releases of `lambdasistemi` and fails when one holds a file or
folder that somebody other than root can write. See
[`package-scan/README.md`](./package-scan/README.md).

## Other directories

`mkdocs/`, `asciinema/`, `static-preview/` are independent dev-shell / docs
helpers, not part of the release standard.
