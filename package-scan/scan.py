#!/usr/bin/env python3
"""Look at the DEB and RPM files published in an owner's releases.

A package fails when it holds a file or folder that anybody but root can
write. The files are judged as they are published: nothing here relies on how
they were built. Needs the standard library and, for zstd, the zstd command.

After that it lists, for information, the owner's projects whose pin of
dev-assets is older than its Linux packaging.

Without --issue-repo nothing is written anywhere but the report. The token is
read from GH_TOKEN or GITHUB_TOKEN and sent to the GitHub API only.

Exit 0: everything read, nothing open. Exit 1: something is open. Exit 2:
something could not be read or done.
"""

import argparse
import io
import json
import lzma
import os
import re
import stat
import struct
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor

FIRST_BYTES = 6_000_000
AT_ONCE = 8
ATTEMPTS = 4
PATHS_SHOWN = 10
# the releases list carries the assets of a release; a long one is asked for
ASSETS_LISTED = 30

ACCOUNT = "github-actions[bot]"
ISSUE_MARK = "<!-- package-scan:issue -->"
REHEARSAL_MARK = "<!-- package-scan:rehearsal -->"
TITLE = "Published packages: something is open or could not be read"
CLEAN_TITLE = "Published packages: nothing open"
REHEARSAL_TITLE = "Rehearsal of the published packages scan (made-up package)"
ISSUE_BYTES = 65_000
SUMMARY_BYTES = 1_000_000

WHOLE, BEGINNING = "the whole list", "only its beginning"

# dpkg applies the mode and owner of a hard link entry to the name it makes,
# and chmod follows a symbolic link
THROUGH_A_LINK = (" (hard link to a symbolic link: installing applies this "
                  "mode to what it points at)")

SHARED = "paolino/dev-assets"
# what makes the Linux packages; a `uses:` of one of these is judged even when
# it names a branch
PACKAGING = ("nix/lib", "linux-release", "linux-install-test",
             ".github/workflows/linux-packages.yml")
USES = re.compile(
    r"""^[ \t]*(?:-[ \t]+)?uses:[ \t]*["']?%s(?:/([^@\s"'#]*))?@([^\s"'#]+)"""
    % SHARED, re.IGNORECASE | re.MULTILINE)
FLAKE_URL = re.compile(
    r'^[^#\n]*\burl[ \t]*=[ \t]*"github:%s(?:/([^"?#]+))?(?:\?([^"#]*))?"'
    % SHARED, re.IGNORECASE | re.MULTILINE)
FILE_BYTES = 5_000_000
PINS_BYTES = 40_000


class Broken(Exception):
    """A package that cannot be read."""


class Cut(Exception):
    """A list of files that stops before its end."""


class Failed(Exception):
    """A request to GitHub that failed."""


# GitHub


class GitHub:
    def __init__(self, api, token, wait):
        self.api = api.rstrip("/")
        self.token = token
        self.wait = wait

    def request(self, method, url, value=None):
        data = None if value is None else json.dumps(value).encode()
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("User-Agent", "package-scan")
        if self.token:
            # not repeated to wherever a redirection points
            request.add_unredirected_header(
                "Authorization", "Bearer " + self.token)
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response), response.headers.get("Link", "")

    def one(self, path):
        """One answer that is not a list to page through."""
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return self.request("GET", self.api + path)[0]
            except Exception as error:
                final = getattr(error, "code", None) in (404, 409)
                if final or attempt == ATTEMPTS:
                    raise Failed("%s: %s" % (path, error)) from error
                time.sleep(self.wait * attempt)

    def pages(self, path):
        """Every item of a list, every page of it."""
        url, items = self.api + path, []
        while url:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    page, links = self.request("GET", url)
                    if not isinstance(page, list):
                        raise ValueError("not a list")
                    break
                except Exception as error:
                    if attempt == ATTEMPTS:
                        raise Failed("%s: %s" % (path, error)) from error
                    time.sleep(self.wait * attempt)
            items += page
            following = re.search(r'<([^>]*)>;\s*rel="next"', links)
            url = following.group(1) if following else None
            if url and not url.startswith(self.api + "/"):
                raise Failed("%s: the next page is not on GitHub" % path)
        return items


