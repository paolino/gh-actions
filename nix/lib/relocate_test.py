"""Cases of relocate.py, on small made-up closures.

Run: python3 nix/lib/relocate_test.py (needs zstd on the path).
"""

import bz2
import gzip
import io
import lzma
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).with_name("relocate.py")

HASH_A = "a" * 31 + "b"
HASH_B = "c" * 31 + "d"
ABSENT = "f" * 32
NOTHING = "e" * 32
A = f"{HASH_A}-libthing-1.0"
B = f"{HASH_B}-program-2.0"
STORE = "/nix/store"


def zstd(data):
    return subprocess.run(
        ["zstd", "-q", "-c"], input=data, capture_output=True, check=True
    ).stdout


def unzstd(data):
    return subprocess.run(
        ["zstd", "-q", "-d", "-c"], input=data, capture_output=True, check=True
    ).stdout


def zipped(data, name="entry.txt"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)
    return out.getvalue()


class Closure:
    """A staged package root: the closure's folders under opt/<name>, and the
    command's link in bin."""

    def __init__(self, tmp, name, folders=(A, B), listed=None):
        self.tmp = Path(tmp)
        self.name = name
        self.root = self.tmp / "root"
        self.opt = self.root / "opt" / name
        (self.root / "bin").mkdir(parents=True)
        for folder in folders:
            (self.opt / folder).mkdir(parents=True)
        (self.tmp / "closure").write_text(
            "".join(f"{STORE}/{f}\n" for f in (listed or folders))
        )
        if B in folders:
            self.put(f"{B}/bin/program", f"#!{STORE}/{A}/bin/sh\n".encode())
            (self.opt / B / "bin/program").chmod(0o755)
            self.put(f"{A}/bin/sh", b"shell")
            os.symlink(f"{STORE}/{B}/bin/program", self.root / "bin/program")

    def put(self, path, data):
        file = self.opt / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def relocate(self):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(self.root),
                "--folder",
                self.name,
                "--closure",
                str(self.tmp / "closure"),
                "--bare-list",
                str(self.tmp / "bare"),
            ],
            capture_output=True,
            text=True,
        )


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def closure(self, name, **kwargs):
        return Closure(tempfile.mkdtemp(dir=self._tmp.name), name, **kwargs)

    def accepted(self, closure):
        run = closure.relocate()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run

    def refused(self, closure, reason):
        run = closure.relocate()
        self.assertNotEqual(run.returncode, 0, "accepted: " + run.stdout)
        self.assertIn(reason, run.stderr)
        return run


class ShortNames(Case):
    """Up to five characters the prefix is replaced, padded to ten."""

    def test_the_prefix_keeps_its_length(self):
        for name, prefix in (
            ("ckeri", "/opt/ckeri"),
            ("sckw", "/opt//sckw"),
            ("cwt", "/opt/./cwt"),
            ("jq", "/opt/.//jq"),
        ):
            with self.subTest(name=name):
                self.assertEqual(len(prefix), len(STORE))
                c = self.closure(name)
                self.accepted(c)
                program = c.root / "opt" / name / B / "bin/program"
                self.assertEqual(
                    program.read_text(), f"#!{prefix}/{A}/bin/sh\n"
                )
                self.assertEqual(
                    os.readlink(c.root / "bin/program"),
                    f"{prefix}/{B}/bin/program",
                )


