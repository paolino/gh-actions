"""Move a staged runtime closure from the store's path to /opt/<name>.

The closure's folders are under ROOT/opt/<name> as the store has them, and
links elsewhere under ROOT still lead into the store. Every mention of the
store is replaced by one of the same length, so that no offset or string table
moves:

- a name of up to five characters: the prefix /nix/store is replaced by
  /opt/<name>, padded with ./ or / to the same ten characters;
- a longer name: /nix/store/<32 characters of hash> is replaced by
  /opt/<name>/<first 37 - length characters of the hash>.

A store path that goes on from a longer path or from a URL is not an address
of its own. It is left as it is when a folder of the package says what it is,
or when a URL stands before it and its hash is not one of the closure; else it
refuses the build. Every address that named something in the package before
the move has to name it after.

Compressed files are unpacked, rewritten and packed again. Archives (zip,
jar) are read and never rewritten: a store path in one refuses the build.
"""

import argparse
import bz2
import gzip
import io
import lzma
import os
import re
import subprocess
import sys
import zipfile
import zlib

LONGEST = 25  # 12 characters of hash stay: 60 bits

BASE32 = rb"0-9a-df-np-sv-z"
# the characters of a name in a path, and the ones that end an address
NAME = rb"A-Za-z0-9._+~@%-"
ADDRESS = re.compile(rb"""[^\x00-\x20"'`:;,=()<>|&{}\[\]$*?\\]+""")
URL = re.compile(rb"""([A-Za-z][A-Za-z0-9+.-]*)://[^\x00-\x20"'<>]*\Z""")
NAME_BEFORE = re.compile(rb"(/?)([" + NAME + rb"]+)\Z")
NAME_AFTER = re.compile(rb"/([" + NAME + rb"]+)")


def zstd(*args):
    def run(data):
        return subprocess.run(
            ["zstd", "-q", "-c", *args],
            input=data,
            capture_output=True,
            check=True,
        ).stdout

    return run


# magic, unpack, pack
PACKED = (
    (b"\x1f\x8b", gzip.decompress, lambda d: gzip.compress(d, 9, mtime=0)),
    (b"\xfd7zXZ\x00", lzma.decompress, lzma.compress),
    (b"BZh", bz2.decompress, bz2.compress),
    (b"\x28\xb5\x2f\xfd", zstd("-d"), zstd()),
)


class Unreadable(Exception):
    """An archive holds an entry that cannot be read back."""


def unpacked(data):
    """(unpack result, pack) when data is a compressed stream, else None."""
    for magic, unpack, pack in PACKED:
        if data.startswith(magic):
            try:
                return unpack(data), pack
            except Exception:  # not a stream after all: read it as it is
                return None
    return None


def archive(data):
    """data opened as a ZIP, wherever its first header sits, else None."""
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return None
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:  # not an archive after all
        return None


def leading(data):
    """What the compressed streams data begins with hold, whatever follows
    them, else None."""
    if data.startswith(b"\x28\xb5\x2f\xfd"):  # zstd says so and goes on
        run = subprocess.run(
            ["zstd", "-q", "-c", "-d"], input=data, capture_output=True
        )
        return run.stdout or None
    for magic, decompressor in (
        (b"\x1f\x8b", lambda: zlib.decompressobj(16 + zlib.MAX_WBITS)),
        (b"\xfd7zXZ\x00", lzma.LZMADecompressor),
        (b"BZh", bz2.BZ2Decompressor),
    ):
        if data.startswith(magic):
            held = b""
            try:
                while data.startswith(magic):
                    stream = decompressor()
                    held += stream.decompress(data)
                    data = stream.unused_data
            except Exception:  # not a stream from here on
                pass
            return held or None
    return None


def innermost(data):
    """data with every compression around it taken off, down to an archive."""
    inner = None if archive(data) is not None else unpacked(data)
    return innermost(inner[0]) if inner else data