def public_repositories(github, owner):
    repos = [repo["name"] for repo in github.pages(
        "/users/%s/repos?type=owner&per_page=100" % urllib.parse.quote(owner))
        if not repo.get("private")]
    if not repos:
        raise Failed("no public repository of %s" % owner)
    return repos


def list_packages(github, owner):
    """The repositories, releases and packages of an owner."""
    repos = public_repositories(github, owner)

    def of_repo(name):
        base = "/repos/%s/%s/releases" % (
            urllib.parse.quote(owner), urllib.parse.quote(name))
        releases, packages = 0, []
        for release in github.pages(base + "?per_page=100"):
            if release.get("draft"):
                continue
            releases += 1
            assets = release["assets"]
            if len(assets) >= ASSETS_LISTED:
                assets = github.pages(
                    "%s/%d/assets?per_page=100" % (base, release["id"]))
            packages += [
                {"repository": "%s/%s" % (owner, name),
                 "release": release["tag_name"],
                 "file": asset["name"],
                 "link": asset["browser_download_url"],
                 "size": asset["size"]}
                for asset in assets
                if asset["name"].lower().endswith((".deb", ".rpm"))]
        return releases, packages

    with ThreadPoolExecutor(AT_ONCE) as pool:
        found = list(pool.map(of_repo, repos))
    packages = [package for _, some in found for package in some]
    if not packages:
        raise Failed("no DEB or RPM file in any release of %s" % owner)
    return len(repos), sum(count for count, _ in found), packages


def download(url, size, wait):
    """The first bytes of a file, all of them that are expected."""
    wanted = min(size, FIRST_BYTES)
    if not url.startswith(("https://", "http://")):
        raise Broken("the link is not a web address")
    for attempt in range(1, ATTEMPTS + 1):
        try:
            request = urllib.request.Request(url, headers={
                "Range": "bytes=0-%d" % (FIRST_BYTES - 1),
                "User-Agent": "package-scan"})
            with urllib.request.urlopen(request, timeout=60) as response:
                if response.status == 206:
                    held = response.headers.get("Content-Range", "")
                    if held != "bytes 0-%d/%d" % (wanted - 1, size):
                        raise Broken("wrong length: the server does not hold "
                                     "the size GitHub gives")
                elif response.headers.get("Content-Length") != str(size):
                    raise Broken("wrong length: the server does not hold the "
                                 "size GitHub gives")
                data = response.read(wanted + 1 if size == wanted else wanted)
            if len(data) != wanted:
                raise Broken("wrong length: %d bytes came, %d expected"
                             % (len(data), wanted))
            return data
        except Exception as error:
            if attempt == ATTEMPTS:
                if isinstance(error, Broken):
                    raise
                raise Broken("download failed: %s" % error) from error
            time.sleep(wait * attempt)


# What a package holds


class Result:
    def __init__(self):
        self.seen = 0
        self.open_count = 0
        self.open = []  # (line, why); at most PATHS_SHOWN of them
        self.whole = False
        self.unread = None

    def entry(self, mode, user_id, user, group, path, why=""):
        self.seen += 1
        if stat.S_ISLNK(mode):
            return
        # a user number or a user name that is not root's
        foreign = user_id != 0 or user not in ("", "root")
        if not (mode & (stat.S_IWGRP | stat.S_IWOTH) or foreign):
            return
        self.open_count += 1
        if len(self.open) < PATHS_SHOWN:
            owner = user or str(user_id)
            if user == "root" and user_id:
                owner = "root(number %d)" % user_id
            self.open.append(("%s %s:%s %s"
                              % (stat.filemode(mode), owner, group, path),
                              why))


def text(raw):
    return raw.decode("utf-8", "backslashreplace")


class Stream:
    """Exact reads from pieces of any size."""

    def __init__(self, pieces):
        self.pieces = pieces
        self.buffer = bytearray()

    def read(self, count):
        while len(self.buffer) < count:
            piece = next(self.pieces, None)
            if piece is None:
                raise Cut()
            self.buffer += piece
        data = bytes(self.buffer[:count])
        del self.buffer[:count]
        return data

    def skip(self, count):
        while count:
            step = min(count, 1 << 20)
            self.read(step)
            count -= step


