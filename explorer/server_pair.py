"""Private Explorer snapshot reader and host-only approval commands."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time

import server_link as link
import server_snapshot as model
from server_link import Refused, check, digest, encode, fingerprint, openssl, parse, protected, save

DEFAULT = Path.home() / ".local/state/usdb-explorer"
FAILURES = (ValueError, OSError, LookupError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError)
WINDOW = 600


def issue(root, csr, role, host=None):
    """Issue a leaf from a dedicated CA without accepting caller-supplied X.509 extensions."""
    check(re.fullmatch(rb"-----BEGIN CERTIFICATE REQUEST-----[A-Za-z0-9+/=\r\n]{1,2048}-----END CERTIFICATE REQUEST-----\n?", csr))
    openssl("req", "-verify", "-noout", data=csr)
    extensions = ["basicConstraints=critical,CA:FALSE", "keyUsage=critical,digitalSignature",
                  f"extendedKeyUsage={role}Auth", "subjectKeyIdentifier=hash", "authorityKeyIdentifier=keyid"]
    if host:
        extensions.append("subjectAltName=IP:" + host)
    with tempfile.NamedTemporaryFile(dir=root) as config:
        config.write(("\n".join(extensions) + "\n").encode())
        config.flush()
        return openssl("x509", "-req", "-sha256", "-days", "365" if host else "32",
                       "-CA", str(root / "ca.pem"), "-CAkey", str(root / "ca.key"),
                       "-set_serial", "0x01" + secrets.token_hex(18), "-extfile", config.name,
                       "-subj", "/CN=Explorer-" + role, data=csr)


def initialize(root, host, port, peer, snapshot, identity):
    """Create a private trust domain once. Emit only the non-secret material used to stage the App."""
    check(not os.path.lexists(root), "ALREADY_INITIALIZED")
    link.private_ip(host)
    link.private_ip(peer)
    check(1024 <= port <= 65535 and host != peer and snapshot.is_absolute()
          and not snapshot.resolve().is_relative_to(root.resolve()), "INVALID_BINDING")
    root.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        folder = Path(tmp) / "identity"
        folder.mkdir(mode=0o700)
        key, _ = link.keypair("Explorer-CA")
        save(folder / "ca.key", key)
        ca = openssl("req", "-new", "-x509", "-sha256", "-days", "730", "-key", str(folder / "ca.key"),
                     "-subj", "/CN=Explorer-" + secrets.token_hex(12),
                     "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                     "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash")
        save(folder / "ca.pem", ca)
        key, csr = link.keypair("Explorer-server")
        save(folder / "server.key", key)
        save(folder / "server.pem", issue(folder, csr, "server", host))
        profile = link.profile(dict(schema=link.PROFILE, scope=link.SCOPE, identity=identity,
                                    host=host, port=port, ca=ca.decode()))
        save(folder / "profile.json", encode(profile))
        binding = encode(dict(peer=peer, snapshot=str(snapshot), profile=digest(encode(profile))))
        save(folder / "binding.json", binding)
        save(folder / "grants.json", encode(dict(binding=digest(binding), clock=int(time.time()), rows={}, events=[])))
        folder.rename(root)
    return profile


class Reader:
    """Each process reopens the same locked grant store for every decision, including revocation."""

    def __init__(self, root, *, validate_sample=None):
        self.root = root
        self.validate_sample = validate_sample
        check(root.is_dir(), "NOT_INITIALIZED")
        link.private_dir(root)
        self.profile = link.profile(parse(protected(root / "profile.json")))
        self.binding = parse(protected(root / "binding.json"))
        check(self.binding["profile"] == digest(encode(self.profile))
              and self.profile["ca"].encode() == protected(root / "ca.pem"), "INVALID_BINDING")
        self.peer = link.private_ip(self.binding["peer"])
        self.snapshot = Path(self.binding["snapshot"])

    def tls(self):
        for name in ("server.key", "server.pem", "ca.key"):
            protected(self.root / name)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(self.root / "server.pem", self.root / "server.key")
        ctx.load_verify_locations(cadata=self.profile["ca"])
        # Only enrollment is anonymous. Reads additionally require an approved leaf fingerprint.
        ctx.verify_mode = ssl.CERT_OPTIONAL
        ctx.num_tickets = 0
        return ctx

    def ledger(self):
        """Check persisted bindings without changing the clock, audit log or grants."""
        data = parse(protected(self.root / "grants.json", 524288))
        check(data["binding"] == digest(encode(self.binding))
              and protected(self.root / "binding.json") == encode(self.binding)
              and protected(self.root / "profile.json") == encode(self.profile), "INVALID_BINDING", 503)
        return data

    @contextmanager
    def transaction(self):
        link.private_dir(self.root)
        with open_lock(self.root / "grants.lock"):
            data = self.ledger()
            now = int(time.time())
            check(now >= data["clock"], "CLOCK_ROLLBACK", 503)
            data["clock"] = now
            rows, events = data["rows"], data["events"]

            def record(action, key=None):
                events.append(dict(at=now, action=action, id=key))

            for key, row in rows.items():
                if row["state"] in ("invited", "pending", "active") and now >= row["expires"]:
                    retire(row, "expired")
                    record("expired", key)
            try:
                yield now, rows, events, record
            except Refused as error:
                record(error.code)
                raise
            finally:
                data["events"] = events[-512:]
                save(self.root / "grants.json", encode(data))

    def admin(self, action, *, key=None, proof=None, hours=24):
        with self.transaction() as (now, rows, events, record):
            if action == "audit":
                return {"events": list(events)}
            if action == "list":
                return dict(scope=link.SCOPE, identity=self.profile["identity"], ca_sha256=fingerprint(self.profile["ca"]),
                            grants=[dict(id=k, **{f: row[f] for f in ("state", "expires", "fingerprint", "hours") if f in row})
                                    for k, row in rows.items()])
            if action == "invite":
                check(type(hours) is int and 1 <= hours <= 720)
                if len(rows) >= 64:
                    victim = next((k for k in rows if rows[k]["state"] in ("revoked", "expired")), None)
                    check(victim, "GRANT_LIMIT")
                    del rows[victim]
                key, secret = secrets.token_hex(12), secrets.token_hex(32)
                rows[key] = dict(state="invited", secret=digest(secret.encode()), hours=hours, expires=now+WINDOW)
                record("invited", key)
                return dict(invitation="es1." + key + "." + secret, expires=now+WINDOW, hours=hours)
            check(key in rows, "UNKNOWN_GRANT")
            row = rows[key]
            if action == "approve":
                check(row["state"] == "pending" and proof == row["fingerprint"], "CONFIRMATION_MISMATCH")
                row.update(state="active", expires=now+row["hours"]*3600)
                record("approved", key)
            elif action == "revoke":
                retire(row, "revoked")
                record("revoked", key)
            else:
                raise Refused()
            return dict(id=key, state=row["state"], expires=row["expires"])

    def claim(self, payload):
        check(set(payload) == {"invitation", "profile", "csr"} and payload["profile"] == digest(encode(self.profile))
              and isinstance(payload["invitation"], str) and isinstance(payload["csr"], str))
        match = re.fullmatch(r"es1\.([a-f0-9]{24})\.([a-f0-9]{64})", payload["invitation"])
        check(match, "INVITATION_INVALID", 403)
        key, secret = match.groups()
        with self.transaction() as (now, rows, _, record):
            row = rows.get(key)
            check(row and row["state"] == "invited" and hmac.compare_digest(row["secret"], digest(secret.encode())),
                  "INVITATION_INVALID", 403)
            # A proof of possession is still required via mTLS before any snapshot can be read.
            cert = issue(self.root, payload["csr"].encode("ascii"), "client").decode()
            del row["secret"]
            row.update(state="pending", fingerprint=fingerprint(cert), expires=now+WINDOW)
            record("claimed", key)
            return dict(id=key, certificate=cert, expires=row["expires"], hours=row["hours"])

    def access(self, cert, disconnect=False, *, bitcoin=False):
        check(cert, "CERTIFICATE_REQUIRED", 401)
        proof = digest(cert)
        with self.transaction() as (_, rows, _, record):
            key = next((k for k, row in rows.items() if row.get("fingerprint") == proof), None)
            check(key, "GRANT_INVALID", 403)
            row = rows[key]
            if disconnect:
                retire(row, "revoked")
                record("disconnected", key)
                return {"state":"revoked"}
            result = dict(id=key, state=row["state"], expires=row["expires"], scope=link.SCOPE)
            if row["state"] == "active":
                try:
                    doc = model.read_snapshot(self.snapshot)
                    if self.validate_sample:
                        self.validate_sample(doc)
                    check(0 <= time.time() - doc["captured_at"] <= model.TTL, "SNAPSHOT_STALE", 503)
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    raise Refused("SNAPSHOT_UNAVAILABLE", 503) from None
                check(int(time.time()) < row["expires"], "GRANT_INVALID", 403)
                result["snapshot"] = model.project(doc, bitcoin=bitcoin)
                record("snapshot", key)
            return result


def retire(row, state):
    row.pop("secret", None)
    row["state"] = state


@contextmanager
def open_lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class Route(BaseHTTPRequestHandler):
    """Only three exact paths. Administrative operations have no network endpoint."""

    server_version = "ExplorerReader"
    sys_version = ""

    def log_message(self, *_):
        pass

    def handle_request(self):
        code = 200
        try:
            service = self.server.reader
            check(self.headers.get_all("Host") == [self.server.authority]
                  and not any(k in self.headers for k in ("Transfer-Encoding", "Cookie", "Authorization", "Origin"))
                  and self.requestline.split()[1] == self.path, "REQUEST_DENIED", 403)
            if self.path == link.CLAIM and self.command == "POST":
                lengths = self.headers.get_all("Content-Length", [])
                check(len(lengths) == 1 and re.fullmatch(r"[1-9][0-9]{0,3}", lengths[0])
                      and int(lengths[0]) <= 4096 and self.headers.get_all("Content-Type") == ["application/json"])
                value = service.claim(parse(self.rfile.read(int(lengths[0]))))
            else:
                check(self.headers.get_all("Content-Length", ["0"]) == ["0"])
                check((self.command, self.path) in (("GET", link.READ), ("POST", link.LEAVE)), "NOT_FOUND", 404)
                value = service.access(self.connection.getpeercert(binary_form=True), self.path == link.LEAVE,
                                       bitcoin=self.headers.get_all(model.ACCEPT_BITCOIN) == [model.BITCOIN_VERSION])
        except Refused as error:
            code, value = error.status, {"error": error.code}
        except FAILURES:
            code, value = 503, {"error":"READER_UNAVAILABLE"}
        body = encode(value)
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = handle_request


class Listener(ThreadingHTTPServer):
    """Limit the source address before doing a TLS handshake on a bounded worker thread."""
    def __init__(self, reader):
        self.reader = reader
        self.context = reader.tls()
        self.slots = threading.BoundedSemaphore(8)
        address = (reader.profile["host"], reader.profile["port"])
        self.authority = "%s:%d" % address
        super().__init__(address, Route)

    def verify_request(self, request, address):
        return address[0] == self.reader.peer and self.slots.acquire(blocking=False)

    def process_request_thread(self, request, address):
        try:
            request.settimeout(6)
            with self.context.wrap_socket(request, server_side=True) as tls:
                self.finish_request(tls, address)
        except (OSError, ValueError):
            pass
        finally:
            self.slots.release()
            self.shutdown_request(request)


def add_parser(commands):
    cmd = commands.add_parser("pair", help="Authorize a private BuckyOS Explorer Server App")
    cmd.add_argument("--dir", type=Path, default=DEFAULT / "pair", help="Private pairing state, separate per site")
    actions = cmd.add_subparsers(dest="pair_action", required=True)
    init = actions.add_parser("init", help="Create a dedicated TLS identity and print a public App profile")
    for key in ("zone", "zone-id", "owner", "host", "peer"):
        init.add_argument("--" + key, required=True)
    init.add_argument("--port", type=int, default=28442)
    init.add_argument("--snapshot", type=Path, default=DEFAULT / "server.json")
    actions.add_parser("serve", help="Run the private snapshot reader")
    from server_pair_service import add_parser as add_service
    add_service(actions)
    invite = actions.add_parser("invite", help="Issue a single-use invitation valid for ten minutes")
    invite.add_argument("--hours", type=int, default=24, help="Lifetime after approval, 1 to 720 hours")
    actions.add_parser("list", help="Inspect pending and active fingerprints")
    actions.add_parser("audit", help="Show up to 512 recent events without credentials")
    approve = actions.add_parser("approve", help="Approve a client fingerprint after comparison with the App")
    approve.add_argument("id")
    approve.add_argument("--fingerprint", required=True)
    actions.add_parser("revoke", help="Revoke an invitation, application or active grant").add_argument("id")


def execute(args, version):
    try:
        root = args.dir.expanduser().absolute()
        action = args.pair_action
        if action == "service":
            from server_pair_service import execute as service
            return service(root, args, version)
        if action == "init":
            result = initialize(root, args.host, args.port, args.peer, args.snapshot.expanduser().absolute(),
                                link.principal(args.zone, args.zone_id, args.owner))
        else:
            reader = Reader(root)
            if action == "serve":
                with Listener(reader) as server:
                    print(f"Private Explorer reader on {server.authority}", file=sys.stderr, flush=True)
                    server.serve_forever()
                return 0
            result = reader.admin(action, key=getattr(args, "id", None), proof=getattr(args, "fingerprint", None),
                                  hours=getattr(args, "hours", 24))
        print(json.dumps(result, indent=2))
        return 0
    except KeyboardInterrupt:
        return 0
    except Refused as error:
        print("Pairing failed:", error.code, file=sys.stderr)
    except FAILURES:
        print("Pairing failed. Check the private directory, OpenSSL, port and profile.", file=sys.stderr)
    return 1