class LongNames(Case):
    """From six characters the hash gives way to the name."""

    NAME = "tx-view"
    KEPT = 37 - len(NAME)

    def new(self, folder):
        return f"{folder[:self.KEPT]}{folder[32:]}"

    def path(self, folder):
        return f"/opt/{self.NAME}/{self.new(folder)}"

    def test_files_links_and_folders(self):
        c = self.closure(self.NAME)
        text = f"{STORE}/{A}/lib:{STORE}/{NOTHING}-gone/x".encode()
        c.put(f"{B}/paths", text)
        os.symlink(f"../../{A}/bin/sh", c.opt / B / "bin/sh")
        self.accepted(c)
        moved = c.opt / self.new(B)
        self.assertEqual(
            sorted(os.listdir(c.opt)), sorted([self.new(A), self.new(B)])
        )
        rewritten = (moved / "paths").read_bytes()
        self.assertEqual(len(rewritten), len(text))
        self.assertEqual(
            rewritten.decode(),
            f"{self.path(A)}/lib:/opt/{self.NAME}/{'e' * self.KEPT}-gone/x",
        )
        self.assertEqual(
            os.readlink(c.root / "bin/program"),
            f"{self.path(B)}/bin/program",
        )
        self.assertEqual(
            os.readlink(moved / "bin/sh"), f"../../{self.new(A)}/bin/sh"
        )
        self.assertTrue(os.access(moved / "bin/program", os.X_OK))

    def test_compressed_files_are_rewritten(self):
        line = f"{STORE}/{A}/lib\n".encode()
        for suffix, pack, unpack in (
            ("gz", gzip.compress, gzip.decompress),
            ("xz", lzma.compress, lzma.decompress),
            ("bz2", bz2.compress, bz2.decompress),
            ("zst", zstd, unzstd),
        ):
            with self.subTest(suffix=suffix):
                c = self.closure(self.NAME)
                c.put(f"{B}/man.{suffix}", pack(line))
                self.accepted(c)
                self.assertEqual(
                    unpack((c.opt / self.new(B) / f"man.{suffix}").read_bytes()),
                    f"{self.path(A)}/lib\n".encode(),
                )

    def test_the_longest_name_taken_keeps_twelve_characters(self):
        c = self.closure("n" * 25)
        self.accepted(c)
        self.assertIn(f"{HASH_A[:12]}-libthing-1.0", os.listdir(c.opt))

    def test_a_longer_name_is_refused(self):
        self.refused(self.closure("n" * 26), "25 characters")


class Refusals(Case):
    def test_a_store_path_left_in_a_file_of_any_kind(self):
        # a hash of no path of the closure is not rewritten, so it stays
        left = f"{STORE}/{ABSENT}-elsewhere".encode()
        for kind, data in (
            ("plain", left),
            ("gz", gzip.compress(left)),
            ("xz", lzma.compress(left)),
            ("bz2", bz2.compress(left)),
            ("zst", zstd(left)),
            ("zip", zipped(left)),
            ("jar", zipped(left, "META-INF/MANIFEST.MF")),
            ("zip in gz", gzip.compress(zipped(left))),
            ("gz in zip", zipped(gzip.compress(left))),
        ):
            with self.subTest(kind=kind):
                c = self.closure("tx-view")
                c.put(f"{B}/file", data)
                self.refused(c, "a store path is left")

    def test_a_store_path_of_the_closure_inside_an_archive(self):
        # archives are not rewritten: what is in one stays, and refuses
        for name in ("tx-view", "ckeri"):
            with self.subTest(name=name):
                c = self.closure(name)
                c.put(f"{B}/lib.jar", zipped(f"{STORE}/{A}".encode()))
                self.refused(c, "a store path is left")

    def test_two_paths_that_become_one_when_shortened(self):
        kept = 37 - len("tx-view")
        one = "1" * kept + "a" * (32 - kept) + "-one"
        two = "1" * kept + "b" * (32 - kept) + "-two"
        c = self.closure("tx-view", folders=(one, two))
        self.refused(c, "become the same name")

    def test_a_rewritten_path_to_a_store_path_not_in_the_package(self):
        c = self.closure("ckeri")
        c.put(f"{B}/file", f"{STORE}/{ABSENT}-elsewhere/lib".encode())
        self.refused(c, "points at nothing")

    def test_a_rewritten_path_to_a_folder_that_was_not_staged(self):
        for name in ("tx-view", "ckeri"):
            with self.subTest(name=name):
                gone = f"{'9' * 32}-gone-1.0"
                c = self.closure(name, listed=(A, B, gone))
                c.put(f"{B}/file", f"{STORE}/{gone}/lib".encode())
                self.refused(c, "points at nothing")

    def test_a_link_that_leads_nowhere_in_the_store_is_no_refusal(self):
        c = self.closure("tx-view")
        os.symlink(f"{STORE}/{A}/absent", c.opt / B / "dangling")
        self.accepted(c)


