"""BuckyOS standard Python Worker for the USDB Explorer read-only client."""

import base64
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from favorites import Favorites, MAX_BYTES, decode
from source_manager import CUSTOM_ID, Manager
from source import PREFIX, Fault, Source, directory, hostname, parse, require

ROOT = Path(__file__).resolve().parent
SESSION = "buckyos_session_token="
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript",
         ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml"}


def claims(token):
    part = token.split(".")[1]
    return parse(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def runtime(env, policy):
    """Match the platform-provided runtime identity to the private package."""
    document = parse(env["BUCKYOS_ZONE_CONFIG"])["zone_document"]
    zone = parse(document) if document.startswith("{") else claims(document)
    owner = policy["owner"]
    app = f"did:bns:usdbexplorer.{owner}"
    instance = f"usdbexplorer.{owner}.bns.did@{owner}"
    require(hostname(policy["zone"]) and policy["zone"] == zone["hostname"]
            and policy["zone_id"] == zone["id"]
            and env["BUCKYOS_APP_DID"] == app
            and env["BUCKYOS_OWNER_USER_ID"] == owner
            and env["BUCKYOS_APP_INSTANCE_ID"] == instance, "INSTANCE_MISMATCH", 403)
    return instance


class VerifyHub:
    """Only verify-hub may authenticate a cookie for this particular App instance."""

    def __init__(self, gateway):
        self.gateway = gateway

    def __call__(self, token, instance):
        seq = secrets.randbelow(2**48)
        data = {"method": "verify_token", "sys": [seq],
                "params": {"session_token": token, "expected_target": {
                    "kind": "app", "app_instance_id": instance}}}
        conn = http.client.HTTPConnection(self.gateway, 3180, timeout=2)
        try:
            conn.request("POST", "/kapi/verify-hub", json.dumps(data),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            body = response.read(8193)
            require(response.status == 200 and len(body) <= 8192, "AUTH_UNAVAILABLE", 503)
            result = parse(body)
            sys = result.get("sys")
            require(type(sys) is list and sys and sys[0] == seq, "AUTH_UNAVAILABLE", 503)
            return result.get("result") is True and "error" not in result
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise Fault("AUTH_UNAVAILABLE", 503) from None
        finally:
            conn.close()


class App(BaseHTTPRequestHandler):
    timeout = 16
    server_version = "Explorer"
    sys_version = ""

    def log_message(self, *_):
        # Default http.server logs contain the full request target.
        pass

    def header(self, name):
        values = self.headers.get_all(name, [])
        require(len(values) <= 1, "INVALID_HEADERS", 400)
        return values[0] if values else ""

    def session(self):
        cookies = [c.strip()[len(SESSION):] for c in self.header("Cookie").split(";")
                   if c.strip().startswith(SESSION)]
        require(len(cookies) == 1 and len(cookies[0]) <= 12288 and
                re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", cookies[0], re.ASCII), "LOGIN_REQUIRED", 401)
        token = cookies[0]
        require(self.server.verify(token, self.server.instance) is True, "LOGIN_REQUIRED", 401)
        # Read the claims only after verify-hub has verified the exact token.
        try:
            user = claims(token)
        except (ValueError, RecursionError):
            raise Fault("LOGIN_REQUIRED", 401) from None
        require(type(user.get("exp")) is int and user["exp"] > time.time(), "LOGIN_REQUIRED", 401)
        require(user.get("principal_kind") == "user" and user.get("sub") == self.server.owner
                and user.get("restricted", False) is False, "OWNER_REQUIRED", 403)
        self.verified_token = token
        return user["exp"]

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


class Server(ThreadingHTTPServer):
    """Bound concurrent requests and share a small per-App rate budget."""

    def __init__(self, address):
        self.slots = threading.BoundedSemaphore(8)
        self.lock = threading.Lock()
        self.last = time.monotonic()
        self.tokens = 24
        super().__init__(address, App)

    def allow(self):
        with self.lock:
            now = time.monotonic()
            self.tokens = min(24, self.tokens + (now - self.last) * 4)
            self.last = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True

    def process_request(self, sock, address):
        if not self.slots.acquire(blocking=False):
            try:
                sock.settimeout(0.5)
                sock.sendall(b"HTTP/1.0 503 Busy\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            finally:
                self.shutdown_request(sock)
            return
        try:
            super().process_request(sock, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()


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
