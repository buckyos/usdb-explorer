"""Accept the optional address index with a private fake Core and Esplora, never a live node."""
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from common.explorer_client import BTC_ADDRESS, ROOT, activity_records, running

KIT = ROOT / "explorer"
sys.path.insert(0, str(KIT))
import esplora
import esplora_checks as checks
import usdb_public as public


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, raw, status=200):
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.headers.get("Authorization") != "Basic dXNlcjp0ZXN0":
            return self.reply(b"secret", 401)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        fixture = self.server.fixture
        method = body["method"]
        fixture.methods.append(method)
        if method == "getblockhash":
            result = fixture.chain[body["params"][0]]
        elif method == "getblockchaininfo":
            result = {"bestblockhash": fixture.chain[2], **fixture.info}
        elif method == "getchainstates":
            result = {"chainstates": [{"bestblockhash": fixture.chain[2], "blocks": 2, **c} for c in fixture.chains]}
        else:
            return self.reply(b"secret", 500)
        self.reply(json.dumps(dict(result=result, id=1, error=None)).encode())

    def do_GET(self):
        fixture = self.server.fixture
        fixture.paths.append(self.path)
        if self.headers.get("Authorization"):
            return self.reply(b"credentials leaked", 500)
        if self.path == "/metrics":
            return self.reply(fixture.metrics)
        if fixture.status != 200:
            return self.reply(b"secret", fixture.status)
        key = self.path.removeprefix("/api")
        value = fixture.data.get(key)
        if value is None:
            return self.reply(b"unknown", 404)
        self.reply(value.encode())


class EsploraTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.state = self.folder / "esplora"
        self.input = self.folder / "esplora.json"
        self.auth = self.folder / "auth"
        self.auth.write_text("user:test")
        self.auth.chmod(0o600)
        self.config = dict(metrics_url="http://127.0.0.1:4224", url="http://127.0.0.1:3001", bitcoin_url="http://127.0.0.1:8332",
                           auth_file=str(self.auth), memory_gib=4, cpus=2, min_free_gib=1,
                           image="example.test/electrs@sha256:" + "ab" * 32)
        self.status = 200
        self.metrics = b"initial_sync_height 1\ninitial_sync_progress_pct 50\nprocess_memory_rss 65536\nforeign secret"
        self.paths, self.methods = [], []
        self.info = dict(chain="main", blocks=2, headers=2, pruned=False, initialblockdownload=False)
        self.chains = [dict(validated=True)]
        self.chain = [checks.GENESIS, "1"*64, "2"*64]
        self.data = {f"/block-height/{i}": h for i, h in enumerate(self.chain)}
        self.data.update({"/blocks/tip/height": "2", "/blocks/tip/hash": self.chain[2]})

    def serve(self):
        for key in ("url", "bitcoin_url", "metrics_url"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.fixture = self
            context = running(server)
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
            self.config[key] = f"http://127.0.0.1:{server.server_port}"

    def cli(self, action, *extra, code=0, error=None, gateway=False):
        out, err = io.StringIO(), io.StringIO()
        args = ["esplora", action, "--gateway-state-dir" if gateway else "--state-dir", str(self.state), *extra]
        if action == "prepare":
            public.write_json(self.input, self.config)
            args.extend(["--config", str(self.input)])
        with redirect_stdout(out), redirect_stderr(err):
            result = public.main(args)
        self.assertEqual(result, code, err.getvalue() + out.getvalue())
        for secret in ("user:test", "dXNlcjp0ZXN0", "secret"):
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        if error:
            self.assertIn(error, err.getvalue())
            return
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue())

    def test_isolated_compose(self):
        self.assertEqual(self.cli("status")["status"], "NOT_PREPARED")
        self.assertFalse(self.state.exists())
        self.cli("down", code=1, error="not prepared")
        self.assertEqual(list(self.folder.iterdir()), [self.auth])
        self.assertEqual(self.cli("prepare")["gateway_source"], {"url": self.config["url"]})
        config, doc = esplora.deployment(self.state)
        self.assertEqual(config, self.config)
        self.assertNotIn("user:test", json.dumps(doc))
        self.assertEqual(list(doc["services"]), ["electrs"])
        service = doc["services"]["electrs"]
        self.assertEqual(service["network_mode"], "host")
        self.assertNotIn("ports", service)
        self.assertIn("--jsonrpc-import", service["command"])
        self.assertNotIn("--cookie", service["command"])
        self.assertTrue(service["read_only"])
        self.assertEqual([v["read_only"] for v in service["volumes"]], [False, True])
        self.assertEqual({v["source"] for v in service["volumes"]}, {str(self.auth), str(self.state / "index")})
        self.assertEqual(service["mem_limit"], "4g")
        self.assertEqual(service["cpus"], 2)
        self.cli("prepare", code=1, error="--replace")
        with public.operation_lock(self.state):
            self.cli("down", code=1, error="another operation")
        with mock.patch.object(public, "docker", side_effect=AssertionError("must reject before Docker access")):
            self.state = self.state / "index" / "nested"
            self.cli("prepare", code=1, error="independent state directory")
            self.assertEqual(list(self.state.parent.iterdir()), [])
            self.state = self.state.parent.parent
        if shutil.which("docker") and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0:
            subprocess.run(["docker", "compose", "-f", self.state / "runtime/compose.json", "config", "--quiet"],
                           check=True, timeout=15)

    def test_invalid_settings_and_unsafe_paths(self):
        for key, value in (("image", "electrs:latest"), ("url", "http://0.0.0.0:3000"),
                           ("url", "http://127.0.0.1:8332"), ("bitcoin_url", "http://127.0.0.1:8888/other"),
                           ("cpus", True), ("memory_gib", 0), ("min_free_gib", -1),
                           ("auth_file", "relative"), ("auth_file", str(self.state / "auth")),
                           ("other", "no")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                esplora.validate({**self.config, key: value}, self.state)
        self.auth.chmod(0o644)
        self.cli("prepare", code=1, error="CORE_AUTH_FILE_INVALID")
        self.auth.chmod(0o600)
        self.state.mkdir()
        (self.state / "irrelevant").touch()
        self.cli("prepare", "--replace", code=1, error="new Esplora directory")
        self.assertEqual(len(list(self.state.iterdir())), 1)

    def test_existing_gateway_optional_and_rollback(self):
        self.serve()
        config = public.read_json(KIT / "config.example.json")
        with mock.patch.object(public, "docker", side_effect=AssertionError("unexpected Docker access")):
            for n, settings in enumerate(({}, {"esplora": dict(url=self.config["url"] + "/api",
                                                               transactions=False, mempool=False)}, {})):
                config["bitcoin_addresses"] = settings
                public.write_json(self.input, config)
                self.state = self.folder / f"gateway-{n}"
                public.prepare(self.input, self.state)
                doc = public.read_json(self.state / "compose.json")
                self.assertNotIn("electrs", doc["services"])
                if not settings:
                    self.assertEqual(self.cli("status", gateway=True)["status"], "DISABLED")
                    self.assertEqual(self.cli("check", gateway=True, code=1)["status"], "DISABLED")
                else:
                    self.assertEqual(self.cli("status", gateway=True)["features"], ["utxos"])
                    self.assertEqual(self.cli("check", gateway=True)["status"], "OK")
                    self.assertTrue(self.paths and all(path.startswith("/api/") for path in self.paths))
                    self.cli("down", code=1, error="independent state directory")
        self.assertEqual(self.methods, [])

    def test_preflight_and_preservation(self):
        self.serve()
        self.cli("prepare")
        runtime = self.state / "runtime"
        project = esplora.deployment(self.state)[1]["name"]
        record = self.state / "index" / "data"
        record.write_bytes(b"preserve me")
        with (mock.patch.object(public, "require_local_docker"),
              mock.patch.object(public, "project_containers", return_value=[]) as containers,
              mock.patch.object(public, "compose") as compose,
              mock.patch.object(public, "docker", return_value=mock.Mock(stdout='{"MemTotal": 1}')) as docker,
              mock.patch.object(checks.shutil, "disk_usage", return_value=mock.Mock(free=0)) as disk):
            self.cli("up", code=1, error="disk space")
            disk.return_value.free = 20 * checks.GIB
            docker.side_effect = lambda args: mock.Mock(stdout='{"MemTotal": 1}' if args[0] == "info" else "")
            self.cli("up", code=1, error="host RAM")
            docker.side_effect = lambda args: mock.Mock(stdout='{"MemTotal": 17179869184}' if args[0] == "info" else "")
            for k, v, message in [("pruned", True, "CORE_PRUNED"), ("headers", 3, "CORE_SYNCING"),
                                  ("chain", "test", "CORE_WRONG_NETWORK"), ("initialblockdownload", True, "CORE_SYNCING")]:
                with mock.patch.dict(self.info, {k: v}):
                    self.cli("up", code=1, error=message)
            self.chains.append(dict(validated=False))
            self.cli("up", code=1, error="CORE_HISTORY_PENDING")
            self.chains.pop()
            with mock.patch.dict(self.chains[0], blocks=1):
                self.cli("up", code=1, error="CORE_TIP_CHANGED")
            self.auth.write_text("user:wrong")
            self.cli("up", code=1, error="CORE_HTTP_401")
            self.auth.write_text("user:test")
            compose.assert_not_called()
            self.assertEqual(self.cli("up")["status"], "START_REQUESTED")
            compose.assert_called_once_with(runtime, ["--project-name", project, "up", "-d", "electrs"],
                                            capture=True, timeout=600)
            containers.return_value = [{"Config": {"Labels": {}}}]
            self.cli("down", code=1, error="another deployment")
            containers.return_value = []
            self.auth.unlink()
            self.cli("down")
            compose.assert_called_with(runtime, ["--project-name", project, "down"], capture=True, timeout=180)
            self.auth.write_text("user:test")
            self.auth.chmod(0o600)
            self.config["cpus"] = 3
            self.cli("prepare", "--replace")
            self.assertEqual(esplora.deployment(self.state)[1]["name"], project)
            self.assertEqual(record.read_bytes(), b"preserve me")
            self.assertEqual(len(list(self.state.glob("runtime.backup-*"))), 1)
            (runtime / "compose.json").write_text("{}")
            self.cli("up", code=1, error="deployment file changed")

    def test_failure_recovery_and_core_comparison(self):
        self.serve()
        self.cli("prepare")
        with mock.patch.object(checks.shutil, "disk_usage", return_value=mock.Mock(free=2 * checks.GIB)):
            for code in (302, 429, 503):
                self.status = code
                self.assertEqual(self.cli("check", code=1)["status"], f"ESPLORA_HTTP_{code}")
            self.status = 200
            for key, value, expected in (("/block-height/0", "a"*64, "ESPLORA_WRONG_NETWORK"),
                                         ("/blocks/tip/height", "0", "ESPLORA_INVALID_HEIGHT"),
                                         ("/blocks/tip/hash", "x"*400, "ESPLORA_OVERSIZED"),
                                         ("/blocks/tip/hash", "bad", "ESPLORA_INVALID_HASH"),
                                         ("/block-height/2", "b"*64, "TIP_CHANGED")):
                with mock.patch.dict(self.data, {key: value}):
                    self.assertEqual(self.cli("check", code=1)["status"], expected)
            self.metrics = b"stale_cleanup_failing 1"
            self.assertEqual(self.cli("check", code=1)["status"], "STALE_CLEANUP_PENDING")
            self.metrics = b"initial_sync_progress_pct NaN"
            self.assertEqual(self.cli("check")["samples"][0]["metrics"]["status"], "METRICS_UNAVAILABLE")
            self.chain[2] = "f"*64
            self.assertEqual(self.cli("check", code=1)["status"], "CORE_BLOCK_MISMATCH")
            self.chain[2] = "2"*64
            self.assertEqual(self.cli("check")["status"], "OK")
            self.assertEqual(set(self.methods), {"getblockhash", "getblockchaininfo", "getchainstates"})

    def test_gateway_latency_acceptance(self):
        from test_client_entry import Handler as Website
        server = ThreadingHTTPServer(("127.0.0.1", 0), Website)
        server.seen, server.live, server.data = [], None, activity_records()
        server.data["/api/usdb/v1/overview"]["bitcoin_address_capabilities"].update(
            transactions=False, mempool=False)
        env = dict(os.environ, EXPLORER_LIVE_ORIGIN=f"http://127.0.0.1:{server.server_port}",
                   EXPLORER_LIVE_BTC_ADDRESS=BTC_ADDRESS, EXPLORER_LIVE_ACTIVITY_SAMPLES="1")
        with running(server):
            proc = subprocess.run([sys.executable, "-B", str(ROOT / "tests/test_client_live.py"),
                                   "LiveBitcoinAddress.test_activity_latency"], env=env,
                                  capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(BTC_ADDRESS, proc.stdout)
        result = json.loads(proc.stdout)["operations"]
        self.assertEqual(set(result), {"utxos"})
        self.assertEqual(result["utxos"]["samples"], 1)
        self.assertIn("p95_ms", result["utxos"])
        self.assertEqual([path.rsplit("/", 1)[1] for path, _ in server.seen], ["overview", "overview", "utxos"])

    def test_measure_reorg_growth_and_catchup(self):
        self.serve()
        self.cli("prepare")
        self.data.update({"/blocks/tip/height": "1", "/blocks/tip/hash": self.chain[1]})
        index = self.state / "index"
        self.cli("measure", "--phase", "catchup", "--samples", "1", code=1, error="samples")

        def advance(_):
            self.data.update({"/blocks/tip/height": "2", "/blocks/tip/hash": self.chain[2]})
            (index / "sst").write_bytes(b"x" * 16384)

        def replace(_):
            self.chain[2] = "3"*64
            self.data.update({"/block-height/2": self.chain[2], "/blocks/tip/hash": self.chain[2]})

        with mock.patch.object(checks.shutil, "disk_usage", return_value=mock.Mock(free=2 * checks.GIB)):
            with mock.patch.object(checks.time, "sleep", advance):
                result = self.cli("measure", "--phase", "catchup", "--samples", "2")
            self.assertEqual(result["samples"][0]["lag_blocks"], 1)
            self.assertEqual(result["samples"][0]["status"], "CATCHING_UP")
            self.assertEqual(result["failures"], 1)
            self.assertGreater(result["growth_bytes"], 0)
            self.assertEqual(result["previous_blocks_replaced"], 0)
            with mock.patch.object(checks.time, "sleep", replace):
                result = self.cli("measure", "--phase", "reorg", "--samples", "2")
            self.assertEqual(result["previous_blocks_replaced"], 1)
            self.assertEqual(result["failures"], 0)
            self.assertIn("probe_p95_ms", result)
            self.status = 503
            with mock.patch.object(checks.time, "sleep", lambda _: setattr(self, "status", 200)):
                result = self.cli("measure", "--phase", "bootstrap", "--samples", "2")
            self.assertEqual(result["failures"], 1)
            self.assertEqual(result["status"], "OK")
            self.assertIn("first_ok_ms", result)
            self.assertEqual(result["samples"][0]["metrics"]["initial_sync_height"], 1)
            self.assertEqual(result["max_sampled_rss_bytes"], 65536)


if __name__ == "__main__":
    unittest.main()
