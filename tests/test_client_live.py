"""Explicit, read-only acceptance against an operator-selected Explorer. No node admin access."""

from datetime import datetime
import http.client
import json
import math
import os
from pathlib import Path
import time
import unittest
from urllib.parse import urlencode, urlsplit

from common.explorer_client import ROOT, running
from common.live_explorer import BASE, CATALOG, NETWORK, PREFIX, Live, preview, source

ORIGIN = os.getenv("EXPLORER_LIVE_ORIGIN")
CHROME = os.getenv("EXPLORER_CHROMIUM")
SAMPLE = os.getenv("EXPLORER_LIVE_SAMPLE")
TRANSFER = os.getenv("EXPLORER_LIVE_TRANSFER")
OUT = os.getenv("EXPLORER_SCREENSHOTS")
POLICY = dict(network=NETWORK, registry=CATALOG["btc_activation_registry_id"])


def amount(value):
    whole, part = divmod(int(value), 10**18)
    return f"{whole:,}.{part:018}".rstrip("0").rstrip(".") + " USDB"


class RecordedTestnet(unittest.TestCase):
    """Use only the redacted public projection, even after the temporary chain resets."""

    def test_historical_response(self):
        sample = source.parse((ROOT / "tests/fixtures/client-testnet-v1.json").read_bytes())
        network = sample["network"]
        self.assertEqual(network["chain_id"], "202610030")
        self.assertEqual(network["genesis_hash"],
                         "0xb0b6ebc9a6c2e051855c2d61dff9a51635ea1db09c898a3c0126e27b9e779314")
        block = source.record("block", sample["block"])
        tx = source.record("transaction", sample["transaction"])
        self.assertEqual(tx["block_number"], block["height"])
        self.assertEqual(tx["gas_used"], block["gas_used"])
        self.assertEqual(int(tx["fee"]["value"]), int(tx["gas_price"]) * int(tx["gas_used"]))
        historical = dict(network=network, registry=sample["economics"]["selector"]["activation_registry_id"])
        econ = source.economics(dict(schema_version=source.SCHEMA, economics=sample["economics"]),
                                block["hash"], historical)["economics"]
        self.assertEqual(econ["amounts"]["fees_atoms"], tx["fee"]["value"])
        self.assertEqual(econ["selector"]["btc_height"], 975283)
        self.assertEqual(amount(tx["fee"]["value"]), "0.000163185001142295 USDB")

        raw = sample["anchors"]
        index = source.anchor_summary(raw, network, {"height": raw["coverage"]["head"]})
        first = source.anchor_row(sample["first_reference"], network)
        self.assertEqual(first["parent_hash"], network["genesis_hash"])
        group = index["recent"][-1]
        self.assertEqual(group["btc_height"], first["btc_height"])
        upper = int(group["last"])
        for page in sample["references"]:
            self.assertEqual((page["first"], page["last"]), (group["first"], group["last"]))
            self.assertEqual(int(page["references"]), int(group["last"]) - int(group["first"]) + 1)
            self.assertEqual(int(page["top"]), upper)
            upper -= page["rows"]
            self.assertEqual(int(page["bottom"]), upper + 1)
        self.assertEqual(upper + 1, int(first["height"]))
        query = urlencode(dict(height=first["btc_height"], state=first["system_state_id"]))
        events = source.event_page(sample["events"], first["pass_id"], "/history?" + query, network)
        self.assertEqual(events["snapshot_id"], first["snapshot_id"])
        self.assertEqual(events["items"][0]["event_type"], "mint")


@unittest.skipUnless(ORIGIN, "requires a designated live Explorer")
@unittest.skipUnless(os.getenv("EXPLORER_LIVE_TRENDS") == "1", "requires an enabled trend sampler")
class LiveTrends(unittest.TestCase):
    def test_trends(self):
        # A quiet testnet may have no transactions, so this check is independent of LiveExplorer.
        live = Live(ORIGIN)
        data = live.read("/api/usdb/v1/trends")
        head = live.head()
        page = source.trend_page(data, head["chain"], head["explorer"], NETWORK)
        self.assertGreaterEqual(len(page["items"]), 2)
        latest = page["items"][0]
        report = source.economics(live.read("/api/usdb/v1/blocks/" + latest["hash"] + "/economics"),
                                  latest["hash"], POLICY)["economics"]
        self.assertEqual(latest["amounts"], report["amounts"])
        self.assertEqual(latest["height"], report["block_number"])
        self.assertEqual(latest["transactions"], len(report["transactions"]))
        self.assertEqual(latest["failed"], sum(tx["status"] == 0 for tx in report["transactions"]))
        self.assertEqual(int(latest["gas_used"]), sum(int(tx["gas_used"]) for tx in report["transactions"]))