def layers(data):
    """Every content data holds: itself or what it unpacks to, and each archive
    entry. An archive is looked for before anything is unpacked, wherever its
    first header sits; what is compressed in front of it is read too."""
    data = innermost(data)
    yield data
    opened = archive(data)
    if opened is None:
        return
    first = leading(data)
    if first:
        yield from layers(first)
    with opened:
        for entry in opened.infolist():
            try:
                content = opened.read(entry)
            except Exception as error:  # checksum, method, password, length
                raise Unreadable(f"{entry.filename}: {error}") from error
            yield from layers(content)


class Relocation:
    def __init__(self, root, name, closure, store):
        self.root = root
        self.store = store.encode()
        self.prefix = f"/opt/{name}"
        self.folder = os.path.join(root, "opt", name)
        self.short = len(name) <= 5
        self.folders = [os.path.basename(p) for p in closure]
        self.hashes = {f[:32].encode() for f in self.folders}
        self.nothing = b"e" * 32  # the store's mark of a removed reference
        self.refusals = []
        # (name before /nix/store, name after it) of every folder of the
        # package that is itself laid out like the store
        self.nested = set()
        path = rb"(?:[" + BASE32 + rb"]{32}|e{32})"
        self.store_path = re.compile(re.escape(self.store) + rb"/" + path)
        # the store's own name, not the beginning of a longer one
        self.named = re.compile(
            re.escape(self.store) + rb"(?![" + NAME + rb"])"
        )
        if self.short:
            pad = 5 - len(name)
            padding = "./" * (pad // 2) + ("/" if pad % 2 else "")
            self.new = f"/opt/{padding}{name}".encode()
            self.kept = 32
        else:
            self.new = self.prefix.encode()
            self.kept = 37 - len(name)
        assert self.short is False or len(self.new) == len(self.store)

    def collisions(self):
        seen = {}
        for folder in self.folders:
            short = folder[: self.kept]
            if short in seen:
                self.refusals.append(
                    f"{seen[short]} and {folder} become the same name with "
                    f"{self.kept} characters of hash"
                )
            seen[short] = folder

    # what an occurrence of the store's path is

    def find_nested(self):
        store = self.store.decode()
        for directory, folders, _ in os.walk(self.folder):
            if not directory.endswith(store):
                continue
            above = os.path.basename(directory[: -len(store)])
            for name in os.listdir(directory):
                for comp in (above, self.renamed(above)):
                    self.nested.add((comp.encode(), name.encode()))

    def where(self, data, start):
        """'address' when the store's path at start begins a path of its own,
        'url' when a URL stands before it, 'elsewhere' when it is part of a path
        that names a folder the package holds, 'unsure' when it goes on from
        another path."""
        before = data[max(0, start - 256) : start]
        url = URL.search(before)
        if url and not url.group(1).lower().endswith(b"file"):
            return "url"
        part = NAME_BEFORE.search(before)
        if part:
            after = NAME_AFTER.match(data, start + len(self.store))
            if after and (part.group(2), after.group(1)) in self.nested:
                return "elsewhere"
            if part.group(1) and part.group(2) not in (b".", b".."):
                return "unsure"
        return "address"

    def left_alone(self, data, match):
        """Whether the store path that match found in data may stay."""
        where = self.where(data, match.start())
        if where == "url":
            return match.group(0)[-32:] not in self.hashes
        return where == "elsewhere"

    def lookup(self, at, parts, prefix):
        """Whether parts, walked from the staged folder at, name something in
        the package; links are followed as the installed package has them,
        absolute ones under prefix read in the staged folder."""
        followed = 0
        parts = list(parts)
        while parts:
            part = parts.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                at = os.path.dirname(at)
                continue
            step = os.path.join(at, part)
            if os.path.islink(step):
                followed += 1
                if followed > 40:
                    return False
                link = os.readlink(step)
                if link.startswith(prefix + "/"):
                    at = self.folder
                    parts = link[len(prefix) + 1 :].split("/") + parts
                elif link.startswith("/"):
                    return False
                else:
                    parts = link.split("/") + parts
                continue
            if not os.path.lexists(step):
                return False
            at = step
        return True

    def names(self, address, prefix):
        """Whether address, the bytes of a path under prefix, names something
        in the package."""
        if not address.startswith(prefix.encode() + b"/"):
            return False
        rest = os.fsdecode(address[len(prefix) + 1 :])
        try:
            return self.lookup(self.folder, rest.split("/"), prefix)
        except (OSError, ValueError):  # too long to be a name of anything
            return False

    def addresses(self, data):
        """(offset, length) of each address in data that names something."""
        plain = innermost(data)
        if archive(plain) is not None:
            return []
        store = self.store.decode()
        found = []
        for match in self.store_path.finditer(plain):
            if match.group(0)[-32:] not in self.hashes:
                continue
            if self.where(plain, match.start()) != "address":
                continue
            address = ADDRESS.match(plain, match.start()).group(0)
            if self.names(address, store):
                found.append((match.start(), len(address)))
        return found

    # rewriting

    def text(self, data):
        """data with every address of a store path of the closure replaced."""

        def replaced(match):
            if self.where(data, match.start()) != "address":
                return match.group(0)
            if self.short:
                return self.new
            digest = match.group(0)[-32:]
            if digest not in self.hashes and digest != self.nothing:
                return match.group(0)
            return self.new + b"/" + digest[: self.kept]

        pattern = self.named if self.short else self.store_path
        return pattern.sub(replaced, data)

    def content(self, data):
        if archive(data) is not None:
            return data
        inner = unpacked(data)
        if inner:
            plain, pack = inner
            rewritten = self.content(plain)
            return data if rewritten == plain else pack(rewritten)
        return self.text(data)

    def renamed(self, component):
        """A path component that is a store folder's name, shortened."""
        if not self.short and component in self.folders:
            return component[: self.kept] + component[32:]
        return component

    def target(self, link, path):
        """The target the link staged at path has after the move."""
        if link.startswith("/"):
            return os.fsdecode(self.text(os.fsencode(link)))
        at = os.path.dirname(path)
        parts = []
        for part in link.split("/"):
            if part == "..":
                at = os.path.dirname(at)
            elif part not in ("", "."):
                at = os.path.join(at, part)
                # only the package's own folders change their name
                if os.path.dirname(at) == self.folder:
                    part = self.renamed(part)
            parts.append(part)
        return "/".join(parts)

    def resolves(self, path, prefix):
        """Whether the link at path leads to something inside the package."""
        directory, name = os.path.split(path)
        return self.lookup(directory, [name], prefix)

    def entries(self):
        for directory, folders, files in os.walk(self.root):
            for name in folders + files:
                yield os.path.join(directory, name)

    def shown(self, path):
        return os.path.relpath(path, self.root)

    def run(self):
        self.collisions()
        if self.refusals:
            return []
        store = self.store.decode()
        self.find_nested()
        links = [p for p in self.entries() if os.path.islink(p)]
        followed = [p for p in links if self.resolves(p, store)]
        alone = []
        named = []
        for path in self.entries():
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            with open(path, "rb") as file:
                data = file.read()
            try:
                count = sum(
                    1
                    for x in layers(data)
                    for m in self.named.finditer(x)
                    if not self.store_path.match(x, m.start())
                    and self.where(x, m.start()) not in ("elsewhere", "url")
                )
            except Unreadable:
                count = 0  # refused by the check below
            if count:
                alone.append((path, count))
            addresses = self.addresses(data)
            if addresses:
                named.append((path, addresses))
            rewritten = self.content(data)
            if rewritten != data:
                with open(path, "wb") as file:
                    file.write(rewritten)
        for path in links:
            link = os.readlink(path)
            target = self.target(link, path)
            if target != link:
                os.unlink(path)
                os.symlink(target, path)
        moved = {}
        for folder in sorted(os.listdir(self.folder)):
            new = self.renamed(folder)
            if new != folder:
                old_path = os.path.join(self.folder, folder)
                new_path = os.path.join(self.folder, new)
                os.rename(old_path, new_path)
                moved[old_path] = new_path

        def now(path):
            for old, new in moved.items():
                if path == old or path.startswith(old + "/"):
                    return new + path[len(old) :]
            return path

        for path in followed:
            if not self.resolves(now(path), self.new.decode()):
                self.refusals.append(
                    f"{self.shown(now(path))} points at nothing: "
                    f"{os.readlink(now(path))}"
                )
        prefix = self.new.decode()
        for path, addresses in named:
            with open(now(path), "rb") as file:
                data = innermost(file.read())
            # nothing has moved inside a file: every replacement keeps length
            for at, length in addresses:
                address = data[at : at + length]
                if not self.names(address, prefix):
                    self.refusals.append(
                        f"{self.shown(now(path))} no longer names what it "
                        f"did: {os.fsdecode(address)}"
                    )
                    break
        self.check()
        return [(now(path), count) for path, count in alone]

    # what must not be there afterwards

    def check(self):
        there = set(os.listdir(self.folder))
        digests = {f[: self.kept].encode() for f in there}
        digests.add(b"e" * self.kept)
        hash_of_length = rb"[" + BASE32 + rb"]{%d}|e{%d}" % (
            self.kept,
            self.kept,
        )
        rewritten = re.compile(
            re.escape(self.new)
            + rb"/("
            + hash_of_length
            + rb")(?![0-9a-z])"
        )
        for path in self.entries():
            if os.path.islink(path):
                contents = [os.fsencode(os.readlink(path))]
            elif os.path.isfile(path):
                try:
                    with open(path, "rb") as file:
                        contents = list(layers(file.read()))
                except Unreadable as error:
                    self.refusals.append(
                        f"an archive in {self.shown(path)} cannot be read: "
                        f"{error}"
                    )
                    continue
            else:
                continue
            for data in contents:
                left = next(
                    (
                        m
                        for m in self.store_path.finditer(data)
                        if not self.left_alone(data, m)
                    ),
                    None,
                )
                if left:
                    self.refusals.append(
                        f"a store path is left in {self.shown(path)}: "
                        f"{left.group(0).decode()}"
                    )
                    break
                gone = set(rewritten.findall(data)) - digests
                if gone:
                    self.refusals.append(
                        f"{self.shown(path)} points at nothing: "
                        f"{self.new.decode()}/{sorted(gone)[0].decode()}"
                    )
                    break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--folder", required=True, help="the name under /opt")
    parser.add_argument(
        "--closure", required=True, help="file with one store path per line"
    )
    parser.add_argument(
        "--bare-list",
        required=True,
        help="where to list the files that name the store with no hash",
    )
    parser.add_argument("--store-dir", default="/nix/store")
    args = parser.parse_args()

    if len(args.folder) > LONGEST:
        sys.exit(
            f"relocate: refused: {args.folder} is longer than "
            f"{LONGEST} characters"
        )
    if len(args.store_dir) != 10:
        sys.exit(
            f"relocate: refused: /opt/<name> replaces a store path of ten "
            f"characters, not {args.store_dir}"
        )
    with open(args.closure) as file:
        closure = file.read().split()

    relocation = Relocation(args.root, args.folder, closure, args.store_dir)
    alone = relocation.run()

    lines = [
        f"{relocation.shown(path)}: {count}" for path, count in sorted(alone)
    ]
    with open(args.bare_list, "w") as file:
        file.write("".join(line + "\n" for line in lines))
    if lines:
        print(
            f"relocate: {args.store_dir} named with no hash "
            f"(listed, not refused) in {len(lines)} files:"
        )
        print("\n".join("  " + line for line in lines))

    if relocation.refusals:
        for refusal in relocation.refusals[:20]:
            print(f"relocate: refused: {refusal}", file=sys.stderr)
        sys.exit(f"relocate: refused: {len(relocation.refusals)} findings")


if __name__ == "__main__":
    main()
