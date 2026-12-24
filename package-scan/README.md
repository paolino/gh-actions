# Scan of the published packages

`scan.py` looks at the DEB and RPM files that anybody can download, and fails
when one holds a file or folder that somebody other than root can write once it
is installed. It reads the published files themselves, so it does not matter how
they were built.

## What it looks at

Every release, prereleases too, of every public repository of an owner (by
default `lambdasistemi`; forks and archived repositories too), and every asset
whose name ends in `.deb` or `.rpm`. Of each file it fetches the first 6 MB.

A file or folder is **open** when it is writable by others, writable by its
group, or owned by a user that is not root. Symbolic links are not judged.

A hard link is judged by its own mode, also when it is a hard link to a symbolic
link: `dpkg` applies that mode to what the symbolic link points at, and the
report says so. A hard link to a name that the list does not hold before it
makes the package unread.

## What red means

The run fails when:

- a package holds something open (exit 1);
- a package could not be read: the download failed, the file is broken, its
  format is not known or it lists nothing (exit 2, or 1 if something is open
  too);
- GitHub did not answer, or there was nothing to read (exit 2; the issue is left
  as it is).

With something open or unread, one issue in this repository is opened, edited or
opened again, always the same one. It is closed by the next complete run that
finds nothing open and nothing unread.

## What to do then

Read the issue. It names the repository, the release, the file and up to ten of
the open paths.

- **Open:** fix how that repository builds its package, then publish a fixed
  release and remove the file from the old one. The scan itself never changes or
  removes anything that is published.
- **Unread:** the report gives the reason. A download that failed once is read
  again by the next run; a broken file has to be published again.

## Old pins

After the packages, the report lists the public projects of the owner whose pin
of `paolino/dev-assets` lacks the newest change of its Linux packaging
(`nix/lib`, `linux-release`, `linux-install-test` and the shared workflow). The
list is for information: it makes nothing red and opens no issue.

It reads the default branch of each project: the flake's own inputs in
`flake.lock` (in `flake.nix` when nothing is locked), and every
`uses: paolino/dev-assets/...@` in its workflows. A tag counts as the commit it
names. Another flake kept in the same repository (`?dir=...`) is not a pin of
the packaging. A moving name such as `main` is listed, as such, only for a flake input
and for `linux-release`, `linux-install-test` and the shared workflow. A project
that cannot be read is named in the list.

## How to run it

Here, without writing anything to GitHub:

```sh
GH_TOKEN="$(gh auth token)" python3 package-scan/scan.py
```

`--help` lists the options. It needs Python 3 and the `zstd` command.

On GitHub the workflow **Published packages** runs every Monday and can be
started by hand. Started with `rehearse` set to `yes`, it reads no published
file: it writes the issue for a made-up package, titled as a rehearsal, and
closes it again, to show that the issue can be written. It stops if the issue is
open for real findings.

The tests make their packages with `dpkg-deb` and `rpmbuild` and serve them from
a small local GitHub:

```sh
bash package-scan/tests/scan.sh
```

## Limits

- Only the first 6 MB of a DEB are read, so an open file that comes later in a
  large package is not seen. The report says when only the beginning of a list
  was seen. An RPM lists all its files at its start.
- It reads the list of files in a package, not the scripts that run at
  installation.
- Private repositories and draft releases are not read.
- A pin written anywhere else, such as in a composite action or a
  shell command, is not seen.
- GitHub stops a schedule after 60 days without activity in the repository.
