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
import time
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


class DiskGuardTest(unittest.TestCase):
    """Exercise the actual PID 1 script with a synthetic capacity reading and real child process."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.capacity = self.folder / "capacity"
        self.started = self.folder / "started"
        self.stopped = self.folder / "stopped"
        self.guard = KIT / "assets/guard-electrs.sh"
        self.env = dict(os.environ, PATH=f"{self.folder}:" + os.environ["PATH"])
        for name, code in {
            "stat": 'test "$4" = "/data" || exit 1\ncat capacity',
            "sleep": 'exec /bin/sleep 0.05',
            "sample": 'trap "touch stopped; exit 0" TERM\ntouch started\nwhile :; do /bin/sleep 0.02; done',
        }.items():
            script = self.folder / name
            script.write_text("#!/bin/sh\n" + code + "\n")
            script.chmod(0o700)

    def start(self, *args):
        proc = subprocess.Popen(["/bin/sh", self.guard, "8192", *args], cwd=self.folder,
                                env=self.env, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(proc.stderr.close)

        def cleanup():
            if proc.poll() is None:
                os.killpg(proc.pid, 9)
                proc.wait(timeout=2)

        self.addCleanup(cleanup)
        return proc

    def running(self):
        self.capacity.write_text("3 4096")
        proc = self.start("sample")
        for _ in range(200):
            if self.started.exists():
                return proc
            if proc.poll() is not None:
                self.fail(proc.stderr.read())
            time.sleep(.01)
        self.fail("sample process did not start")

    def test_block_at_threshold_or_when_probe_fails(self):
        for raw, code in (("2 4096", 75), ("0 4096", 75), ("? ?", 76), ("1 0", 76), ("", 76)):
            with self.subTest(raw=raw):
                self.capacity.write_text(raw)
                proc = self.start("sample")
                self.assertEqual(proc.wait(timeout=3), code, proc.stderr.read())
                self.assertFalse(self.started.exists())

    def test_shutdown_on_capacity_loss_and_manual_recovery(self):
        proc = self.running()
        next_value = self.folder / "next"
        next_value.write_text("1 4096")
        next_value.replace(self.capacity)
        self.assertEqual(proc.wait(timeout=3), 75, proc.stderr.read())
        self.assertTrue(self.stopped.exists())
        self.stopped.unlink()
        self.started.unlink()
        proc = self.running()
        proc.terminate()
        self.assertEqual(proc.wait(timeout=3), 0, proc.stderr.read())
        self.assertTrue(self.stopped.exists())

    def test_failed_measurement_stops_child(self):
        proc = self.running()
        self.capacity.unlink()
        self.assertEqual(proc.wait(timeout=3), 76, proc.stderr.read())
        self.assertTrue(self.stopped.exists())

    def test_propagate_indexer_failure(self):
        self.capacity.write_text("3 4096")
        for code in (0, 42, 75, 76):
            with self.subTest(code=code):
                proc = self.start("/bin/sh", "-c", f"exit {code}")
                expected = 1 if code in (75, 76) else code
                self.assertEqual(proc.wait(timeout=3), expected, proc.stderr.read())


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
        if action in ("prepare", "install"):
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
        if action == "install":
            self.assertIn(err.getvalue(), ("Building electrs locally. The first build may take up to two hours.\n",
                                            "Pulling the pinned electrs image.\n", ""))
        else:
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
        self.assertEqual([v["read_only"] for v in service["volumes"]], [False, True, True])
        self.assertEqual({v["source"] for v in service["volumes"]},
                         {str(self.auth), str(self.state / "index"), str(self.state / "runtime/guard-electrs.sh")})
        self.assertEqual(service["entrypoint"], ["/bin/sh", "/guard-electrs.sh", str(checks.GIB),
                                                 "/usr/local/bin/electrs"])
        self.assertNotIn("--lightmode", service["command"])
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
        self.validate_compose()

    def validate_compose(self):
        if shutil.which("docker") and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0:
            subprocess.run(["docker", "compose", "-f", self.state / "runtime/compose.json", "config", "--quiet"],
                           check=True, timeout=15)

    def test_light_mode_is_bound_to_the_index(self):
        self.config["mode"] = "light"
        report = self.cli("prepare")
        self.assertEqual(report["mode"], "light")
        self.assertTrue(report["disk_guard"])
        config, doc = esplora.deployment(self.state)
        self.assertEqual(config["mode"], "light")
        service = doc["services"]["electrs"]
        self.assertEqual(service["command"].count("--lightmode"), 1)
        self.assertEqual(service["restart"], "no")
        with mock.patch.object(public, "docker", side_effect=AssertionError("unexpected Docker access")):
            self.config.pop("mode")
            self.cli("prepare", "--replace", code=1, error="mode cannot change")
            self.config.update(mode="full", image="build")
            self.cli("install", "--replace", code=1, error="mode cannot change")
            guard = self.state / "runtime/guard-electrs.sh"
            guard.write_text("exit 0")
            self.cli("up", code=1, error="deployment file changed")

    def test_legacy_full_needs_guard_before_start(self):
        self.cli("prepare")
        runtime = self.state / "runtime"
        data = self.state / "index/data"
        data.write_text("existing full index")
        manifest = public.read_json(runtime / "esplora.json")
        doc = public.read_json(runtime / "compose.json")
        service = doc["services"]["electrs"]
        service["volumes"].pop()
        service["entrypoint"] = ["/usr/local/bin/electrs"]
        public.write_json(runtime / "compose.json", doc)
        (runtime / "guard-electrs.sh").unlink()
        manifest.pop("mode")
        manifest["files"].pop("guard-electrs.sh")
        manifest["files"]["compose.json"] = public.digest(runtime / "compose.json")
        public.write_json(runtime / "esplora.json", manifest)
        with (mock.patch.object(esplora, "containers", return_value=[]) as containers,
              mock.patch.object(public, "compose") as compose,
              mock.patch.object(checks, "metrics", return_value={})):
            before = self.cli("status")
            self.assertEqual(before["mode"], "full")
            self.assertFalse(before["disk_guard"])
            self.cli("up", code=1, error="legacy index")
            compose.assert_not_called()
            self.cli("down")
            self.config["mode"] = "light"
            self.cli("prepare", "--replace", code=1, error="mode cannot change")
            self.config["mode"] = "full"
            self.cli("prepare", "--replace")
            containers.return_value = [{"State": {"Status": "exited", "ExitCode": 75}}]
            after = self.cli("status")
            self.assertTrue(after["disk_guard"] and after["guard_stop"])
            self.assertEqual(after["exit_codes"], [75])
            self.assertEqual(data.read_text(), "existing full index")

    def test_local_build_isolated_and_pinned(self):
        self.config.update(image="build", mode="light")
        self.cli("prepare", code=1, error="esplora install")
        image_id = "sha256:" + "a" * 64
        info = dict(Id=image_id, Config={"Labels": {
            "org.opencontainers.image.source": "https://github.com/Blockstream/electrs",
            "org.opencontainers.image.revision": esplora.ELECTRS_REVISION}})
        calls = []

        def docker(args, **kwargs):
            calls.append(args)
            if args[0] == "buildx":
                self.assertIn("--load", args)
                context = Path(args[-1])
                self.assertEqual(list(context.iterdir()), [context / "Dockerfile"])
                recipe = (context / "Dockerfile").read_text()
                self.assertEqual(recipe.count("@sha256:"), 2)
                self.assertIn(esplora.ELECTRS_REVISION, recipe)
                self.assertNotIn(str(self.auth), recipe)
                return
            self.assertEqual(args[:2], ["image", "inspect"])
            return mock.Mock(stdout=json.dumps([info]))

        with (mock.patch.object(public, "require_local_docker"),
              mock.patch.object(public, "docker", side_effect=docker),
              mock.patch.object(checks.shutil, "disk_usage", return_value=mock.Mock(free=2 * checks.GIB))):
            report = self.cli("install")
            self.assertEqual(report["status"], "INSTALLED")
            self.assertEqual(report["image"], image_id)
            self.assertEqual(calls[0][-2], calls[1][-1])
            self.assertEqual(len(calls), 2)
            self.assertEqual(public.read_json(self.input)["image"], "build")
            config, doc = esplora.deployment(self.state)
            self.assertEqual(config["image"], image_id)
            service = doc["services"]["electrs"]
            self.assertEqual(service["image"], image_id)
            self.assertEqual(service["pull_policy"], "never")
            self.validate_compose()
            self.assertIn("--lightmode", service["command"])
            with (mock.patch.object(esplora, "containers", return_value=[]),
                  mock.patch.object(public, "require_resources"),
                  mock.patch.object(checks, "core_tip", return_value=123),
                  mock.patch.object(public, "compose") as compose):
                self.cli("up")
                compose.assert_called_once()
                self.assertEqual(calls[-1], ["image", "inspect", image_id])
                info["Id"] = "sha256:" + "b" * 64
                self.cli("up", code=1, error="mismatch")
                compose.assert_called_once()
            with self.assertRaisesRegex(ValueError, "mismatch"):
                esplora.verify_built_image(image_id)
            info["Config"]["Labels"].clear()
            with self.assertRaisesRegex(ValueError, "mismatch"):
                esplora.verify_built_image("local:test")

    def test_install_preserves_generation_on_failure(self):
        image = self.config["image"]
        info = dict(Id="sha256:" + "b" * 64, RepoDigests=[image])
        with (mock.patch.object(public, "require_local_docker"),
              mock.patch.object(esplora, "containers", return_value=[]) as containers,
              mock.patch.object(public, "docker", return_value=mock.Mock(stdout=json.dumps([info]))) as docker,
              mock.patch.object(checks.shutil, "disk_usage", return_value=mock.Mock(free=checks.GIB)) as disk):
            self.cli("install", code=1, error="disk space")
            self.assertFalse(self.state.exists())
            docker.assert_not_called()
            disk.return_value.free = 2 * checks.GIB
            self.assertEqual(self.cli("install")["image"], image)
            self.assertEqual([call.args[0] for call in docker.call_args_list],
                             [["pull", image], ["image", "inspect", image]])
            old = public.file_hashes(self.state)
            containers.return_value = [object()]
            self.cli("install", "--replace", code=1, error="esplora down")
            containers.return_value = []
            self.config["image"] = "example.test/electrs@sha256:" + "ee" * 32
            self.cli("install", "--replace", code=1, error="digest mismatch")
            self.config["image"] = image
            self.config["cpus"] += 1
            disk.side_effect = [mock.Mock(free=2 * checks.GIB), mock.Mock(free=0)]
            self.cli("install", "--replace", code=1, error="reserve reached")
            disk.side_effect = None
            docker.side_effect = subprocess.CalledProcessError(1, "docker")
            self.cli("install", "--replace", code=1, error="electrs pull failed")
            self.config["image"] = "build"
            self.cli("install", "--replace", code=1, error="electrs build failed")
            self.assertEqual(old, public.file_hashes(self.state))

    def test_invalid_settings_and_unsafe_paths(self):
        for key, value in (("mode", True), ("mode", "Light"), ("image", "sha256:1234"),
                           ("min_free_gib", 2**33), ("image", "electrs:latest"), ("url", "http://0.0.0.0:3000"),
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

        def measure(phase, transition):
            # subprocess.wait may also sleep while collecting du's exit status.
            # Only the sampler's own interval should advance the fake chain.
            with mock.patch.object(checks, "time", wraps=time) as clock:
                clock.sleep.side_effect = transition
                report = self.cli("measure", "--phase", phase, "--samples", "2")
                clock.sleep.assert_called_once_with(10)
                return report

        with mock.patch.object(checks.shutil, "disk_usage", return_value=mock.Mock(free=2 * checks.GIB)):
            result = measure("catchup", advance)
            self.assertEqual(result["samples"][0]["lag_blocks"], 1)
            self.assertEqual(result["samples"][0]["status"], "CATCHING_UP")
            self.assertEqual(result["failures"], 1)
            self.assertGreater(result["growth_bytes"], 0)
            self.assertEqual(result["previous_blocks_replaced"], 0)
            result = measure("reorg", replace)
            self.assertEqual(result["previous_blocks_replaced"], 1)
            self.assertEqual(result["failures"], 0)
            self.assertIn("probe_p95_ms", result)
            self.status = 503
            result = measure("bootstrap", lambda _: setattr(self, "status", 200))
            self.assertEqual(result["failures"], 1)
            self.assertEqual(result["status"], "OK")
            self.assertIn("first_ok_ms", result)
            self.assertEqual(result["samples"][0]["metrics"]["initial_sync_height"], 1)
            self.assertEqual(result["max_sampled_rss_bytes"], 65536)


if __name__ == "__main__":
    unittest.main()