def number(field):
    if field[0] == 0x80:
        return int.from_bytes(field[1:], "big")
    digits = field.split(b"\0")[0].strip()
    if not re.fullmatch(rb"[0-7]*", digits):
        raise Broken("damaged list of files: not a number")
    return int(digits or b"0", 8)


TAR_KINDS = {
    b"\0": stat.S_IFREG, b"0": stat.S_IFREG,
    # dpkg gives a hard link's mode and owner to the file it names
    b"1": stat.S_IFREG,
    b"2": stat.S_IFLNK, b"3": stat.S_IFCHR, b"4": stat.S_IFBLK,
    b"5": stat.S_IFDIR, b"6": stat.S_IFIFO,
}


def member(name):
    """A name of a tar, however its beginning is written."""
    return re.sub(r"^(\./|/)+", "", name).rstrip("/")


def read_tar(stream, result):
    """Every entry of a tar, as far as its end mark.

    Written out here because a damaged header has to be an error: the tarfile
    module takes one for the end of the archive.
    """
    long_name = long_link = None
    seen = {}  # name: whether it is, through hard links too, a symbolic link
    while True:
        header = stream.read(512)
        if header == bytes(512):
            result.whole = True
            return
        if number(header[148:156]) != sum(header) - sum(header[148:156]) + 256:
            raise Broken("damaged list of files: a header does not add up")
        size = number(header[124:136])
        kind = header[156:157]
        padded = (size + 511) // 512 * 512
        if kind in (b"L", b"K"):  # a long name, or a long link target
            if size > 65536:
                raise Broken("damaged list of files: a name too long")
            value = stream.read(padded)[:size].split(b"\0")[0]
            if kind == b"L":
                long_name = value
            else:
                long_link = value
            continue
        if kind not in TAR_KINDS:
            raise Broken("tar format not known: entry of type %s"
                         % ascii(text(kind)))
        name = long_name
        if name is None:
            name = header[:100].split(b"\0")[0]
            prefix = header[345:500].split(b"\0")[0]
            if header[257:263] == b"ustar\0" and prefix:
                name = prefix + b"/" + name
        linked = long_link
        if linked is None:
            linked = header[157:257].split(b"\0")[0]
        long_name = long_link = None
        through = kind == b"2"
        if kind == b"1":
            through = seen.get(member(text(linked)))
        seen[member(text(name))] = through
        mode = stat.S_IMODE(number(header[100:108])) | TAR_KINDS[kind]
        result.entry(mode, number(header[108:116]),
                     text(header[265:297].split(b"\0")[0]),
                     text(header[297:329].split(b"\0")[0])
                     or str(number(header[116:124])), text(name),
                     THROUGH_A_LINK if kind == b"1" and through else "")
        if through is None:
            raise Broken("damaged list of files: a hard link to a name that "
                         "is not in the list before it")
        if kind in (b"\0", b"0"):  # only a file is followed by its content
            stream.skip(padded)


# Each of these raises Cut when the data runs out before the stream says it
# has ended, and another error when what it holds does not pass its checks.


def gunzip(data):
    unpacker = zlib.decompressobj(31)
    while True:
        piece = unpacker.decompress(data, 1 << 20)
        if piece:
            yield piece
        if unpacker.eof:
            data = unpacker.unused_data
            if not data.strip(b"\0"):
                return
            unpacker = zlib.decompressobj(31)
            continue
        data = unpacker.unconsumed_tail
        if not data and not piece:
            raise Cut()


def unxz(data):
    unpacker = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
    while True:
        piece = unpacker.decompress(data, 1 << 20)
        data = b""
        if piece:
            yield piece
        if unpacker.eof:
            data = unpacker.unused_data
            if not data.strip(b"\0"):
                return
            unpacker = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        elif unpacker.needs_input:
            raise Cut()


