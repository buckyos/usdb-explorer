"""Explorer Worker contract tests. All integration traffic stays on loopback."""

from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from common.explorer_client import (
    ADDRESS, BLOCK, HASH, HEAD, HOST, INSTANCE, NETWORK, POLICY, ROOT, TX, ZONE,
    cookie, local_tls, running, source,
)
import main as worker

PREFIX = source.PREFIX


class PolicyTest(unittest.TestCase):
    def test_runtime(self):
        env = dict(BUCKYOS_ZONE_CONFIG=json.dumps(dict(zone_document=json.dumps(
            {"hostname": ZONE, "id": POLICY["zone_id"]}))), BUCKYOS_OWNER_USER_ID="alice",
            BUCKYOS_APP_DID="did:bns:usdbexplorer.alice", BUCKYOS_APP_INSTANCE_ID=INSTANCE)
        self.assertEqual(worker.runtime(env, POLICY), INSTANCE)
        for key in ("BUCKYOS_APP_DID", "BUCKYOS_APP_INSTANCE_ID", "BUCKYOS_OWNER_USER_ID"):
            with self.assertRaisesRegex(source.Fault, "INSTANCE_MISMATCH"):
                worker.runtime({**env, key: "other"}, POLICY)
        for key in ("zone_id", "zone"):
            with self.assertRaisesRegex(source.Fault, "INSTANCE_MISMATCH"):
                worker.runtime(env, {**POLICY, key: "other"})

    def test_approved_origin(self):
        self.assertEqual(source.origin("https://explorer.example.test:28443"), ("explorer.example.test", 28443))
        for value in ("https://127.0.0.1", "https://[::1]", "https://user@demo.example.test",
                      "http://one.example", "https://one.example/path", "https://one.example?x=1",
                      "https://one.example#fragment", "https://one.example:0"):
            with self.subTest(origin=value), self.assertRaises((source.Fault, ValueError)):
                source.origin(value)
        for ip in ("10.0.0.1", "127.0.0.1", "::1", "::ffff:127.0.0.1", "169.254.169.254", "ff02::1"):
            replies = [(0, 0, 0, "", ("1.1.1.1", 443)), (0, 0, 0, "", (ip, 443))]
            with patch.object(socket, "getaddrinfo", return_value=replies), self.assertRaises(source.Fault):
                source.public_ips("example.test", 443)

    def test_targets(self):
        for path in ("overview?foo=1", "blocks?type=invalid", "transactions?filter=pending",
                     "transaction?hash=" + TX + "&url=x", "block?ref=-1", "block?ref=00", "block?ref=1?",
                     "block?ref=" + str(2**64), "../rpc", "%2f", "address?address=" + ADDRESS + "#"):
            with self.subTest(path=path), self.assertRaises(source.Fault):
                source.request_path(PREFIX + path)
        self.assertEqual(source.request_path(PREFIX + "block?ref=0")[-1], "/api/v2/blocks/0")

    def test_verify_hub_binding(self):
        with patch.object(http.client, "HTTPConnection") as connection, patch.object(worker.secrets, "randbelow", return_value=42):
            verifier = worker.VerifyHub("gateway")
            reply = connection.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b'{"sys":[42],"result":true}'
            self.assertTrue(verifier("test-token", INSTANCE))
            request = connection.return_value.request.call_args.args
            self.assertEqual(request[:2], ("POST", "/kapi/verify-hub"))
            self.assertEqual(json.loads(request[2])["params"]["expected_target"],
                             {"kind": "app", "app_instance_id": INSTANCE})
            reply.read.return_value = b'{"sys":[99],"result":true}'
            with self.assertRaisesRegex(source.Fault, "AUTH_UNAVAILABLE"):
                verifier("token", INSTANCE)
            reply.read.return_value = b'{"sys":[42],"result":true,"error":"failed"}'
            self.assertFalse(verifier("token", INSTANCE))

    def test_bad_data(self):
        with self.assertRaises(ValueError):
            source.parse('{"height":"0","height":"1"}')
        for value in (True, -1, 1.1, "00", str(2**256)):
            with self.assertRaises(source.Fault):
                source.decimal(value, 256)
        for invalid in ({"schema_version": "v2"}, {"network": {**NETWORK, "chain_id": 1}},
                        {"indexer": {**HEAD["indexer"], "query_ready": False}},
                        {"explorer": {**HEAD["explorer"], "hash": TX}}):
            with self.assertRaises(source.Fault):
                source.overview({**HEAD, **invalid}, NETWORK)

    def test_inflight_read_cannot_cross_identity_failure(self):
        client = source.Source(POLICY)

        def fixture(*_):
            with patch.object(source, "fetch", return_value={**HEAD, "network": {}}):
                with self.assertRaisesRegex(source.Fault, "NETWORK_MISMATCH"):
                    client.read(PREFIX + "overview")
            return {"items": [BLOCK]}

        with patch.object(source, "fetch", return_value=HEAD):
            client.read(PREFIX + "overview")
        with patch.object(source, "fetch", side_effect=fixture), self.assertRaisesRegex(source.Fault, "RECHECK_HEAD"):
            client.read(PREFIX + "blocks")


