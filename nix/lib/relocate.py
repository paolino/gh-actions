"""Move a staged runtime closure from the store's path to /opt/<name>.

The closure's folders are under ROOT/opt/<name> as the store has them, and
links elsewhere under ROOT still lead into the store. Every mention of the
store is replaced by one of the same length, so that no offset or string table
moves:

- a name of up to five characters: the prefix /nix/store is replaced by
  /opt/<name>, padded with ./ or / to the same ten characters;
- a longer name: /nix/store/<32 characters of hash> is replaced by
  /opt/<name>/<first 37 - length characters of the hash>.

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

LONGEST = 25  # 12 characters of hash stay: 60 bits

BASE32 = rb"0-9a-df-np-sv-z"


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
ZIP = b"PK\x03\x04"


def unpacked(data):
    """(unpack result, pack) when data is a compressed stream, else None."""
    for magic, unpack, pack in PACKED:
        if data.startswith(magic):
            try:
                return unpack(data), pack
            except Exception:  # not a stream after all: read it as it is
                return None
    return None


def layers(data):
    """Every content data holds: itself, unpacked, and each archive entry."""
    inner = unpacked(data)
    if inner:
        yield from layers(inner[0])
        return
    yield data
    if data.startswith(ZIP):
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:  # not an archive after all
            return
        with archive:
            for entry in archive.infolist():
                yield from layers(archive.read(entry))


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
        path = rb"(?:[" + BASE32 + rb"]{32}|e{32})"
        self.store_path = re.compile(re.escape(self.store) + rb"/" + path)
        self.alone = re.compile(
            re.escape(self.store) + rb"(?!/" + path + rb")"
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

    # rewriting

    def text(self, data):
        """data with every mention of a store path of the closure replaced."""
        if self.short:
            return data.replace(self.store, self.new)

        def replaced(match):
            digest = match.group(0)[-32:]
            if digest not in self.hashes and digest != self.nothing:
                return match.group(0)
            return self.new + b"/" + digest[: self.kept]

        return self.store_path.sub(replaced, data)

    def content(self, data):
        inner = unpacked(data)
        if inner:
            plain, pack = inner
            rewritten = self.content(plain)
            return data if rewritten == plain else pack(rewritten)
        if data.startswith(ZIP):
            return data
        return self.text(data)

    def renamed(self, component):
        """A path component that is a store folder's name, shortened."""
        if not self.short and component in self.folders:
            return component[: self.kept] + component[32:]
        return component

    def target(self, link):
        if link.startswith("/"):
            return os.fsdecode(self.text(os.fsencode(link)))
        return "/".join(self.renamed(part) for part in link.split("/"))

    def resolves(self, path, prefix):
        """Whether the link at path leads to something inside the package,
        absolute targets under prefix read in the staged folder."""
        for _ in range(40):
            if not os.path.islink(path):
                return os.path.exists(path)
            link = os.readlink(path)
            if link.startswith(prefix + "/"):
                path = self.folder + link[len(prefix) :]
            elif link.startswith("/"):
                return False
            else:
                path = os.path.join(os.path.dirname(path), link)
        return False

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
        links = [p for p in self.entries() if os.path.islink(p)]
        followed = [p for p in links if self.resolves(p, store)]
        alone = []
        for path in self.entries():
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            with open(path, "rb") as file:
                data = file.read()
            count = sum(len(self.alone.findall(x)) for x in layers(data))
            if count:
                alone.append((path, count))
            rewritten = self.content(data)
            if rewritten != data:
                with open(path, "wb") as file:
                    file.write(rewritten)
        for path in links:
            link = os.readlink(path)
            target = self.target(link)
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
                with open(path, "rb") as file:
                    contents = list(layers(file.read()))
            else:
                continue
            for data in contents:
                left = self.store_path.search(data)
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
