"""A small local GitHub: repositories, releases, assets, files and issues.

Every list is served in short pages with a Link header, whatever the client
asks for. Every request is recorded, so a test can tell what was written.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

BOT = "github-actions[bot]"
BODY_LIMIT = 65536
SHARED = "paolino/dev-assets"
PACKAGING = ("nix/lib", "linux-release", "linux-install-test",
             ".github/workflows/linux-packages.yml")


class Asset:
    def __init__(self, name, data, size=None, status=200, short=0,
                 kind="application/octet-stream", ranges=True):
        self.name = name
        self.data = data
        self.size = len(data) if size is None else size
        self.status = status
        self.short = short  # bytes promised and not sent
        self.kind = kind
        self.ranges = ranges


class World:
    owner = "acme"
    issue_repo = "acme/tools"

    def __init__(self, repos):
        # {name: [(tag, [Asset, ...]), ...]}
        self.repos = repos
        self.issues = []
        self.page = 1
        self.inline_assets = 30
        self.failures = []  # [path regex, status, times left, method]
        self.log = []  # (method, path, had Authorization)
        self.ranges = []  # the Range of every download
        self.files = {}  # {name: {path: bytes}} of the default branch
        self.cut_trees = set()  # repositories whose whole file list is cut
        self.cut_folders = set()  # and whose lists of one folder are too
        # the history of the shared repository, oldest first, the newest
        # change of each part of its packaging and its tags
        self.history = ["1" * 40]
        self.newest = {path: "1" * 40 for path in PACKAGING}
        self.tags = []  # (name, sha)
        self.lock = threading.Lock()

    def add_issue(self, body, user=BOT, state="open", title="kept",
                  pull_request=False):
        issue = {
            "number": len(self.issues) + 1,
            "title": title,
            "body": body,
            "state": state,
            "user": {"login": user},
        }
        if pull_request:
            issue["pull_request"] = {}
        self.issues.append(issue)
        return issue

    def fail(self, pattern, status=500, times=10**6, method="GET"):
        self.failures.append([pattern, status, times, method])

    def writes(self):
        return [(m, p) for m, p, _ in self.log if m != "GET"]

    def forbidden_writes(self):
        allowed = re.compile(
            r"^(POST /repos/%s/issues|PATCH /repos/%s/issues/\d+)$"
            % (self.issue_repo, self.issue_repo))
        return [(m, p) for m, p in self.writes()
                if not allowed.match("%s %s" % (m, p))]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    @property
    def world(self):
        return self.server.world

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.server.server_address[1]

    def reply(self, status, value, headers=()):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, text in headers:
            self.send_header(name, text)
        self.end_headers()
        self.wfile.write(data)

    def paged(self, items):
        split = urlsplit(self.path)
        query = parse_qs(split.query)
        page = int(query.get("page", ["1"])[0])
        size = self.world.page
        headers = []
        if page * size < len(items):
            query["page"] = [str(page + 1)]
            text = "&".join("%s=%s" % (k, v[0]) for k, v in query.items())
            headers.append(("Link", '<%s%s?%s>; rel="next"'
                            % (self.base, split.path, text)))
        self.reply(200, items[(page - 1) * size:page * size], headers)

    def handle_one(self):
        path = urlsplit(self.path).path
        with self.world.lock:
            self.world.log.append(
                (self.command, path, "Authorization" in self.headers))
            for failure in self.world.failures:
                pattern, status, times, method = failure
                if (method == self.command and times > 0
                        and re.search(pattern, self.path)):
                    failure[2] -= 1
                    self.reply(status, {"message": "no"})
                    return
        body = None
        if "Content-Length" in self.headers:
            body = self.rfile.read(int(self.headers["Content-Length"]))
        self.route(path, body)

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = handle_one

    def release_json(self, repo, index):
        tag, assets = self.world.repos[repo][index]
        listed = [self.asset_json(repo, index, n) for n in range(len(assets))]
        return {
            "id": index + 1,
            "tag_name": tag,
            "draft": False,
            "prerelease": index % 2 == 1,
            "assets": listed[:self.world.inline_assets],
        }

    def asset_json(self, repo, index, number):
        asset = self.world.repos[repo][index][1][number]
        return {
            "name": asset.name,
            "size": asset.size,
            "browser_download_url": "%s/dl/%s/%d/%d"
            % (self.base, repo, index, number),
        }

    def route(self, path, body):
        world = self.world
        parts = path.strip("/").split("/")
        if self.command == "GET" and parts[0] == "dl":
            world.ranges.append(self.headers.get("Range"))
            self.download(world.repos[parts[1]][int(parts[2])][1][int(parts[3])])
        elif self.command == "GET" and path == "/users/%s/repos" % world.owner:
            self.paged([{"name": name, "private": False,
                         "fork": n % 2 == 1, "archived": n % 3 == 1}
                        for n, name in enumerate(world.repos)])
        elif self.command == "GET" and parts[0] == "raw":
            self.raw(parts[2], unquote("/".join(parts[4:])))
        elif self.command == "GET" \
                and path.startswith("/repos/%s/" % SHARED):
            self.shared(parts[3:])
        elif self.command == "GET" and parts[0] == "repos" \
                and parts[1] == world.owner and parts[3:5] == ["git", "trees"]:
            self.tree(parts[2], parts[5])
        elif path.startswith("/repos/%s/issues" % world.issue_repo):
            self.issue(parts, body)
        elif self.command == "GET" and parts[0] == "repos" \
                and parts[1] == world.owner and parts[3] == "releases":
            repo = parts[2]
            if len(parts) == 4:
                self.paged([self.release_json(repo, n)
                            for n in range(len(world.repos[repo]))])
            else:
                index = int(parts[4]) - 1
                self.paged([self.asset_json(repo, index, n) for n in
                            range(len(world.repos[repo][index][1]))])
        else:
            self.reply(404, {"message": "Not Found"})

    def tree(self, repo, sha):
        """The whole list of files, or one folder; a folder's sha is its path
        with ":" for "/"."""
        world = self.world
        found = world.files.get(repo, {})
        if "recursive" in parse_qs(urlsplit(self.path).query):
            cut = repo in world.cut_trees
            entries = [{"path": p, "type": "blob"} for p in found]
            if cut:
                entries = entries[:0]
        else:
            cut = repo in world.cut_folders
            folder = "" if sha == "HEAD" else sha.replace(":", "/") + "/"
            entries = {}
            for path in found:
                if path.startswith(folder):
                    name, slash, _ = path[len(folder):].partition("/")
                    entries[name] = {
                        "path": name, "type": "tree" if slash else "blob",
                        "sha": (folder + name).replace("/", ":")}
            entries = list(entries.values())
        self.reply(200, {"tree": entries, "truncated": cut})

    def raw(self, repo, path):
        data = self.world.files.get(repo, {}).get(path)
        if data is None:
            self.reply(404, {"message": "Not Found"})
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def shared(self, parts):
        world = self.world
        query = parse_qs(urlsplit(self.path).query)
        if parts == ["commits"]:
            sha = world.newest[query["path"][0]]
            date = "2026-01-%02dT00:00:00Z" % (world.history.index(sha) + 1)
            # one of many: a client that follows the pages asks for too much
            self.reply(200, [{"sha": sha,
                              "commit": {"committer": {"date": date}}}],
                       [("Link", '<%s/no-more>; rel="next"' % self.base)])
        elif parts == ["tags"]:
            self.paged([{"name": name, "commit": {"sha": sha}}
                        for name, sha in world.tags])
        elif len(parts) == 2 and parts[0] == "compare":
            base, head = parts[1].split("...")
            if base not in world.history or head not in world.history:
                self.reply(404, {"message": "Not Found"})
                return
            apart = world.history.index(head) - world.history.index(base)
            self.reply(200, {"status": "ahead" if apart > 0 else
                             "behind" if apart < 0 else "identical"})
        else:
            self.reply(404, {"message": "Not Found"})

    def issue(self, parts, body):
        world = self.world
        if self.command == "GET" and len(parts) == 4:
            state = parse_qs(urlsplit(self.path).query).get("state", ["open"])[0]
            self.paged([i for i in world.issues
                        if state == "all" or i["state"] == state])
            return
        value = json.loads(body) if body else {}
        if len(value.get("body", "")) > BODY_LIMIT:
            self.reply(422, {"message": "body is too long"})
        elif self.command == "POST" and len(parts) == 4:
            issue = world.add_issue(value["body"], title=value["title"])
            self.reply(201, issue)
        elif self.command == "PATCH" and len(parts) == 5:
            issue = world.issues[int(parts[4]) - 1]
            for key in ("title", "body", "state"):
                if key in value:
                    issue[key] = value[key]
            self.reply(200, issue)
        else:
            self.reply(404, {"message": "Not Found"})

    def download(self, asset):
        if asset.status != 200:
            self.reply(asset.status, {"message": "no"})
            return
        data, status, headers = asset.data, 200, []
        wanted = re.match(r"bytes=0-(\d+)$", self.headers.get("Range", ""))
        if wanted and asset.ranges and data:
            data = data[:int(wanted.group(1)) + 1]
            status = 206
            headers.append(("Content-Range", "bytes 0-%d/%d"
                            % (len(data) - 1, len(asset.data))))
        self.send_response(status)
        self.send_header("Content-Type", asset.kind)
        self.send_header("Content-Length", str(len(data)))
        for name, text in headers:
            self.send_header(name, text)
        self.end_headers()
        self.wfile.write(data[:len(data) - asset.short])
        self.close_connection = True


def serve(world):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.world = world
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