def unzstd(data):
    process = subprocess.Popen(
        ["zstd", "-d", "-c"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=dict(os.environ, LC_ALL="C"))

    def feed():
        try:
            process.stdin.write(data)
            process.stdin.close()
        except OSError:
            pass  # zstd stopped reading

    feeder = threading.Thread(target=feed)
    feeder.start()
    try:
        while piece := process.stdout.read(1 << 20):
            yield piece
        errors = process.stderr.read()
        if process.wait():
            if b"premature end" in errors:
                raise Cut()
            raise Broken("damaged compressed data (zstd)")
    finally:
        process.kill()
        process.wait()
        feeder.join()
        process.stdout.close()
        process.stderr.close()


UNPACKERS = {
    "data.tar": lambda data: iter([data]),
    "data.tar.gz": gunzip,
    "data.tar.xz": unxz,
    "data.tar.zst": unzstd,
}


def read_deb(data, size, result):
    """data: the first bytes of a file of the given size."""
    if data[:8] != b"!<arch>\n":
        raise Broken("format not known: not a DEB")
    offset = 8
    while True:
        header = data[offset:offset + 60]
        length = header[48:58].strip()
        if len(header) < 60 or header[58:] != b"`\n" or not length.isdigit():
            raise Broken("no list of files: the DEB has no data.tar here")
        name = text(header[:16]).rstrip().rstrip("/")
        length = int(length)
        if offset == 8 and name != "debian-binary":
            raise Broken("format not known: not a DEB")
        if name.startswith("data.tar"):
            break
        offset += 60 + length + length % 2
    if name not in UNPACKERS:
        raise Broken("format not known: the list is in %s" % ascii(name))
    end = offset + 60 + length
    member = data[offset + 60:end]
    # the only cut that is in order: the fetch stopped inside a data.tar that
    # the published file is long enough to hold
    cut_by_fetch = len(member) < length and end <= size
    pieces = UNPACKERS[name](member)
    try:
        read_tar(Stream(pieces), result)
        if not cut_by_fetch:
            for _ in pieces:  # to the end of the stream, where it is checked
                pass
    except Cut:
        if not cut_by_fetch:
            raise Broken("broken archive: the list of files ends early")
    except (zlib.error, lzma.LZMAError) as error:
        raise Broken("damaged compressed data: %s" % error) from error
    finally:
        if hasattr(pieces, "close"):
            pieces.close()
    if len(member) < length and not cut_by_fetch:
        raise Broken("broken archive: the file ends inside its data")


def read_rpm(data, size, result):
    """The header of an RPM lists every file with its mode and owner."""
    if data[:4] != b"\xed\xab\xee\xdb":
        raise Broken("format not known: not an RPM")

    def short():
        if size > len(data):
            return Broken("its header is longer than what is fetched")
        return Broken("broken archive: the file ends inside its header")

    offset = 96
    for _ in ("signature", "header"):
        offset = (offset + 7) // 8 * 8
        intro = data[offset:offset + 16]
        if len(intro) < 16:
            raise short()
        if intro[:4] != b"\x8e\xad\xe8\x01":
            raise Broken("broken archive: no RPM header")
        count, length = struct.unpack(">II", intro[8:])
        index = offset + 16
        store = index + 16 * count
        offset = store + length
        if offset > len(data):
            raise short()
    tags = {}
    for at in range(index, store, 16):
        tag, kind, start, items = struct.unpack(">IIII", data[at:at + 16])
        tags[tag] = (kind, store + start, items)

    def strings(tag):
        kind, at, items = tags.get(tag, (8, store, 0))
        found = data[at:offset].split(b"\0", items)[:items]
        if kind not in (6, 8, 9) or len(found) != items:
            raise Broken("broken archive: damaged RPM header")
        return [text(value) for value in found]

    def integers(tag, kind_wanted, letter, width):
        kind, at, items = tags.get(tag, (kind_wanted, store, 0))
        if kind != kind_wanted or at + width * items > offset:
            raise Broken("broken archive: damaged RPM header")
        return struct.unpack(">%d%s" % (items, letter),
                             data[at:at + width * items])

    if 1117 in tags:  # base names, each in one of the folders
        folders = strings(1118)
        names = strings(1117)
        where = integers(1116, 4, "I", 4)
        if len(where) != len(names) or any(i >= len(folders) for i in where):
            raise Broken("broken archive: damaged RPM header")
        paths = [folders[i] + name for i, name in zip(where, names)]
    else:  # whole names, the old form
        paths = strings(1027)
    modes = integers(1030, 3, "H", 2)
    users = strings(1039)
    groups = strings(1040)
    if not len(paths) == len(modes) == len(users) == len(groups):
        raise Broken("broken archive: damaged RPM header")
    for path, mode, user, group in zip(paths, modes, users, groups):
        result.entry(mode, 0, user or "(none)", group, path)
    result.whole = True


def read_package(name, size, fetch):
    """What a package holds; fetch() gives its first bytes."""
    result = Result()
    try:
        data = fetch()
        read = read_deb if name.lower().endswith(".deb") else read_rpm
        read(data, size, result)
        if not result.seen:
            raise Broken("no entry in its list of files")
    except Broken as error:
        result.unread = str(error)
    except Exception as error:  # never counted as clean
        result.unread = "could not be read (%s)" % type(error).__name__
    return result


# The report


def plain(value, limit=300):
    """A name from GitHub or from a package, on one line and harmless."""
    value = "".join(
        ascii(c)[1:-1]
        if unicodedata.category(c)[0] == "C"
        or unicodedata.category(c) in ("Zl", "Zp") else c
        for c in value[:limit + 1])
    return value if len(value) <= limit else value[:limit] + "..."


def block(package, result):
    lines = ["repository: " + plain(package["repository"]),
             "release: " + plain(package["release"]),
             "file: " + plain(package["file"]),
             "link: " + plain(package["link"], 1000),
             "seen: %d entries, %s"
             % (result.seen, WHOLE if result.whole else BEGINNING),
             "open: %d" % result.open_count]
    lines += ["  " + plain(line) + why for line, why in result.open]
    if result.unread:
        lines.append("unread: " + plain(result.unread))
    return fenced("\n".join(lines))


def fenced(body):
    """A code block that nothing inside it can end."""
    longest = max(map(len, re.findall("`+", body)), default=0)
    fence = "`" * max(3, longest + 1)
    return "%s\n%s\n%s\n" % (fence, body, fence)


def report(head, results, limit):
    """The report in at most `limit` bytes of Markdown."""
    opened = [(p, r) for p, r in results if r.open_count]
    unread = [(p, r) for p, r in results if r.unread and not r.open_count]
    clean = [(p, r) for p, r in results if not r.unread and not r.open_count]
    partial = sum(1 for _, r in results if not r.whole and not r.unread)
    out = head + (
        "Packages whose list was seen whole: %d; only their beginning: %d\n"
        "Open packages: %d\nUnread packages: %d\n" % (
            sum(1 for _, r in results if r.whole and not r.unread), partial,
            len(opened), sum(1 for _, r in results if r.unread)))
    used = len(out.encode()) + 300  # room for headings and the last line
    cut, heading = [], None
    for title, package, result in (
            [("Open", p, r) for p, r in opened]
            + [("Unread", p, r) for p, r in unread]
            + [("Nothing open", p, r) for p, r in clean]):
        piece = "\n" + block(package, result)
        if title != heading:
            piece = "\n## %s\n%s" % (title, piece)
        if cut or used + len(piece.encode()) > limit:
            cut.append(result)
            continue
        heading = title
        used += len(piece.encode())
        out += piece
    if cut:
        out += ("\n%d more packages are not shown here (%d open, %d unread); "
                "the report was cut to fit.\n" % (
                    len(cut), sum(1 for r in cut if r.open_count),
                    sum(1 for r in cut if r.unread)))
    return out


# Pins of the shared repository


def raw_file(base, repo, path, wait):
    """A file of the default branch, not counted against the API's limit and
    asked for without the token."""
    url = "%s/%s/HEAD/%s" % (
        base.rstrip("/"), urllib.parse.quote(repo), urllib.parse.quote(path))
    for attempt in range(1, ATTEMPTS + 1):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "package-scan"})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read(FILE_BYTES + 1)
            break
        except Exception as error:
            if attempt == ATTEMPTS:
                raise Failed("%s: %s" % (path, error)) from error
            time.sleep(wait * attempt)
    if len(data) > FILE_BYTES:
        raise Failed("%s is too large" % path)
    return data.decode("utf-8", "replace")


