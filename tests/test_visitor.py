"""Verify anonymous website routing, projection, private boundaries and an independent client."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import check_visitor
from common.explorer_client import HEAD, POLICY, local_tls, running, source
from source_manager import endpoint, probe

ROOT = Path(__file__).resolve().parents[1]
HOST = "explorer.alice.example.test"
HEAD_PATH = "/api/usdb/v1/overview"
BLOCKS = "/api/v2/blocks?type=block"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


guest = module("guest", "visitor/main.py")
package = module("guest_stage", "deploy/buckyos-visitor/stage.py")


def get(site, path, *, method="GET", host=HOST, scheme="https", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", site.server_port, timeout=18)
    try:
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", host)
        if scheme:
            conn.putheader("X-Forwarded-Proto", scheme)
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        with conn.getresponse() as response:
            return response.status, dict(response.headers), response.read()
    finally:
        conn.close()


class VisitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote, origin = self.enterContext(local_tls(self.root, http=True))
        self.policy = dict(POLICY, origin=origin)
        web = self.root / "web"
        (web / "assets").mkdir(parents=True)
        (web / "index.html").write_text("USDB Explorer")
        (web / "NOTICE.txt").write_text("license")
        (web / "assets/test.js").write_text("main")
        self.site = self.enterContext(running(guest.create(("127.0.0.1", 0), self.policy, web)))

    def test_identity_never_flows_to_site_or_client(self):
        secret = "test-only-sentinel"
        self.remote.data[HEAD_PATH] = dict(HEAD, origin=secret, client_session=secret, bitcoin_version=1,
                                          bitcoin_address_capabilities=dict(version=1, miner_passes=True, balance=True))
        status, headers, body = get(self.site, HEAD_PATH, headers={key: secret for key in
            ("Cookie", "Authorization", "X-Forwarded-For", "X-Server-CSRF", "Cyfs-Original-User")})
        self.assertEqual(status, 200)
        self.assertNotIn(secret, str((headers, body, self.remote.seen)))
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body)["bitcoin_address_capabilities"], {"version": 1, "miner_passes": True})
        self.assertNotIn("bitcoin_version", json.loads(body))
        self.assertEqual([p for p, _ in self.remote.seen], [HEAD_PATH])
        self.assertTrue(set(self.remote.seen[0][1]) <= {"Connection", "Accept-Encoding", "Accept", "Host"})

    def test_denied_before_network(self):
        for path in ("/rpc", "/network.json", "/api/server/v1/snapshot", "/api/faucet/v1/claims",
                     "/api/v1/connections", "/client/v1/session", "/kapi/verify-hub",
                     "/assets/../policy.json", "/web/NOTICE.txt", "/policy.json", "/api/v2/blocks",
                     HEAD_PATH + "?", HEAD_PATH + "?url=http://example.test", BLOCKS + "&type=block",
                     BLOCKS + "&", "/api/v2/blocks/0/transactions", "/api/v2/blocks/0001",
                     "/api/usdb/v1/bitcoin/status", "/api/usdb/v1/bitcoin/addresses/a/balance"):
            with self.subTest(path=path):
                self.assertIn(get(self.site, path)[0], (400, 404))
        for method in ("HEAD", "POST", "PUT", "DELETE", "OPTIONS"):
            self.assertEqual(get(self.site, HEAD_PATH, method=method)[0], 405)
        for opts in (dict(host=HOST + ".other.test"), dict(scheme="http"), dict(scheme=None),
                     dict(headers={"X-Forwarded-Proto": "https"}), dict(headers={"Host": HOST})):
            self.assertEqual(get(self.site, "/", **opts)[0], 403)
        self.assertEqual(get(self.site, HEAD_PATH, headers={"Content-Length": "1"})[0], 400)
        self.assertEqual(self.remote.seen, [])

    def test_routes_round_trip(self):
        for op in ("overview", "blocks", "transactions", "passes", "accounts", "internal-transactions",
                   "block?ref=1", "block?ref=0x" + "a"*64, "transaction?hash=0x" + "2"*64,
                   "address?address=0x" + "a"*40, "address-internal-transactions?address=0x" + "a"*40,
                   "pass?id=" + "a"*64 + "i0", "history?id=" + "1"*64 + "i0&height=2&state=" + "0"*64,
                   "bitcoin?ref=966000", "economics?ref=0x" + "a"*64,
                   "blocks?block_number=1&items_count=5", "trends"):
            with self.subTest(op=op):
                target = source.PREFIX + op
                self.assertEqual(guest.operation(source.request_path(target)[2]), target)

    def test_independent_client_and_failure_recovery(self):
        candidate = dict(self.policy, origin="http://127.0.0.1:" + str(self.site.server_port))
        def transport(host, port, path, *args):
            status, _, body = get(self.site, path)
            self.assertEqual(status, 200, path)
            return json.loads(body)

        original = source.fetch
        with patch.object(source, "fetch", side_effect=lambda h, p, url, *rest:
                          (transport if p == self.site.server_port else original)(h, p, url, *rest)):
            result = probe(candidate, time.monotonic() + 12)
            self.assertEqual(result["head"], HEAD["chain"]["height"])
            client = source.Source(candidate)
            for op in ("accounts", "internal-transactions", "transactions"):
                self.assertTrue(client.read(source.PREFIX + op)["items"])
        with self.assertRaisesRegex(source.Fault, "SOURCE_DENIED"):
            endpoint("https://" + HOST, POLICY["zone"])
        for data, code in (("redirect", 503), (dict(HEAD, network={}), 409), (dict(HEAD, chain={}), 502)):
            self.remote.data[HEAD_PATH] = data
            self.assertEqual(get(self.site, HEAD_PATH)[0], code)
        self.remote.data[HEAD_PATH] = HEAD
        self.assertEqual(get(self.site, HEAD_PATH)[0], 200)

    def test_exhaustion_does_not_forward_or_block_static_content(self):
        with patch.object(self.site, "allow", return_value=False):
            status, headers, _ = get(self.site, BLOCKS)
            self.assertEqual((status, headers["Retry-After"]), (429, "1"))
            self.assertEqual(get(self.site, "/")[0], 200)
        self.assertFalse(self.remote.seen)

    def test_live_check_with_isolated_profile(self):
        zone = "other.example.test"
        host = "explorer." + zone
        self.site.host = host
        self.site.assets["/"] = ("text/html", (
            f'USDB Explorer<meta name="usdb-public-base" content="https://{host}/">').encode())
        original = source.fetch

        def read_site(name, path):
            self.assertEqual(name, host)
            status, _, body = get(self.site, path, host=host)
            return status, body

        def transport(name, port, path, *rest):
            if name != host:
                self.assertEqual(name, "127.0.0.1")
                return original(name, port, path, *rest)
            self.assertEqual(port, 443)
            status, body = read_site(name, path)
            self.assertEqual(status, 200)
            return json.loads(body)

        with patch.object(check_visitor, "website", read_site), patch.object(source, "fetch", transport):
            result = check_visitor.check(zone)
            self.assertEqual(result["head"], HEAD["chain"]["height"])
            self.assertGreater(result["rows"]["blocks"], 0)
            self.site.assets["/rpc"] = ("text/plain", b"unexpected")
            with self.assertRaisesRegex(source.Fault, "UNEXPECTED_ROUTE"):
                check_visitor.check(zone)
        with self.assertRaisesRegex(source.Fault, "BAD_ZONE"):
            check_visitor.check("https://example.test")

    def test_staging_rejects_implicit_lan_and_zone_recursion(self):
        for upstream in ("http://192.168.0.10:28080", "https://" + HOST, "http://127.0.0.1:28080"):
            with self.assertRaises(source.Fault):
                package.stage(self.root / "out", POLICY["zone"], POLICY["zone_id"], "alice", upstream)
        self.assertFalse((self.root / "out").exists())


@unittest.skipUnless(os.getenv("EXPLORER_CHROMIUM"), "Build website and configure EXPLORER_CHROMIUM")
class BrowserTests(unittest.TestCase):
    def test_anonymous_website(self):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            root = Path(tmp)
            candidate = root / "site"
            package.stage(candidate, POLICY["zone"], POLICY["zone_id"], "alice",
                          "http://192.168.0.10:28080", allow_lan_http=True)
            meta = json.loads((candidate / "dapp_meta/app.json").read_bytes())
            self.assertEqual(meta["permissions"], [])
            self.assertTrue(meta["service_config_tips"]["service_endpoints"]["www"]["expose"]["allow_guest"])
            web = candidate / "dist/web"
            browser = playwright.chromium.launch(executable_path=os.getenv("EXPLORER_CHROMIUM"))
            try:
                with local_tls(root, http=True) as (_, upstream), running(guest.create(
                        ("127.0.0.1", 0), dict(POLICY, origin=upstream), web)) as site:
                    page = browser.new_page()
                    page.set_default_timeout(10000)
                    paths = []
                    def visit(route):
                        u = urlsplit(route.request.url)
                        if u.hostname != HOST:
                            return route.abort()
                        path = u.path + ("?" + u.query if u.query else "")
                        paths.append(path)
                        status, headers, body = get(site, path)
                        route.fulfill(status=status, headers=headers, body=body)
                    page.route("**/*", visit)
                    page.goto("https://" + HOST + "/")
                    page.locator(".hero-content").wait_for()
                    self.assertIn(HOST, page.locator("footer").inner_text())
                    self.assertEqual(page.locator(".portals").count(), 0)
                    for path, key in (("accounts", "accounts"), ("internal-transactions", "calls")):
                        page.evaluate("path=>location.hash='#/usdb-testnet-v1/'+path", path)
                        page.locator("table." + key + " tbody tr").first.wait_for()
                    self.assertEqual(page.locator("meta[name=usdb-public-base]").get_attribute("content"),
                                     "https://" + HOST + "/")
                    self.assertFalse(any(p.startswith(("/rpc", "/client/", "/api/server/", "/api/faucet/")) for p in paths))
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
