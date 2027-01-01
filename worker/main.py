"""BuckyOS standard Python Worker for the USDB Explorer read-only client."""

import hmac
import json
import logging
import os
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from owner_session import OwnerSession, SESSION, VerifyHub, WorkerServer, runtime as owner_runtime
from favorites import Favorites, MAX_BYTES, decode
from source_manager import CUSTOM_ID, Manager
from source import PREFIX, Fault, Source, directory, parse, require

ROOT = Path(__file__).resolve().parent
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript",
         ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml"}


def runtime(env, policy):
    return owner_runtime(env, policy, "usdbexplorer")


class App(OwnerSession, BaseHTTPRequestHandler):
    timeout = 16
    server_version = "Explorer"
    sys_version = ""

    def log_message(self, *_):
        # Default http.server logs contain the full request target.
        pass

    def private_token(self, verify, kind="FAVORITES"):
        app = self.server
        bound = (kind + ":" + app.favorites.scope + ":" + self.verified_token).encode()
        token = hmac.digest(app.secret, bound, "sha256").hex()
        if verify:
            supplied = self.header("X-Explorer-CSRF")
            require(supplied.isascii() and hmac.compare_digest(token, supplied), kind + "_SESSION", 403)
        return token

    def private_body(self, limit):
        require(self.header("Origin") == "https://" + self.server.host, "ORIGIN_DENIED", 403)
        length = self.header("Content-Length")
        require(self.header("Content-Type") == "application/json" and
                re.fullmatch(r"[1-9][0-9]{0,5}", length) and int(length) <= limit, "INVALID_REQUEST", 400)
        body = self.rfile.read(int(length))
        require(len(body) == int(length), "INVALID_REQUEST", 400)
        return body

    def favorites(self, expiry):
        app = self.server
        token = self.private_token(verify=self.command == "PUT")
        replacement = None
        if self.command == "PUT":
            replacement = decode(self.private_body(MAX_BYTES))
            expiry = self.session()
        data = app.favorites.access(expiry, replacement)
        if replacement is None:
            expiry = self.session()
        payload = dict(collection=data, expires_at=expiry, csrf=token, network=app.favorites.network)
        return "application/json", json.dumps(payload, ensure_ascii=False).encode()

    def metadata(self, expiry, name, source, data):
        app = self.server
        return dict(expires_at=expiry, source=source.policy["origin"], source_id=name,
                    network=source.network["bundle_id"], sources=app.directory + data["items"],
                    public_base=app.public_base, classic=app.classic, faucet=app.faucet,
                    source_revision=data["revision"], preferred=data["preferred"],
                    source_error=data.get("error"), source_csrf=self.private_token(False, "SOURCES"))

    def manage(self):
        app = self.server
        token = self.private_token(True, "SOURCES")
        try:
            body = parse(self.private_body(2048).decode("utf-8"))
        except (ValueError, RecursionError):
            raise Fault("INVALID_REQUEST", 400) from None
        expiry = self.session()
        if self.command == "POST":
            result = app.manager.test(body, token, expiry)
            self.session()
        else:
            data = app.manager.update(body, token, expiry)
            result = self.metadata(expiry, "default", app.sources["default"], data)
        return "application/json", json.dumps(result).encode()

    def route(self):
        app = self.server
        private = self.path == PREFIX + "favorites"
        methods = {PREFIX + "source-test": "POST", PREFIX + "source-settings": "PUT"}
        management = methods.get(self.path)
        allowed = self.command == management if management else (
            self.command == "GET" or (private and self.command == "PUT"))
        require(allowed, "READ_ONLY", 405)
        require((self.command in ("POST", "PUT") or self.header("Content-Length") in ("", "0"))
                and not self.headers.get_all("Transfer-Encoding")
                and self.requestline.split()[1] == self.path, "INVALID_REQUEST", 400)
        if self.path in app.assets:
            return app.assets[self.path]
        require(self.path.startswith("/client/v1/"), "NOT_FOUND", 404)
        require(self.header("Host").lower() == app.host, "HOST_DENIED", 403)
        require(self.header("Origin") in ("", "https://" + app.host)
                and self.header("Sec-Fetch-Site") in ("", "same-origin", "none"), "ORIGIN_DENIED", 403)
        require(app.allow(), "RATE_LIMITED", 429)
        expiry = self.session()
        if private:
            return self.favorites(expiry)
        if management:
            return self.manage()
        target, name = self.path, "default"
        if target.startswith(PREFIX + "sources/"):
            name, sep, operation = target[len(PREFIX + "sources/"):].partition("/")
            require(sep and name != "default", "SOURCE_UNKNOWN", 404)
            target = PREFIX + operation
        source = app.sources.get(name)
        custom = source is None
        if custom:
            require(CUSTOM_ID.fullmatch(name), "SOURCE_UNKNOWN", 404)
            source = app.manager.resolve(name, expiry)
        if self.path == "/client/v1/session":
            if self.header("X-Explorer-CSRF"):
                self.private_token(verify=True)
            settings = app.manager.snapshot(expiry)
            session = self.metadata(expiry, name, source, settings)
            return "application/json", json.dumps(session).encode()
        data = source.read(target)
        # A slow remote read must not survive revocation or removal of the selected source.
        expiry = self.session()
        if custom:
            require(app.manager.resolve(name, expiry) is source, "SOURCE_UNKNOWN", 404)
        if target == PREFIX + "overview":
            settings = app.manager.snapshot(expiry)
            if custom:
                require(any(row["id"] == name for row in settings["items"]), "SOURCE_UNKNOWN", 404)
            data["client_session"] = self.metadata(expiry, name, source, settings)
        return "application/json", json.dumps(data, allow_nan=False).encode()

    def respond(self):
        started = time.monotonic()
        try:
            mime, body = self.route()
            status = 200
        except Exception as exc:
            fault = exc if isinstance(exc, Fault) else Fault("SERVICE_UNAVAILABLE", 503)
            status = fault.status
            logging.warning("Request failed: code=%s status=%s elapsed_ms=%d", fault.code, status,
                            (time.monotonic() - started) * 1000)
            mime = "application/json"
            body = json.dumps({"error": {"code": fault.code, "retryable": status in (429, 502, 503)}}).encode()
        self.send_response(status)
        for name, value in {
            "Content-Type": mime, "Content-Length": str(len(body)), "Cache-Control": "no-store",
            "Connection": "close", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": self.server.csp,
        }.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = respond