def is_shared(locked):
    if locked.get("type") == "github":
        name = "%s/%s" % (locked.get("owner"), locked.get("repo"))
        return name.lower() == SHARED
    return bool(re.search(r"github\.com[/:]%s(\.git)?/?$" % SHARED,
                          locked.get("url", ""), re.IGNORECASE))


def locked_inputs(content):
    """(input, commit) for each input of the flake itself that is SHARED."""
    lock = json.loads(content)
    nodes, root = lock["nodes"], lock["root"]

    def node_of(value):
        # an input names its node, or follows a path of inputs from the root
        if isinstance(value, str):
            return value
        node = root
        for step in value:
            node = node_of(nodes[node]["inputs"][step])
        return node

    found = []
    for name, value in nodes[root].get("inputs", {}).items():
        locked = nodes[node_of(value)].get("locked", {})
        # with `dir`, another flake of the same repository, not this one
        if is_shared(locked) and not locked.get("dir"):
            found.append((name, locked["rev"]))
    return found


def file_paths(github, repo):
    """The files of a project's default branch that a pin can be in."""
    base = "/repos/%s/git/trees/" % urllib.parse.quote(repo)
    tree = github.one(base + "HEAD?recursive=1")
    if not tree["truncated"]:
        return [e["path"] for e in tree["tree"] if e["type"] == "blob"]
    # too long to be listed whole: the root, then down to the workflows
    paths, sha, above = [], "HEAD", ""
    for folder in (".github", "workflows", None):
        tree = github.one(base + sha)
        if tree["truncated"]:
            raise Failed("its list of files is cut short")
        paths += [above + e["path"] for e in tree["tree"] if e["type"] == "blob"]
        below = [e["sha"] for e in tree["tree"]
                 if e["type"] == "tree" and e["path"] == folder]
        if not below:
            break
        sha, above = below[0], above + folder + "/"
    return paths


