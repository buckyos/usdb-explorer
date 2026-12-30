"""Synthetic public Explorer records and authenticated local test transport."""

import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import subprocess
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "worker"))
import source  # noqa: E402

ZONE = "alice.example.test"
HOST = "usdbexplorer." + ZONE
INSTANCE = "usdbexplorer.alice.bns.did@alice"
ORIGIN = "https://explorer.example.test"
NETWORK = {k: v["const"] for k, v in json.loads(
    (ROOT / "docs/client/overview.schema.json").read_text())["properties"]["network"]["properties"].items()}
POLICY = dict(owner="alice", zone=ZONE, zone_id="did:bns:alice", network=NETWORK, origin=ORIGIN)
HASH = "0x" + "a" * 64
TX = "0x" + "b" * 64
ADDRESS = "0x" + "c" * 40
TIME = "2026-12-30T01:02:03Z"
HEAD = dict(schema_version=source.SCHEMA, updated_at=TIME, network=NETWORK,
            chain=dict(hash=HASH, height="154516", timestamp="1798592523"),
            explorer=dict(status="ready", height="154516", hash=HASH),
            indexer=dict(status="ready", query_ready=True, consensus_ready=True,
                         btc_height=967961, btc_stable_height=967951))
BLOCK = dict(hash=HASH, height=154516, transactions_count=1, miner=dict(hash=ADDRESS), timestamp=TIME)
TRANSFER = {"hash": TX, "from": {"hash": ADDRESS}, "to": {"hash": "0x" + "e" * 40},
            "value": "1000000000000000001", "status": "ok", "block_number": 154516,
            "fee": {"value": "21000000000000", "type": "actual"}, "timestamp": TIME}
ACCOUNT = {"hash": ADDRESS, "coin_balance": "9007199254740993000000000001", "metadata": "never-forward"}


def records():
    return {
        "/api/usdb/v1/overview": HEAD,
        "/api/v2/blocks?type=block": {"items": [BLOCK]},
        "/api/v2/transactions?filter=validated": {"items": [TRANSFER]},
        "/api/v2/transactions/" + TX: TRANSFER,
        "/api/v2/blocks/154516": BLOCK,
        "/api/v2/blocks/" + HASH: BLOCK,
        "/api/v2/addresses/" + ADDRESS: ACCOUNT,
    }


def cookie(**updates):
    payload = dict(principal_kind="user", sub="alice", exp=int(time.time()) + 3600)
    payload.update(updates)
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return "mock." + body + ".signature"


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def local_tls(folder):
    """Use the real pinned TLS connection, substituting only the resolver and test trust root."""
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.server.seen.append((self.path, dict(self.headers)))
            data = self.server.data.get(self.path)
            if data == "redirect":
                self.send_response(302)
                self.send_header("Location", "https://127.0.0.1/private")
            else:
                self.send_response(200 if data else 404)
            body = json.dumps(data).encode()
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "never-forward=yes")
            self.end_headers()
            self.wfile.write(body)

    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=explorer.example.test", "-addext", "subjectAltName=DNS:explorer.example.test",
                    "-keyout", str(key), "-out", str(cert)], stderr=subprocess.PIPE, check=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=str(cert))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    server.seen, server.data = [], records()
    with running(server), patch.object(source, "public_ips", return_value=[source.ipaddress.ip_address("127.0.0.1")]), \
            patch.object(source.ssl, "create_default_context", return_value=client):
        yield server, ORIGIN + ":" + str(server.server_port)