@unittest.skipUnless(ORIGIN, "requires a designated live Explorer")
@unittest.skipUnless(os.getenv("EXPLORER_LIVE_BTC_ADDRESS"), "requires a designated mainnet address")
class LiveBitcoinAddress(unittest.TestCase):
    def test_address(self):
        live = Live(ORIGIN)
        address = os.environ["EXPLORER_LIVE_BTC_ADDRESS"]
        caps = live.head().get("bitcoin_address_capabilities", {})
        self.assertTrue(any(caps.get(key) for _, key in source.ADDRESS_OPS.values() if key != "balance_history"))
        scripts = set()

        def query(op, **params):
            args = source.request_path(source.PREFIX + op + "?" + urlencode(dict(address=address, **params)))
            data = source.address_page(*args, live.read(args[2]), NETWORK)
            scripts.add(data["script_hash"])
            return data

        if caps.get("miner_passes"):
            owner = query("btc-owner")
            pin = dict(height=owner["btc_height"], state=owner["system_state_id"])
            self.assertEqual(query("btc-owner", **pin), owner)
            if "next_cursor" in owner:
                next_page = query("btc-owner", **pin, cursor=owner["next_cursor"])
                self.assertEqual(next_page["snapshot_id"], owner["snapshot_id"])
                self.assertEqual(next_page["total"], owner["total"])
                self.assertFalse({p["inscription_id"] for p in owner["items"]}.intersection(
                    p["inscription_id"] for p in next_page["items"]))
            if owner["items"]:
                pass_id = owner["items"][0]["inscription_id"]
                path = "/api/usdb/v1/passes/" + pass_id + "?" + urlencode(pin)
                profile = source.pass_detail(live.read(path), pass_id, path, POLICY)
                self.assertEqual(profile["external_state"]["snapshot_id"], owner["snapshot_id"])
                self.assertEqual(profile["pass"]["owner_script_hash"], owner["script_hash"])
                if profile["pass"]["owner_btc_addr"]:
                    self.assertEqual(profile["pass"]["owner_btc_addr"], address)
        if caps.get("balance"):
            point = query("btc-balance")
            if caps.get("balance_history") and point["history_floor"] <= point["btc_height"]:
                for window in (144, 1008):
                    series = query("btc-history", height=point["btc_height"], commit=point["commit"], window=window)
                    self.assertEqual(series["bitcoin_hash"], point["bitcoin_hash"])
                    self.assertEqual(series["balance_sat"], point["balance_sat"])
        for op, kind in source.ACTIVITY_OPS.items():
            if caps.get(kind):
                first = query(op)
                if "next_cursor" in first:
                    second = query(op, cursor=first["next_cursor"])
                    self.assertEqual(first["bitcoin_hash"], second["bitcoin_hash"])
                    self.assertTrue({t["txid"] for t in first["items"]}.isdisjoint(t["txid"] for t in second["items"]))
        self.assertEqual(len(scripts), 1)

    @unittest.skipUnless(os.getenv("EXPLORER_LIVE_ACTIVITY_SAMPLES"), "requires explicit measurement count")
    def test_activity_latency(self):
        """Measure end-to-end validated reads through the selected Gateway, never raw address payloads."""
        count = int(os.environ["EXPLORER_LIVE_ACTIVITY_SAMPLES"])
        self.assertIn(count, range(1, 101))
        live = Live(ORIGIN)
        caps = live.head().get("bitcoin_address_capabilities", {})
        address = os.environ["EXPLORER_LIVE_BTC_ADDRESS"]
        timings = {}
        for op, kind in source.ACTIVITY_OPS.items():
            if not caps.get(kind):
                continue
            args = source.request_path(source.PREFIX + op + "?" + urlencode(dict(address=address)))
            values = []
            for _ in range(count):
                time.sleep(1)
                start = time.monotonic()
                source.address_page(*args, live.read(args[2]), NETWORK)
                values.append(round((time.monotonic() - start) * 1000, 2))
            timings[kind] = dict(samples=count, p95_ms=sorted(values)[math.ceil(count * .95) - 1],
                                 max_ms=max(values))
        self.assertTrue(timings, "no Esplora activity capability advertised")
        print(json.dumps(dict(schema_version="usdb-explorer-activity-latency:v1", operations=timings)))


