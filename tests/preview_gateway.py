"""Opt-in two-stage visitor gateway rehearsal. Replay ONLY in a disposable offline container."""
from __future__ import annotations

import argparse
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading
import time
from unittest.mock import patch

from common.explorer_client import NETWORK, source
from owner_session import hostname
import source_manager

LOOPBACK = "127.0.0.1"
PORT = 38443
HEAD = "/api/usdb/v1/overview"
BLOCKS = "/api/v2/blocks?type=block"
STRIP = ("cookie", "authorization", "cyfs-original-user", "x-cyfs-rtcp-device", "x-cyfs-rtcp-trust",
         "x-forwarded-user", "x-forwarded-for", "x-real-ip", "proxy-authorization", "x-server-csrf")


def capture(origin):
    """The only LAN reads. Do not replay the source's wallet metadata or other arbitrary fields."""
    host, port = source.origin(origin)
    if not source.local_ip(ipaddress.ip_address(host)) or port not in source_manager.PORTS[origin.split(":")[0]]:
        raise ValueError("Use an explicit LAN or loopback Explorer origin")
    client = source.Source(dict(origin=origin, network=NETWORK), deadline=time.monotonic() + 12)
    head = client.read(source.PREFIX + "overview")
    data = {key: head[key] for key in ("schema_version", "network", "chain", "explorer", "indexer", "updated_at")}
    blocks = client.read(source.PREFIX + "blocks")
    if not blocks["items"] or blocks["items"][0]["height"] != data["explorer"]["height"]:
        raise ValueError("Sample changed across reads; collect a fresh pair")
    return {HEAD: data, BLOCKS: dict(items=blocks["items"], next_page_params=None)}


def config(host, port):
    """Standalone gateway, never merged into the running Zone's configuration."""
    def hook(block):
        return {"main": {"priority": 1, "blocks": {"default": {"priority": 1, "block": block}}}}

    commands = [
        f'eq $REQ.host "{host}" || eq $REQ.host "{host}:{PORT}" || return "error 403";',
        'eq $REQ.method "GET" || return "error 405";',
        f'eq $REQ.uri "/" || eq $REQ.uri "{HEAD}" || eq $REQ.uri "{BLOCKS}" || return "error 404";',
        *(f'match-include $REQ "{key}" && map-remove REQ {key};' for key in STRIP),
        f'return "forward http://{LOOPBACK}:{port}";',
    ]
    identity = dict(public_root_path="/tmp/identity", security_root_path="/tmp/security")
    listener = dict(bind=f"{LOOPBACK}:{PORT}", protocol="tls", hosts=[host], identity_manager=identity,
                    hook_point=hook('return "server visitor";'))
    return dict(stacks=dict(preview=listener),
                servers=dict(visitor=dict(type="http", hook_point=hook("\n".join(commands)))))


