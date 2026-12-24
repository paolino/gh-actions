"""Run the scan against made-up packages on a made-up GitHub.

The packages are made by dpkg-deb and rpmbuild. The few that those tools
refuse to make (damaged ones, a hard link with its own mode) are put together
here, with nothing taken from the scan itself.
"""

import gzip
import io
import json
import lzma
import os
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from fake_github import Asset, World, serve

HERE = Path(__file__).resolve().parent
SCAN = Path(os.environ.get("SCAN", HERE.parent / "scan.py")).resolve()
TOKEN = "made-up-token-4711"
ME = pwd.getpwuid(os.getuid()).pw_name
CONTROL = (b"Package: made-up\nVersion: 1\nArchitecture: all\n"
           b"Maintainer: a <a@b.c>\nDescription: d\n")


def run_tool(*args):
    done = subprocess.run(args, capture_output=True)
    if done.returncode:
        raise AssertionError("%s failed: %s" % (args[0], done.stderr.decode()))


def scratch():
    path = Path(tempfile.mkdtemp(dir=WORK))
    # dpkg-deb refuses the set-group-id bit that a folder can pass on
    subprocess.run(["chmod", "u=rwx,go=,g-s", str(path)], check=True)
    return path


def make_tree(root, entries):
    """entries: (path, kind, mode, content); content names a link's target."""
    for path, kind, mode, content in entries:
        full = root / path
        for parent in reversed(full.relative_to(root).parents[:-1]):
            if not (root / parent).exists():
                (root / parent).mkdir()
                os.chmod(root / parent, 0o755)
        if kind == "dir":
            full.mkdir(exist_ok=True)
            os.chmod(full, mode)
        elif kind == "link":
            full.symlink_to(content)
        else:
            full.write_bytes(content)
            os.chmod(full, mode)


def deb(entries, compression="xz", root_owner=True):
    top = scratch()
    tree = top / "tree"
    (tree / "DEBIAN").mkdir(parents=True)
    (tree / "DEBIAN" / "control").write_bytes(CONTROL)
    for path in (tree, tree / "DEBIAN"):
        os.chmod(path, 0o755)
    make_tree(tree, entries)
    command = ["dpkg-deb", "-Z" + compression, "--build"]
    if root_owner:
        command.append("--root-owner-group")
    run_tool(*command, str(tree), str(top / "made.deb"))
    return (top / "made.deb").read_bytes()


def rpm_from_spec(top, install, files):
    (top / "made.spec").write_text(
        "Name: made-up\nVersion: 1\nRelease: 1\nSummary: s\nLicense: MIT\n"
        "BuildArch: noarch\n%description\nd\n%install\n" + install + "\n"
        + files + "\n")
    run_tool("rpmbuild", "--define", "_topdir %s" % (top / "rpm"),
             "-bb", str(top / "made.spec"))
    (made,) = (top / "rpm" / "RPMS" / "noarch").iterdir()
    return made.read_bytes()


def rpm(files):
    """files: (path, kind, mode, user, content)."""
    top = scratch()
    source = top / "source"
    source.mkdir()
    make_tree(source, [(p.lstrip("/"), k, 0o755 if k == "dir" else 0o644, c)
                       for p, k, _, _, c in files])
    listing = []
    for path, kind, mode, user, _ in files:
        if kind == "link":
            listing.append(path)
            continue
        line = "%%attr(%04o,%s,root) %s" % (mode, user, path)
        listing.append(("%dir " if kind == "dir" else "") + line)
    (top / "files").write_text("\n".join(listing) + "\n")
    return rpm_from_spec(top, "cp -a %s/. %%{buildroot}/" % source,
                         "%%files -f %s" % (top / "files"))


def ar(members):
    out = [b"!<arch>\n"]
    for name, data in members:
        header = "%-16s%-12d%-6d%-6d%-8s%-10d`\n" % (
            name, 0, 0, 0, "100644", len(data))
        out += [header.encode(), data, b"\n" if len(data) % 2 else b""]
    return b"".join(out)