@unittest.skipUnless(ORIGIN, "requires a designated live Explorer")
@unittest.skipUnless(os.getenv("EXPLORER_LIVE_BITCOIN_STATS") == "1", "requires Bitcoin statistics")
class LiveBitcoinStats(unittest.TestCase):
    def test_statistics(self):
        # This is independent of USDB activity and txindex availability.
        live = Live(ORIGIN)
        head = live.head()
        self.assertEqual(head.get("bitcoin_stats_version"), 1)
        path = "/api/usdb/v1/bitcoin/stats"
        stats = source.core_page("btc-stats", "", path, live.read(path), NETWORK)
        tip = stats["tip"]
        age = datetime.fromisoformat(stats["updated_at"]) - datetime.fromisoformat(head["updated_at"])
        self.assertLessEqual(abs(age.total_seconds()), 120)
        headers = source.core_page("btc-blocks", "", "/api/usdb/v1/bitcoin/blocks",
                                   live.read("/api/usdb/v1/bitcoin/blocks"), NETWORK)
        self.assertIn((tip["height"], tip["hash"]), [(row["height"], row["hash"]) for row in headers["items"]])
        self.assertEqual(stats["mempool"]["status"], "ready")
        self.assertIn("difficulty", stats["mining"])
        self.assertIn("hashes_per_second", stats["mining"])
        print("Available fee targets:", [item["target"] for item in stats["fees"] if "sat_kvb" in item])