@contextlib.contextmanager
def visitor(sample):
    """A minimal fixed response adapter. No general proxy or access to the management service."""
    observed = []
    window_start = time.monotonic()
    used = 0

    class Visitor(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            nonlocal used, window_start
            now = time.monotonic()
            if now - window_start >= 30:
                window_start, used = now, 0
            used += 1
            observed.append((self.path, any("preview-sentinel" in v for v in self.headers.values())))
            status = 200
            mime = "application/json"
            if self.path not in ("/", HEAD, BLOCKS):
                status, body = 404, b"{}"
            elif used > 8:
                status, body = 429, b"{}"
            elif self.path == "/":
                height = int(sample[HEAD]["chain"]["height"])
                mime = "text/html"
                body = f"<!doctype html><title>USDB preview</title><h1>Block {height}</h1>".encode()
            else:
                body = json.dumps(sample[self.path]).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer((LOOPBACK, 0), Visitor) as service:
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield service.server_port, observed
        finally:
            service.shutdown()
            thread.join()


@contextlib.contextmanager
def gateway(executable, host, port):
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1", "-addext", "basicConstraints=critical,CA:FALSE",
                    "-subj", "/CN=" + host, "-addext", "subjectAltName=DNS:" + host,
                    "-keyout", "server.key", "-out", "server.crt"], check=True, stderr=subprocess.DEVNULL)
    for root, name, file in (("identity", "server.fullchain.pem", "server.crt"),
                             ("security", "server.private.pem", "server.key")):
        directory = Path("/tmp") / root / host
        directory.mkdir(mode=0o700, parents=True)
        (directory / name).hardlink_to(Path(file))
    Path("preview.yaml").write_text(json.dumps(config(host, port)))
    with open("preview.log", "wb") as logs:
        process = subprocess.Popen([executable, "--config_file", "preview.yaml"], stdout=logs, stderr=logs,
                                   stdin=subprocess.DEVNULL)
        try:
            for _ in range(80):
                if process.poll() is not None:
                    break
                try:
                    with socket.create_connection((LOOPBACK, PORT), timeout=.25):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise TimeoutError("Preview listener did not start")
            if process.poll() is not None:
                raise RuntimeError("Preview gateway exited")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def replay(executable, host, sample):
    if (not hostname(host) or os.getuid() == 0 or not Path("/.dockerenv").is_file()
            or {name for _, name in socket.if_nameindex()} != {"lo"}):
        raise RuntimeError("Run as a non-root user in an offline Docker container")
    zone = host.split(".", 1)[1]
    candidate = f"https://{host}:{PORT}"
    source_manager.endpoint(candidate, "other.example.test")
    try:
        source_manager.endpoint(candidate, zone)
    except source.Fault as exc:
        assert exc.code == "SOURCE_DENIED"
    else:
        raise AssertionError("Source policy unexpectedly accepted its own Zone")
    if Path.cwd() != Path("/tmp"):
        raise RuntimeError("Use a disposable /tmp working directory")
    with visitor(sample) as (port, observed), gateway(executable, host, port):
        tls = ssl.create_default_context(cafile="server.crt")

        def get(path, method="GET", authority=host, headers=None):
            conn = http.client.HTTPConnection(LOOPBACK, PORT, timeout=4)
            with contextlib.closing(conn):
                conn.connect()
                conn.sock = tls.wrap_socket(conn.sock, server_hostname=host)
                conn.request(method, path, headers={"Host": authority, **(headers or {})})
                with conn.getresponse() as res:
                    assert not (res.getheader("Location") or res.getheader("Set-Cookie"))
                    return res.status, res.read()

        status, body = get("/", headers={key: "preview-sentinel" for key in STRIP})
        assert status == 200 and b"USDB preview" in body, ("homepage", status)
        assert observed == [("/", False)], "Unexpected request or visitor identity leaked"
        denied = [
            ("/", "GET", zone), (HEAD, "GET", host + ".example.test"), (HEAD, "POST", host),
            (HEAD + "?extra=true", "GET", host), ("/api/server/v1/snapshot", "GET", host),
            ("/kapi/verify-hub", "GET", host), ("/rpc", "POST", host), ("/rpc", "GET", host),
            ("/api/faucet/v1/claims", "POST", host), ("/api/v2/blocks", "GET", host),
            ("/api/server/v1/connect/probe", "POST", host), (HEAD, "HEAD", host),
            ("/api/v2/blocks?type=block&next=1", "GET", host), ("/rpc/healthz", "GET", host),
        ]
        for path, method, authority in denied:
            status, _ = get(path, method, authority)
            assert status in (403, 404, 405) and len(observed) == 1, (path, method, status)
        # Only the test client's DNS answer changes. SNI, trust, HTTP and schema checks stay enabled.
        with patch.object(source, "public_ips", return_value=[ipaddress.ip_address(LOOPBACK)]), \
                patch.dict(os.environ, SSL_CERT_FILE=str(Path("server.crt").absolute())):
            result = source_manager.probe(dict(origin=candidate, network=NETWORK), time.monotonic() + 12)
        assert [path for path, _ in observed] == ["/", HEAD, BLOCKS]
        for _ in range(5):
            assert get(HEAD)[0] == 200
        assert get(HEAD)[0] == 429
        assert not any(leaked for _, leaked in observed)
        print(json.dumps(dict(https=True, denied=len(denied), identity_stripped=True, rate_limited=True,
                              same_zone_denied=True, head=result["head"], indexed=result["indexed"])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", metavar="LAN_ORIGIN")
    mode.add_argument("--replay", metavar="GATEWAY_BINARY")
    parser.add_argument("--hostname", default="explorer.demo.example.test")
    args = parser.parse_args()
    if args.capture:
        print(json.dumps(capture(args.capture)))
    else:
        if not __debug__:
            parser.error("Assertions must be enabled")
        data = sys.stdin.buffer.read(source.MAX_BYTES + 1)
        if len(data) > source.MAX_BYTES:
            parser.error("Sample too large")
        replay(args.replay, args.hostname, source.parse(data))
