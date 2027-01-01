"""Loopback-only snapshot reader and separately launched connection wizard."""
from __future__ import annotations

import functools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import time

from server_snapshot import read_snapshot, report, write_snapshot

ASSETS = Path(__file__).resolve().parent / "console"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/console.css": ("console.css", "text/css"),
          "/help.js": ("help.js", "text/javascript"),
          "/console.js": ("console.js", "text/javascript"), "/mark.svg": ("mark.svg", "image/svg+xml"),
          "/connect.js": ("connect.js", "text/javascript"), "/rack.svg": ("rack.svg", "image/svg+xml")}
API = "/api/server/v1/snapshot"
CONNECT = "/api/server/v1/connect"


def add_parser(actions):
    server = actions.add_parser("server", help="Private Explorer Server console, discovery and deployment maintenance")
    commands = server.add_subparsers(dest="server_command", required=True)
    from server_connect import add_parser as add_connect
    add_connect(commands)
    from server_lifecycle import add_parser as add_lifecycle
    add_lifecycle(commands)
    import server_pair
    server_pair.add_parser(commands)
    for name, description in (("collect", "Collect a sanitized snapshot from a prepared deployment"),
                              ("serve", "View private snapshots using a temporary terminal password"),
                              ("demo", "Explore isolated synthetic samples without a deployment")):
        command = commands.add_parser(name, help=description)
        if name != "demo":
            command.add_argument("--snapshot", type=Path, default=Path.home() / ".local/state/usdb-explorer/server.json")
        if name == "collect":
            command.add_argument("--state-dir", type=Path, default=Path.home() / ".config/usdb-public/default")
            command.add_argument("--interval", type=int, default=0, help="Seconds between collections (minimum 30, 0 for once)")
        else:
            command.add_argument("--port", type=int, default=28042, help="Listen only on 127.0.0.1 (default 28042)")


class Handler(BaseHTTPRequestHandler):
    server_version = "ExplorerServer"
    sys_version = ""
    timeout = 10

    def __init__(self, *args, snapshot, token, wizard):
        self.wizard = wizard
        self.snapshot = snapshot
        self.token = token
        super().__init__(*args)

    def log_message(self, *args):
        # Never log user-supplied URLs or headers.
        pass

    def reply(self, code, data, mime="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.reply(405 if code == 501 else code, {"error": "request_rejected"})

    def allowed(self, *, write=False):
        host = "127.0.0.1:" + str(self.server.server_port)
        origins = self.headers.get_all("Origin")
        if (self.headers.get_all("Host") != [host] or origins not in (None, ["http://" + host])
                or (write and origins is None) or self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin")):
            self.reply(403, {"error": "origin_denied"})
            return False
        return True

    def authorized(self):
        credentials = self.headers.get_all("Authorization") or []
        if (not self.token or len(credentials) != 1 or not credentials[0].isascii()
                or not secrets.compare_digest(credentials[0], "Bearer " + self.token)):
            self.reply(401, {"error": "unauthorized"})
            return False
        return True

    def do_POST(self):
        if not self.wizard:
            return self.reply(405, {"error": "request_rejected"})
        if not self.allowed(write=True) or not self.authorized():
            return
        if self.path not in (CONNECT + "/probe", CONNECT + "/save"):
            return self.reply(404, {"error": "unknown_path"})
        from node_discovery import ERRORS, Rejected
        try:
            lengths = self.headers.get_all("Content-Length") or []
            if (self.headers.get_all("Content-Type") != ["application/json"] or self.headers.get("Transfer-Encoding")
                    or len(lengths) != 1 or not 0 < int(lengths[0]) <= 8192):
                return self.reply(400, {"error": "INVALID_FIELDS"})
            data = json.loads(self.rfile.read(int(lengths[0])))
            result = self.wizard.process(self.path.rsplit("/", 1)[1], data)
        except Rejected as error:
            return self.reply(409, {"error": str(error)})
        except ERRORS:
            return self.reply(400, {"error": "INVALID_FIELDS"})
        return self.reply(200, result)

    def do_GET(self):
        if not self.allowed():
            return
        demo = self.token is None
        if self.path in STATIC:
            filename, mime = STATIC[self.path]
            data = (ASSETS / filename).read_bytes()
            if self.path == "/":
                mode = b"connect" if self.wizard else b"demo" if demo else b"live"
                data = data.replace(b"__MODE__", mode)
            return self.reply(200, data, mime)

        if demo:
            from server_demo import SCENARIOS, sample
            if self.path == API:
                scenario = "healthy"
            elif self.path in {API + "/" + name for name in SCENARIOS}:
                scenario = self.path.split("/")[-1]
            else:
                return self.reply(404, {"error": "unknown_path"})
            return self.reply(200, report(sample(scenario), "demo"))

        if self.path != (CONNECT if self.wizard else API):
            return self.reply(404, {"error": "unknown_path"})
        if not self.authorized():
            return
        if self.wizard:
            return self.reply(200, self.wizard.options())
        try:
            result = report(read_snapshot(self.snapshot), "live")
        except (OSError, ValueError, TypeError, RecursionError):
            return self.reply(503, {"error": "snapshot_unavailable"})
        return self.reply(200, result)


def listener(port, *, snapshot=None, token=None, wizard=None):
    if (snapshot is not None and wizard is not None) or ((snapshot is None and wizard is None) != (token is None)) or token == "":
        raise ValueError("A live console requires a snapshot and token")
    handler = functools.partial(Handler, snapshot=snapshot, token=token, wizard=wizard)
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def execute(args, version):
    if args.server_command == "pair":
        import server_pair
        return server_pair.execute(args, version)
    if getattr(args, "maintenance", False):
        from server_lifecycle import execute as maintain
        return maintain(args, version)
    try:
        if args.server_command == "discover":
            from server_connect import run_discovery
            return run_discovery(args.config)
        if args.server_command == "collect":
            from server_collector import collect, snapshot_writer
            from usdb_public import safe_directory
            if args.interval != 0 and not 30 <= args.interval <= 86400:
                raise ValueError("Use --interval 0 or 30 to 86400 seconds")
            root = safe_directory(args.state_dir)
            path = args.snapshot.expanduser()
            if path.resolve().is_relative_to(root):
                raise ValueError("Store the server snapshot outside the deployment directory")
            with snapshot_writer(path):
                while True:
                    doc = collect(root, version)
                    write_snapshot(path, doc)
                    print("Server snapshot updated:", report(doc, "live")["health"], flush=True)
                    if not args.interval:
                        return 0
                    time.sleep(args.interval)
        if not 1 <= args.port <= 65535:
            raise ValueError("Invalid server port")
        demo = args.server_command == "demo"
        if not demo and not sys.stderr.isatty():
            raise ValueError("Use an interactive terminal for the private console password")
        token = None if demo else secrets.token_urlsafe(32)
        wizard = None
        if args.server_command == "connect":
            from server_connect import Wizard
            wizard = Wizard(args)
            print("Private draft destination (must be new):", wizard.path, file=sys.stderr)
        snapshot = args.snapshot.expanduser() if args.server_command == "serve" else None
        with listener(args.port, snapshot=snapshot, token=token, wizard=wizard) as server:
            print(f"Explorer Server {'demo' if demo else 'connection wizard' if wizard else 'console'}: http://127.0.0.1:{args.port}/", file=sys.stderr)
            if not demo:
                print("Private password until this process stops:", token, file=sys.stderr)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