class Server(WorkerServer):
    def __init__(self, address):
        super().__init__(address, App)


def create(address, policy, instance, verify, web, data_dir=None):
    """Expose the UI, verified session, named reads and private collection."""
    zone = policy["zone"]
    origins = directory(policy)
    sources = {key: Source(dict(policy, origin=value)) for key, value in origins.items()}
    assets = {"/" + path.relative_to(web).as_posix(): (TYPES[path.suffix], path.read_bytes())
              for path in web.rglob("*") if path.is_file() and path.suffix in TYPES}
    if (web / "NOTICE.txt").is_file():
        assets["/NOTICE.txt"] = ("text/plain; charset=utf-8", (web / "NOTICE.txt").read_bytes())
    assets["/"] = assets["/index.html"]
    server = Server(address)
    server.assets = assets
    server.sources = sources
    server.directory = [{"id": key, "origin": value} for key, value in origins.items()]
    server.classic = policy.get("classic", False)
    server.faucet = policy.get("faucet", False)
    server.public_base = policy.get("public_base")
    server.manager = Manager(data_dir, policy, instance)
    server.favorites = Favorites(data_dir, policy, instance)
    server.secret = secrets.token_bytes(32)
    server.host = "usdbexplorer." + zone
    server.verify = verify
    server.instance = instance
    server.owner = policy["owner"]
    server.csp = ("default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
                  f"frame-ancestors 'self' https://{zone} https://sys.{zone} https://desktop.{zone}")
    return server


def main():
    env = os.environ
    policy = parse((ROOT / "policy.json").read_bytes())
    instance = runtime(env, policy)
    server = create(("0.0.0.0", int(env["BUCKYOS_SERVICE_PORT"])), policy, instance,
                    VerifyHub(env["BUCKYOS_HOST_GATEWAY"]), ROOT / "web", env.get("BUCKYOS_DATA_DIR"))
    print("USDB Explorer Worker ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
