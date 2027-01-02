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
from common.explorer_client import (
    ADDRESS_API, ANCHORS, ANCHOR_ROWS, BTC_ADDRESS, BTC_API, BTC_HASH, BTC_PAGE, ECONOMICS, HASH, HEAD,
    HISTORY, PASS, POLICY, STATE, TIME, activity_records, address_records, local_tls, running, source,
)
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
        self.assertEqual(json.loads(body)["bitcoin_address_capabilities"], {
            "version": 1, "miner_passes": True, "balance": True, "balance_history": False})
        self.assertNotIn("bitcoin_version", json.loads(body))
        self.assertEqual([p for p, _ in self.remote.seen], [HEAD_PATH])
        self.assertTrue(set(self.remote.seen[0][1]) <= {"Connection", "Accept-Encoding", "Accept", "Host"})

    def test_denied_before_network(self):
        for path in ("/rpc", "/network.json", "/api/server/v1/snapshot", "/api/faucet/v1/claims",
                     "/api/v1/connections", "/client/v1/session", "/kapi/verify-hub",
                     "/assets/../policy.json", "/web/NOTICE.txt", "/policy.json", "/api/v2/blocks",
                     HEAD_PATH + "?", HEAD_PATH + "?url=http://example.test", BLOCKS + "&type=block",
                     BLOCKS + "&", "/api/v2/blocks/0/transactions", "/api/v2/blocks/0001",
                     "/api/usdb/v1/bitcoin/status", "/api/usdb/v1/bitcoin/addresses/a/balance",
                     BTC_API.rstrip("/"), "/api/usdb/v1/bitcoin/block/967957", "/api/usdb/v1/bitcoin/stats",
                     ADDRESS_API + "utxos", ADDRESS_API + "transactions", ADDRESS_API + "mempool",
                     ADDRESS_API + "balance?height=1", ADDRESS_API + "history?height=1&window=144",
                     ADDRESS_API + "history?height=1&commit=" + "1"*64 + "&window=145",
                     ADDRESS_API + "history?height=1&commit=" + "1"*64 + "&window=144&height=1"):
            with self.subTest(path=path):
                self.assertIn(get(self.site, path)[0], (400, 404))
        for method in ("HEAD", "POST", "PUT", "DELETE", "OPTIONS"):
            self.assertEqual(get(self.site, HEAD_PATH, method=method)[0], 405)
        for opts in (dict(host=HOST + ".other.test"), dict(scheme="http"), dict(scheme=None),
                     dict(headers={"X-Forwarded-Proto": "https"}), dict(headers={"Host": HOST})):
            self.assertEqual(get(self.site, "/", **opts)[0], 403)
        self.assertEqual(get(self.site, HEAD_PATH, headers={"Content-Length": "1"})[0], 400)
        self.assertEqual(self.remote.seen, [])

    def test_bitcoin_read_boundaries(self):
        self.remote.data.update(activity_records())
        head = json.loads(get(self.site, HEAD_PATH)[2])
        self.assertEqual(head["bitcoin_address_capabilities"], {
            "version": 1, "miner_passes": True, "balance": True, "balance_history": True})
        self.assertTrue({"bitcoin_version", "bitcoin_stats_version"}.isdisjoint(head))
        for path in (ADDRESS_API + "passes", ADDRESS_API + "balance", BTC_API + BTC_HASH):
            self.assertEqual(get(self.site, path)[0], 200)
        path = ADDRESS_API + "history?height=967961&commit=" + "2"*64 + "&window="
        for window, buckets in (("144", 24), ("1008", 4)):
            target = path + window
            self.remote.data[target]["private"] = "never-forward"
            status, _, body = get(self.site, target)
            self.assertEqual(status, 200)
            self.assertNotIn(b"never-forward", body)
            self.assertEqual(len(json.loads(body)["buckets"]), buckets)
        self.remote.data[path + "144"]["commit"] = "1"*64
        self.assertEqual(get(self.site, path + "144")[0], 409)
        self.remote.data[HEAD_PATH] = dict(HEAD, bitcoin_address_capabilities=dict(version=1, balance_history=True))
        self.assertFalse(json.loads(get(self.site, HEAD_PATH)[2])["bitcoin_address_capabilities"]["balance_history"])
        self.remote.seen.clear()
        self.assertEqual(get(self.site, path + "144")[0], 503)
        self.assertEqual(get(self.site, ADDRESS_API + "balance")[0], 503)
        self.assertFalse(self.remote.seen)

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
            self.assertNotIn("bitcoin", result)
            self.remote.data.update(address_records())
            self.site.tokens = 24
            result = check_visitor.check(zone, require_anchor_tip=True)
            self.assertEqual(result["bitcoin"]["buckets"], {"144": 24, "1008": 4})
            self.assertEqual(result["bitcoin"]["reverse"], "verified")
            self.assertEqual(result["bitcoin"]["economics"], "verified")
            self.assertNotIn(BTC_ADDRESS, str(result))
            self.assertNotIn(PASS, str(result))
            self.site.assets["/rpc"] = ("text/plain", b"unexpected")
            with self.assertRaisesRegex(source.Fault, "UNEXPECTED_ROUTE"):
                check_visitor.check(zone)
        with self.assertRaisesRegex(source.Fault, "BAD_ZONE"):
            check_visitor.check("https://example.test")

    def test_anchor_tip_needs_the_sampled_row_and_matching_economics(self):
        def read(op):
            if op.startswith("bitcoin?"):
                return BTC_PAGE
            return {"economics": {
                "block_number": ANCHORS["latest"]["height"], "parent_hash": ANCHORS["latest"]["parent_hash"],
                "selector": dict(STATE, pass_id=PASS, btc_anchor_age_blocks=0)}}

        for expected, changes in (
                ("ANCHOR_TIP_PENDING", {"status": "backfilling"}),
                ("ANCHOR_BINDING_PENDING", {"bitcoin_hash": None}),
                ("STATE_CHANGED", {"latest": dict(ANCHORS["latest"], age=2)}),
                ("STATE_CHANGED", {})):
            with self.assertRaisesRegex(source.Fault, expected):
                check_visitor.anchor_read(read, dict(HEAD, anchors=dict(ANCHORS, **changes)), require_tip=True)
        old = ANCHOR_ROWS[-1]
        covered = dict(ANCHORS, latest=old, coverage=dict(through=old["height"], head=old["height"], hash=old["hash"]))
        view = dict(HEAD, anchors=covered, chain=dict(height=old["height"]))
        self.assertEqual(check_visitor.anchor_read(read, view, require_tip=False)["reverse"], "moved")
        with self.assertRaisesRegex(source.Fault, "ANCHOR_SAMPLE_MOVED"):
            check_visitor.anchor_read(read, view, require_tip=True)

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
                with local_tls(root, http=True) as (remote, upstream), running(guest.create(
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
                    self.review_bitcoin(page, remote, site, paths)
                    self.assertFalse(any(p.startswith(("/rpc", "/client/", "/api/server/", "/api/faucet/")) for p in paths))
            finally:
                browser.close()

    def review_bitcoin(self, page, remote, site, paths):
        def visible(label):
            page.get_by_text(label, exact=True).first.wait_for()

        def check_layout(name):
            for width in (1280, 320):
                page.set_viewport_size({"width": width, "height": 900})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                if folder := os.environ.get("EXPLORER_SCREENSHOTS"):
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(Path(folder) / f"guest-{name}-{width}.png"), full_page=True)

        base = "https://" + HOST + "/#/usdb-testnet-v1/"
        start = len(paths)
        page.goto(base + "bitcoin")
        visible("未启用")
        self.assertEqual([p for p in paths[start:] if p.startswith("/api/")], [HEAD_PATH])
        self.assertNotIn("BTC 查引用", page.locator("main").inner_text())
        remote.data.update(address_records())
        head = remote.data[HEAD_PATH]
        head["anchors"] = dict(status="backfilling", updated_at=TIME,
                               coverage=dict(through="0", head=HEAD["chain"]["height"], hash=HEAD["network"]["genesis_hash"]))
        page.get_by_text("刷新", exact=True).click()
        visible("回填中")
        self.assertNotIn("0 个区块", page.locator("main").inner_text())
        self.assertNotIn(ECONOMICS, paths)
        check_layout("backfill")
        start = len(paths)
        page.get_by_text("核对最新已索引区块", exact=True).click()
        visible("单块核对结果")
        visible("低于 BH 稳定高度 4 块")
        self.assertEqual([p for p in paths[start:] if p.startswith("/api/")],
                         [HEAD_PATH, "/api/v2/blocks/" + HASH, ECONOMICS, HISTORY])
        check_layout("single")
        page.get_by_text("查看地址", exact=True).click()
        page.locator(".balance-detail").wait_for()
        visible("1.23456789 BTC")
        self.assertIn(BTC_ADDRESS + "/967957/" + STATE["system_state_id"], page.url)
        self.assertEqual(page.locator(".balance-plot button").count(), 24)
        self.assertIn("#967,799 – #967,961", page.locator("main").inner_text())
        self.assertIn("#967,800 – #967,961", page.locator("main").inner_text())
        check_layout("balance")
        page.get_by_text("1008 块", exact=True).click()
        page.get_by_text("历史已裁剪", exact=False).wait_for()
        self.assertEqual(page.locator(".balance-plot button").count(), 4)
        page.get_by_text("下一页", exact=False).click()
        visible("第一页")
        self.assertTrue(page.url.endswith("?cursor=1"))
        site.tokens = 24
        page.evaluate("navigator.clipboard.writeText = async value => {window.copied = value}")
        page.get_by_role("button", name="复制公开链接").click()
        self.assertEqual(page.evaluate("window.copied"), page.url.split("?")[0])
        self.review_recovery(page, remote)
        site.tokens = 24
        head["anchors"] = {key: value for key, value in ANCHORS.items() if key != "tip"}
        remote.data[BTC_API + BTC_HASH] = {key: value for key, value in BTC_PAGE.items() if key != "header"}
        page.goto(base + "bitcoin")
        visible("已追上")
        self.assertIn("27 个区块", page.locator("main").inner_text())
        self.assertIn("Bitcoin 链头\n未提供", page.locator("main").inner_text())
        check_layout("ready")
        page.get_by_text("BTC #967,957", exact=True).click()
        visible("27 个区块")
        page.get_by_text("核对本块锚点", exact=True).first.wait_for()
        self.assertTrue(page.url.endswith("/btc/" + BTC_HASH))
        page.locator('a[title="' + PASS + '"]').first.click()
        visible("查看地址")
        self.assertIn("/pass/" + PASS + "/967957/" + STATE["system_state_id"], page.url)
        self.assertFalse(any(path.endswith(("/utxos", "/mempool", "/stats", "/status")) for path in paths))
        self.review_coverage(page, remote, base)

    def review_recovery(self, page, remote):
        data = remote.data
        history = next(path for path in data if path.startswith(ADDRESS_API + "history?") and path.endswith("=144"))
        stale = dict(data[history], commit="8"*64)
        with patch.dict(data, {history: stale}):
            page.goto(page.evaluate("window.copied"))
            page.get_by_text("历史状态不匹配", exact=False).wait_for()
            self.assertFalse(page.locator(".balance-plot").count())
            self.assertIn("1.23456789 BTC", page.locator("main").inner_text())
        with patch.dict(data, {HEAD_PATH: "redirect"}):
            page.get_by_text("刷新", exact=True).click()
            page.get_by_text("暂时无法连接数据源", exact=False).wait_for()
            self.assertNotIn("1.23456789 BTC", page.locator("main").inner_text())
        page.get_by_text("重新查询", exact=True).click()
        page.locator(".balance-detail").wait_for()

    def review_coverage(self, page, remote, base):
        # Only an independently verified Bitcoin header can establish an empty reference set.
        ref, digest = "967958", "e"*64
        target = BTC_API + digest
        remote.data[target] = (404, {"error": {"code": "ANCHOR_NOT_FOUND"}})
        page.goto(base + "btc/" + digest)
        page.get_by_text("当前索引未找到已核对的关联", exact=False).wait_for()
        self.assertNotIn("0 个区块", page.locator("main").inner_text())
        remote.data[target] = dict(schema_version=source.SCHEMA, btc_height=int(ref), bitcoin_hash=digest,
                                   header=dict(BTC_PAGE["header"], hash=digest, height=int(ref)),
                                   coverage=dict(through="10", head=HEAD["chain"]["height"], hash="0x"+"7"*64),
                                   references="0", first=None, last=None, items=[])
        page.get_by_text("重新查询", exact=True).click()
        page.get_by_text("回填范围内尚未找到引用", exact=False).wait_for()
        self.assertNotIn("0 个区块", page.locator("main").inner_text())
        remote.data[target]["coverage"] = ANCHORS["coverage"]
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("已覆盖的 USDB 区块中暂无引用", exact=True).wait_for()
        self.assertIn("0 个区块", page.locator("main").inner_text())


if __name__ == "__main__":
    unittest.main()
