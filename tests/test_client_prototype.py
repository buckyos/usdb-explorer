"""Offline M0 contract and review checks. No real node, HTTP server or OOD needed."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "docs" / "client"
PROTOTYPE = DESIGN / "prototype"
SCHEMA = json.loads((DESIGN / "overview.schema.json").read_text())


class OverviewContract(unittest.TestCase):
    def test_catalog_identity(self):
        catalog = json.loads((ROOT / "explorer/networks/usdb-testnet-v1.json").read_text())
        network = SCHEMA["properties"]["network"]
        expected = {
            "bundle_id": catalog["bundle_id"],
            "chain_id": str(catalog["chain_id"]),
            "chain_id_hex": hex(catalog["chain_id"]),
            "genesis_hash": catalog["genesis_block_hash"],
            "btc_network": catalog["btc_network_id"],
            "btc_index_origin_height": catalog["btc_index_origin_height"],
        }
        self.assertEqual(set(network["required"]), set(expected))
        self.assertEqual({key: val["const"] for key, val in network["properties"].items()}, expected)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_sample_responses(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("requires jsonschema")
        Draft202012Validator.check_schema(SCHEMA)
        schema = Draft202012Validator(SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER)
        source = (PROTOTYPE / "sample.js").read_text()
        source += '\nconsole.log(JSON.stringify(["ready","lag","partial","conflict","mismatch"].map(overview)));'
        *valid, mismatch = json.loads(subprocess.check_output(["node", "-"], input=source, text=True))
        for payload in valid:
            schema.validate(payload)
        self.assertFalse(schema.is_valid(mismatch))
        overview = valid[0]
        for key in ("empty", "unavailable"):
            schema.validate({**overview, "explorer": {"status": key}})
        for section, key, value in [
            ("chain", "height", 154516),
            ("chain", "timestamp", "01"),
            ("explorer", "hash", None),
            ("indexer", "query_ready", False),
            ("indexer", "btc_height", 2**32),
            ("network", "genesis_hash", "0x" + "0" * 64),
        ]:
            with self.subTest(section=section, field=key):
                invalid = copy.deepcopy(overview)
                invalid[section][key] = value
                self.assertFalse(schema.is_valid(invalid))


@unittest.skipUnless(os.getenv("EXPLORER_PROTOTYPE_BROWSER") == "1", "opt in to Chromium review")
class PrototypeReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(executable_path=os.getenv("EXPLORER_CHROMIUM"), timeout=10000)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        page = self.page = self.browser.new_page(offline=True)
        self.addCleanup(page.close)
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("console", lambda msg: self.errors.append(msg.text) if msg.type == "error" else None)
        page.on("request", lambda req: self.errors.append(req.url) if not req.url.startswith("file:") else None)
        page.set_default_timeout(4000)
        page.goto((PROTOTYPE / "index.html").as_uri())

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def content(self):
        return self.page.locator("main").inner_text()

    def test_portable_export(self):
        html = subprocess.check_output([sys.executable, "-B", PROTOTYPE / "export.py"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "review.html"
            path.write_bytes(html)
            page = self.page
            page.goto(path.as_uri())
            self.assertTrue(page.evaluate("Array.from(document.images).every(img => img.naturalWidth > 0)"))
            page.locator(".examples button").first.click()
            page.get_by_text("区块哈希", exact=True).wait_for()

    def test_drill_down(self):
        page = self.page
        page.locator("input").fill("154516")
        page.locator("input").press("Enter")
        page.get_by_text("区块经济", exact=True).click()
        page.get_by_text("本块增发", exact=True).wait_for()
        self.assertIn("42,000,000,000,000 atoms", self.content())
        page.locator("main a[href^='#/pass/']").click()
        page.get_by_text("有效能量", exact=True).wait_for()
        self.assertIn("966,412,839,129,010,209", self.content())
        page.go_back()
        page.get_by_text("本块增发", exact=True).wait_for()
        page.locator("nav a").first.click()
        page.locator("input").fill("unknown")
        page.locator("input").press("Enter")
        self.assertIn("未找到匹配", self.content())
        page.locator(".examples button").nth(1).click()
        page.get_by_text("交易哈希", exact=True).wait_for()
        page.locator("main a[href^='#/address/']").first.click()
        page.locator("[data-save]").click()
        page.locator("nav a[href='#/saved']").click()
        page.get_by_text("收藏的地址", exact=True).wait_for()
        self.assertIn("移除", self.content())
        page.select_option("#mode", "app")
        self.assertNotIn("移除", self.content())
        page.select_option("#scenario", "expired")
        self.assertIn("会话已过期", self.content())
        page.locator("[data-action=reset]").click()
        page.select_option("#mode", "web")
        page.locator("[data-remove]").click()
        self.assertNotIn("移除", self.content())

    def test_data_boundaries(self):
        page = self.page
        page.select_option("#scenario", "lag")
        self.assertIn("落后 3 个区块", self.content())
        self.assertNotIn("#154,516", self.content())
        page.select_option("#scenario", "partial")
        self.assertIn("矿工证索引暂不可用", self.content())
        self.assertIn("#154,516", self.content())
        for scenario in ("offline", "mismatch", "conflict"):
            page.select_option("#scenario", scenario)
            self.assertNotIn("154,516", self.content())
            self.assertEqual(page.locator("main .row").count(), 0)
            self.assertIn("已暂停", page.locator("footer").inner_text())
            page.locator("[data-action=reset]").click()
            self.assertIn("#154,516", self.content())
        page.locator(".network").click()
        self.assertTrue(page.locator("dialog .choice:disabled").is_visible())
        page.keyboard.press("Escape")
        self.assertFalse(page.locator("dialog").is_visible())

    def test_layout(self):
        page = self.page
        for width, height in ((320, 640), (390, 844), (538, 346), (768, 900), (944, 720), (1280, 960)):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": height})
                page.select_option("#mode", "app" if width < 600 else "web")
                for route in ("", "txs", "passes", "block/154516", "economics/154516"):
                    page.evaluate("""route => new Promise(resolve => {
                        window.addEventListener('hashchange', () => resolve(true), {once: true});
                        location.hash = '/' + route;
                    })""", route)
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width, route)


if __name__ == "__main__":
    unittest.main()