@unittest.skipUnless(os.environ.get("EXPLORER_WORKER_INTEGRATION") == "1", "opt in to local TLS tests")
class IntegrationTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.upstream, self.origin = stack.enter_context(local_tls(tmp))
        self.verify = Mock(return_value=True)
        (tmp / "index.html").write_text("Explorer")
        web = ROOT / "web/dist-buckyos"
        server = worker.create(("127.0.0.1", 0), {**POLICY, "origin": self.origin},
                               INSTANCE, self.verify, web if web.is_dir() else tmp)
        self.app = stack.enter_context(running(server))
        self.cookie = cookie()

    def call(self, path="overview", method="GET", headers=None):
        target = path if path.startswith("/") else PREFIX + path
        defaults = {"Host": HOST, "Cookie": worker.SESSION + self.cookie}
        conn = http.client.HTTPConnection(*self.app.server_address, timeout=5)
        try:
            conn.request(method, target, headers={**defaults, **(headers or {})})
            response = conn.getresponse()
            self.assertIsNone(response.getheader("Set-Cookie"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_authentication(self):
        self.assertEqual(self.call("/client/v1/session")[1]["source"], self.origin)
        self.verify.assert_called_with(self.cookie, INSTANCE)
        for headers, status in (({"Cookie": ""}, 401), ({"Host": "direct.test"}, 403),
                                ({"Origin": "https://other.example.test"}, 403),
                                ({"Sec-Fetch-Site": "cross-site"}, 403),
                                ({"Cookie": worker.SESSION + self.cookie + "; " + worker.SESSION + self.cookie}, 401),
                                ({"Cookie": worker.SESSION + cookie(sub="bob")}, 403),
                                ({"Cookie": worker.SESSION + cookie(exp=0)}, 401),
                                ({"Cookie": worker.SESSION + cookie(restricted=True)}, 403)):
            self.assertEqual(self.call(headers=headers)[0], status)
        self.verify.return_value = False
        self.assertEqual(self.call()[0], 401)
        self.assertFalse(self.upstream.seen)

    def test_contract_and_privacy(self):
        for path in ("overview", "blocks", "transactions", "block?ref=154516",
                     "block?ref=" + HASH, "transaction?hash=" + TX, "address?address=" + ADDRESS):
            status, data = self.call(path, headers={"Authorization": "test", "Referer": "private"})
            self.assertEqual(status, 200, (path, data))
        self.assertEqual(data, {"hash": ADDRESS, "coin_balance": "9007199254740993000000000001"})
        for path, headers in self.upstream.seen:
            self.assertIn(path, self.upstream.data)
            self.assertTrue(set(headers) <= {"Host", "Accept", "Accept-Encoding", "Connection"})
        self.verify.side_effect = [True, False]
        self.assertEqual(self.call("blocks"), (401, {"error": {"code": "LOGIN_REQUIRED", "retryable": False}}))

    def test_denied_routes(self):
        for path in ("/rpc", "/api/faucet/v1/claims", "/policy.json", "/main.py", "/../policy.json",
                     "/client/v1/other/overview", "blocks?url=https://example.test", "address?address=bad"):
            self.assertIn(self.call(path)[0], (400, 404))
        for method in ("POST", "PUT", "DELETE", "OPTIONS"):
            self.assertEqual(self.call(method=method)[0], 405)
        self.assertFalse(self.upstream.seen)
        self.app.tokens = 0
        self.assertEqual(self.call()[0], 429)

    def test_source_validation(self):
        self.upstream.data["/api/v2/blocks/" + HASH] = {**BLOCK, "hash": TX}
        self.assertEqual(self.call("block?ref=" + HASH)[0], 502)
        self.upstream.data["/api/v2/blocks?type=block"] = "redirect"
        self.assertEqual(self.call("blocks")[0], 503)
        self.assertEqual(self.upstream.seen[-1][0], "/api/v2/blocks?type=block")
        self.upstream.data["/api/usdb/v1/overview"] = {**HEAD, "network": {**NETWORK, "genesis_hash": HASH}}
        self.assertEqual(self.call()[0], 409)
        self.assertEqual(self.call("transactions")[0], 409)
        self.assertEqual(self.upstream.seen[-1][0], "/api/usdb/v1/overview")
        with self.assertRaisesRegex(source.Fault, "SOURCE_UNAVAILABLE"):
            source.fetch("other.example.test", self.upstream.server_port, "/api/usdb/v1/overview")

    @unittest.skipUnless(os.getenv("EXPLORER_SCRIPT_ARCHIVE"), "requires the script archive from pikg build")
    def test_isolated_worker_startup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with tarfile.open(os.environ["EXPLORER_SCRIPT_ARCHIVE"]) as archive:
                archive.extractall(root, filter="data")
            policy = source.parse((root / "policy.json").read_bytes())
            self.assertEqual(policy["network"], NETWORK)
            self.assertFalse(list(root.rglob("*.key")))
            for name in ("main.py", "source.py"):
                self.assertEqual((root / name).read_bytes(), (ROOT / "worker" / name).read_bytes())
            owner = policy["owner"]
            zone = json.dumps(dict(hostname=policy["zone"], id=policy["zone_id"]))
            env = dict(BUCKYOS_SERVICE_PORT="0", BUCKYOS_HOST_GATEWAY="127.0.0.1",
                       BUCKYOS_ZONE_CONFIG=json.dumps(dict(zone_document=zone)),
                       BUCKYOS_OWNER_USER_ID=owner, BUCKYOS_APP_DID=f"did:bns:usdbexplorer.{owner}",
                       BUCKYOS_APP_INSTANCE_ID=f"usdbexplorer.{owner}.bns.did@{owner}")
            # Run with no checkout, environment credentials or site packages.
            program = ("import main; main.Server.serve_forever = lambda server: "
                       "print(len(server.assets['/'][1])); main.main()")
            output = subprocess.check_output([sys.executable, "-B", "-S", "-c", program],
                                             env=env, cwd=root, timeout=5, text=True)
            self.assertIn("Worker ready", output)
            self.assertGreater(int(output.splitlines()[-1]), 0)

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_desktop_and_web(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=os.environ["EXPLORER_CHROMIUM"], timeout=10000)
            try:
                for mode in ("app", "website"):
                    self.review(browser, mode)
            finally:
                browser.close()

    def review(self, browser, mode):
        page = browser.new_page(viewport={"width": 538, "height": 346})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        base = "https://" + HOST
        page.context.add_cookies([dict(name=worker.SESSION[:-1], value=self.cookie, url=base)])

        def proxy(route):
            request = route.request
            self.assertEqual(request.method, "GET")
            if request.url == f"https://desktop.{ZONE}/":
                route.fulfill(content_type="text/html", body=f'<iframe width="538" height="346" src="{base}/"></iframe>')
                return
            self.assertTrue(request.url.startswith(base + "/"))
            path = request.url[len(base):]
            if mode == "app":
                self.assertFalse(path.startswith("/api/"))
                conn = http.client.HTTPConnection(*self.app.server_address, timeout=4)
                try:
                    conn.request("GET", path, headers={**request.all_headers(), "host": HOST})
                    response = conn.getresponse()
                    route.fulfill(status=response.status, body=response.read(), headers=dict(response.getheaders()))
                finally:
                    conn.close()
            elif path.startswith("/api/"):
                self.assertNotIn("cookie", request.all_headers())
                payload = self.upstream.data.get(path)
                route.fulfill(status=200 if payload else 404, json=payload or {})
            else:
                self.assertTrue(path.startswith("/assets/") or path == "/")
                route.fulfill(path=ROOT / "web/dist" / ("index.html" if path == "/" else path[1:]))

        page.route("**/*", proxy)
        page.goto(base + "/")
        page.locator(".row").filter(has_text="1.000000000000000001 USDB").wait_for()
        self.assertNotIn("模拟", page.locator("body").inner_text())
        for width in (320, 390, 538, 960, 1280):
            page.set_viewport_size({"width": width, "height": 346 if width == 538 else 850})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        if folder := os.getenv("EXPLORER_SCREENSHOTS"):
            page.screenshot(path=str(Path(folder) / f"{mode}.png"), full_page=True)
        page.locator("input").fill(TX)
        page.locator("input").press("Enter")
        page.get_by_text("交易详情", exact=True).wait_for()
        page.get_by_text(ADDRESS, exact=True).click()
        page.get_by_text("9,007,199,254.740993000000000001 USDB", exact=True).wait_for()
        if mode == "app":
            page.goto(f"https://desktop.{ZONE}/")
            frame = page.frame_locator("iframe")
            frame.get_by_text("探索 USDB 网络", exact=True).wait_for()
            self.assertLess(frame.locator("input").evaluate("el => el.getBoundingClientRect().bottom"), 346)
            self.upstream.data["/api/usdb/v1/overview"] = {**HEAD, "explorer": {**HEAD["explorer"], "hash": TX}}
            frame.get_by_text("刷新", exact=True).click()
            frame.get_by_text("同一高度的区块哈希不一致，已暂停展示。", exact=True).wait_for()
            self.assertNotIn("154,516", frame.locator("body").inner_text())
            self.upstream.data["/api/usdb/v1/overview"] = HEAD
            frame.get_by_text("重新查询", exact=True).click()
            frame.get_by_text("探索 USDB 网络", exact=True).wait_for()
            self.verify.return_value = False
            frame.get_by_text("刷新", exact=True).click()
            frame.get_by_text("BuckyOS 会话已失效，请从桌面重新登录后再试。", exact=True).wait_for()
            self.assertNotIn("154,516", frame.locator("body").inner_text())
            self.verify.return_value = True
        page.close()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