def project_pins(github, raw_base, repo, wait):
    """(where, ref, whether it is the packaging) for each pin of a project."""
    try:
        files = file_paths(github, repo)
    except Failed as failed:
        if getattr(failed.__cause__, "code", None) == 409:
            return []  # an empty repository
        raise

    def read(path):
        return raw_file(raw_base, repo, path, wait)

    pins = []
    if "flake.lock" in files:
        pins = [("flake.lock input " + name, rev, True)
                for name, rev in locked_inputs(read("flake.lock"))]
    if not pins and "flake.nix" in files:
        for ref, query in FLAKE_URL.findall(read("flake.nix")):
            asked = urllib.parse.parse_qs(query)
            if "dir" not in asked:
                ref = ref or (asked.get("rev") or asked.get("ref") or [None])[0]
                pins.append(("flake.nix input", ref, True))
    for path in files:
        if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
            pins += [("%s uses %s" % (path, part or "the root"), ref,
                      part in PACKAGING)
                     for part, ref in USES.findall(read(path))]
    return pins


def outdated_pins(github, owner, raw_base, wait):
    """The newest change of the packaging and a line for each pin without it."""
    newest = {}
    for path in PACKAGING:
        commit = github.one("/repos/%s/commits?path=%s&per_page=1"
                            % (SHARED, urllib.parse.quote(path)))[0]
        newest[commit["sha"]] = commit["commit"]["committer"]["date"]
    tags = {tag["name"]: tag["commit"]["sha"] for tag in
            github.pages("/repos/%s/tags?per_page=100" % SHARED)}
    judged = {}

    def lacking(commit):
        """None when the commit holds every newest change."""
        if commit not in judged:
            judged[commit] = None
            for change in newest:
                try:
                    status = github.one("/repos/%s/compare/%s...%s?per_page=1"
                                        % (SHARED, change, commit))["status"]
                except Failed as failed:
                    if getattr(failed.__cause__, "code", None) != 404:
                        del judged[commit]
                        raise
                    judged[commit] = (", a commit that %s does not have"
                                      % SHARED)
                    break
                if status not in ("ahead", "identical"):
                    judged[commit] = ""
                    break
        return judged[commit]

    def read(name):
        repo = "%s/%s" % (owner, name)
        try:
            return repo, project_pins(github, raw_base, repo, wait), None
        except Failed as failed:
            return repo, [], str(failed)
        except Exception as error:
            return repo, [], type(error).__name__

    with ThreadPoolExecutor(AT_ONCE) as pool:
        projects = list(pool.map(read, public_repositories(github, owner)))
    lines = []
    for repo, pins, unread in projects:
        if unread:
            lines.append("%s: could not be read: %s" % (repo, unread))
        for where, ref, packaging in pins:
            if ref and re.fullmatch(r"[0-9a-fA-F]{40}", ref):
                commit, shown = ref, ref[:7]
            elif ref in tags:
                commit = tags[ref]
                shown = "%s (%s)" % (ref, commit[:7])
            else:
                if packaging:
                    lines.append("%s: %s at %s, a moving name"
                                 % (repo, where, ref or "the default branch"))
                continue
            why = lacking(commit)
            if why is not None:
                lines.append("%s: %s at %s%s" % (repo, where, shown, why))
    sha, date = max(newest.items(), key=lambda item: item[1])
    return "%s (%s)" % (sha[:7], date[:10]), list(dict.fromkeys(lines))


