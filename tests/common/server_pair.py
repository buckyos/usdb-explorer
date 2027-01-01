"""Loopback-only paired reader, standard Worker and simulated owner verification."""
from contextlib import ExitStack
from http.client import HTTPConnection
from importlib.util import module_from_spec, spec_from_file_location
import ipaddress
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from common.explorer_client import ROOT, ZONE, cookie, running

KIT = ROOT / "explorer"
sys.path.insert(0, str(KIT))
import server_pair as pair
import server_link as link
import server_snapshot as model
from server_demo import sample


def module(name, path):
    spec = spec_from_file_location(name, path)
    target = module_from_spec(spec)
    spec.loader.exec_module(target)
    return target


stage = module("server_stage", ROOT / "deploy/buckyos-server/stage.py")
worker = module("server_worker", ROOT / "server_app/main.py")
PRINCIPAL = link.principal(ZONE, "did:bns:alice", "alice")
HOST = link.APP + "." + ZONE
ORIGIN = "https://" + HOST
TOKEN = cookie()


def environment(root):
    zone = json.dumps(dict(hostname=ZONE, id=PRINCIPAL["zone_id"]))
    return dict(BUCKYOS_OWNER_USER_ID="alice", BUCKYOS_APP_DID=PRINCIPAL["app_did"],
                BUCKYOS_APP_INSTANCE_ID=PRINCIPAL["instance"], BUCKYOS_DATA_DIR=str(root / "data"),
                BUCKYOS_ZONE_CONFIG=json.dumps(dict(zone_document=zone)), BUCKYOS_HOST_GATEWAY="127.0.0.1",
                BUCKYOS_SERVICE_PORT="0")


class Paired(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        # Production profiles reject loopback. Only this isolated fixture may bind it.
        self.stack.enter_context(patch.object(link, "LAN", (ipaddress.ip_network("127.0.0.0/8"),)))
        self.directory = self.home / "identity"
        self.snapshot = self.home / "snapshot.json"
        self.doc = sample("healthy")
        model.write_snapshot(self.snapshot, self.doc)
        with socket.socket() as sock:
            sock.bind(("127.0.0.2", 0))
            port = sock.getsockname()[1]
        self.profile = pair.initialize(self.directory, "127.0.0.2", port, "127.0.0.1", self.snapshot, PRINCIPAL)
        self.candidate = self.home / "candidate"
        stage.stage(self.candidate, self.profile)
        self.env = environment(self.home)
        self.verify = Mock(side_effect=lambda token, target: token == TOKEN and target == PRINCIPAL["instance"])
        self.launch()

    def launch(self):
        self.reader = pair.Reader(self.directory)
        self.apps = ExitStack()
        self.stack.callback(self.apps.close)
        self.listener = self.apps.enter_context(running(pair.Listener(self.reader)))
        self.app = self.apps.enter_context(running(worker.create(("127.0.0.1", 0), self.env, self.profile,
                                                                 self.candidate / "dist/web", self.verify)))

    def http(self, method, path, headers=None, body=None):
        conn = HTTPConnection(*self.app.server_address, timeout=10)
        try:
            conn.request(method, path, body=body, headers={"Host":HOST, "Cookie":"buckyos_session_token="+TOKEN,
                                                          **(headers or {})})
            reply = conn.getresponse()
            return reply.status, reply.read(), dict(reply.headers)
        finally:
            conn.close()

    def request(self, path="snapshot", body=None, headers=None, expected=200):
        fields = {"Origin": ORIGIN, "X-Server-CSRF": getattr(self,"csrf",""), "Content-Type":"application/json"}
        code, data, response = self.http("POST" if body is not None else "GET", worker.API+path,
                                         {**fields, **(headers or {})}, link.encode(body) if body is not None else None)
        self.assertEqual(code, expected, data[:180])
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertNotIn(TOKEN.encode(), data)
        self.assertNotIn(b"PRIVATE KEY", data)
        self.assertNotIn(b"CERTIFICATE-----", data)
        result = link.parse(data)
        if "csrf" in result:
            self.csrf = result["csrf"]
        return result

    def claim(self):
        self.assertEqual(self.request()["state"], "unpaired")
        self.invitation = self.reader.admin("invite")["invitation"]
        pending = self.request("claim", {"invitation":self.invitation})
        self.assertEqual(pending["state"], "pending")
        self.assertNotIn("report", pending)
        self.assertNotIn(self.invitation, json.dumps(pending))
        return pending

    def approve(self, pending):
        # Exercise a separate operator process' view of the grant store.
        return pair.Reader(self.directory).admin("approve", key=pending["id"], proof=pending["fingerprint"])
