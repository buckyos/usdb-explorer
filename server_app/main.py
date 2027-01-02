"""BuckyOS owner-only Explorer Server Worker. No deployment or node access."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import fcntl
import hmac
import http.client
from http.server import BaseHTTPRequestHandler
import logging
import os
from pathlib import Path
import re
import secrets
import ssl
import time

import server_link as link
import server_snapshot as model
from owner_session import Fault, OwnerSession, VerifyHub, WorkerServer, require, runtime

ROOT = Path(__file__).resolve().parent
API = "/api/server/v1/"
MIME = {"index.html": "text/html; charset=utf-8", "console.css": "text/css", "mark.svg": "image/svg+xml",
        "rack.svg": "image/svg+xml", "help.js": "text/javascript", "console.js": "text/javascript", "pair.js": "text/javascript"}


def remote(profile, path, *, client=None, body=None):
    """Pin a single Server CA and literal address. Do not forward any visitor headers or cookies."""
    require(path in (link.CLAIM, link.READ, link.LEAVE) and (client is None) == (path == link.CLAIM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.hostname_checks_common_name = False
    ctx.load_verify_locations(cadata=profile["ca"])
    require(ctx.cert_store_stats()["x509_ca"] == 1)
    if client:
        with ExitStack() as stack:
            def material(field):
                fd = os.memfd_create("explorer-client", os.MFD_CLOEXEC)
                stack.callback(os.close, fd)
                value = client[field].encode()
                require(os.write(fd, value) == len(value))
                return f"/proc/self/fd/{fd}"
            ctx.load_cert_chain(material("certificate"), material("private"))
    conn = http.client.HTTPSConnection(profile["host"], profile["port"], timeout=4, context=ctx)
    try:
        conn.request("GET" if path == link.READ else "POST", path, body=link.encode(body) if body else None,
                     headers=({model.ACCEPT_BITCOIN: model.BITCOIN_VERSION} if path == link.READ
                              else {"Content-Type":"application/json"} if body else {}))
        reply = conn.getresponse()
        data = reply.read(model.LIMIT + 4097)
        require(len(data) <= model.LIMIT + 4096)
        result = link.parse(data)
        if reply.status != 200:
            code = result.get("error")
            if code in ("INVITATION_INVALID", "GRANT_INVALID", "SNAPSHOT_STALE", "SNAPSHOT_UNAVAILABLE"):
                raise Fault(code, 409 if reply.status == 403 else 503)
            raise Fault("READER_UNAVAILABLE", 502)
        return result
    finally:
        conn.close()


class Connection:
    """Store only the key and grant for the exact principal, CA and approved endpoint."""
    def __init__(self, profile, data_dir):
        require(data_dir.is_absolute() and not data_dir.is_symlink(), "DATA_DIRECTORY_REQUIRED", 503)
        self.profile = link.profile(profile)
        self.scope = link.digest(link.encode(profile))
        self.root = data_dir / "explorer-server" / self.scope
        link.private_dir(self.root.parent)
        link.private_dir(self.root)
        self.path = self.root / "client.json"

    @contextmanager
    def lock(self):
        fd = os.open(self.root / "client.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fault("BUSY", 409) from None
            yield
        finally:
            os.close(fd)

    def load(self):
        try:
            row = link.parse(link.protected(self.path))
        except FileNotFoundError:
            return None
        require(row["profile"] == self.scope and row["fingerprint"] == link.fingerprint(row["certificate"])
                and re.fullmatch("[a-f0-9]{24}", row["id"]) and type(row["hours"]) is int
                and 1 <= row["hours"] <= 720 and type(row["issued"]) is int, "CLIENT_INVALID", 503)
        return row

    def claim(self, invitation):
        match = isinstance(invitation, str) and re.fullmatch(r"es1\.([a-f0-9]{24})\.[a-f0-9]{64}", invitation)
        require(match, "INVITATION_INVALID", 400)
        require(not self.load(), "ALREADY_PAIRED", 409)
        if not os.access("/usr/bin/openssl", os.X_OK) or not hasattr(os, "memfd_create"):
            raise Fault("PAIRING_UNAVAILABLE", 503)
        key, csr = link.keypair("Explorer-client")
        reply = remote(self.profile, link.CLAIM, body=dict(invitation=invitation, profile=self.scope, csr=csr.decode()))
        now = int(time.time())
        require(set(reply) == {"id", "certificate", "expires", "hours"} and reply["id"] == match[1]
                and type(reply["expires"]) is int and now < reply["expires"] <= now + 605
                and type(reply["hours"]) is int and 1 <= reply["hours"] <= 720)
        cert = reply["certificate"]
        row = dict(profile=self.scope, certificate=cert, fingerprint=link.fingerprint(cert),
                   private=key.decode(), id=reply["id"], hours=reply["hours"], issued=now)
        link.save(self.path, link.encode(row))

    def status(self):
        row = self.load()
        if not row:
            return {"state": "unpaired"}
        public = {k:row[k] for k in ("id", "fingerprint", "hours")}
        if int(time.time()) >= row["issued"] + row["hours"] * 3600 + 610:
            self.path.unlink()
            return dict(public, state="expired")
        try:
            reply = remote(self.profile, link.READ, client=row)
        except Fault as error:
            if error.code == "GRANT_INVALID":
                self.path.unlink()
            raise
        state, expires = reply["state"], reply["expires"]
        require(reply["scope"] == link.SCOPE and reply["id"] == row["id"] and type(expires) is int
                and state in ("active", "pending", "revoked", "expired"))
        public.update(state=state, expires=expires)
        if state in ("revoked", "expired") or expires <= time.time():
            self.path.unlink()
            if state != "revoked":
                public["state"] = "expired"
        elif state == "active":
            doc = model.validate(reply["snapshot"])
            require(0 <= time.time() - doc["captured_at"] <= model.TTL, "SNAPSHOT_STALE", 503)
            public["report"] = model.report(doc, "paired")
        return public

    def disconnect(self, key):
        row = self.load()
        require(row and row["id"] == key, "GRANT_INVALID", 409)
        require(remote(self.profile, link.LEAVE, client=row) == {"state":"revoked"})
        self.path.unlink()
        return {"state":"unpaired"}


class Handler(OwnerSession, BaseHTTPRequestHandler):
    server_version = "ExplorerServer"
    sys_version = ""
    timeout = 10

    def log_message(self, *_):
        pass

    def route(self):
        app = self.server
        require(self.requestline.split()[1] == self.path and "Transfer-Encoding" not in self.headers
                and "Authorization" not in self.headers, "INVALID_REQUEST", 400)
        length = self.header("Content-Length")
        if self.command == "GET":
            require(length in ("", "0"), "INVALID_REQUEST", 400)
            if self.path in app.assets:
                return app.assets[self.path]
        endpoint = {("GET", API+"snapshot"): "status", ("POST", API+"claim"): "claim",
                    ("POST", API+"disconnect"): "disconnect"}.get((self.command, self.path))
        require(endpoint, "NOT_FOUND", 404)
        require(self.header("Host").lower() == app.host, "HOST_DENIED", 403)
        origin = self.header("Origin")
        require(self.header("Sec-Fetch-Site") in ("", "same-origin", "none")
                and (origin == "https://" + app.host or (not origin and endpoint == "status")), "ORIGIN_DENIED", 403)
        require(app.allow(), "RATE_LIMITED", 429)
        expiry = self.session()
        conn = app.connection
        token = hmac.digest(app.secret, (conn.scope + ":" + self.verified_token).encode(), "sha256").hex()
        if endpoint != "status":
            supplied = self.header("X-Server-CSRF")
            require(supplied.isascii() and hmac.compare_digest(token, supplied), "SESSION_CHANGED", 403)
            require(self.header("Content-Type") == "application/json" and re.fullmatch("[1-9][0-9]{0,2}", length)
                    and int(length) <= 512, "INVALID_REQUEST", 400)
            try:
                body = link.parse(self.rfile.read(int(length)))
            except (ValueError, RecursionError):
                raise Fault("INVALID_REQUEST", 400) from None
            require(set(body) == ({"invitation"} if endpoint == "claim" else {"id"}), "INVALID_REQUEST", 400)
            self.session()
        with conn.lock():
            if endpoint == "claim":
                conn.claim(body["invitation"])
            result = conn.disconnect(body["id"]) if endpoint == "disconnect" else conn.status()
            # A slow upstream may outlive an owner session. Never return the old snapshot in that case.
            self.session()
            require(expiry > time.time(), "LOGIN_REQUIRED", 401)
            if result.get("state") == "active":
                now = time.time()
                require(result["expires"] > now, "GRANT_INVALID", 409)
                require(now - result["report"]["snapshot"]["captured_at"] < model.TTL, "SNAPSHOT_STALE", 503)
            result.update(session_expires=expiry, csrf=token, scope=link.SCOPE,
                          host=conn.profile["host"], port=conn.profile["port"],
                          ca_sha256=link.fingerprint(conn.profile["ca"]), owner=app.owner)
            return "application/json", link.encode(result)

    def respond(self):
        try:
            mime, body = self.route()
            status = 200
        except Exception as exc:
            fault = exc if isinstance(exc, (Fault, link.Refused)) else Fault("SERVICE_UNAVAILABLE", 503)
            logging.warning("Server App request denied: %s", fault.code)
            mime, body, status = "application/json", link.encode({"error":fault.code}), fault.status
        self.send_response(status)
        for name, value in {
            "Content-Type":mime, "Content-Length":str(len(body)), "Cache-Control":"no-store",
            "Connection":"close", "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff",
            "Content-Security-Policy":self.server.csp,
        }.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = respond


def create(address, env, profile, web, verify):
    """Construct a single-instance Worker only after runtime and package identity agree."""
    identity = link.profile(profile)["identity"]
    instance = runtime(env, identity, link.APP)
    connection = Connection(profile, Path(env["BUCKYOS_DATA_DIR"]))
    assets = {"/"+name:(mime, (web/name).read_bytes()) for name, mime in MIME.items()}
    assets["/"] = assets["/index.html"]
    server = WorkerServer(address, Handler)
    server.assets, server.instance, server.owner = assets, instance, identity["owner"]
    server.connection, server.verify, server.secret = connection, verify, secrets.token_bytes(32)
    zone = identity["zone"]
    server.host = link.APP + "." + zone
    server.csp = ("default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
                  f"frame-ancestors 'self' https://{zone} https://sys.{zone} https://desktop.{zone}")
    return server


def main():
    os.umask(0o077)
    env = os.environ
    server = create(("0.0.0.0", int(env["BUCKYOS_SERVICE_PORT"])), env,
                    link.parse((ROOT / "profile.json").read_bytes()), ROOT / "web",
                    VerifyHub(env["BUCKYOS_HOST_GATEWAY"]))
    print("USDB Explorer Server Worker ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