def tar(entries, form=tarfile.GNU_FORMAT):
    """entries: (name, type, mode, content or link target)."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=form) as archive:
        for name, kind, mode, content in entries:
            info = tarfile.TarInfo(name)
            info.type, info.mode = kind, mode
            info.uname = info.gname = "root"
            if kind == tarfile.REGTYPE:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            else:
                info.linkname = content or ""
                archive.addfile(info)
    return out.getvalue()


def crafted_deb(data, name="data.tar.gz"):
    control = gzip.compress(tar([("./control", tarfile.REGTYPE, 0o644,
                                  CONTROL)]))
    return ar([("debian-binary", b"2.0\n"), ("control.tar.gz", control),
               (name, data)])


FOLDERS = [("./", tarfile.DIRTYPE, 0o755, None),
           ("./opt/", tarfile.DIRTYPE, 0o755, None)]

CLOSED_DEB = [("opt/x/a", "file", 0o755, b"a"),
              ("opt/x/b", "file", 0o644, b"b"),
              ("opt/x/link", "link", 0, "a")]
OPEN_DEB = [("opt/x/open", "file", 0o666, b"a")]
CLOSED_RPM = [("/opt/x/a", "file", 0o755, "root", b"a"),
              ("/opt/x/link", "link", 0, "root", "a")]
OPEN_RPM = [("/opt/x/open", "file", 0o666, "root", b"a")]


def blocks(report):
    """The fenced blocks of a report, and the lines outside them."""
    found, outside, fence, current = [], [], None, []
    for line in report.split("\n"):
        if fence is None:
            opening = re.match(r"(`{3,})", line)
            if opening:
                fence, current = opening.group(1), []
            else:
                outside.append(line)
        elif re.fullmatch("`{%d,} *" % len(fence), line):
            found.append(current)
            fence = None
        else:
            current.append(line)
    if fence is not None:
        raise AssertionError("a code fence is left open")
    return found, outside


def package(report, name):
    for block in blocks(report)[0]:
        if "file: " + name in block:
            values = dict(line.split(": ", 1) for line in block
                          if not line.startswith(" ") and ": " in line)
            values["paths"] = [line[2:] for line in block
                               if line.startswith("  ")]
            return values
    raise AssertionError("no block for %s in:\n%s" % (name, report))


class Case(unittest.TestCase):
    def setUp(self):
        self.servers = {}

    def tearDown(self):
        for world, server in self.servers.values():
            server.shutdown()
            server.server_close()
            # in every test: nothing is written but the issue
            self.assertEqual(world.forbidden_writes(), [])

    def world(self, *assets, repos=None):
        if repos is None:
            repos = {"tool": [("v1", list(assets))]}
        world = World(repos)
        self.servers[id(world)] = (world, serve(world))
        return world

    def scan(self, world, *args, issue=True):
        port = self.servers[id(world)][1].server_address[1]
        here = scratch()
        summary = here / "summary.md"
        command = [sys.executable, "-B", str(SCAN), "--owner", world.owner,
                   "--retry-wait", "0", "--summary", str(summary), *args]
        if issue:
            command += ["--issue-repo", world.issue_repo]
        env = dict(os.environ, GH_TOKEN=TOKEN,
                   GITHUB_API_URL="http://127.0.0.1:%d" % port,
                   GITHUB_RAW_URL="http://127.0.0.1:%d/raw" % port)
        done = subprocess.run(command, capture_output=True, env=env,
                              cwd=here, timeout=240)
        out = done.stdout.decode() + done.stderr.decode()
        report = summary.read_text() if summary.exists() else ""
        self.assertNotIn(TOKEN, out + report)
        # no text from a package ran as a command
        self.assertEqual([p.name for p in here.iterdir()
                          if p != summary], [])
        return done.returncode, report, out

    def one(self, data, name="made.deb", **asset):
        world = self.world(Asset(name, data, **asset))
        code, report, out = self.scan(world)
        return code, report, out, world

    def assert_clean(self, data, name="made.deb"):
        code, report, out, world = self.one(data, name)
        self.assertEqual(code, 0, out)
        self.assertIn("Open packages: 0\n", report)
        self.assertIn("Unread packages: 0\n", report)
        self.assertEqual(world.writes(), [])
        return report

    def assert_open(self, data, name, *lines):
        code, report, out, world = self.one(data, name)
        self.assertEqual(code, 1, out)
        self.assertIn("Open packages: 1\n", report)
        found = package(report, name)
        for line in lines:
            self.assertIn(line, found["paths"])
        self.assertEqual(found["open"], str(len(lines)), found["paths"])
        self.assertEqual(found["repository"], "acme/tool")
        self.assertEqual(found["release"], "v1")
        self.assertTrue(found["link"].endswith("/dl/tool/0/0"))
        self.assertEqual(len(world.issues), 1)
        self.assertIn("file: " + name, world.issues[0]["body"])
        return found

    def assert_unread(self, data, name="made.deb", **asset):
        code, report, out, world = self.one(data, name, **asset)
        self.assertEqual(code, 2, out)
        self.assertIn("Open packages: 0\n", report)
        self.assertIn("Unread packages: 1\n", report)
        found = package(report, name)
        self.assertTrue(found["unread"])
        self.assertEqual(world.issues[0]["state"], "open")
        return found


class OpenPackageReported(Case):
    def test_closed_deb_and_rpm_pass(self):
        self.assert_clean(deb(CLOSED_DEB))
        report = self.assert_clean(rpm(CLOSED_RPM), "made.rpm")
        self.assertIn("1 repositories, 1 releases, 1 packages", report)

    def test_a_package_with_nothing_open_is_reported_too(self):
        report = self.assert_clean(deb(CLOSED_DEB))
        found = package(report, "made.deb")
        # ./ ./opt/ ./opt/x/ a, b and the link
        self.assertEqual((found["seen"], found["open"], found["paths"]),
                         ("6 entries, the whole list", "0", []))
        self.assertEqual((found["repository"], found["release"]),
                         ("acme/tool", "v1"))
        self.assertTrue(found["link"].endswith("/dl/tool/0/0"))

    def test_open_entries_of_a_deb(self):
        cases = [
            ("writable by others", [("opt/x/f", "file", 0o646, b"a")],
             "-rw-r--rw- root:root ./opt/x/f"),
            ("folder, files closed", [("opt/x", "dir", 0o777, None),
                                      ("opt/x/f", "file", 0o644, b"a")],
             "drwxrwxrwx root:root ./opt/x/"),
            ("writable by the group", [("opt/x/f", "file", 0o664, b"a")],
             "-rw-rw-r-- root:root ./opt/x/f"),
        ]
        for label, entries, line in cases:
            with self.subTest(label):
                self.assert_open(deb(entries), "made.deb", line)

    def test_owner_not_root_in_a_deb(self):
        self.assertNotEqual(os.getuid(), 0, "run the tests as a plain user")
        data = deb([("opt/x/f", "file", 0o644, b"a")], root_owner=False)
        code, report, out, _ = self.one(data)
        self.assertEqual(code, 1, out)
        found = package(report, "made.deb")
        self.assertEqual(found["open"], "4")  # ./ ./opt/ ./opt/x/ and f
        self.assertTrue([p for p in found["paths"]
                         if p.startswith("-rw-r--r-- %s:" % ME)
                         and p.endswith(" ./opt/x/f")], found["paths"])

    def test_open_entries_of_an_rpm(self):
        cases = [
            ("writable by others",
             ("/opt/x/f", "file", 0o646, "root", b"a"),
             "-rw-r--rw- root:root /opt/x/f"),
            ("folder", ("/opt/x", "dir", 0o777, "root", None),
             "drwxrwxrwx root:root /opt/x"),
            ("writable by the group",
             ("/opt/x/f", "file", 0o664, "root", b"a"),
             "-rw-rw-r-- root:root /opt/x/f"),
            ("owner not root",
             ("/opt/x/f", "file", 0o644, "nobody", b"a"),
             "-rw-r--r-- nobody:root /opt/x/f"),
        ]
        for label, entry, line in cases:
            with self.subTest(label):
                self.assert_open(rpm([entry]), "made.rpm", line)

    def test_a_hard_link_entry_is_judged(self):
        # dpkg gives the file the mode of a hard link entry that follows it
        data = gzip.compress(tar(FOLDERS + [
            ("./opt/f", tarfile.REGTYPE, 0o755, b"a"),
            ("./opt/again", tarfile.LNKTYPE, 0o777, "./opt/f")]))
        self.assert_open(crafted_deb(data), "made.deb",
                         "-rwxrwxrwx root:root ./opt/again")

    # dpkg applies the mode of a hard link entry with chmod, which follows a
    # symbolic link: the 0777 of such an entry lands on a real file or folder
    WHY = (" (hard link to a symbolic link: installing applies this mode to "
           "what it points at)")

    def linked(self, *links, symlink="./opt/x/a-link"):
        """A DEB of a file, a symbolic link to it and hard links:
        (name, mode, the name it links to)."""
        entries = FOLDERS + [
            ("./opt/x/", tarfile.DIRTYPE, 0o755, None),
            ("./opt/x/target", tarfile.REGTYPE, 0o644, b"a"),
            (symlink, tarfile.SYMTYPE, 0o777, "target")]
        entries += [(name, tarfile.LNKTYPE, mode, to)
                    for name, mode, to in links]
        return crafted_deb(gzip.compress(tar(entries)))

    def test_a_hard_link_to_a_symbolic_link_says_why(self):
        for label, to in (("as written", "./opt/x/a-link"),
                          ("without the dot", "opt/x/a-link")):
            with self.subTest(label):
                self.assert_open(
                    self.linked(("./opt/x/b", 0o777, to)), "made.deb",
                    "-rwxrwxrwx root:root ./opt/x/b" + self.WHY)

    def test_a_chain_of_hard_links_says_why(self):
        self.assert_open(
            self.linked(("./opt/x/b", 0o777, "./opt/x/a-link"),
                        ("./opt/x/c", 0o777, "./opt/x/b")),
            "made.deb",
            "-rwxrwxrwx root:root ./opt/x/b" + self.WHY,
            "-rwxrwxrwx root:root ./opt/x/c" + self.WHY)

    def test_long_names_of_hard_links(self):
        long = "./opt/x/" + "n" * 200
        self.assert_open(
            self.linked(("./opt/x/b", 0o777, long), symlink=long),
            "made.deb", "-rwxrwxrwx root:root ./opt/x/b" + self.WHY)

    def test_the_reason_is_kept_behind_a_long_path(self):
        long = "./opt/x/" + "n" * 400
        found = package(self.one(self.linked(
            (long, 0o777, "./opt/x/a-link")))[1], "made.deb")
        self.assertTrue(found["paths"][0].endswith("..." + self.WHY),
                        found["paths"])

    def test_a_hard_link_to_a_file_gives_no_reason(self):
        self.assert_open(
            self.linked(("./opt/x/b", 0o777, "./opt/x/target"),
                        ("./opt/x/c", 0o777, "./opt/x/b")),
            "made.deb", "-rwxrwxrwx root:root ./opt/x/b",
            "-rwxrwxrwx root:root ./opt/x/c")
        self.assert_clean(self.linked(("./opt/x/b", 0o644, "./opt/x/target")))

    def test_hard_links_packed_by_dpkg_deb(self):
        # the two files of one inode that dpkg-deb turns into a hard link entry
        for label, first in (("to a symbolic link", ("link", 0, "f")),
                             ("to a file", ("file", 0o644, b"a"))):
            with self.subTest(label):
                top = scratch()
                tree = top / "tree"
                (tree / "DEBIAN").mkdir(parents=True)
                (tree / "DEBIAN" / "control").write_bytes(CONTROL)
                for folder in (tree, tree / "DEBIAN"):
                    os.chmod(folder, 0o755)
                make_tree(tree, [("opt/f", "file", 0o644, b"a"),
                                 ("opt/one",) + first])
                os.link(tree / "opt/one", tree / "opt/two",
                        follow_symlinks=False)
                run_tool("dpkg-deb", "--root-owner-group", "--build",
                         str(tree), str(top / "made.deb"))
                data = (top / "made.deb").read_bytes()
                if label == "to a file":
                    self.assert_clean(data)
                    continue
                code, report, out, _ = self.one(data)
                self.assertEqual(code, 1, out)
                found = package(report, "made.deb")
                self.assertEqual(found["open"], "1", found["paths"])
                self.assertTrue(found["paths"][0].endswith(self.WHY),
                                found["paths"])

    def test_a_hard_link_to_a_name_not_seen_is_never_clean(self):
        for label, to in (("nowhere", "./opt/x/absent"),
                          ("outside", "./etc/passwd"),
                          ("later", "./opt/x/c")):
            with self.subTest(label):
                links = [("./opt/x/b", 0o644, to)]
                if label == "later":
                    links.append(("./opt/x/c", 0o644, "./opt/x/target"))
                self.assert_unread(self.linked(*links))
        code, report, out, _ = self.one(
            self.linked(("./opt/x/b", 0o777, "./opt/x/absent")))
        self.assertEqual(code, 1, out)
        self.assertIn("Open packages: 1\n", report)
        self.assertIn("Unread packages: 1\n", report)

    def test_at_most_ten_paths(self):
        data = deb([("opt/f%02d" % n, "file", 0o666, b"a") for n in range(15)])
        code, report, out, _ = self.one(data)
        found = package(report, "made.deb")
        self.assertEqual((code, found["open"], len(found["paths"])),
                         (1, "15", 10), out)

    def test_every_compression_of_a_deb(self):
        for compression in ("none", "gzip", "xz", "zstd"):
            with self.subTest(compression):
                self.assert_open(deb(OPEN_DEB, compression), "made.deb",
                                 "-rw-rw-rw- root:root ./opt/x/open")
                self.assert_clean(deb(CLOSED_DEB, compression))

    def big_deb(self, mode, compression):
        data = deb([("opt/a-first", "file", mode, b"a"),
                    ("opt/z-big", "file", 0o644, os.urandom(7_000_000))],
                   compression)
        self.assertGreater(len(data), 6_000_000)
        return data

    def test_over_six_megabytes_an_early_open_entry_is_found(self):
        for compression in ("none", "gzip", "xz", "zstd"):
            with self.subTest(compression):
                found = self.assert_open(
                    self.big_deb(0o666, compression), "made.deb",
                    "-rw-rw-rw- root:root ./opt/a-first")
                self.assertIn("only its beginning", found["seen"])

    def test_over_six_megabytes_closed_is_clean_and_says_so(self):
        for compression in ("none", "gzip", "xz", "zstd"):
            with self.subTest(compression):
                code, report, out, _ = self.one(
                    self.big_deb(0o644, compression))
                self.assertEqual(code, 0, out)
                self.assertIn("Unread packages: 0\n", report)
                self.assertIn("only their beginning: 1", report)

    def test_a_big_rpm_is_read_from_its_header(self):
        data = rpm([("/opt/x/f", "file", 0o666, "root",
                     os.urandom(7_000_000))])
        self.assertGreater(len(data), 6_000_000)
        found = self.assert_open(data, "made.rpm",
                                 "-rw-rw-rw- root:root /opt/x/f")
        self.assertIn("the whole list", found["seen"])

    def test_later_pages_are_read(self):
        closed = deb(CLOSED_DEB)
        world = self.world(repos={
            "one": [("v1", [Asset("one.deb", closed)])],
            "two": [("v1", [Asset("two.deb", closed)])],
            "three": [("v2", [Asset("three.deb", closed)]),
                      ("v1", [Asset("last.deb", deb(OPEN_DEB))])],
        })
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        self.assertEqual(package(report, "last.deb")["repository"],
                         "acme/three")
        self.assertIn("3 repositories, 4 releases, 4 packages", report)

    def test_more_assets_than_the_release_lists(self):
        closed = deb(CLOSED_DEB)
        assets = [Asset("p%02d.deb" % n, closed) for n in range(33)]
        assets.append(Asset("last.deb", deb(OPEN_DEB)))
        world = self.world(*assets)
        world.page = 10
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        self.assertIn("34 packages", report)
        package(report, "last.deb")

    def test_which_assets_are_read(self):
        world = self.world(Asset("A.DEB", deb(OPEN_DEB)),
                           Asset("B.Rpm", rpm(OPEN_RPM)),
                           Asset("notes.txt", b"x", status=500))
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        self.assertIn("Open packages: 2\n", report)
        self.assertNotIn("/dl/tool/0/2", [p for _, p, _ in world.log])

    def test_a_server_that_ignores_the_range(self):
        code, _, out, _ = self.one(deb(OPEN_DEB), ranges=False)
        self.assertEqual(code, 1, out)

    def test_the_token_goes_to_the_api_only(self):
        world = self.world(Asset("made.deb", deb(OPEN_DEB)))
        self.scan(world)
        downloads = [auth for _, path, auth in world.log
                     if path.startswith("/dl/")]
        api = [auth for _, path, auth in world.log
               if not path.startswith("/dl/")]
        self.assertEqual(downloads, [False])
        self.assertTrue(api and all(api))

    def test_the_first_six_megabytes_are_asked_for(self):
        world = self.world(Asset("made.deb", deb(OPEN_DEB)))
        self.scan(world)
        self.assertEqual(world.ranges, ["bytes=0-5999999"])


class UnreadPackageFails(Case):
    def test_a_cut_small_deb(self):
        whole = deb([("opt/f", "file", 0o644, os.urandom(50_000))], "gzip")
        for label, length in (("in its list", len(whole) // 2),
                              ("before its list", 100)):
            with self.subTest(label):
                self.assert_unread(whole[:length])

    def test_a_list_cut_inside_a_whole_container(self):
        entries = FOLDERS + [("./opt/f", tarfile.REGTYPE, 0o644,
                              os.urandom(50_000))]
        for name, data in (
                ("data.tar", tar(entries)[:2000]),
                ("data.tar.gz", gzip.compress(tar(entries))[:2000])):
            with self.subTest(name):
                self.assert_unread(crafted_deb(data, name))

    def assert_keeps_the_issue(self, data):
        """Unread, and an issue open for findings is not closed by it."""
        world = self.world(Asset("made.deb", deb(OPEN_DEB)))
        self.scan(world)
        world.repos["tool"][0][1][:] = [Asset("made.deb", data)]
        code, report, out = self.scan(world)
        self.assertEqual(code, 2, out)
        self.assertIn("Unread packages: 1\n", report)
        self.assertTrue(package(report, "made.deb")["unread"])
        self.assertEqual(world.issues[0]["state"], "open")

    def test_a_list_longer_than_the_published_file(self):
        for compression in ("gzip", "xz", "zstd"):
            whole = deb([("opt/a-first", "file", 0o644, b"a"),
                         ("opt/z-big", "file", 0o644, os.urandom(7_000_000))],
                        compression)
            with self.subTest(compression, published="whole"):
                self.assert_clean(whole)
            # the fetch stops inside it, and the file ends right after
            with self.subTest(compression, published="cut short"):
                self.assert_keeps_the_issue(whole[:6_000_001])

    def test_a_compressed_list_that_does_not_finish(self):
        # more follows the end mark than is unpacked in one piece
        raw = tar(FOLDERS + [("./opt/f", tarfile.REGTYPE, 0o644, b"a")])
        raw += bytes(4_000_000)
        zstd = subprocess.run(["zstd", "-q", "-c", "--check"], input=raw,
                              capture_output=True, check=True).stdout
        # name, data, the place of a byte of its check
        for name, data, check in (
                ("data.tar.gz", gzip.compress(raw), -6),
                ("data.tar.xz", lzma.compress(raw), -11),
                ("data.tar.zst", zstd, -2)):
            with self.subTest(name, stream="whole"):
                self.assert_clean(crafted_deb(data, name))
            # the tar has ended before what is missing or wrong here
            with self.subTest(name, stream="four bytes short"):
                self.assert_keeps_the_issue(crafted_deb(data[:-4], name))
            damaged = bytearray(data)
            damaged[check] ^= 1
            with self.subTest(name, stream="its check does not hold"):
                self.assert_keeps_the_issue(crafted_deb(bytes(damaged), name))

    def test_zeros_after_a_compressed_list_are_not_damage(self):
        raw = tar(FOLDERS)
        for name, data in (("data.tar.gz", gzip.compress(raw)),
                           ("data.tar.xz", lzma.compress(raw))):
            with self.subTest(name):
                self.assert_clean(crafted_deb(data + bytes(8), name))

    def test_damaged_data(self):
        whole = bytearray(tar(FOLDERS + [("./opt/f", tarfile.REGTYPE, 0o644,
                                          b"a")]))
        # one letter of the second name: only the header's sum can tell
        whole[512 + 2] ^= 0x01
        with self.subTest("a header of the list"):
            self.assert_unread(crafted_deb(bytes(whole), "data.tar"))
        for compression in ("gzip", "xz", "zstd"):
            with self.subTest(compression):
                data = bytearray(deb(
                    [("opt/f", "file", 0o644, b"abc" * 100_000)], compression))
                at = data.index(b"data.tar") + 60
                data[at:at + 40] = os.urandom(40)
                self.assert_unread(bytes(data))

    def test_broken_and_strange_files(self):
        good = rpm(CLOSED_RPM)
        cases = [
            ("rpm, wrong start", "made.rpm", b"\0" + good[1:]),
            ("rpm, cut", "made.rpm", good[:200]),
            ("rpm, empty", "made.rpm", b""),
            ("deb, empty", "made.deb", b""),
            ("deb, list with no entry", "made.deb",
             crafted_deb(gzip.compress(tar([])))),
            ("deb, compression not known", "made.deb",
             crafted_deb(b"BZh91AY&SY" + b"x" * 100, "data.tar.bz2")),
            ("deb, tar form not known", "made.deb",
             crafted_deb(gzip.compress(tar(
                 [("./" + "n" * 200, tarfile.REGTYPE, 0o644, b"")],
                 tarfile.PAX_FORMAT)))),
            ("deb, no data member", "made.deb",
             ar([("debian-binary", b"2.0\n")])),
        ]
        for label, name, data in cases:
            with self.subTest(label):
                self.assert_unread(data, name)

    def test_downloads_that_fail(self):
        good = deb(CLOSED_DEB)
        page = b"<!DOCTYPE html><html><body>Sorry</body></html>"
        cases = [
            ("not found", dict(data=good, status=404)),
            ("server error", dict(data=good, status=500)),
            ("a web page", dict(data=page, kind="text/html")),
            ("too short", dict(data=good, short=10)),
            ("another size", dict(data=good, size=len(good) + 10)),
            ("another size, no range",
             dict(data=good, size=len(good) - 10, ranges=False)),
        ]
        for label, asset in cases:
            with self.subTest(label):
                data = asset.pop("data")
                self.assert_unread(data, **asset)

    def test_an_rpm_header_longer_than_what_is_fetched(self):
        data = rpm_from_spec(
            scratch(),
            "mkdir -p %{buildroot}/opt/y\ncd %{buildroot}/opt/y\n"
            "seq -f '%%05g" + "n" * 245 + "' 26000 | xargs touch",
            "%files\n/opt/y")
        self.assertGreater(len(data), 6_000_000)
        self.assert_unread(data, "made.rpm")

    def test_open_and_unread_together(self):
        world = self.world(Asset("open.deb", deb(OPEN_DEB)),
                           Asset("gone.deb", b"x", status=404))
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        self.assertIn("Open packages: 1\n", report)
        self.assertIn("Unread packages: 1\n", report)
        for name in ("open.deb", "gone.deb"):
            self.assertIn("file: " + name, world.issues[0]["body"])

    def test_a_list_that_breaks_after_an_open_entry_is_both(self):
        data = tar(FOLDERS + [("./opt/f", tarfile.REGTYPE, 0o666, b"a")])[:2048]
        code, report, out, _ = self.one(crafted_deb(data, "data.tar"))
        self.assertEqual(code, 1, out)
        self.assertIn("Open packages: 1\n", report)
        self.assertIn("Unread packages: 1\n", report)
        found = package(report, "made.deb")
        self.assertTrue(found["unread"])
        self.assertEqual(found["paths"], ["-rw-rw-rw- root:root ./opt/f"])


class ListingFailureFails(Case):
    def assert_stops(self, world):
        kept = [dict(issue) for issue in world.issues]
        code, report, out = self.scan(world)
        self.assertEqual(code, 2, out)
        self.assertEqual(world.writes(), [])
        self.assertEqual(world.issues, kept)
        self.assertIn("did not complete", report)

    def two_releases(self):
        closed = deb(CLOSED_DEB)
        return self.world(repos={"tool": [
            ("v2", [Asset("a.deb", closed)]),
            ("v1", [Asset("b.deb", closed)])]})

    def test_a_later_page_of_releases_fails(self):
        world = self.two_releases()
        world.add_issue("<!-- package-scan:issue -->\nold")
        world.fail(r"/releases\?.*page=2")
        self.assert_stops(world)

    def test_the_repository_list_fails(self):
        world = self.two_releases()
        world.fail(r"/users/acme/repos")
        self.assert_stops(world)

    def test_the_asset_list_fails(self):
        closed = deb(CLOSED_DEB)
        world = self.world(*[Asset("p%d.deb" % n, closed) for n in range(31)])
        world.fail(r"/releases/1/assets")
        self.assert_stops(world)

    def test_the_issue_list_fails(self):
        world = self.world(Asset("made.deb", deb(OPEN_DEB)))
        world.fail(r"/issues\?")
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        self.assertEqual(world.writes(), [])
        self.assertIn("Open packages: 1\n", report)

    def test_no_repository(self):
        self.assert_stops(self.world(repos={}))

    def test_no_package_at_all(self):
        self.assert_stops(self.world(Asset("notes.txt", b"x")))

    def test_a_short_failure_is_retried(self):
        world = self.two_releases()
        world.fail(r"/users/acme/repos", status=502, times=1)
        world.fail(r"/releases\?.*page=2", status=503, times=2)
        code, report, out = self.scan(world)
        self.assertEqual(code, 0, out)
        self.assertIn("2 packages", report)


class NothingIsDeleted(Case):
    def test_a_run_writes_the_issue_and_nothing_else(self):
        world = self.world(Asset("open.deb", deb(OPEN_DEB)),
                           Asset("bad.rpm", b"bad"),
                           Asset("good.deb", deb(CLOSED_DEB)))
        self.scan(world)
        self.scan(world)
        del world.repos["tool"][0][1][:2]
        code, _, out = self.scan(world)
        self.assertEqual(code, 0, out)
        self.assertEqual(world.writes(), [
            ("POST", "/repos/acme/tools/issues"),
            ("PATCH", "/repos/acme/tools/issues/1"),
            ("PATCH", "/repos/acme/tools/issues/1")])


class OneIssueKept(Case):
    def open_world(self):
        return self.world(Asset("made.deb", deb(OPEN_DEB)))

    def assets(self, world):
        return world.repos["tool"][0][1]

    def test_opened_edited_closed_and_opened_again(self):
        world = self.open_world()
        self.scan(world)
        self.assertEqual([i["state"] for i in world.issues], ["open"])
        self.assertNotIn("Rehearsal", world.issues[0]["title"])
        self.assets(world).append(Asset("more.deb", deb(OPEN_DEB)))
        self.scan(world)
        self.assertEqual(len(world.issues), 1)
        self.assertIn("file: more.deb", world.issues[0]["body"])
        self.assets(world)[:] = [Asset("made.deb", deb(CLOSED_DEB))]
        code, _, out = self.scan(world)
        self.assertEqual(code, 0, out)
        self.assertEqual(world.issues[0]["state"], "closed")
        self.assertIn("Open packages: 0", world.issues[0]["body"])
        self.assets(world)[:] = [Asset("back.deb", deb(OPEN_DEB))]
        self.scan(world)
        self.assertEqual(len(world.issues), 1)
        self.assertEqual(world.issues[0]["state"], "open")
        self.assertIn("file: back.deb", world.issues[0]["body"])

    def test_a_clean_run_without_an_issue_writes_nothing(self):
        self.assert_clean(deb(CLOSED_DEB))

    def test_an_incomplete_run_does_not_close(self):
        world = self.open_world()
        self.scan(world)
        self.assets(world)[:] = [Asset("made.deb", b"x", status=404)]
        code, _, out = self.scan(world)
        self.assertEqual(code, 2, out)
        self.assertEqual(world.issues[0]["state"], "open")
        self.assertIn("Unread packages: 1", world.issues[0]["body"])

    def test_without_an_issue_repository_nothing_is_written(self):
        world = self.open_world()
        code, report, out = self.scan(world, issue=False)
        self.assertEqual(code, 1, out)
        self.assertEqual(world.writes(), [])
        self.assertIn("file: made.deb", report)

    def test_other_issues_are_left_alone(self):
        first = self.open_world()
        self.scan(first)
        body = first.issues[0]["body"]
        world = self.open_world()
        world.add_issue(body, user="someone")
        world.add_issue("another workflow's issue")
        world.add_issue("It quotes the mark:\n" + body)
        world.add_issue(body, pull_request=True)
        kept = [dict(issue) for issue in world.issues]
        self.scan(world)
        self.assertEqual(world.issues[:4], kept)
        self.assertEqual(len(world.issues), 5)
        self.scan(world)
        self.assertEqual(len(world.issues), 5)

    def test_a_closed_issue_on_a_later_page_is_found(self):
        first = self.open_world()
        self.scan(first)
        world = self.open_world()
        for _ in range(3):
            world.add_issue("unrelated", state="closed")
        world.add_issue(first.issues[0]["body"], state="closed")
        self.scan(world)
        self.assertEqual(len(world.issues), 4)
        self.assertEqual(world.issues[3]["state"], "open")

    def test_a_refused_write_fails_the_run(self):
        with self.subTest("opening"):
            world = self.open_world()
            world.fail(r"/issues", 403, method="POST")
            code, _, out = self.scan(world)
            self.assertEqual(code, 1, out)
            self.assertIn("could not be written", out)
        with self.subTest("opening, with only an unread package"):
            world = self.world(Asset("made.deb", b"x", status=404))
            world.fail(r"/issues", 410, method="POST")
            code, _, out = self.scan(world)
            self.assertEqual(code, 2, out)
            self.assertIn("could not be written", out)
        with self.subTest("closing"):
            world = self.open_world()
            self.scan(world)
            self.assets(world)[:] = [Asset("made.deb", deb(CLOSED_DEB))]
            world.fail(r"/issues/1", 403, method="PATCH")
            code, _, out = self.scan(world)
            self.assertEqual(code, 2, out)
            self.assertIn("could not be written", out)

    def test_rehearsal_opens_and_closes(self):
        world = self.open_world()
        code, report, out = self.scan(world, "--rehearse")
        self.assertEqual(code, 0, out)
        (issue,) = world.issues
        self.assertEqual(issue["state"], "closed")
        self.assertIn("Rehearsal", issue["title"])
        self.assertIn("Open packages: 1", issue["body"])
        self.assertIn("made up", issue["body"])
        self.assertIn("Open packages: 1", report)
        # the real pages are not read
        self.assertEqual([p for _, p, _ in world.log
                          if "/issues" not in p], [])
        code, _, out = self.scan(world, "--rehearse")
        self.assertEqual((code, len(world.issues)), (0, 1), out)
        self.scan(world)
        self.assertEqual(len(world.issues), 1)
        self.assertNotIn("Rehearsal", world.issues[0]["title"])
        self.assertEqual(world.issues[0]["state"], "open")

    def test_rehearsal_stops_at_an_issue_open_for_findings(self):
        world = self.open_world()
        self.scan(world)
        kept = dict(world.issues[0])
        before = len(world.writes())
        code, _, out = self.scan(world, "--rehearse")
        self.assertEqual(code, 2, out)
        self.assertIn("open for real findings", out)
        self.assertEqual(world.issues, [kept])
        self.assertEqual(len(world.writes()), before)

    def test_a_package_cannot_pose_as_a_rehearsal(self):
        practice = self.open_world()
        self.scan(practice, "--rehearse")
        marks = re.findall(r"<!--.*?-->", practice.issues[0]["body"])
        self.assertEqual(len(marks), 2, practice.issues[0]["body"])
        data = deb([("opt/" + marks[1], "file", 0o666, b"a")])
        world = self.world(Asset("made.deb", data))
        self.scan(world)
        self.assertIn(marks[1], world.issues[0]["body"])
        code, _, out = self.scan(world, "--rehearse")
        self.assertEqual(code, 2, out)
        self.assertEqual(world.issues[0]["state"], "open")

    def test_rehearsal_with_a_refused_write_fails(self):
        world = self.open_world()
        world.fail(r"/issues", 403, method="POST")
        code, _, out = self.scan(world, "--rehearse")
        self.assertEqual(code, 2, out)
        self.assertIn("could not be written", out)


OLD, TAGGED, BETWEEN, CHANGE, LATER = (c * 40 for c in "abcde")


def lock(rev, root=None, nodes=None):
    """A flake.lock whose root input dev-assets is locked at rev."""
    held = {"root": {"inputs": root or {"dev-assets": "shared"}},
            "shared": {"locked": {"type": "github", "owner": "paolino",
                                  "repo": "dev-assets", "rev": rev}}}
    held.update(nodes or {})
    return json.dumps({"nodes": held, "root": "root"}).encode()


def uses(*pins):
    return ("jobs:\n  a:\n    steps:\n" + "".join(
        "      - uses: paolino/dev-assets/%s\n" % pin for pin in pins)
    ).encode()


def pins(report):
    head = "## Pins of paolino/dev-assets"
    assert head in report, report
    return report[report.index(head):]


class OutdatedPins(Case):
    def projects(self, files, open_package=False):
        repos = {name: [] for name in files}
        repos["tool"] = [("v1", [Asset("made.deb", deb(
            OPEN_DEB if open_package else CLOSED_DEB))])]
        world = self.world(repos=repos)
        world.files = files
        world.history = [OLD, TAGGED, BETWEEN, CHANGE, LATER]
        world.newest = {"nix/lib": CHANGE, "linux-release": BETWEEN,
                        "linux-install-test": TAGGED,
                        ".github/workflows/linux-packages.yml": CHANGE}
        world.tags = [("v0.1.0", TAGGED), ("new", LATER)]
        return world

    def listed(self, world, code=0):
        got, report, out = self.scan(world)
        self.assertEqual(got, code, out)
        return pins(report)

    def test_old_pins_are_listed_and_current_ones_are_not(self):
        ci = ".github/workflows/ci.yml"
        world = self.projects({
            "current": {"flake.lock": lock(LATER),
                        ci: uses("linux-release@" + CHANGE,
                                 "setup-nix@new")},
            "stale": {"flake.lock": lock(OLD),
                      ci: uses("setup-nix@" + BETWEEN)},
            "tagged": {".github/workflows/release.yaml":
                       uses("linux-release@v0.1.0")},
        })
        found = self.listed(world)
        self.assertIn("acme/stale: flake.lock input dev-assets at aaaaaaa\n",
                      found)
        self.assertIn("acme/stale: %s uses setup-nix at ccccccc\n" % ci, found)
        self.assertIn("acme/tagged: .github/workflows/release.yaml uses "
                      "linux-release at v0.1.0 (bbbbbbb)\n", found)
        self.assertNotIn("acme/current", found)
        self.assertEqual(world.writes(), [])

    def test_a_pin_older_than_one_part_is_old(self):
        # newer than the install test and the action, older than nix/lib
        world = self.projects({"partly": {"flake.lock": lock(BETWEEN)}})
        self.assertIn("acme/partly: flake.lock input dev-assets at ccccccc\n",
                      self.listed(world))

    def test_a_moving_name_counts_for_the_packaging_only(self):
        ci = ".github/workflows/ci.yml"
        world = self.projects({
            "moving": {ci: uses("linux-release@main",
                                "linux-install-test@main",
                                ".github/workflows/linux-packages.yml@main",
                                "static-preview@main", "setup-nix@main")
                       + b"      # - uses: paolino/dev-assets/linux-release@x\n",
                       "flake.nix": b'x.url = "github:paolino/dev-assets";\n'},
            "quiet": {ci: uses("static-preview@main"),
                      "flake.nix": b"nix run github:paolino/dev-assets#graph\n"},
        })
        found = self.listed(world)
        for part in ("linux-release", "linux-install-test",
                     ".github/workflows/linux-packages.yml"):
            self.assertIn("acme/moving: %s uses %s at main, a moving name\n"
                          % (ci, part), found)
        self.assertIn("acme/moving: flake.nix input at the default branch, "
                      "a moving name\n", found)
        self.assertEqual(found.count("acme/"), 4, found)

    def test_only_the_projects_own_inputs_count(self):
        other = {"inputs": {"dev-assets": "shared"}}
        world = self.projects({
            "transitive": {"flake.lock": lock(
                OLD, root={"other": "other"}, nodes={"other": other})},
            "follows": {"flake.lock": lock(
                OLD, root={"other": "other",
                           "mine": ["other", "dev-assets"]},
                nodes={"other": other})},
        })
        found = self.listed(world)
        self.assertIn("acme/follows: flake.lock input mine at aaaaaaa\n",
                      found)
        self.assertNotIn("acme/transitive", found)

    def test_a_long_list_of_files_is_read_folder_by_folder(self):
        ci = ".github/workflows/ci.yml"
        world = self.projects({
            "large": {"flake.lock": lock(OLD), "src/a/b": b"",
                      ci: uses("linux-release@main")},
            "plain": {"flake.lock": lock(OLD)},
        })
        world.cut_trees = {"large", "plain"}
        found = self.listed(world)
        self.assertIn("acme/large: flake.lock input dev-assets at aaaaaaa\n",
                      found)
        self.assertIn("acme/large: %s uses linux-release at main, a moving "
                      "name\n" % ci, found)
        self.assertIn("acme/plain: flake.lock input dev-assets at aaaaaaa\n",
                      found)
        self.assertNotIn("could not be read", found)

    def test_another_flake_of_the_same_repository_is_not_listed(self):
        docs = {"locked": {"type": "github", "owner": "paolino",
                           "repo": "dev-assets", "rev": OLD, "dir": "mkdocs"}}
        world = self.projects({
            "docs": {"flake.lock": lock(
                OLD, root={"mkdocs": "docs"}, nodes={"docs": docs}),
                "flake.nix": b'm.url = "github:paolino/dev-assets?dir=mkdocs";'},
        })
        self.assertIn("\nNone.\n", self.listed(world))

    def test_an_unknown_commit_is_listed(self):
        world = self.projects({"odd": {"flake.lock": lock("f" * 40)}})
        self.assertIn("acme/odd: flake.lock input dev-assets at fffffff, a "
                      "commit that paolino/dev-assets does not have\n",
                      self.listed(world))

    def test_a_project_that_cannot_be_read_is_named_and_not_red(self):
        world = self.projects({
            "down": {"flake.lock": lock(OLD)},
            "broken": {"flake.lock": b"{"},
            "cut": {"flake.lock": lock(LATER)},
            "stale": {"flake.lock": lock(OLD)},
        })
        world.cut_trees = world.cut_folders = {"cut"}
        world.fail(r"/repos/acme/down/git/trees/", 500)
        found = self.listed(world)
        for name in ("down", "broken", "cut"):
            self.assertIn("acme/%s: could not be read" % name, found)
        self.assertIn("acme/stale: flake.lock input dev-assets at aaaaaaa",
                      found)
        self.assertEqual(world.writes(), [])

    def test_no_history_means_no_list_and_not_red(self):
        world = self.projects({"stale": {"flake.lock": lock(OLD)}})
        world.fail(r"/repos/paolino/dev-assets/commits", 500)
        self.assertIn("The list could not be made", self.listed(world))

    def test_nothing_old(self):
        self.assertIn("\nNone.\n", self.listed(self.projects({})))

    def test_the_rest_is_as_before(self):
        world = self.projects({"stale": {"flake.lock": lock(OLD)}},
                              open_package=True)
        self.listed(world, code=1)
        self.assertEqual(len(world.issues), 1)
        self.assertNotIn("Pins of", world.issues[0]["body"])
        # the issue is written before the projects are read, so their reading
        # cannot use up what is needed to write it
        order = [(m, p) for m, p, _ in world.log]
        written = order.index(("POST", "/repos/acme/tools/issues"))
        self.assertLess(written, order.index(
            ("GET", "/repos/acme/stale/git/trees/HEAD")))

    def test_one_api_request_a_project_and_no_token_for_the_files(self):
        world = self.projects({"stale": {
            "flake.lock": lock(OLD),
            ".github/workflows/a.yml": uses("linux-release@main"),
            ".github/workflows/b.yml": uses("linux-release@main")}})
        self.listed(world)
        api = [p for _, p, _ in world.log
               if p.startswith("/repos/acme/stale/")
               and not p.endswith("/releases")]
        self.assertEqual(api, ["/repos/acme/stale/git/trees/HEAD"])
        raw = [auth for _, p, auth in world.log if p.startswith("/raw/")]
        self.assertEqual(raw, [False] * 3)

    def test_names_cannot_leave_the_block(self):
        name = ".github/workflows/a```\n# b.yml"
        world = self.projects({"odd": {name: uses("linux-release@main")}})
        found = self.listed(world)
        self.assertEqual(found.count("\n````\n"), 2, found)
        self.assertNotIn("\n# b.yml", found)

    def test_a_rehearsal_reads_no_project(self):
        world = self.projects({"stale": {"flake.lock": lock(OLD)}})
        code, report, out = self.scan(world, "--rehearse")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Pins of", report)
        self.assertEqual([p for _, p, _ in world.log
                          if "/git/trees/" in p], [])


class TextFromPackagesIsData(Case):
    def test_names_cannot_leave_their_code_block(self):
        fence = "`" * 7
        asset = ("EVIL %s\n# EVIL heading\n%s\n${{ github.token }} "
                 "$(touch PWNED) @someone\r\x1b\u202e.deb" % (fence, fence))
        path = "./opt/EVIL\n```\n# EVIL ${{ secrets.X }} `touch PWNED`\x07"
        data = gzip.compress(tar(
            FOLDERS + [(path, tarfile.REGTYPE, 0o666, b"")]))
        world = self.world(repos={"tool": [(
            "v1\n```\nEVIL tag", [Asset(asset, crafted_deb(data))])]})
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        for text in (report, world.issues[0]["body"]):
            found, outside = blocks(text)
            self.assertEqual(len(found), 1, text)
            self.assertEqual([line for line in outside if "EVIL" in line], [])
            opening = re.search("(?m)^`{3,}$", text).group()
            longest = max(map(len, re.findall("`+", "\n".join(found[0]))))
            self.assertEqual(longest, len(fence))
            self.assertGreater(len(opening), longest)
            self.assertIn("${{ github.token }}", "\n".join(found[0]))
            self.assertIn("${{ secrets.X }}", "\n".join(found[0]))
            self.assertIsNone(re.search(
                "[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\u202e]", text))
        self.assertNotIn("\n# EVIL", out)

    def test_a_long_report_is_cut_and_says_so(self):
        data = deb([("opt/%02d%s" % (n, "n" * 200), "file", 0o666, b"a")
                    for n in range(10)])
        world = self.world(*[Asset("p%02d.deb" % n, data) for n in range(40)])
        world.page = 100
        world.inline_assets = 100
        code, report, out = self.scan(world)
        self.assertEqual(code, 1, out)
        body = world.issues[0]["body"]
        self.assertLess(len(body.encode()), 65536)
        found, _ = blocks(body)
        self.assertGreater(len(found), 5)
        self.assertIn("%d more packages are not shown" % (40 - len(found)),
                      body)
        self.assertEqual(len(blocks(report)[0]), 40)


if __name__ == "__main__":
    for tool in ("dpkg-deb", "rpmbuild", "zstd"):
        if not shutil.which(tool):
            sys.exit("the tests need %s" % tool)
    with tempfile.TemporaryDirectory() as WORK:
        unittest.main()
