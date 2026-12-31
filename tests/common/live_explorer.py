"""Read-only, opt-in loopback preview for testing the built website against a real Explorer."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sys

from common.explorer_client import NETWORK, ROOT, source

sys.path.insert(0, str(ROOT / "explorer"))
from public_config import endpoint  # noqa: E402

BASE = "/preview/"
PREFIX = "#/" + NETWORK["bundle_id"] + "/"
CATALOG = json.loads((ROOT / "explorer/networks/usdb-testnet-v1.json").read_text())
PUBLIC = re.compile(
    r"/api/(?:v2/(?:addresses/|internal-transactions|addresses/0x[a-fA-F0-9]{40}/internal-transactions"
    r"|transactions/0x[a-f0-9]{64}/internal-transactions"
    r"|(?:blocks|transactions|addresses)(?:/(?:0x[a-fA-F0-9]{40,64}|[0-9]{1,20})(?:/transactions)?)?)"
    r"|usdb/v1/(?:overview|trends|passes|blocks/0x[a-f0-9]{64}/economics|passes/[a-f0-9]{64}i[0-9]{1,10}(?:/history)?"
    r"|bitcoin/(?:addresses/[a-zA-Z0-9]{14,90}/(?:passes|balance|history|transactions|utxos|mempool)|status|stats|blocks|(?:blocks|block)/(?:[a-f0-9]{64}|[0-9]{1,10})|transactions/[a-f0-9]{64})))"
)


class Live:
    def __init__(self, origin):
        self.origin = origin.rstrip("/")
        self.url = endpoint(self.origin, origin=True)
        if self.origin != self.url.scheme + "://" + self.url.netloc:
            raise ValueError("Expected a canonical origin")
        self.head()

    def fetch(self, path):
        cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.url.hostname, self.url.port, timeout=13)
        try:
            conn.request("GET", path, headers={"Accept": "application/json"})
            with conn.getresponse() as res:
                if res.headers.get_content_type() != "application/json" or 300 <= res.status < 400:
                    raise ValueError("Expected JSON without redirects")
                body = res.read(source.MAX_BYTES + 1)
                if len(body) > source.MAX_BYTES:
                    raise ValueError("Oversized response")
                return res.status, body
        finally:
            conn.close()

    def read(self, path):
        status, body = self.fetch(path)
        if status != 200:
            raise ValueError(f"Explorer HTTP {status}")
        return source.parse(body)

    def head(self):
        return source.overview(self.read("/api/usdb/v1/overview"), NETWORK)


class Preview(BaseHTTPRequestHandler):
    """No RPC, write path, credentials, directory listing or arbitrary destination."""

    def log_message(self, *_):
        pass

    def reply(self, status, content=b"", mime="text/plain"):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if self.headers.get_all("Host") != [self.server.host] or not self.server.enabled:
            return self.reply(404)
        if self.path in self.server.assets:
            return self.reply(200, *self.server.assets[self.path])
        if (len(self.path) > 1024 or not PUBLIC.fullmatch(self.path.partition("?")[0])
                or not re.fullmatch(r"[a-zA-Z0-9/_.?=&%-]+", self.path)):
            return self.reply(404)
        try:
            code, body = self.server.live.fetch(self.path)
        except (OSError, ValueError, http.client.HTTPException):
            return self.reply(502)
        return self.reply(code, body, "application/json")


def preview(live, port=0):
    web = ROOT / "web/dist"
    assets = {BASE: ((web / "index.html").read_bytes(), "text/html; charset=utf-8")}
    assets[BASE + "NOTICE.txt"] = ((web / "NOTICE.txt").read_bytes(), "text/plain; charset=utf-8")
    types = {".css": "text/css", ".js": "text/javascript", ".png": "image/png", ".svg": "image/svg+xml"}
    for file in (web / "assets").iterdir():
        if file.is_file() and file.suffix in types and not file.is_symlink():
            assets[BASE + "assets/" + file.name] = (file.read_bytes(), types[file.suffix])
    server = ThreadingHTTPServer(("127.0.0.1", port), Preview)
    server.host = f"127.0.0.1:{server.server_port}"
    server.live, server.assets, server.enabled = live, assets, True
    return server


if __name__ == "__main__":
    server = preview(Live(os.environ["EXPLORER_LIVE_ORIGIN"]), int(os.getenv("EXPLORER_PREVIEW_PORT", 0)))
    with server:
        print(f"http://{server.host}{BASE}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
