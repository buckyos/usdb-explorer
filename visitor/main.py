"""Public, read-only Explorer website for one BuckyOS guest route."""
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode

from owner_session import Fault, WorkerServer, parse, require, runtime
from source import PREFIX, Source, request_path

ROOT = Path(__file__).resolve().parent
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
        ".png": "image/png", ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8"}
USDB = "/api/usdb/v1/"
CHAIN = "/api/v2/"

# Only these public operations can reach the Worker projection layer. In particular,
# new capabilities added to the private Worker do not expand the guest namespace.
FIXED = {
    USDB + "overview": "overview", USDB + "trends": "trends", USDB + "passes": "passes",
    CHAIN + "addresses/": "accounts", CHAIN + "internal-transactions": "internal-transactions",
}
LISTS = {CHAIN + "blocks": ("blocks", "type=block"),
         CHAIN + "transactions": ("transactions", "filter=validated")}
DETAILS = [
    (CHAIN + "blocks/", {"": "block", "/transactions": "block-transactions"}, "ref"),
    (CHAIN + "transactions/", {"": "transaction", "/internal-transactions": "transaction-internal-transactions"}, "hash"),
    (CHAIN + "addresses/", {"": "address", "/transactions": "address-transactions",
                            "/internal-transactions": "address-internal-transactions"}, "address"),
    (USDB + "blocks/", {"/economics": "economics"}, "ref"),
    (USDB + "passes/", {"": "pass", "/history": "history"}, "id"),
    (USDB + "bitcoin/blocks/", {"": "bitcoin"}, "ref"),
    (USDB + "bitcoin/addresses/", {"/passes": "btc-owner", "/balance": "btc-balance",
                                  "/history": "btc-history"}, "address"),
]


def operation(path):
    """Require a canonical round trip before opening any outbound connection."""
    route, sep, query = path.partition("?")
    require(not sep or query, "INVALID_QUERY", 400)
    op = FIXED.get(route)
    if route in LISTS:
        op, selector = LISTS[route]
        require(query == selector or query.startswith(selector + "&"), "INVALID_QUERY", 400)
        query = query[len(selector) + 1:]
    if op is None:
        for prefix, suffixes, parameter in DETAILS:
            if route.startswith(prefix):
                value, slash, tail = route[len(prefix):].partition("/")
                op = suffixes.get(slash + tail)
                require(op and re.fullmatch("[A-Za-z0-9]+", value), "NOT_FOUND", 404)
                query = urlencode({parameter: value}) + ("&" + query if query else "")
                break
    require(op, "NOT_FOUND", 404)
    target = PREFIX + op + ("?" + query if query else "")
    require(request_path(target)[2] == path, "INVALID_QUERY", 400)
    return target


def encode(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode()


class Visitor(BaseHTTPRequestHandler):
    timeout = 12
    server_version = "Explorer"
    sys_version = ""

    def log_message(self, *_):
        # Never log request targets, visitor addresses, credentials or arbitrary headers.
        pass

    def read(self):
        site = self.server
        require(len(self.path) <= 5100 and self.requestline.split()[1] == self.path
                and not self.headers.get_all("Transfer-Encoding")
                and self.headers.get_all("Content-Length") in (None, ["0"]), "INVALID_REQUEST", 400)
        # The Zone gateway sets the scheme from its receiving port. Require a
        # single value and never construct a redirect from client input.
        require(self.headers.get_all("Host") in ([site.host], [site.host + ":443"]), "HOST_DENIED", 403)
        require(self.headers.get_all("X-Forwarded-Proto") == ["https"], "HTTPS_REQUIRED", 403)
        if self.path in site.assets:
            return site.assets[self.path]
        target = operation(self.path)
        require(site.allow(), "RATE_LIMITED", 429)
        data = site.client.read(target)
        if target == PREFIX + "overview":
            # Advertise only the capabilities reachable on this guest host.
            data.pop("bitcoin_version", None)
            data.pop("bitcoin_stats_version", None)
            caps = data.get("bitcoin_address_capabilities")
            if caps:
                data["bitcoin_address_capabilities"] = {
                    key: caps[key] for key in ("version", "miner_passes", "balance", "balance_history")}
        return "application/json", encode(data)

    def do_GET(self):
        self.close_connection = True
        try:
            mime, body = self.read()
            status = 200
        except (Fault, ValueError, KeyError, TypeError, RecursionError) as error:
            fault = error if isinstance(error, Fault) else Fault()
            mime, body, status = "application/json", encode({"error": {"code": fault.code}}), fault.status
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", self.server.csp)
        self.send_header("Connection", "close")
        if status == 429:
            self.send_header("Retry-After", "1")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, *args):
        # The standard handler otherwise echoes the rejected method into an HTML page.
        self.close_connection = True
        self.send_response(405 if code == 501 else code)
        self.send_header("Allow", "GET")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()


def create(address, policy, web):
    """Load static files once. No request path is ever resolved on disk."""
    files = [web / "index.html", web / "NOTICE.txt", *(web / "assets").iterdir()]
    assets = {"/" + path.relative_to(web).as_posix(): (MIME[path.suffix], path.read_bytes()) for path in files}
    assets["/"] = assets.pop("/index.html")
    client = Source(policy)
    server = WorkerServer(address, Visitor)
    server.host = "explorer." + policy["zone"]
    server.assets = assets
    server.client = client
    server.csp = ("default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
                  "style-src 'self' 'unsafe-inline'; frame-ancestors 'self' https://" + policy["zone"] +
                  " https://sys." + policy["zone"] + " https://desktop." + policy["zone"])
    return server


if __name__ == "__main__":
    config = parse((ROOT / "policy.json").read_bytes())
    runtime(os.environ, config, "explorer")
    with create(("0.0.0.0", int(os.environ["BUCKYOS_SERVICE_PORT"])), config, ROOT / "web") as server:
        print("USDB Explorer guest website ready", flush=True)
        server.serve_forever()