class Addresses(Case):
    """An address that named something in the package still does, or the build
    refuses; what only contains the letters of a store path is left alone."""

    NAMES = ("tx-view", "cwt")

    def moved(self, closure, name):
        [folder] = (closure.root / "opt" / name).glob("*-program-2.0")
        return folder

    def there(self, closure, address):
        """Whether address, read in the staged root, names something."""
        return os.path.exists(f"{closure.root}{address}")

    def inside(self, name):
        c = self.closure(name)
        c.put(f"{A}/config", b"ok")
        inner = f"share{STORE}/{A}/config"
        c.put(f"{B}/{inner}", b"real data")
        return c, inner

    def test_an_address_of_a_file_in_a_folder_called_like_the_store(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                c, inner = self.inside(name)
                c.put(f"{B}/settings", f"{STORE}/{B}/{inner}".encode())
                self.accepted(c)
                address = (self.moved(c, name) / "settings").read_text()
                self.assertTrue(address.startswith("/opt/"), address)
                self.assertTrue(address.endswith(inner), address)
                self.assertTrue(self.there(c, address), address)

    def test_a_link_into_a_folder_called_like_the_store(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                c, inner = self.inside(name)
                os.symlink(f"{STORE}/{B}/{inner}", c.opt / B / "absolute")
                os.symlink(inner, c.opt / B / "relative")
                self.accepted(c)
                moved = self.moved(c, name)
                target = os.readlink(moved / "absolute")
                self.assertTrue(self.there(c, target), target)
                self.assertTrue((moved / "relative").exists())

    def test_what_only_contains_the_letters_is_not_changed(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                c, inner = self.inside(name)
                text = (
                    f"https://example.org/nix/storefront\n"
                    f"https://example.org/nix/store/{ABSENT}-other/config\n"
                    f"/nix/storefront\n"
                    f"{inner}\n"
                ).encode()
                c.put(f"{B}/notes", text)
                self.accepted(c)
                self.assertEqual(
                    (self.moved(c, name) / "notes").read_bytes(), text
                )

    def test_a_path_of_the_closure_after_a_url_is_not_skipped(self):
        assignments = f"url=https://example.org;config={STORE}/{A}/bin/sh\n"
        of_the_url = f"https://example.org/nix/store/{A}/config\n"
        for name in self.NAMES:
            for text in (assignments, of_the_url):
                for data in (text.encode(), gzip.compress(text.encode())):
                    with self.subTest(name=name, text=text, size=len(data)):
                        c = self.closure(name)
                        c.put(f"{B}/conf", data)
                        run = self.refused(c, "a store path is left")
                        self.assertIn("conf", run.stderr)

    def test_addresses_however_they_are_introduced(self):
        for before in (
            b"", b" ", b"\x00", b"=", b":", b'"', b"#!", b"-L", b"-I",
            b"-Wl,-rpath,", b"file://", b"/", b"/./", b"z\x00\x00\x00A",
        ):
            for name in self.NAMES:
                with self.subTest(before=before, name=name):
                    c = self.closure(name)
                    c.put(f"{B}/x", before + f"{STORE}/{A}/bin/sh".encode())
                    self.accepted(c)
                    after = (self.moved(c, name) / "x").read_bytes()
                    self.assertNotIn(b"/nix/store", after)

    def test_a_path_going_on_from_an_unknown_one_is_refused(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                c = self.closure(name)
                c.put(f"{B}/conf", f"/usr/share{STORE}/{A}/bin/sh".encode())
                run = self.refused(c, "a store path is left")
                self.assertIn("conf", run.stderr)

    def test_an_address_that_would_stop_naming_its_file_is_refused(self):
        # it climbs out of one folder into another, whose name is shortened
        c = self.closure("tx-view")
        c.put(f"{B}/conf", f"{STORE}/{B}/../{A}/bin/sh".encode())
        run = self.refused(c, "no longer names")
        self.assertIn("conf", run.stderr)

    def test_the_same_address_in_a_compressed_file_is_refused_too(self):
        c = self.closure("tx-view")
        data = f"{STORE}/{B}/../{A}/bin/sh".encode()
        c.put(f"{B}/conf.gz", gzip.compress(data))
        self.refused(c, "no longer names")


class Archives(Case):
    """A ZIP, wherever its first header sits, is never changed."""

    LAUNCHER = b"#!/bin/sh\nexec true\n"

    def behind_a_launcher(self, data, how):
        out = io.BytesIO(self.LAUNCHER)
        out.seek(0, io.SEEK_END)
        with zipfile.ZipFile(out, "a", how) as z:
            z.writestr("config.txt", data)
        return out.getvalue()

    def test_a_store_path_in_one_behind_a_launcher_is_refused(self):
        for how in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            for name in ("tx-view", "cwt"):
                with self.subTest(how=how, name=name):
                    c = self.closure(name)
                    data = f"{STORE}/{A}/bin/sh".encode()
                    c.put(f"{B}/app.pyz", self.behind_a_launcher(data, how))
                    run = self.refused(c, "a store path is left")
                    self.assertIn("app.pyz", run.stderr)

    def test_one_without_a_store_path_is_left_as_it_was(self):
        for how in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            with self.subTest(how=how):
                c = self.closure("cwt")
                data = self.behind_a_launcher(b"nothing here", how)
                c.put(f"{B}/app.pyz", data)
                self.accepted(c)
                [after] = c.opt.glob("*/app.pyz")
                self.assertEqual(after.read_bytes(), data)

    COMPRESSORS = {
        "gzip": gzip.compress,
        "xz": lzma.compress,
        "bzip2": bz2.compress,
        "zstd": zstd,
    }

    def refused_for_its_beginning(self, data):
        c = self.closure("tx-view")
        c.put(f"{B}/share/settings.bin", data)
        run = self.refused(c, "begins with compressed data")
        self.assertIn(f"{B[:30]}", run.stderr)
        self.assertIn("share/settings.bin", run.stderr)
        self.assertIn("maintainers of the packaging", run.stderr)

    def test_one_that_begins_with_compressed_data_is_refused(self):
        # harmless inside and out: the beginning is not looked into
        skippable = b"\x50\x2a\x4d\x18\x04\x00\x00\x00note"
        beginnings = {how: pack(b"plain") for how, pack in self.COMPRESSORS.items()}
        beginnings["zstd after a skippable frame"] = skippable + zstd(b"plain")
        for how, beginning in beginnings.items():
            with self.subTest(how=how):
                self.refused_for_its_beginning(beginning + zipped(b"ok"))

    def test_padding_between_two_streams_hides_nothing(self):
        first = lzma.compress(b"# settings\n").ljust(512, b"\0")
        second = lzma.compress(f"shell={STORE}/{A}/bin/sh\n".encode())
        self.refused_for_its_beginning(first + second + zipped(b"metadata"))

    def test_the_same_inside_a_compressed_file_or_an_archive(self):
        inner = gzip.compress(b"plain") + zipped(b"ok")
        for how, data in (
            ("in a compressed file", lzma.compress(inner)),
            ("in an archive", zipped(inner)),
        ):
            with self.subTest(how=how):
                self.refused_for_its_beginning(data)

    def test_one_that_does_not_pass_its_checksums_is_refused(self):
        c = self.closure("tx-view")
        data = bytearray(zipped(b"0123456789" * 8))
        at = data.index(b"PK\x01\x02") - 4
        data[at] ^= 0xFF
        c.put(f"{B}/broken.zip", bytes(data))
        run = self.refused(c, "cannot be read")
        self.assertIn("broken.zip", run.stderr)


class NotWhatItSeems(Case):
    def test_a_file_that_only_begins_like_an_archive_is_read_as_it_is(self):
        c = self.closure("tx-view")
        c.put(f"{B}/data", b"PK\x03\x04 not a zip")
        self.accepted(c)


class StoreNamedAlone(Case):
    """/nix/store with no hash after it is listed, not refused."""

    def test_listed_in_the_output_and_in_the_list_file(self):
        for name, after in (
            # a long name has no replacement of the same length for it
            ("tx-view", b"dir=/nix/store\x00"),
            # a short one replaces it with the rest
            ("ckeri", b"dir=/opt/ckeri\x00"),
        ):
            with self.subTest(name=name):
                c = self.closure(name)
                c.put(f"{B}/conf", b"dir=/nix/store\x00")
                run = self.accepted(c)
                self.assertIn("conf", (c.tmp / "bare").read_text())
                self.assertIn("conf", run.stdout)
                [moved] = [p for p in c.opt.iterdir() if "program" in p.name]
                self.assertEqual((moved / "conf").read_bytes(), after)

    def test_a_store_path_is_not_listed(self):
        c = self.closure("tx-view")
        self.accepted(c)
        self.assertEqual((c.tmp / "bare").read_text(), "")


if __name__ == "__main__":
    unittest.main()
