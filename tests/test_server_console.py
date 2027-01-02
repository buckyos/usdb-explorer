#!/usr/bin/env python3
"""Exercise the private server with synthetic data, never a deployed target."""
from contextlib import redirect_stdout
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "explorer"))
import server_collector as collector
import server_snapshot as model
from server_console import API
from server_demo import sample
import usdb_public as public
from common.public_services import rpc_server
from common.server_console import console, Gateway

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "explorer"
TOKEN = "temporary-test-password"


class Isolated(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "server.json"
        self.state = self.root / "deployment"

    def command(self, *arguments, check=True, **kwargs):
        return subprocess.run([sys.executable, "-B", str(KIT / "usdb-explorer"), "server", *arguments],
                              timeout=25, text=True, capture_output=True, check=check, **kwargs)


class SnapshotTests(Isolated):
    def test_files_and_schema(self):
        doc = sample("healthy")
        model.write_snapshot(self.path, doc)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(model.read_snapshot(self.path), doc)
        for field, value in (("schema_version", "v0"), ("credentials", "unsafe"), ("paths", doc["paths"] * 70),
                             ("site", {**doc["site"], "origin": "https://u:pw@host/"}),
                             ("services", [{"name": "unknown-container", "state": "dead", "health": "unknown"}])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                model.write_snapshot(self.path, {**doc, field: value})
        self.assertEqual(model.read_snapshot(self.path), doc)
        link = self.root / "link"
        link.symlink_to(self.path)
        with self.assertRaises(OSError):
            model.read_snapshot(link)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            model.read_snapshot(self.path)
        self.path.chmod(0o600)
        self.path.write_text("x" * (model.LIMIT + 1))
        with self.assertRaises(ValueError):
            model.read_snapshot(self.path)
        with self.assertRaises(ValueError):
            model.write_snapshot(self.path, doc)

    def test_health_preserves_sample_scope(self):
        for mode, result in (("healthy","healthy"), ("degraded","degraded"), ("stale","stale"), ("empty","unprepared")):
            self.assertEqual(model.report(sample(mode), "demo")["health"], result)
        doc = sample("healthy")
        doc["upstream"]["trace"] = "pending_no_transaction_sample"
        self.assertEqual(model.report(doc, "live")["health"], "healthy")
        doc["overview"].update(indexed=479912, match="mismatch")
        self.assertEqual(model.report(doc, "live")["health"], "failed")
        doc["overview"]["match"] = "equal"
        doc["paths"][-1].update(status="FAILED", rpc="FAILED")
        self.assertIn("visitor_failed", model.report(doc, "live")["issues"])
        doc["upstream"]["status"] = "FAILED"
        self.assertEqual(model.report(doc, "live")["issues"], ["upstream_failed"])

    def test_cli_unprepared_and_noninteractive_guard(self):
        args = ["collect", "--state-dir", str(self.state), "--snapshot", str(self.path)]
        self.command(*args)
        self.assertFalse(self.state.exists())
        self.assertEqual(model.read_snapshot(self.path)["deployment"], "unprepared")
        self.assertNotEqual(self.command(*args, "--interval", "1", check=False).returncode, 0)
        self.assertNotEqual(self.command(*args, "--snapshot", str(self.state/"snapshot"), check=False).returncode, 0)
        result = self.command("serve", "--snapshot", str(self.path), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interactive terminal", result.stderr)
        self.assertNotIn("Private password", result.stderr)


class CollectorTests(Isolated):
    def setUp(self):
        super().setUp()
        self.identity = public.read_json(KIT / "networks/usdb-testnet-v1.json")
        self.config = public.read_json(KIT / "config.example.json")

    def prepare(self):
        config = self.root / "config.json"
        config.write_text(json.dumps(self.config))
        with redirect_stdout(io.StringIO()):
            public.prepare(config, self.state)

    def test_real_commands_with_isolated_gateway(self):
        gateway = Gateway(self.identity)
        with rpc_server(gateway, api=True) as origin:
            self.config["rpc"] = {"mode":"external", "read_url": origin, "transaction":gateway.transaction,
                                  "historical_block":10}
            self.config["ingress"] = {"mode":"external", "explorer_url":origin}
            self.prepare()
            before = public.file_hashes(self.state)
            docker = self.root / "docker"
            docker.write_text("#!/usr/bin/env python3\nimport json,sys\nassert 'ps' in sys.argv\n"
                              "print(json.dumps([dict(Service=s,State='running',Name='NEVER_FORWARD') "
                              "for s in ['gateway','backend','frontend','postgres','redis']]))\n")
            docker.chmod(0o755)
            env = dict(os.environ, PATH=str(self.root)+os.pathsep+os.environ["PATH"], no_proxy="*")
            self.command("collect","--state-dir",str(self.state),"--snapshot",str(self.path),env=env)
            self.assertEqual(before, public.file_hashes(self.state))
            doc = model.read_snapshot(self.path)
            self.assertEqual(model.report(doc, "live")["health"], "healthy", doc)
            self.assertEqual(doc["upstream"]["checkpoint"], gateway.height)
            self.assertEqual(doc["overview"]["match"], "equal")
            self.assertEqual(doc["paths"][-1]["canonical"], "PASSED")
            self.assertIsNone(doc["faucet"])
            self.assertNotIn("NEVER_FORWARD", self.path.read_text())
            self.assertNotIn("credentials", self.path.read_text())

    def test_partial_sources_identity_and_generation(self):
        self.prepare()
        raw = Gateway(self.identity).api("/api/usdb/v1/overview")
        raw["network"]["genesis_hash"] = "0x" + "00"*32
        with patch.object(collector, "fetch", return_value=raw), patch.object(collector, "observe", side_effect=ValueError("secret")):
            doc = collector.collect(self.state, "development")
            self.assertIsNone(doc["overview"])
            self.assertEqual(doc["services"][0]["state"], "unknown")
            self.assertEqual(model.report(doc, "live")["health"], "degraded")
            self.assertNotIn("secret", json.dumps(doc))
            deployment = public.verify(self.state)
            with patch.object(public, "verify", side_effect=[deployment, {}]):
                doc = collector.collect(self.state, "development")
                self.assertEqual(doc["deployment"], "changed")
                self.assertIsNone(doc["site"])
        (self.state/"compose.json").write_text("{}")
        self.assertEqual(collector.collect(self.state, "development")["deployment"], "invalid")

    def test_distinct_readiness_configuration_and_gateway(self):
        self.config["bitcoin_addresses"] = {"miner_passes": True, "balance_history_url":"http://127.0.0.1:28010"}
        self.prepare()
        raw = Gateway(self.identity).api("/api/usdb/v1/overview")
        raw["indexer"] = dict(status="ready")
        flags = dict(miner_passes=True, balance=True, balance_history=True)
        raw["bitcoin_address_capabilities"] = dict(flags, version=1, private="NEVER_FORWARD")
        bh = dict(status="passed", height=981000, history_floor=980001, balance_floor=980000,
                  _stable_hash="NEVER_FORWARD")
        with (patch.object(collector, "fetch", return_value=raw),
              patch.object(collector, "observe", side_effect=ValueError("missing")),
              patch.object(collector.discovery, "indexer", return_value=dict(status="passed")),
              patch.object(collector.discovery, "balance_history", return_value=bh) as probe):
            doc = collector.collect(self.state, "development")
            self.assertEqual(doc["schema_version"], model.BITCOIN_VERSION)
            self.assertNotIn("NEVER_FORWARD", json.dumps(doc))
            self.assertEqual(doc["bitcoin_reads"]["stable"], 981000)
            self.assertEqual(doc["bitcoin_reads"]["gateway"], flags)
            self.assertNotIn("bitcoin_reads", model.issues_for(doc))
            legacy = model.project(doc, bitcoin=False)
            self.assertEqual(model.validate(legacy)["schema_version"], model.VERSION)
            self.assertNotIn("bitcoin_reads", legacy)
            with self.assertRaises(ValueError):
                model.validate(dict(legacy, bitcoin_reads=doc["bitcoin_reads"]))
            with self.assertRaises(ValueError):
                model.validate(dict(doc, bitcoin_reads=dict(doc["bitcoin_reads"], address="not allowed")))
            invalid = dict(doc["bitcoin_reads"], history_floor=981001)
            with self.assertRaises(ValueError):
                model.validate(dict(doc, bitcoin_reads=invalid))
            limited = model.validate(dict(doc, bitcoin_reads=dict(invalid, bh="limited")))
            self.assertIn("bitcoin_reads", model.issues_for(limited))
            raw["bitcoin_address_capabilities"]["balance"] = False
            mismatch = collector.collect(self.state, "development")
            self.assertIn("bitcoin_reads", model.issues_for(mismatch))
            self.assertTrue(mismatch["bitcoin_reads"]["enabled"]["balance"])
            probe.side_effect = ValueError("NEVER_FORWARD")
            raw["bitcoin_address_capabilities"]["balance"] = 1
            missing = collector.collect(self.state, "development")
            self.assertIsNone(missing["bitcoin_reads"]["gateway"])
            self.assertEqual(missing["bitcoin_reads"]["bh"], "unavailable")
            self.assertIsNone(missing["bitcoin_reads"]["stable"])
            self.assertIn("bitcoin_reads", model.issues_for(missing))
            self.assertIsNotNone(missing["overview"])
            self.assertNotIn("NEVER_FORWARD", json.dumps(missing))

    def test_optional_source_and_anchor_diagnostics(self):
        raw = Gateway(self.identity).api("/api/usdb/v1/overview")
        raw["anchors"] = {"status":"backfilling","coverage":{"through":"123"}}
        with patch.object(collector, "fetch", return_value=raw):
            result = collector.overview(self.config, self.identity)
        self.assertEqual(result["through"], 123)
        self.assertEqual(result["anchors"], "backfilling")
        for status in ("OK", "TIP_CHANGED", "ESPLORA_WRONG_NETWORK", "ESPLORA_HTTP_500"):
            data = {"status":status, "samples":[{"height":123, "block_hash":"secret"}]}
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([],int(status!="OK"),
                              json.dumps(data).encode())) as command:
                source = collector.esplora(self.state)
            self.assertEqual(command.call_args.args[0][-4:], ["esplora","check","--gateway-state-dir",str(self.state)])
            self.assertTrue(model.matches(source,model.ESPLORA))
            self.assertEqual(source["height"], 123 if status=="OK" else None)
            self.assertNotIn("secret",json.dumps(source))
            doc = sample("healthy")
            doc["esplora"] = source
            self.assertEqual(model.report(doc,"live")["health"], "healthy" if status=="OK" else "degraded")

    def test_faucet_history_restricted_and_failure_not_zero(self):
        value = {"faucet":{"status":"ready","chain_id":"202610030","claim_amount":"0.01","daily_budget":"1",
                           "cooldown_seconds":86400,"address":"secret"},"chain":{"status":"unavailable"},
                 "claims":[{"amount_usdb":"0.01","created_at":123,"status":"confirmed","address":"secret",
                            "transaction_hash":"secret"}]*8, "transfers":["secret"]}
        with patch.object(collector, "observe", return_value=value):
            result = collector.faucet(self.state, self.identity)
        self.assertTrue(model.matches(result, model.FAUCET))
        self.assertEqual(len(result["claims"]), 5)
        self.assertIsNone(result["balance"])
        self.assertNotIn("secret", json.dumps(result))

    def test_check_nonzero_keeps_partial_evidence(self):
        data = {"upstream":{"status":"PASSED"}, "ingress_results":[{"name":"configured","status":"FAILED",
                "url":"secret","checks":{"api":"FAILED", "rpc":"PASSED"}, "error":{"category":"RPC_TIMEOUT","message":"secret"}}]}
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([],1,json.dumps(data).encode())):
            result = collector.probes(self.state)
        self.assertEqual(result["paths"][0]["canonical"], "NOT_RUN")
        self.assertEqual(result["paths"][0]["rpc"], "PASSED")
        self.assertEqual(result["paths"][0]["error"], "RPC_TIMEOUT")
        self.assertNotIn("secret", json.dumps(result))


class ApiTests(Isolated):
    def get(self, url, path=API, method="GET", **headers):
        client = HTTPConnection(url.removeprefix("http://"), timeout=5)
        try:
            client.request(method, path, headers=headers)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"),"no-store")
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
            return response.status, response.read()
        finally:
            client.close()

    def test_auth_isolation_and_reloading(self):
        auth = {"Authorization": "Bearer " + TOKEN}
        with console(self.path, TOKEN) as url, patch.object(collector,"collect", side_effect=AssertionError):
            self.assertEqual(self.get(url)[0],401)
            self.assertEqual(self.get(url, Authorization="Bearer invalid")[0],401)
            self.assertEqual(self.get(url, Host="evil.test", **auth)[0],403)
            self.assertEqual(self.get(url, Origin="http://evil.test", **auth)[0],403)
            self.assertEqual(self.get(url, method="POST", **auth)[0],405)
            self.assertEqual(self.get(url, **auth)[0],503)
            for path in ("/deployment.json","/../config.json",API+"/healthy",API+"?token="+TOKEN,"/rpc"):
                self.assertEqual(self.get(url, path, **auth)[0],404)
            model.write_snapshot(self.path,sample("healthy"))
            self.assertEqual(json.loads(self.get(url, **auth)[1])["health"],"healthy")
            model.write_snapshot(self.path,sample("stale"))
            self.assertEqual(json.loads(self.get(url, **auth)[1])["health"],"stale")
            self.path.write_text('{"internal":"NEVER_FORWARD"}')
            code, body = self.get(url, **auth)
            self.assertEqual(code,503)
            self.assertNotIn(b"NEVER_FORWARD",body)

    def test_demo_cannot_access_snapshot(self):
        with patch("server_console.read_snapshot",side_effect=AssertionError), console() as url:
            self.assertEqual(json.loads(self.get(url, API+"/degraded")[1])["mode"],"demo")
            self.assertEqual(self.get(url, API+"/../server.json")[0],404)
            self.assertEqual(self.get(url, API+"?path=/tmp/test")[0],404)


@unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "requires isolated Chromium")
class BrowserTests(Isolated):
    def test_views_and_private_login(self):
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ["EXPLORER_CHROMIUM"],
                                                 args=["--no-sandbox", "--no-proxy-server"])
            page = browser.new_page(viewport={"width":1400,"height":950},locale="zh-CN")
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            with console() as url:
                page.goto(url)
                expect(page.locator(".hero")).to_contain_text("站点运行正常")
                self.shot(page,"overview")
                for route, text in (("node","Bitcoin Core"), ("data","PostgreSQL"), ("site","HTTPS"),
                                    ("rpc","规范链"), ("faucet","已确认"), ("system","导出诊断")):
                    page.locator(f'nav a[href="#{route}"]').click()
                    expect(page.locator("main")).to_contain_text(text)
                    if route == "node":
                        expect(page.locator(".topology")).to_contain_text("与站点同机")
                        expect(page.locator("main")).to_contain_text("已设来源")
                        self.shot(page,"node")
                        button = page.locator('[data-help="upstream.trace"]')
                        button.press("Enter")
                        expect(page.locator("#help")).to_contain_text("callTracer")
                        page.evaluate("render()")
                        page.keyboard.press("Escape")
                        expect(button).to_be_focused()
                        page.locator('[data-help="guide.private"]').click()
                        expect(page.locator("#help")).to_contain_text("server connect")
                        page.click("#dismiss")
                    if route == "data":
                        expect(page.locator("main")).to_contain_text("探针覆盖 1 / 7")
                        expect(page.locator(".services")).to_contain_text("未单独检查")
                        self.shot(page,"services")
                expect(page.locator("main")).to_contain_text("usdb-explorer server upgrade")
                self.shot(page,"maintenance")
                page.locator('nav a[href="#overview"]').click()
                page.select_option("#scenario","degraded")
                expect(page.locator(".hero")).to_contain_text("部分服务")
                self.shot(page,"degraded")
                page.locator(".notice summary").click()
                expect(page.locator(".notice")).to_contain_text("水龙头状态")
                page.locator('nav a[href="#data"]').click()
                row = page.locator("tr").filter(has_text="Blockscout 后端")
                for text in ("重启中","不健康","暂无观察"):
                    expect(row).to_contain_text(text)
                page.locator('nav a[href="#rpc"]').click()
                expect(page.locator("main")).to_contain_text("RPC_HTTP")
                page.locator('nav a[href="#overview"]').click()
                page.select_option("#scenario","stale")
                expect(page.locator("main")).to_contain_text("历史数据")
                page.select_option("#scenario","empty")
                expect(page.locator("main")).to_contain_text("尚未准备")
                page.select_option("#scenario","healthy")
                expect(page.locator(".hero")).to_contain_text("站点运行正常")
                page.set_viewport_size({"width":390,"height":844})
                self.shot(page,"mobile")
                for route in ("overview","node","data","site","rpc","faucet","system"):
                    page.locator(f'nav a[href="#{route}"]').click()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"),route)
                    if route == "data":
                        self.assertTrue(page.locator(".services .scroll").evaluate("el=>el.scrollWidth <= el.clientWidth"))
                        expect(page.locator("main")).to_contain_text("访客入口未验证")
                        page.locator('[data-help="data.reads"]').click()
                        expect(page.locator("#help")).to_contain_text("访客网站独立")
                        page.click("#dismiss")
                        page.locator('[data-help="service.health"]').click()
                        expect(page.locator("#help")).to_contain_text("Docker")
                        self.shot(page,"help-mobile")
                        page.click("#dismiss")
            with console(self.path,TOKEN) as url:
                page.goto(url)
                expect(page.locator("#secret")).to_be_visible()
                page.fill("#secret","incorrect")
                page.click("#login button")
                expect(page.locator("#error")).to_contain_text("口令不正确")
                page.fill("#secret", TOKEN)
                page.click("#login button")
                expect(page.locator("main")).to_contain_text("无法读取快照")
                old = sample("healthy")
                old["site"].update(release="0.2.15",rpc="external")
                old["site"]["features"].update(bitcoin=False,bh=False)
                old["upstream"]["trace"] = "pending_no_transaction_sample"
                model.write_snapshot(self.path, old)
                page.click("#refresh")
                expect(page.locator(".hero")).to_contain_text("站点运行正常")
                expect(page.locator("#demo")).to_be_hidden()
                page.locator('nav a[href="#node"]').click()
                for text in ("0.2.15 尚不支持","本站未接入 · 可选","待交易样本","外部 RPC"):
                    expect(page.locator("main")).to_contain_text(text)
                page.locator('[data-help="node.bh"]').click()
                page.evaluate("location.hash = 'system'")
                expect(page.locator("#help")).to_be_hidden()
                flags = dict(miner_passes=True, balance=True, balance_history=True)
                reads = dict(indexer="passed", bh="passed", stable=964279, balance_floor=963800,
                             history_floor=963801, enabled=flags, gateway=dict(flags, balance_history=False))
                live = dict(sample("healthy"), schema_version=model.BITCOIN_VERSION, bitcoin_reads=reads)
                model.write_snapshot(self.path, live)
                page.locator('nav a[href="#overview"]').click()
                page.click("#refresh")
                expect(page.locator(".hero")).to_contain_text("部分服务")
                page.locator('nav a[href="#data"]').click()
                expect(page.locator("tr").filter(has_text="区块净变化")).to_contain_text("未声明")
                expect(page.locator("tr").filter(has_text="稳定余额")).to_contain_text("已声明")
                for text in ("963,800", "963,801", "访客入口未验证"):
                    expect(page.locator("main")).to_contain_text(text)
                reads["gateway"] = flags
                model.write_snapshot(self.path, live)
                page.click("#refresh")
                expect(page.locator("tr").filter(has_text="区块净变化")).to_contain_text("已声明")
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                self.shot(page, "bitcoin-reads")
                page.locator('nav a[href="#overview"]').click()
                expect(page.locator(".hero")).to_contain_text("站点运行正常")
                page.locator('nav a[href="#system"]').click()
                with page.expect_download() as download:
                    page.click("#download")
                text = download.value.path().read_text()
                self.assertEqual(json.loads(text)["mode"], "live")
                self.assertNotIn(TOKEN, text)
                self.assertEqual(page.evaluate("localStorage.length + sessionStorage.length"), 0)
                page.click("#logout")
                expect(page.locator("#secret")).to_be_visible()
                self.assertEqual(page.locator("main").text_content(),"")
            browser.close()
            self.assertEqual(errors, [])

    def shot(self,page,name):
        if directory := os.environ.get("EXPLORER_SCREENSHOTS"):
            folder = Path(directory)
            folder.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=folder/(name+".png"),full_page=True)


if __name__ == "__main__":
    unittest.main()