def pins_section(github, owner, raw_base, wait):
    """The list as Markdown. It informs and never changes the result."""
    title = "\n## Pins of %s older than its Linux packaging\n\n" % SHARED
    try:
        newest, lines = outdated_pins(github, owner, raw_base, wait)
    except Exception as error:
        return title + "The list could not be made:\n\n%s" % fenced(
            plain(str(error)))
    title += ("Newest change of the packaging: %s. For information only: "
              "nothing here makes the run red.\n\n" % newest)
    if not lines:
        return title + "None.\n"
    shown, used = [], 0
    for line in map(plain, lines):
        used += len(line.encode()) + 1
        if used > PINS_BYTES:
            break
        shown.append(line)
    rest = len(lines) - len(shown)
    return title + fenced("\n".join(shown)) + (
        "\n%d more lines are not shown.\n" % rest if rest else "")


# The issue


def keep_issue(github, repo, rehearse, found, body):
    """Keep the one issue of this scan up to date."""
    try:
        issues = github.pages("/repos/%s/issues?state=all&per_page=100" % repo)
    except Failed as error:
        raise Failed("the issue could not be read: %s" % error) from error
    mine = [issue for issue in issues
            if "pull_request" not in issue
            and issue["user"]["login"] == ACCOUNT
            and (issue.get("body") or "").startswith(ISSUE_MARK)]
    kept = min(mine, key=lambda issue: issue["number"], default=None)

    def write(method, path, value):
        try:
            answer, _ = github.request(
                method, "%s/repos/%s/issues%s" % (github.api, repo, path),
                value)
            if "state" in value and answer["state"] != value["state"]:
                raise ValueError("the state did not change")
        except Exception as error:
            raise Failed("the issue could not be written: %s" % error
                         ) from error
        return answer

    def save(title, state):
        value = {"title": title, "body": body}
        if kept is None:
            return write("POST", "", value)
        return write("PATCH", "/%d" % kept["number"],
                     dict(value, state=state))

    if rehearse:
        lines = (kept or {}).get("body", "").split("\n") + [""]
        if (kept and kept["state"] == "open"
                and lines[1].strip() != REHEARSAL_MARK):
            raise Failed("issue #%d is open for real findings: the rehearsal "
                         "stops and leaves it as it is" % kept["number"])
        issue = save(REHEARSAL_TITLE, "open")
        write("PATCH", "/%d" % issue["number"], {"state": "closed"})
        print("rehearsal: issue #%d written and closed" % issue["number"])
    elif found:
        print("issue #%d is open" % save(TITLE, "open")["number"])
    elif kept and kept["state"] == "open":
        save(CLEAN_TITLE, "closed")
        print("issue #%d closed" % kept["number"])


# The run


