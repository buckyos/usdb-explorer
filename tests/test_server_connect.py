#!/usr/bin/env python3
"""Node discovery, draft isolation and end-to-end private onboarding tests."""
from contextlib import ExitStack, redirect_stdout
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

KIT = Path(__file__).resolve().parents[1] / "explorer"
sys.path.insert(0, str(KIT))

from common.public_services import PublicRpcFixture, RpcFixtureError, rpc_server
from common.node_discovery import Auxiliary
from common.server_console import console
from node_discovery import destination, discover, Rejected
from public_config import load_config, read_json
from server_connect import Wizard
from server_console import CONNECT
import usdb_public as public


class Setup(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.root = Path(contexts.enter_context(tempfile.TemporaryDirectory()))
        self.config = self.root / "operator.json"
        self.output = self.root / "draft.json"
        self.state = self.root / "deployment"
        self.identity = read_json(KIT / "networks/usdb-testnet-v1.json")
        self.chain = PublicRpcFixture(self.identity)
        self.ix = Auxiliary("indexer", self.identity)
        self.bh = Auxiliary("bh", self.identity)
        self.btc = Auxiliary("btc", self.identity)
        self.auth_headers = []
        self.auth = self.root / "auth"
        self.auth.write_text("operator:NEVER_FORWARD\n")
        self.auth.chmod(0o600)
        self.source = read_json(KIT / "config.example.json")
        self.source["rpc"].update(read_url=contexts.enter_context(rpc_server(self.chain)),
                                  indexer_url=contexts.enter_context(rpc_server(self.ix)),
                                  historical_block=10, transaction=self.chain.transaction)
        self.source["bitcoin_addresses"] = {"balance_history_url":contexts.enter_context(rpc_server(self.bh))}
        self.core = contexts.enter_context(rpc_server(self.btc, request_observer=lambda _, h:self.auth_headers.append(h.get("Authorization"))))
        self.source["bitcoin"] = {"enabled":True, "bitcoin_url":self.core, "auth_file":str(self.auth)}
        self.write()
        self.args = public.parser().parse_args(["server","connect","--config",str(self.config),"--output",str(self.output),
                                                 "--state-dir",str(self.state)])

    def write(self):
        self.config.write_text(json.dumps(self.source))

    def report(self):
        self.write()
        return discover(*load_config(self.config,KIT))


class DiscoveryTests(Setup):
    def test_split_trace_must_serve_matching_historical_balances(self):
        trace = PublicRpcFixture(self.identity)
        with rpc_server(trace) as url:
            self.source["rpc"]["trace_url"] = url
            for balance, code in ((RpcFixtureError("forbidden private detail"), "RPC_AUTH"),
                                  ("0x1", "RPC_INVALID_RESPONSE"), (None, "RPC_INVALID_RESPONSE")):
                with self.subTest(balance=balance):
                    trace.failures["eth_getBalance"] = balance
                    report = self.report()
                    self.assertEqual(report["status"], "blocked")
                    self.assertEqual(report["checks"]["history"], {"status": "failed", "code": code})
                    self.assertNotIn("private detail", json.dumps(report))
            trace.failures.clear()
            trace.calls.clear()
            self.assertEqual(self.report()["status"], "ready")
            self.assertEqual([p for m, p in trace.calls if m == "eth_getBalance"], [["0x" + "11"*20, "0xa"]])
            self.assertNotIn("eth_call", dict(trace.calls))

    def test_shared_trace_reuses_read_balance(self):
        self.assertEqual(self.report()["status"], "ready")
        self.assertEqual(sum(m == "eth_getBalance" for m, _ in self.chain.calls), 1)

    def test_full_contract_cli(self):
        env = dict(os.environ, HTTP_PROXY="http://invalid.invalid:1234",http_proxy="http://invalid.invalid:1234",
                   NO_PROXY="",no_proxy="")
        result = subprocess.run([KIT/"usdb-explorer","server","discover","--config",self.config],
                                text=True, capture_output=True, timeout=15, check=True, env=env)
        doc = json.loads(result.stdout)
        self.assertEqual(doc["status"],"ready",doc)
        self.assertEqual(doc["checks"]["canonical"]["height"],300)
        self.assertEqual(doc["checks"]["history"]["height"],10)
        self.assertEqual(doc["checks"]["bh"]["history_floor"],963801)
        self.assertEqual(doc["checks"]["bitcoin"]["txindex"],"ready")
        self.assertEqual(self.bh.calls[-1],("get_block_commit",[964285]))
        self.assertIn(("getindexinfo",["txindex"]),self.btc.calls)
        self.assertEqual(doc["checks"]["bitcoin_bh"],{"status":"passed","height":964285})
        self.assertNotIn("a"*64,result.stdout)
        self.assertTrue(all(h and h.startswith("Basic ") for h in self.auth_headers))
        self.assertNotIn("eth_sendRawTransaction",dict(self.chain.calls))
        for value in ("NEVER_FORWARD", "127.0.0.1", str(self.root), self.chain.transaction):
            self.assertNotIn(value,result.stdout+result.stderr)

    def test_upstream_failures_and_pending(self):
        for method, result, stage, code in (
            ("eth_chainId","0x2","identity","CHAIN_MISMATCH"),
            ("eth_syncing",{},"identity","CHAIN_SYNCING"),
            ("eth_getBalance",RpcFixtureError("missing trie node private text"),"history","HISTORICAL_STATE_UNAVAILABLE"),
            ("debug_traceTransaction",RpcFixtureError("forbidden method",-32601),"trace","RPC_AUTH"),
            ("debug_traceBlockByNumber",RpcFixtureError("unknown private method",-32601),"trace","TRACING_UNAVAILABLE"),
        ):
            with self.subTest(method=method):
                self.chain.failures = {method:result}
                report = self.report()
                self.assertEqual(report["status"],"blocked")
                self.assertEqual(report["checks"][stage]["code"],code)
                self.assertEqual(report["checks"]["canonical"]["status"],"not_run")
                self.assertNotIn("private",json.dumps(report))
        self.chain.failures = {}
        self.chain.transaction_block = None
        self.source["rpc"].pop("transaction")
        report = self.report()
        self.assertEqual(report["status"],"limited")
        self.assertEqual(report["checks"]["trace"]["status"],"pending_no_transaction_sample")

    def test_optional_mismatch_and_lag(self):
        self.ix.responses["get_rpc_info"]["activation_registry_id"] = "0"*64
        self.bh.responses["get_block_commit"]["block_commit"] = "0"*64
        self.btc.responses["getblockchaininfo"]["chain"] = "regtest"
        report = self.report()
        self.assertEqual(report["status"],"blocked")
        for key,code in [("indexer","INDEXER_NETWORK"),("bh","BH_CHANGED"),("bitcoin","BTC_NETWORK")]:
            self.assertEqual(report["checks"][key]["code"],code)
        self.ix.responses["get_rpc_info"]["features"] = []
        self.bh.responses["get_readiness"]["query_ready"] = False
        self.btc.responses["getblockchaininfo"].update(chain="main",initialblockdownload=True)
        checks = self.report()["checks"]
        self.assertEqual(checks["indexer"]["code"],"INDEXER_INCOMPATIBLE")
        self.assertEqual(checks["bh"]["status"],"syncing")
        self.assertEqual(checks["bitcoin"]["status"],"syncing")
        self.btc.responses["getblockchaininfo"].update(initialblockdownload=False,pruned=True)
        self.btc.responses["getindexinfo"]["txindex"]["best_block_height"] = 0
        btc = self.report()["checks"]["bitcoin"]
        self.assertEqual((btc["status"],btc["txindex"]), ("limited","syncing"))

    def test_same_height_cross_check(self):
        self.bh.responses["get_readiness"]["stable_height"] = 964280
        self.bh.responses["get_block_commit"]["block_height"] = 964280
        self.btc.hashes[964280] = "d"*64
        result = self.report()
        self.assertEqual(result["checks"]["bitcoin_bh"]["code"],"BTC_BH_MISMATCH")
        self.assertEqual(result["status"],"blocked")
        self.assertNotIn("d"*64,json.dumps(result))
        self.btc.hashes[964280] = "a"*64
        self.assertEqual(self.report()["checks"]["bitcoin_bh"]["height"],964280)

    def test_reference_and_identity_scope(self):
        fork = PublicRpcFixture(self.identity)
        fork.fork = True
        with rpc_server(fork) as reference:
            self.source["rpc"]["reference_url"] = reference
            result = self.report()
            self.assertEqual(result["checks"]["identity"]["code"], "CHECKPOINT_MISMATCH")
        self.source["rpc"].pop("reference_url")
        self.source["rpc"].pop("transaction")
        self.source["rpc"].pop("historical_block")
        self.chain.height = 0
        self.chain.transaction_block = None
        result = self.report()
        self.assertEqual(result["status"],"limited")
        self.assertEqual(result["checks"]["history"]["status"],"genesis_only")
        self.assertEqual(result["checks"]["trace"]["status"],"pending_no_transaction_sample")

    def test_endpoint_and_network_scope(self):
        for url in ("http://127.0.0.1:8545","http://[::1]","https://169.254.169.254",
                    "https://1.1.1.1","http://10.1.1.1?token=x","http://user:pw@10.0.0.2",
                    "http://internal.test","https://[::ffff:127.0.0.1]"):
            with self.subTest(url=url),self.assertRaises(ValueError):
                destination(url,"external")
        self.assertEqual(destination("http://192.168.1.25:8545","external"),("192.168.1.25",8545))
        with patch("socket.getaddrinfo",return_value=[(0,0,0,0,("10.0.0.2",443)),(0,0,0,0,("8.8.8.8",443))]):
            with self.assertRaises(Rejected):
                destination("https://node.example","external")
        with self.assertRaises(Rejected):
            destination("http://192.168.1.25","external",tls=True)
        with self.assertRaises(Rejected):
            destination("http://192.168.1.25","local-node")
        self.source["bitcoin"]["auth_file"] = str(self.root / "unknown")
        self.write()
        result = subprocess.run([KIT/"usdb-explorer","server","discover","--config",self.config],
                                text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,1)
        self.assertEqual(json.loads(result.stdout)["error"],"INVALID_CONFIG")
        self.assertNotIn(str(self.root),result.stdout+result.stderr)


class WizardTests(Setup):
    def test_only_create_reviewed_draft(self):
        with redirect_stdout(io.StringIO()):
            public.prepare(self.config,self.state)
        before = public.file_hashes(self.state)
        source = self.config.read_bytes()
        wizard = Wizard(self.args)
        form = wizard.options()["fields"]
        self.assertNotIn(str(self.auth),json.dumps(wizard.options()))
        for invalid in ({**form,"auth_file":str(self.config)},{**form,"bitcoin_url":"http://127.0.0.1:1"}):
            with self.assertRaises(Rejected):
                wizard.process("probe",invalid)
        result = wizard.process("probe",form)
        self.assertEqual(result["status"],"ready")
        request = {"review":result["review"],"accept_limited":False}
        with self.assertRaises(Rejected):
            wizard.process("save",{**request,"mode":"external"})
        with patch("server_connect.time.monotonic",return_value=wizard.review[1]+121):
            with self.assertRaisesRegex(Rejected,"RECHECK_REQUIRED"):
                wizard.process("save",request)
        self.assertFalse(self.output.exists())
        wizard.process("save",request)
        self.assertEqual(self.output.stat().st_mode & 0o777,0o600)
        value, identity = load_config(self.output,KIT)
        self.assertEqual((value,identity),load_config(self.config,KIT))
        self.assertEqual(source,self.config.read_bytes())
        self.assertEqual(before,public.file_hashes(self.state))
        self.assertNotIn("NEVER_FORWARD",self.output.read_text())
        with self.assertRaisesRegex(Rejected,"OUTPUT_EXISTS"):
            wizard.process("save",request)

    def test_recheck_discard_and_drift(self):
        wizard = Wizard(self.args)
        form = wizard.options()["fields"]
        result = wizard.process("probe",form)
        self.chain.failures["eth_chainId"] = "0x2"
        self.assertNotIn("review",wizard.process("probe",form))
        with self.assertRaisesRegex(Rejected,"RECHECK_REQUIRED"):
            wizard.process("save",{"review":result["review"],"accept_limited":False})
        self.chain.failures.clear()
        self.bh.responses["get_readiness"]["query_ready"] = False
        result = wizard.process("probe",form)
        request = {"review":result["review"],"accept_limited":False}
        with self.assertRaisesRegex(Rejected,"REVIEW_LIMITS"):
            wizard.process("save",request)
        self.source["trends"] = {"enabled":True}
        self.write()
        with self.assertRaisesRegex(Rejected,"SOURCE_CHANGED"):
            wizard.process("save",{**request,"accept_limited":True})
        self.assertFalse(self.output.exists())

    def test_optional_disable_retains_explicit_null_and_no_overwrite(self):
        wizard = Wizard(self.args)
        form = dict(wizard.options()["fields"],indexer_url="",balance_history_url="",bitcoin=False)
        result = wizard.process("probe",form)
        self.assertEqual(result["checks"]["indexer"]["status"],"disabled")
        self.assertEqual(self.ix.calls+self.bh.calls+self.btc.calls,[])
        self.output.write_text("unrelated")
        with self.assertRaisesRegex(Rejected,"OUTPUT_EXISTS"):
            wizard.process("save",{"review":result["review"],"accept_limited":False})
        self.assertEqual(self.output.read_text(),"unrelated")
        self.output.unlink()
        wizard.process("save",{"review":result["review"],"accept_limited":False})
        self.assertIsNone(load_config(self.output,KIT)[0]["rpc"]["indexer_url"])

    def test_fresh_install_and_wrong_network_safety(self):
        self.args.config = None
        with patch("server_connect.BASE",self.root/"empty"):
            wizard = Wizard(self.args)
            form = wizard.options()["fields"]
            self.assertFalse(form["bitcoin"])
            self.assertEqual(form["indexer_url"],"http://127.0.0.1:28020")
            form.update(read_url=self.source["rpc"]["read_url"],indexer_url=self.source["rpc"]["indexer_url"])
            self.ix.responses["get_rpc_info"]["network"] = "regtest"
            result = wizard.process("probe",form)
            self.assertNotIn("review",result)
            self.assertEqual(result["checks"]["indexer"]["code"],"INDEXER_NETWORK")
            form["indexer_url"] = ""
            result = wizard.process("probe",form)
            wizard.process("save",{"review":result["review"],"accept_limited":True})
            self.assertFalse(self.state.exists())
            self.assertEqual(load_config(self.output,KIT)[0]["ingress"]["exposure"],"private")

    def test_authenticated_api_scope(self):
        wizard = Wizard(self.args)
        with console(token="pass",wizard=wizard) as url:
            def send(path, *, method="POST", origin=url, password="pass", value=None):
                client = HTTPConnection(url.split("//")[1],timeout=10)
                try:
                    client.request(method,path,body=json.dumps(value),headers={"Origin":origin,
                        "Content-Type":"application/json","Authorization":"Bearer "+password})
                    response = client.getresponse()
                    return response.status,json.loads(response.read())
                finally:
                    client.close()
            self.assertEqual(send(CONNECT,method="GET",password="wrong")[0],401)
            self.assertEqual(send(CONNECT+"/probe",origin="http://evil.test")[0],403)
            self.assertEqual(send(CONNECT+"/save",password="wrong")[0],401)
            self.assertEqual(send(CONNECT+"/apply")[0],404)
            self.assertEqual(send(CONNECT+"/probe",value={"mode":"fake"})[0],409)
            self.assertEqual(send(CONNECT+"/probe",value={"mode":"s"*9000})[0],400)
            code,options = send(CONNECT,method="GET")
            self.assertEqual(code,200)
            self.assertNotIn("NEVER_FORWARD",json.dumps(options))
            code,report = send(CONNECT+"/probe",value=options["fields"])
            self.assertEqual((code,report["status"]),(200,"ready"))
            self.assertFalse(self.output.exists())
            self.assertEqual(send(CONNECT+"/save",value={"review":report["review"],"accept_limited":False})[0],200)
            self.assertTrue(self.output.exists())
        with console(token="pass",path=self.root/"session") as url:
            self.assertEqual(send(CONNECT,method="GET",origin=url)[0],404)
            self.assertEqual(send(CONNECT+"/probe",origin=url)[0],405)


@unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"),"requires Chromium")
class BrowserTests(Setup):
    def shot(self,page,name):
        if directory := os.environ.get("EXPLORER_SCREENSHOTS"):
            path = Path(directory)
            path.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=path/(name+".png"),full_page=True)

    def test_browser_wizard(self):
        from playwright.sync_api import sync_playwright,expect
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ["EXPLORER_CHROMIUM"],
                                                 args=["--no-sandbox","--no-proxy-server"])
            page = browser.new_page(viewport={"width":1366,"height":940},locale="zh-CN")
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror",lambda error:errors.append(str(error)))
            with console() as url:
                page.goto(url+"#node")
                page.click("#tryWizard")
                page.click("#next")
                expect(page.locator("#wizard")).to_contain_text("节点检查通过")
                page.click("#next")
                page.click("#next")
                expect(page.locator("#wizard")).to_contain_text("演示完成")
                page.click("#finish")
                self.assertFalse(self.chain.calls)
            with console(token="pass",wizard=Wizard(self.args)) as url:
                page.goto(url)
                page.fill("#secret","pass")
                page.click("#login button")
                expect(page.locator("#wizard")).to_be_visible()
                self.shot(page,"connect")
                page.check('input[value="external"]')
                expect(page.locator('[name="read_url"]')).to_have_value("")
                page.check('input[value="local-node"]')
                expect(page.locator('[name="read_url"]')).to_have_value(self.source["rpc"]["read_url"])
                self.chain.failures["eth_chainId"] = "0x0"
                page.click("#next")
                expect(page.locator("#wizard")).to_contain_text("暂不满足")
                expect(page.locator("#next")).to_have_count(0)
                self.chain.failures.clear()
                self.ix.responses["get_readiness"]["query_ready"] = False
                page.click("#back")
                page.click("#next")
                expect(page.locator("#wizard")).to_contain_text("部分能力受限")
                self.shot(page,"capabilities")
                page.set_viewport_size({"width":390,"height":844})
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
                self.shot(page,"capabilities-mobile")
                page.click("#next")
                page.click("#next")
                self.assertFalse(self.output.exists())
                page.check("#ack")
                page.click("#next")
                expect(page.locator("#wizard")).to_contain_text("配置草稿已保存")
                self.assertTrue(self.output.exists())
                self.assertEqual(page.evaluate("localStorage.length + sessionStorage.length"),0)
                page.click("#logout")
                expect(page.locator("#wizard")).to_be_hidden()
                self.assertNotIn("127.0.0.1",page.locator("body").text_content())
            browser.close()
            self.assertEqual(errors,[])


if __name__ == "__main__":
    unittest.main()
