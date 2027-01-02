#!/usr/bin/env python3
"""Explorer Server owner login, pair/revoke and packaged read-only acceptance without an OOD."""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
import http.client
import ipaddress
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from common.explorer_client import cookie, INSTANCE
from common.server_pair import KIT, ORIGIN, PRINCIPAL, TOKEN, Paired, link, pair, stage, worker
from owner_session import Fault


class PolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.directory = self.home / "identity"
        self.profile = pair.initialize(self.directory, "192.168.20.10", 28442, "192.168.20.20",
                                       self.home / "snapshot", PRINCIPAL)
        self.reader = pair.Reader(self.directory)

    def test_cli_identity_lifetime_and_package_isolation(self):
        def cli(*args, ok=True):
            output = subprocess.run([KIT/"usdb-public", "server","pair","--dir", self.directory, *args],
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(output.returncode, int(not ok), output.stderr)
            return json.loads(output.stdout) if ok else output.stderr

        cli("init","--zone","a.example","--owner","alice","--zone-id","did:bns:alice",
            "--host","192.168.20.10","--peer","192.168.20.20",ok=False)
        cli("invite","--hours","721",ok=False)
        key = cli("invite","--hours","12")["invitation"].split(".")[1]
        self.assertEqual(cli("list")["grants"][0]["id"], key)
        self.assertEqual(cli("revoke",key)["state"], "revoked")
        self.assertEqual(cli("audit")["events"][-1]["action"], "revoked")
        folder = self.home / "candidate"
        stage.stage(folder, self.profile)
        script = folder / "dist"
        files = {str(f.relative_to(script)) for f in script.rglob("*") if f.is_file()}
        self.assertEqual(files, {"main.py", "endpoint.py", "server_link.py", "server_snapshot.py",
                                 "owner_session.py", "profile.json", *("web/"+name for name in worker.MIME)})
        self.assertNotIn(b"PRIVATE KEY", b"".join((script/f).read_bytes() for f in files))
        self.assertEqual(json.loads((folder/"delivery.json").read_bytes())["grant"], [])
        app = json.loads((folder/"dapp_meta/app.json").read_bytes())
        self.assertEqual(app["did"], PRINCIPAL["app_did"])
        mime, data = app["presentation"]["links"]["app_icon_url"].split(",", 1)
        self.assertEqual(mime, "data:image/svg+xml;base64")
        self.assertEqual(b64decode(data, validate=True), (script/"web/mark.svg").read_bytes())
        self.assertFalse(app["service_config_tips"]["service_endpoints"]["www"]["expose"]["allow_guest"])
        self.assertNotIn("server serve",(script/"web/index.html").read_text())
        self.assertNotIn("connect.js",(script/"web/index.html").read_text())
        self.assertEqual((self.directory/"ca.key").stat().st_mode & 0o777, 0o600)

    def test_unsupported_target_and_credentials_never_reach_staging(self):
        for changes in (dict(host="127.0.0.1"), dict(host="8.8.8.8"), dict(host="example.test"),
                        dict(host="169.254.169.254"), dict(host="0.0.0.0"), dict(host="::1"),
                        dict(port=443), dict(scope="node.read"), dict(scope="explorer.write"),
                        dict(identity={**PRINCIPAL,"instance":INSTANCE}), dict(schema="usdb-node:v1"),
                        dict(identity={**PRINCIPAL,"app_did":"did:bns:usdbnode.alice"}),
                        dict(invitation="do-not-package"), dict(ca=self.profile["ca"]*2)):
            with self.subTest(changes=list(changes)), self.assertRaises((link.Refused, ValueError)):
                stage.stage(self.home/"rejected", {**self.profile,**changes})
        self.assertFalse((self.home/"rejected").exists())

    def test_unclaimed_invitation_and_pending_client_expire(self):
        invitation = self.reader.admin("invite")["invitation"]
        with patch("server_pair.time.time", return_value=time.time()+610):
            self.assertEqual(self.reader.admin("list")["grants"][0]["state"], "expired")
            with self.assertRaisesRegex(link.Refused,"INVITATION_INVALID"):
                self.reader.claim(dict(invitation=invitation, csr="", profile=link.digest(link.encode(self.profile))))
        with self.assertRaisesRegex(link.Refused,"CLOCK_ROLLBACK"):
            self.reader.admin("invite")

    def test_replay_and_concurrent_claims_are_serialized(self):
        invitation = self.reader.admin("invite")["invitation"]
        data = dict(invitation=invitation, csr=link.keypair("client")[1].decode(),
                    profile=link.digest(link.encode(self.profile)))

        def attempt(_):
            try:
                return self.reader.claim(data)
            except link.Refused:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            ok = [answer for answer in pool.map(attempt, range(4)) if answer]
        self.assertEqual(len(ok), 1)
        self.assertNotIn(invitation.split(".")[2],(self.directory/"grants.json").read_text())
        with patch("server_pair.time.time", return_value=time.time()+605):
            with self.assertRaisesRegex(link.Refused, "CONFIRMATION_MISMATCH"):
                self.reader.admin("approve", key=ok[0]["id"], proof=link.fingerprint(ok[0]["certificate"]))

    def test_grant_limit_and_bounded_audit(self):
        grants = [self.reader.admin("invite")["invitation"].split(".")[1] for _ in range(64)]
        with self.assertRaisesRegex(link.Refused, "GRANT_LIMIT"):
            self.reader.admin("invite")
        self.reader.admin("revoke", key=grants[1])
        new = self.reader.admin("invite")["invitation"].split(".")[1]
        keys = {row["id"] for row in self.reader.admin("list")["grants"]}
        self.assertEqual(keys, set(grants) - {grants[1]} | {new})
        with self.reader.transaction() as (_, _, _, record):
            for _ in range(520):
                record("snapshot", new)
        events = self.reader.admin("audit")["events"]
        self.assertEqual(len(events), 512)
        self.assertTrue(all(set(row) == {"id", "action", "at"} and row["id"] == new for row in events))

    def test_profile_drift_and_unsafe_directories_block_access(self):
        self.directory.chmod(0o755)
        with self.assertRaisesRegex(link.Refused,"PRIVATE_DIRECTORY"):
            pair.Reader(self.directory)
        self.directory.chmod(0o700)
        binding = self.directory / "binding.json"
        original = binding.read_bytes()
        link.save(binding, link.encode(dict(self.reader.binding, snapshot="/other")))
        for reader in (self.reader, pair.Reader(self.directory)):
            with self.assertRaisesRegex(link.Refused, "INVALID_BINDING"):
                reader.admin("list")
        link.save(binding, original)
        link.save(self.directory/"profile.json",link.encode(dict(self.profile,port=3000)))
        with self.assertRaisesRegex(link.Refused,"INVALID_BINDING"):
            pair.Reader(self.directory)


class IntegrationTests(Paired):
    def test_bitcoin_extension_is_negotiated_after_authentication(self):
        self.approve(self.claim())
        flags = dict(miner_passes=True, balance=True, balance_history=True)
        reads = dict(indexer="passed", bh="passed", stable=964279, balance_floor=963800, history_floor=963801,
                     enabled=flags, gateway=flags)
        extended = dict(self.doc, schema_version=pair.model.BITCOIN_VERSION, bitcoin_reads=reads)
        pair.model.write_snapshot(self.snapshot, extended)
        self.assertEqual(self.request()["report"]["snapshot"], extended)
        row = self.app.connection.load()
        der = ssl.PEM_cert_to_DER_cert(row["certificate"])
        self.assertEqual(self.reader.access(der)["snapshot"], self.doc)
        self.assertEqual(self.reader.access(der, bitcoin=True)["snapshot"], extended)
        self.reader.validate_sample = lambda raw: self.assertEqual(raw, extended)
        self.assertEqual(self.reader.access(der)["snapshot"], self.doc)

    def test_pair_reboot_revoke_and_repair(self):
        pending = self.claim()
        self.assertEqual(self.reader.admin("list")["grants"][0]["fingerprint"], pending["fingerprint"])
        with self.assertRaisesRegex(link.Refused,"CONFIRMATION_MISMATCH"):
            self.reader.admin("approve", key=pending["id"], proof="0"*64)
        self.assertEqual(self.request()["state"], "pending")
        self.approve(pending)
        active = self.request()
        self.assertEqual(active["report"]["snapshot"], self.doc)
        self.assertEqual(active["scope"], "explorer.snapshot.read")
        self.assertEqual(self.app.connection.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.invitation, self.app.connection.path.read_text())
        self.apps.close()
        self.launch()
        self.assertEqual(self.request()["state"], "active")
        self.reader.admin("revoke", key=pending["id"])
        self.apps.close()
        self.launch()
        revoked = self.request()
        self.assertEqual(revoked["state"], "revoked")
        self.assertNotIn("report", revoked)
        self.assertFalse(self.app.connection.path.exists())
        events = self.reader.admin("audit")["events"]
        self.assertTrue({"claimed","approved","snapshot","revoked"} <= {r["action"] for r in events})
        self.assertNotIn(self.invitation, str(events))
        self.assertEqual(self.request("claim", {"invitation":self.invitation}, expected=409)["error"],
                         "INVITATION_INVALID")
        self.approve(self.claim())
        self.assertEqual(self.request()["state"], "active")

    def test_disconnect_revokes_even_if_client_key_was_copied(self):
        pending = self.claim()
        self.approve(pending)
        row = self.app.connection.load()
        self.request("disconnect", {"id":"wrong"}, expected=409)
        self.assertTrue(self.app.connection.path.is_file())
        self.assertEqual(self.request("disconnect", {"id":pending["id"]})["state"], "unpaired")
        self.assertFalse(self.app.connection.path.exists())
        self.assertEqual(worker.remote(self.profile,link.READ,client=row)["state"], "revoked")
        self.assertEqual(self.reader.admin("audit")["events"][-1]["action"], "disconnected")

    def test_wrong_zone_app_instance_or_port_principal(self):
        for key, value in (("BUCKYOS_APP_DID","did:bns:usdbnode.alice"),
                           ("BUCKYOS_APP_INSTANCE_ID",INSTANCE), ("BUCKYOS_OWNER_USER_ID","bob"),
                           ("BUCKYOS_ZONE_CONFIG",json.dumps({"zone_document":json.dumps(
                               {"hostname":PRINCIPAL["zone"],"id":"did:bns:bob"})}))):
            with self.assertRaisesRegex(Fault,"INSTANCE_MISMATCH"):
                worker.create(("127.0.0.1",0),{**self.env,key:value},self.profile,Path("unused"),self.verify)
        self.request()
        self.verify.assert_called_with(TOKEN,PRINCIPAL["instance"])
        self.verify.side_effect = lambda token, target: target == INSTANCE
        self.request(expected=401)
        self.verify.side_effect = None
        self.verify.return_value = True
        for token, status in ((cookie(exp=0),401),(cookie(sub="bob"),403),
                              (cookie(restricted=True),403),(cookie(principal_kind="app"),403)):
            self.request(headers={"Cookie":"buckyos_session_token="+token},expected=status)
        self.request(headers={"Cookie":""},expected=401)
        self.request(headers={"Cookie":"buckyos_session_token="+TOKEN+"; buckyos_session_token="+TOKEN},expected=401)
        self.request(headers={"Authorization":"Bearer node.read"},expected=400)

    def test_verify_hub_target_and_runtime_dependencies(self):
        with patch.object(http.client, "HTTPConnection") as connection:
            gateway = worker.VerifyHub("gateway")
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.side_effect = lambda size: link.encode({
                "sys": link.parse(connection.return_value.request.call_args.args[2])["sys"], "result": True})
            self.assertTrue(gateway(TOKEN, self.app.instance))
            request = connection.return_value.request.call_args.args
            self.assertEqual(request[:2], ("POST", "/kapi/verify-hub"))
            self.assertEqual(link.parse(request[2])["params"]["expected_target"],
                             {"kind": "app", "app_instance_id": PRINCIPAL["instance"]})
        with self.assertRaisesRegex(Fault, "DATA_DIRECTORY_REQUIRED"):
            worker.Connection(self.profile, Path("."))
        parent = self.home / "unsafe"
        parent.mkdir()
        (parent / "explorer-server").symlink_to(self.home)
        with self.assertRaisesRegex(link.Refused, "PRIVATE_DIRECTORY_REQUIRED"):
            worker.Connection(self.profile, parent)
        self.request()
        body = {"invitation": self.reader.admin("invite")["invitation"]}
        with patch.object(os, "access", return_value=False):
            self.assertEqual(self.request("claim", body, expected=503)["error"], "PAIRING_UNAVAILABLE")
        self.assertEqual(self.reader.admin("list")["grants"][0]["state"], "invited")

    def test_headers_csrf_and_scoped_paths(self):
        for headers in ({"Host":"usdbexplorer.alice.example.test"},{"Origin":"https://other.test"},
                        {"Sec-Fetch-Site":"cross-site"}):
            self.request(headers=headers,expected=403)
        self.request()
        body = {"invitation":self.reader.admin("invite")["invitation"]}
        for update in ({"X-Server-CSRF":"wrong"}, {"Origin":""}):
            self.request("claim",body,update,403)
        self.request("claim",dict(body,scope="node.read"),expected=400)
        for path in ("/rpc", "/node/v1/snapshot", "/client/v1/session", "/api/server/v1/connect",
                     "/api/server/v1/upgrade", "/api/server/v1/snapshot?url=x", "/profile.json", "/main.py",
                     "/connect.js", "/api/faucet/v1/claims"):
            self.assertEqual(self.http("GET", path)[0],404,path)
        self.assertEqual(self.reader.admin("list")["grants"][0]["state"], "invited")

    def test_reader_requires_mtls_and_expected_peer(self):
        other = pair.initialize(self.home/"other","127.0.0.2",28444,"127.0.0.1",self.snapshot,PRINCIPAL)
        with self.assertRaises(ssl.SSLError):
            worker.remote(dict(self.profile,ca=other["ca"]), link.CLAIM, body={})
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=self.profile["ca"])
        for path, status in ((link.READ,401),("/node/v1/snapshot",404),("/rpc",404),(link.BASE+"approve",404)):
            conn = http.client.HTTPSConnection(self.profile["host"],self.profile["port"],context=ctx,timeout=3)
            conn.request("GET",path)
            self.assertEqual(conn.getresponse().status,status)
            conn.close()
        self.assertFalse(self.listener.verify_request(None,("192.168.1.20", 33)))
        self.assertEqual(self.claim()["state"],"pending")
        wrong = self.app.connection.load()
        wrong["certificate"] = (self.home/"other/server.pem").read_text()
        wrong["private"] = (self.home/"other/server.key").read_text()
        with self.assertRaises((ssl.SSLError,OSError,http.client.HTTPException)):
            worker.remote(self.profile,link.READ,client=wrong)

    def test_expiry_and_separate_client_partition(self):
        pending = self.claim()
        self.approve(pending)
        other = dict(self.profile,identity=link.principal(PRINCIPAL["zone"],"did:bns:bob","alice"))
        self.assertIsNone(worker.Connection(other, Path(self.env["BUCKYOS_DATA_DIR"])).load())
        client = self.app.connection.load()
        with patch("server_pair.time.time",return_value=time.time()+86402):
            self.assertEqual(worker.remote(self.profile, link.READ, client=client)["state"], "expired")
            self.assertEqual(self.reader.admin("list")["grants"][0]["state"], "expired")
            self.assertEqual(self.request(headers={"Cookie":"buckyos_session_token="+TOKEN},expected=401)["error"],
                             "LOGIN_REQUIRED")

    def test_stale_or_invalid_snapshots_and_session_revocation_fail_closed(self):
        self.approve(self.claim())
        for age, expected in ((300,"SNAPSHOT_STALE"), (0,"SNAPSHOT_UNAVAILABLE")):
            doc = dict(self.doc, captured_at=int(time.time())-age)
            if not age:
                doc["secret"] = "must-be-hidden"
            self.snapshot.write_bytes(link.encode(doc))
            reply = self.request(expected=503)
            self.assertEqual(reply, {"error":expected})
        self.snapshot.write_bytes(link.encode(self.doc))
        self.verify.side_effect = [True,False]
        self.assertEqual(self.request(expected=401),{"error":"LOGIN_REQUIRED"})

    def test_packaged_worker_starts_without_checkout_or_site_packages(self):
        package = self.home / "start"
        with patch.object(link, "LAN", (ipaddress.ip_network("192.168.0.0/16"),)):
            stage.stage(package, dict(self.profile, host="192.168.20.10"))
        program = ("import main; main.WorkerServer.serve_forever = lambda s: print(s.instance); main.main()")
        proc = subprocess.run([sys.executable,"-B","-S","-c",program], cwd=package/"dist",env=self.env,
                              text=True,capture_output=True,timeout=10)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertIn(PRINCIPAL["instance"],proc.stdout)


@unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "requires Chromium")
class BrowserTests(Paired):
    def test_owner_pairs_reviews_and_loses_access(self):
        from playwright.sync_api import expect, sync_playwright

        def gateway(route):
            req = route.request
            url = urlsplit(req.url)
            self.assertEqual(f"{url.scheme}://{url.netloc}", ORIGIN)
            headers = {k.title(): v for k, v in req.headers.items()
                       if k in ("origin", "content-type", "x-server-csrf", "sec-fetch-site")}
            status, data, fields = self.http(req.method, url.path, headers, req.post_data_buffer)
            route.fulfill(status=status, body=data, headers={k: v for k, v in fields.items()
                          if k.lower() in ("content-type", "content-security-policy", "cache-control")})

        def capture(name):
            if directory := os.environ.get("EXPLORER_SCREENSHOTS"):
                Path(directory).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=Path(directory) / ("server-" + name + ".png"), full_page=True)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["EXPLORER_CHROMIUM"],
                                         args=["--no-sandbox", "--no-proxy-server"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", gateway)
            page.goto(ORIGIN + "/#bfp=desktop")
            expect(page.locator("#invite")).to_be_visible()
            capture("pair")
            invitation = self.reader.admin("invite")["invitation"]
            page.fill("#invite", invitation)
            page.click("#reviewPair")
            expect(page.locator("#fingerprint")).to_be_visible()
            pending = self.reader.admin("list")["grants"][0]
            self.assertEqual(page.inner_text("#fingerprint"), pending["fingerprint"])
            self.assertNotIn(invitation, page.content())
            page.set_viewport_size({"width": 375, "height": 812})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            capture("pending")
            proof = page.query_selector("#fingerprint")
            with page.expect_response(ORIGIN + worker.API + "snapshot"):
                page.click("#reviewPair")
            page.wait_for_function("!document.getElementById('reviewPair').disabled")
            self.assertTrue(proof.evaluate("element => element.isConnected"))
            self.approve(pending)
            expect(page.locator(".hero")).to_be_visible(timeout=10000)
            page.set_viewport_size({"width": 1280, "height": 900})
            for key in ("node", "data", "site", "rpc", "faucet", "system"):
                page.click(f'nav a[href="#{key}"]')
                expect(page.locator('nav [aria-current="page"]')).to_have_attribute("href", "#" + key)
                expect(page.locator("#content")).not_to_be_empty()
            expect(page.locator("#disconnect")).to_be_visible()
            capture("system")
            page.click('nav a[href="#node"]')
            page.locator('[data-help="node.indexer"]').click()
            expect(page.locator("#help")).to_be_visible()
            self.reader.admin("revoke", key=pending["id"])
            page.evaluate("syncPair()")
            expect(page.locator("#login h1")).to_have_text("站点已撤销授权")
            expect(page.locator("#help")).to_be_hidden()
            expect(page.locator("#content")).to_be_empty()
            self.assertFalse(page.evaluate("localStorage.length + sessionStorage.length"))
            page.fill("#invite", self.reader.admin("invite")["invitation"])
            page.click("#reviewPair")
            expect(page.locator("#fingerprint")).to_be_visible()
            page.once("dialog", lambda d: d.accept())
            page.click("#disconnect")
            expect(page.locator("#invite")).to_be_visible()
            self.assertTrue(all(row["state"] == "revoked" for row in self.reader.admin("list")["grants"]))
            self.verify.side_effect = lambda *_: False
            page.reload()
            expect(page.locator("#login p")).to_contain_text("登录已失效")
            self.assertEqual(errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