def made_up_package():
    """A DEB with one file that anybody can write, for the rehearsal."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as tar:
        info = tarfile.TarInfo("./made-up-open-file")
        info.mode, info.uname, info.gname = 0o666, "root", "root"
        tar.addfile(info)
    data = b"!<arch>\n"
    for name, member in (("debian-binary", b"2.0\n"),
                         ("data.tar", out.getvalue())):
        data += b"%-16s%-32s%-10d`\n" % (name.encode(), b"0", len(member))
        data += member
    package = {"repository": "made-up/package", "release": "rehearsal",
               "file": "made-up.deb", "link": "none", "size": len(data)}
    return package, data


def scan(args, github):
    """Read every package; the head of the report and what was found."""
    head = "# Published packages\n\n"
    if args.rehearse:
        package, data = made_up_package()
        head += ("This is a rehearsal: the package below is made up and "
                 "nothing published was read.\n\n")
        return head, [(package, read_package(
            package["file"], package["size"], lambda: data))]
    repos, releases, packages = list_packages(github, args.owner)
    head += ("Read from %s: %d repositories, %d releases, %d packages.\n"
             % (plain(args.owner), repos, releases, len(packages)))

    def read(package):
        return package, read_package(
            package["file"], package["size"], lambda: download(
                package["link"], package["size"], args.retry_wait))

    with ThreadPoolExecutor(AT_ONCE) as pool:
        return head, list(pool.map(read, packages))


def main():
    parser = argparse.ArgumentParser(
        description="Find published DEB and RPM files that somebody else "
        "than root could write once installed.")
    parser.add_argument("--owner", default="lambdasistemi",
                        help="whose public repositories to read "
                        "(default: %(default)s)")
    parser.add_argument("--issue-repo", metavar="OWNER/NAME",
                        help="keep one issue there; without it nothing is "
                        "written to GitHub")
    parser.add_argument("--rehearse", action="store_true",
                        help="use a made-up open package instead of the "
                        "published ones, and close the issue at once")
    parser.add_argument("--summary", metavar="FILE",
                        help="append the report to this file instead of "
                        "printing it")
    parser.add_argument("--retry-wait", type=float, default=2.0,
                        metavar="SECONDS",
                        help="pause before a second attempt, longer each time "
                        "(default: %(default)s)")
    args = parser.parse_args()
    github = GitHub(
        os.environ.get("GITHUB_API_URL") or "https://api.github.com",
        os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"),
        args.retry_wait)

    def publish(value):
        if args.summary:
            with open(args.summary, "a", encoding="utf-8") as summary:
                summary.write(value)
        else:
            sys.stdout.write(value)

    try:
        head, results = scan(args, github)
    except Failed as error:
        publish("# Published packages\n\nThe scan did not complete and the "
                "issue was not touched.\n\n```\n%s\n```\n"
                % plain(str(error)).replace("```", "'''"))
        print("the scan did not complete: " + plain(str(error)),
              file=sys.stderr)
        return 2
    opened = sum(1 for _, r in results if r.open_count)
    unread = sum(1 for _, r in results if r.unread)
    publish(report(head, results, SUMMARY_BYTES))
    print("%d packages: %d open, %d unread" % (len(results), opened, unread))
    code = 1 if opened else 2 if unread else 0
    if args.rehearse:
        code = 0
    if args.issue_repo:
        mark = ISSUE_MARK + "\n"
        if args.rehearse:
            mark += REHEARSAL_MARK + "\n"
        body = mark + report(head, results,
                             ISSUE_BYTES - len(mark.encode()))
        try:
            keep_issue(github, args.issue_repo, args.rehearse,
                       bool(opened or unread), body)
        except Failed as error:
            print(plain(str(error)), file=sys.stderr)
            publish("\n%s\n" % ("The issue could not be kept up to date; see "
                                "the log of the run."))
            code = 1 if opened and not args.rehearse else 2
    # last, so that reading the projects cannot use up what the issue needs
    if not args.rehearse:
        publish(pins_section(
            github, args.owner,
            os.environ.get("GITHUB_RAW_URL")
            or "https://raw.githubusercontent.com", args.retry_wait))
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # an exit of 1 would say "something is open"
        print("the scan failed: %s: %s" % (type(error).__name__, error),
              file=sys.stderr)
        sys.exit(2)