@unittest.skipUnless(ORIGIN, "requires a designated live Explorer")
class LiveExplorer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.live = Live(ORIGIN)
        cls.server = cls.enterClassContext(running(preview(cls.live)))
        cls.site = "http://" + cls.server.host + BASE
        txs = cls.live.read("/api/v2/transactions?filter=validated")["items"]
        if not txs:
            raise unittest.SkipTest("requires a mined transaction")
        cls.tx = source.record("transaction", txs[0])
        cls.block = source.record("block", cls.live.read("/api/v2/blocks/" + cls.tx["block_number"]))
        cls.hash = cls.block["hash"]
        econ = cls.live.read("/api/usdb/v1/blocks/" + cls.hash + "/economics")
        cls.report = source.economics(econ, cls.hash, POLICY)["economics"]

    def test_worker_transport(self):
        # Exercise the packaged transport policy independently of the preview adapter.
        worker = source.Source(dict(POLICY, origin=self.live.origin))
        overview = worker.read(source.PREFIX + "overview")
        self.assertEqual(overview["network"]["genesis_hash"], NETWORK["genesis_hash"])
        block = worker.read(source.PREFIX + "block?ref=" + self.hash)
        tx = worker.read(source.PREFIX + "transaction?hash=" + self.tx["hash"])
        self.assertEqual(block["hash"], self.hash)
        self.assertEqual(tx["hash"], self.tx["hash"])
        self.assertEqual(tx["block_number"], block["height"])
        self.assertEqual(tx["fee"], self.tx["fee"])

    def test_candidates(self):
        path = "/api/usdb/v1/passes"
        data = source.candidate_page(self.live.read(path), path, POLICY)
        print("Candidates on first page:", len(data["items"]), "more:", bool(data.get("next_cursor")))

    def test_api(self):
        from public_checks import check_explorer
        # Exercise the CLI visitor checks, without pretending to have the private
        # trace preflight or a second independent RPC.
        origin = self.live.origin
        checkpoint = {"number": int(self.block["height"]), "hash": self.hash}
        report = check_explorer({"ingress": {"explorer_url": origin}, "rpc": {"read_url": origin + "/rpc"}},
                                CATALOG, preflight_report={"transaction": self.tx["hash"], "checkpoint": checkpoint})
        self.assertEqual(report["status"], "CHECKED")
        self.assertEqual(self.live.read("/network.json")["chainId"], NETWORK["chain_id_hex"])
        self.assertEqual(self.live.read("/api/faucet/v1/status")["status"], "ready")
        b = self.live.read("/api/v2/blocks/" + self.hash + "/transactions")
        if not b.get("next_page_params"):
            self.assertIn(self.tx["hash"], [t["hash"] for t in b["items"]])
        self.assertEqual(self.report["parent_hash"], self.block["parent_hash"])
        self.assertEqual(self.report["block_number"], self.block["height"])
        selected = self.report["selector"]
        path = "/api/usdb/v1/passes/" + selected["pass_id"] + "?" + urlencode(
            dict(height=selected["btc_height"], state=selected["system_state_id"]))
        profile = source.pass_detail(self.live.read(path), selected["pass_id"], path, POLICY)
        self.assertEqual(profile["external_state"]["snapshot_id"], selected["snapshot_id"])
        print("cross-check", self.block["height"], selected["btc_height"], self.tx["fee"]["value"])

    def test_chain_lists(self):
        address = self.tx["from"]["hash"]
        for operation, subject in (("accounts", ""), ("internal-transactions", ""),
                                    ("address-internal-transactions", "?address=" + address),
                                    ("transaction-internal-transactions", "?hash=" + self.tx["hash"])):
            route = source.PREFIX + operation + subject
            cursor = ""
            for number in range(1, 4):
                _, value, path = source.request_path(route + cursor)
                page = source.blockchain_list(operation, value, path, self.live.read(path))
                print("list", operation, "page", number, "rows", len(page["items"]))
                if operation == "transaction-internal-transactions":
                    for row in page["items"]:
                        self.assertEqual(row["block_number"], self.tx["block_number"])
                        if row.get("transaction_index") is not None and self.tx.get("position") is not None:
                            self.assertEqual(row["transaction_index"], self.tx["position"])
                if not page["next_page_params"]:
                    break
                cursor = ("&" if subject else "?") + urlencode(page["next_page_params"])

    def start_browser(self):
        from playwright.sync_api import sync_playwright
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch(executable_path=CHROME)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1360, "height": 930}, service_workers="block")
        self.page.set_default_timeout(14000)
        self.requests = []
        self.page.route("**/*", self.route)

    def route(self, route):
        req = route.request
        if req.method != "GET" or not req.url.startswith((self.live.origin + "/", self.site.removesuffix(BASE) + "/")):
            return route.abort()
        if "/api/" in req.url:
            self.requests.append(urlsplit(req.url).path)
        route.continue_()

    def visit(self, label, url, text):
        # Force a full document load on both sites, including hash routes.
        self.page.goto("about:blank")
        self.requests.clear()
        started = time.monotonic()
        self.page.goto(url, wait_until="domcontentloaded")
        self.page.get_by_text(text, exact=True).first.wait_for()
        print(label, "ms", round(1000 * (time.monotonic() - started)), "API requests", len(self.requests), flush=True)
        return self.page.locator("body").inner_text()

    def capture(self, label):
        if OUT:
            dest = Path(OUT)
            dest.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(dest / (label + ".png")))

    @unittest.skipUnless(CHROME and TRANSFER, "requires an existing nonzero transaction and Chromium")
    def test_transfer(self):
        # Use the RPC object for the amount and the mined receipt for the fee.
        # The CLI visitor check covers the canonical block and the API projection.
        from public_checks import ReadRpc, check_explorer, fetch
        txid = source.identifier(TRANSFER)
        origin = self.live.origin
        rpc = origin + "/rpc"
        tx = fetch(rpc, {"jsonrpc": "2.0", "id": 1, "method": "eth_getTransactionByHash",
                         "params": [txid]})["result"]
        receipt = ReadRpc(rpc)("eth_getTransactionReceipt", [txid])
        self.assertEqual(tx["hash"], txid)
        self.assertEqual(tx["blockHash"], receipt["blockHash"])
        self.assertEqual(int(receipt["status"], 16), 1)
        value = int(tx["value"], 16)
        self.assertGreater(value, 0)
        fee = int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)
        checkpoint = {"number": int(tx["blockNumber"], 16), "hash": tx["blockHash"]}
        report = check_explorer({"ingress": {"explorer_url": origin}, "rpc": {"read_url": rpc}},
                                CATALOG, preflight_report={"transaction": txid, "checkpoint": checkpoint})
        self.assertEqual(report["status"], "CHECKED")
        row = self.live.read("/api/v2/transactions/" + txid)
        self.assertEqual(int(row["value"]), value)
        self.start_browser()
        legacy = self.visit("legacy transfer", origin + "/tx/" + txid, "Transaction fee")
        self.assertIn(txid, legacy)
        self.assertIn(amount(value), legacy)
        body = self.visit("transfer", self.site + PREFIX + "transaction/" + txid, "交易详情")
        self.assertIn(amount(value), body)
        self.assertIn(amount(fee), body)
        self.capture("live-transfer")

    @unittest.skipUnless(CHROME, "requires a local Chromium executable")
    def test_site(self):
        self.start_browser()
        page = self.page
        self.visit("home", self.site, "探索 USDB 网络")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(page.locator(".row").count(), 8)
        self.capture("live-overview")
        root = self.site + PREFIX
        body = self.visit("block", root + "block/" + self.hash, "块内交易")
        self.assertIn(self.hash, body)
        self.assertIn(f"{int(self.block['gas_used']):,}", body)
        body = self.visit("transaction", root + "transaction/" + self.tx["hash"], "交易详情")
        self.assertIn(amount(self.tx["fee"]["value"]), body)
        self.assertIn(amount(self.tx["value"]), body)
        self.capture("live-transaction")
        body = self.visit("anchor", root + "anchor/" + self.block["height"], "出块时的矿工证")
        self.assertIn(self.hash, body)
        self.assertTrue(page.url.endswith(self.hash))
        self.assertEqual(sum(p.endswith("/economics") for p in self.requests), 1)
        self.assertIn("本块发行与手续费", body)
        self.assertIn(self.report["selector"]["pass_id"], body)
        self.assertIn(f"{self.report['selector']['btc_height']:,}", body)
        self.assertIn(amount(self.report["amounts"]["fees_atoms"]), body)
        self.capture("live-anchor")
        page.reload()
        page.get_by_text("出块时的矿工证", exact=True).wait_for()
        self.assertTrue(page.url.endswith(self.hash))
        for route in ("blocks", "transactions", "address/" + self.tx["from"]["hash"]):
            page.goto(root + route)
            first = page.locator(".row a").first
            before = first.get_attribute("href")
            page.get_by_text("下一页", exact=True).click()
            page.get_by_text("第一页", exact=True).wait_for()
            self.assertNotEqual(before, first.get_attribute("href"))
            page.get_by_text("上一页", exact=True).click()
            page.get_by_text("下一页", exact=True).wait_for()
            self.assertEqual(page.url, root + route)
            self.assertGreater(page.evaluate("window.scrollY"), 0)
        page.set_viewport_size({"width": 320, "height": 840})
        self.visit("narrow", root + "anchor/1", "出块时的矿工证")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        self.capture("live-narrow")
        for route in ("accounts", "internal-transactions", "address/" + self.tx["from"]["hash"] + "/internal-transactions",
                      "transaction/" + self.tx["hash"] + "/internal-transactions"):
            self.visit("chain list", root + route, "余额排名" if route == "accounts" else "调用记录")
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)

    @unittest.skipUnless(CHROME, "requires a local Chromium executable")
    def test_legacy(self):
        self.start_browser()
        origin = self.live.origin
        self.visit("legacy network", origin + "/usdb", "USDB chain head")
        self.page.get_by_text("Add network to wallet", exact=True).wait_for()
        wallet = self.page.get_by_text("Add network to wallet", exact=True)
        if not wallet.is_enabled():
            self.assertIn("requires an HTTPS", self.page.locator("#wallet-network-feedback").inner_text())
        print("wallet button enabled", wallet.is_enabled())
        self.visit("legacy passes", origin + "/usdb/passes", "Active standard passes")
        self.visit("legacy faucet", origin + "/usdb/faucet", "Receive test USDB")
        body = self.visit("legacy block", origin + "/block/" + self.hash, "Gas used")
        self.assertIn(f"{int(self.block['gas_used']):,}", body)
        body = self.visit("legacy transaction", origin + "/tx/" + self.tx["hash"], "Transaction fee")
        self.assertIn(self.tx["hash"], body)
        body = self.visit("legacy anchor", origin + "/usdb/economics?block=" + self.block["height"], "Selected Miner Pass")
        self.assertIn(self.hash, body)
        self.assertIn(self.report["selector"]["pass_id"], body)
        self.assertIn(f"{self.report['selector']['btc_height']:,}", body)
        self.assertIn(amount(self.report["amounts"]["fees_atoms"]), body)
        self.capture("legacy-economics")

    def test_rollback(self):
        local = Live(self.site.removesuffix(BASE))

        def status(path, method="GET", headers=None):
            client = http.client.HTTPConnection(self.server.host, timeout=5)
            try:
                client.request(method, path, headers=headers or {})
                return client.getresponse().status
            finally:
                client.close()

        self.assertEqual(status(BASE), 200)
        for path in ("/", "/rpc", "/network.json", "/api/faucet/v1/status", BASE + "../index.html"):
            self.assertEqual(status(path), 404)
        self.assertEqual(status(BASE, headers={"Host": "other.example"}), 404)
        self.assertEqual(status("/api/usdb/v1/overview", "POST"), 501)
        self.server.enabled = False
        try:
            self.assertEqual(status(BASE), 404)
            self.assertEqual(self.live.head()["network"], NETWORK)
        finally:
            self.server.enabled = True
        self.assertEqual(status(BASE), 200)
        self.assertEqual(local.head()["network"], NETWORK)

    @unittest.skipUnless(SAMPLE and CHROME, "requires the gateway sample and Chromium")
    def test_reverse_sample(self):
        # Replay only the new API extension. Keep legacy data live and verify
        # the sample still belongs to the same canonical branch before using it.
        sample = source.parse(Path(SAMPLE).read_bytes())
        for key in ("bundle_id", "chain_id", "genesis_block_hash", "btc_network_id",
                    "btc_rules_scope", "btc_index_origin_height", "btc_activation_registry_id"):
            self.assertEqual(sample["catalog"][key], CATALOG[key])
        limit = sample["anchors"]["coverage"]
        observed = self.live.read("/api/v2/blocks/" + limit["through"])
        self.assertEqual(observed["hash"], limit["hash"])
        events = sample["events"]
        h, btc = str(events["btc_height"]), events["bitcoin_hash"]
        query = urlencode(dict(height=h, state=events["system_state_id"]))
        path = "/api/usdb/v1/passes/" + events["pass_id"]
        profile = source.pass_detail(self.live.read(path + "?" + query), events["pass_id"], path + "?" + query, POLICY)
        self.assertEqual(profile["external_state"]["stable_block_hash"], btc)
        self.assertEqual(profile["external_state"]["snapshot_id"], events["snapshot_id"])
        event_path = path + "/history?" + query
        data = {event_path: source.event_page(events, events["pass_id"], event_path, NETWORK)}
        base = "/api/usdb/v1/bitcoin/blocks/"
        cursor = ""
        for page in sample["pages"]:
            target = base + btc + cursor
            data[target] = source.bitcoin_page(page, btc, target, NETWORK)
            cursor = "?cursor=" + page["next_cursor"] if "next_cursor" in page else ""
        self.assertFalse(cursor)
        data[base + h] = data[base + btc]
        self.start_browser()
        browser = self.page
        origin = self.site.removesuffix(BASE)

        def extension(route):
            target = route.request.url.removeprefix(origin)
            if target == "/api/usdb/v1/overview":
                original = route.fetch(max_redirects=0)
                self.assertTrue(original.ok)
                route.fulfill(json=dict(original.json(), anchors=sample["anchors"]))
            elif target in data:
                route.fulfill(json=data[target])
            else:
                route.fallback()

        browser.route(origin + "/api/usdb/v1/**", extension)
        browser.goto(self.site + PREFIX + "btc/" + h)
        total = 0
        for i, page in enumerate(sample["pages"]):
            if i:
                browser.get_by_text("下一页", exact=True).click()
            first = page["items"][0]
            browser.get_by_text(f"USDB #{int(first['height']):,}", exact=True).wait_for()
            self.assertIn(btc, browser.url)
            self.assertEqual(browser.locator(".row").count(), len(page["items"]))
            total += len(page["items"])
            if i == 0:
                self.capture("gateway-sample")
        self.assertEqual(total, int(page["references"]))
        self.assertEqual(browser.locator("a[data-next]").count(), 0)
        browser.get_by_text("核对本块锚点", exact=True).last.click()
        browser.get_by_text("矿工证历史事件", exact=True).click()
        browser.get_by_text("事件 #" + events["items"][0]["event_id"], exact=True).wait_for()
        self.capture("gateway-events")


if __name__ == "__main__":
    unittest.main()
