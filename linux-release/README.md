# Linux release composite action

Build the Linux flake artifacts of one program (AppImage / DEB / RPM and a
static musl tarball) and smoke-test them against the program's output. It works
on `x86_64-linux` and `aarch64-linux`.

**It publishes nothing.** It used to create releases and upload to them; those
steps, their inputs and their scripts are gone. A project that still calls it at
an earlier commit keeps the earlier behaviour. To publish, call the shared
workflow [`linux-packages.yml`](../.github/workflows/linux-packages.yml), which
runs this action, installs the packages on machines without Nix and only then
attaches them to a release; the file to copy is in the
[top-level README](../README.md#releasing-linux-packages).

## Artifacts

| System | AppImage | DEB | RPM | musl tarball |
|---|---|---|---|---|
| `x86_64-linux` | ✓ | ✓ | ✓ | ✓ |
| `aarch64-linux` | ✓ | ✓ | ✓ | ✓ |

The architecture is that of the runner and of the flake output; the action takes
no `arch` input. For `aarch64-linux`, run on `ubuntu-24.04-arm` and point
`release-output` at the aarch64 package.

Projects build these artifacts with `dev-assets.lib.mkLinuxArtifacts`; see
[`nix/lib/`](../nix/lib/README.md).

## What the project's flake exposes

- A package output for releases and one for development builds, named by
  `release-output` and `dev-output`.
- A smoke app named `linux-artifact-smoke` (override with `smoke-app`), made by
  `dev-assets.lib.mkLinuxArtifactSmoke`. It takes `--artifacts-dir`,
  `--artifact-version`, `--executable-name`, `--usage-grep`, and as needed
  `--commands` and `--smoke-args`. It runs the program of each AppImage and
  tarball and requires `--usage-grep` in its output; for the DEB and the RPM,
  whose programs run only installed, it checks that each command leads to a
  program in the package. A project without a musl tarball passes `artifacts`
  to `mkLinuxArtifactSmoke` to say so.
- A command that prints the version (`release-version-command`). In `dev-linux`
  mode the short commit is appended to it.

## Inputs

See `action.yaml`. Required: `mode`, `release-output`, `dev-output`,
`executable-name`, `usage-grep`, `release-version-command`.

For a product of several commands (`mkLinuxArtifacts { commands = [ ... ]; }`),
pass `commands: a,b,c` and, when a command run without arguments does more than
print its usage, `smoke-args` (for example `--version`).

## Steps

1. Validate the mode, build the flake output, run the smoke app, and copy the
   files to `artifacts/` in the workspace.
2. Upload them as a workflow artifact (`upload-artifact: "false"` leaves it out).

## Tests

```
bash linux-release/tests/build-dispatch.sh   # the build step, with a made-up nix
bash linux-release/tests/decide.sh           # when the workflow may publish
bash linux-release/tests/check-call.sh       # what the workflow accepts
bash linux-release/tests/tested.sh           # the record of the tested files
bash linux-release/tests/publish.sh          # publishing, against a made-up GitHub
bash linux-release/tests/workflow-text.sh    # the workflow as it is written
```

`check-call.sh` and `publish.sh` need `jq`; `workflow-text.sh` needs `yq`.
