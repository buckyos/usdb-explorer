#!/usr/bin/env python3
"""Pairing service lifecycle, isolated unit verification and live loopback readiness."""
from contextlib import ExitStack, redirect_stdout
import io
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from common.server_pair import KIT, PRINCIPAL, link, model, pair, sample, worker
from common.server_pair_service import Manager
from common.public_services import rpc_server
from common.server_console import Gateway
import server_collector as collector
import server_pair_service as service
import server_pair_units as units
import usdb_public as public


class Services(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.state = self.tmp / "prepared site"
        self.source = self.tmp / "source.json"
        self.source.write_bytes((KIT / "config.example.json").read_bytes())
        with redirect_stdout(io.StringIO()):
            public.prepare(self.source, self.state)
        self.snapshot = self.tmp / "snapshots/site.json"
        self.root = self.tmp / 'a "$FOO" %i'
        self.profile = pair.initialize(self.root, "192.168.9.10", 28442, "192.168.9.11", self.snapshot, PRINCIPAL)
        self.stack.enter_context(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "config")}))
        self.manager = Manager(units.unit_directory())
        self.stack.enter_context(patch.object(units, "command", self.manager))
        self.manager.start = self.refresh

    @property
    def paths(self):
        return units.Units(self.root)

    def refresh(self, scenario="healthy"):
        doc = sample(scenario)
        model.write_snapshot(self.snapshot, doc)
        link.save(self.root / "collected.json", service.sample_proof(self.paths.read(), doc))

    def cli(self, op, *flags, ok=True):
        argv = ["server", "pair", "--dir", str(self.root), "service", op, *map(str, flags)]
        if op == "install" and "--state-dir" not in argv:
            argv.extend(["--state-dir", str(self.state)])
        with redirect_stdout(io.StringIO()) as out:
            code = public.main(argv)
        raw = out.getvalue()
        self.assertEqual(code, 0 if ok else 1, raw)
        self.assertNotIn("NEVER_LOG", raw)
        self.assertNotIn("PRIVATE KEY", raw)
        result = json.loads(raw)
        self.assertEqual(result["schema_version"], service.SCHEMA)
        return result

    def apply(self, op="install", *flags, ok=True):
        review = self.cli(op, *flags)
        self.assertEqual(review["status"], "planned")
        return self.cli(op, *flags, "--apply", review["plan_id"], ok=ok)

    def test_preview_install_and_uninstall_preserve_identity_and_site(self):
        reader = pair.Reader(self.root)
        reader.admin("invite")
        previous = public.file_hashes(self.root)
        deployed = public.file_hashes(self.state)
        self.assertEqual(self.cli("status")["status"], "not_installed")
        plan = self.cli("install")
        self.assertFalse(self.manager.directory.exists())
        self.assertEqual(self.cli("install", "--interval", 55, "--apply", plan["plan_id"],
                                  ok=False)["error"], "REVIEW_REQUIRED")
        self.assertEqual(public.file_hashes(self.root), previous)
        self.assertEqual(self.apply()["status"], "installed")
        self.assertEqual(self.cli("install")["status"], "unchanged")
        self.assertEqual(self.cli("status")["status"], "stopped")
        self.assertFalse(self.manager.enabled | self.manager.running)
        self.assertEqual(self.apply("uninstall")["status"], "uninstalled")
        self.assertEqual(self.cli("uninstall")["status"], "not_installed")
        after = public.file_hashes(self.root)
        self.assertTrue(after.pop("service-site.json"))
        self.assertEqual(after, previous)
        self.assertEqual(public.file_hashes(self.state), deployed)
        self.assertFalse(list(self.manager.directory.iterdir()))

    def test_linger_explicit_and_stop_distinct_from_disable(self):
        self.apply()
        self.assertEqual(self.cli("enable", ok=False)["error"], "LINGER_REQUIRED")
        self.assertFalse(self.manager.enabled | self.manager.running)
        self.assertEqual(self.cli("start")["status"], "ready")
        self.assertFalse(self.cli("status")["persistent"])
        self.manager.fail = "linger"
        self.assertEqual(self.cli("enable", "--enable-linger", ok=False)["error"], "LINGER_NOT_ENABLED")
        self.manager.fail = None
        enabled = self.cli("enable", "--enable-linger")
        self.assertTrue(enabled["persistent"] and enabled["ready"])
        self.assertEqual(len(self.manager.running), 2)
        removal = self.cli("uninstall")
        self.assertTrue(removal["disable_required"])
        self.assertEqual(self.cli("uninstall", "--apply", removal["plan_id"], ok=False)["error"], "STOP_REQUIRED")
        self.assertEqual(len(self.manager.running), 2)
        self.assertTrue(self.cli("stop")["persistent"])
        self.assertFalse(self.manager.running)
        self.assertEqual(len(self.manager.enabled), 2)
        self.assertEqual(self.cli("restart")["status"], "ready")
        self.assertEqual(self.cli("disable")["status"], "stopped")
        self.assertFalse(self.manager.enabled | self.manager.running)
        self.assertEqual(self.manager.linger, "yes")
        self.assertFalse(any("disable-linger" in cmd for cmd in self.manager.calls))

    def test_update_is_explicit_stopped_and_recoverable(self):
        self.apply()
        original = self.paths.read()
        self.cli("start")
        update = self.cli("install", "--interval", 45)
        self.assertEqual(update["current"]["interval"], 60)
        self.assertTrue(update["disable_required"])
        self.assertEqual(self.cli("install", "--interval", 45, "--apply", update["plan_id"],
                                  ok=False)["error"], "STOP_REQUIRED")
        self.cli("disable")
        self.assertEqual(self.cli("install", "--interval", 45)["plan_id"], update["plan_id"])
        self.manager.fail = "daemon-reload"
        self.apply("install", "--interval", 45, ok=False)
        self.assertEqual(self.paths.read(), original)
        self.assertEqual(self.cli("status")["interval"], 60)
        self.apply("install", "--interval", 45)
        self.assertEqual(self.cli("status")["interval"], 45)
        self.assertNotEqual(original["revision"], self.paths.read()["revision"])
        self.assertEqual(self.cli("status")["snapshot"]["state"], "invalid")
        self.manager.fail = "daemon-reload"
        self.apply("uninstall", ok=False)
        self.assertEqual(self.cli("status")["interval"], 45)

    def test_rollback_partial_start_and_startup_links(self):
        self.manager.fail = "daemon-reload"
        self.apply(ok=False)
        self.assertFalse(self.paths.record.exists())
        self.assertFalse(self.paths.pin.exists())
        self.assertFalse(list(self.manager.directory.iterdir()))
        self.apply()
        self.manager.linger = "yes"
        for op in ("start", "enable"):
            self.manager.fail = op
            self.cli("enable", ok=False)
            self.assertFalse(self.manager.enabled | self.manager.running)
        self.cli("start")
        self.manager.fail = "enable"
        self.cli("enable", ok=False)
        self.assertEqual(len(self.manager.running), 2)
        self.assertFalse(self.manager.enabled)
        self.cli("stop")
        self.manager.start = lambda: self.refresh("stale")
        self.assertEqual(self.cli("start", ok=False)["error"], "SERVICE_NOT_READY")
        self.assertFalse(self.manager.running)

    def test_foreign_fragments_overrides_and_modified_files_are_not_managed(self):
        directory = self.manager.directory
        for folder in (directory.parent.parent, directory.parent, directory):
            folder.mkdir(mode=0o700)
        path = directory / self.paths.names["reader"]
        path.write_text("pre-existing")
        self.assertEqual(self.cli("install", ok=False)["error"], "UNIT_CONFLICT")
        self.assertEqual(path.read_text(), "pre-existing")
        path.unlink()
        self.apply()
        for override in ({"DropInPaths": "/etc/override.conf"}, {"FragmentPath": "/tmp/other"}, {"FragmentPath": ""},
                         {"NeedDaemonReload": "yes"}, {"UnitFileState": "enabled-runtime"}):
            self.manager.overrides[path.name] = override
            self.cli("start", ok=False)
            self.assertFalse(self.manager.running)
        self.manager.overrides.clear()
        with patch.object(units, "command", side_effect=OSError("NEVER_LOG")):
            self.assertEqual(self.cli("status", ok=False)["error"], "USER_MANAGER_UNAVAILABLE")
        path.write_text("local override")
        self.assertEqual(self.cli("uninstall", ok=False)["error"], "UNIT_DRIFT")
        self.assertEqual(path.read_text(), "local override")

    def test_existing_startup_link_cannot_silently_enable_new_installation(self):
        name = self.paths.names["reader"]
        self.manager.enabled.add(name)
        self.assertEqual(self.apply(ok=False)["error"], "UNIT_CONFLICT")
        self.assertEqual(self.manager.enabled, {name})
        self.assertFalse(self.paths.record.exists())
        self.assertFalse(self.paths.pin.exists())
        self.assertFalse(list(self.manager.directory.iterdir()))

    def test_snapshot_health_and_manager_health_are_distinct(self):
        self.apply()
        self.cli("start")
        self.refresh("degraded")
        report = self.cli("status")
        self.assertEqual(report["snapshot"]["health"], "degraded")
        self.assertTrue(report["ready"])
        self.refresh("stale")
        self.assertEqual(self.cli("status")["snapshot"]["state"], "stale")
        self.assertFalse(self.cli("status")["ready"])
        self.refresh()
        self.snapshot.write_bytes(link.encode(sample("empty")))
        self.assertEqual(self.cli("status")["snapshot"]["state"], "invalid")
        self.snapshot.unlink()
        self.assertEqual(self.cli("status")["snapshot"]["state"], "missing")
        self.refresh()
        self.manager.running.remove(self.paths.names["collector"])
        self.assertFalse(self.cli("status")["ready"])

    def test_invalid_install_and_lost_deployment_cannot_block_teardown(self):
        self.assertEqual(self.cli("install", "--interval", 120, ok=False)["error"], "INVALID_INTERVAL")
        self.assertEqual(self.cli("install", "--state-dir", self.tmp / "missing", ok=False)["error"], "SITE_MISMATCH")
        self.apply()
        self.cli("enable", "--enable-linger")
        (self.state / "config.json").write_text("NEVER_LOG")
        self.assertEqual(self.cli("restart", ok=False)["error"], "SITE_MISMATCH")
        self.cli("disable")
        self.apply("uninstall")

    def test_certificate_warning_and_invalid_identity_do_not_block_shutdown(self):
        self.apply()
        state = self.cli("start")
        self.assertEqual(state["identity"]["state"], "valid")
        with patch.object(service.ssl, "cert_time_to_seconds", return_value=state["identity"]["expires_at"] - 350 * 86400):
            self.assertEqual(self.cli("status")["identity"]["state"], "expiring")
        (self.root / "server.pem").write_bytes(b"NEVER_LOG")
        self.assertFalse(self.cli("status")["ready"])
        self.assertEqual(self.cli("restart", ok=False)["error"], "INVALID_CERTIFICATE")
        self.cli("disable")
        self.apply("uninstall")

    def test_one_writer_and_one_operation_at_a_time(self):
        with service.management_lock(self.paths):
            self.assertEqual(self.cli("install", ok=False)["error"], "SERVICE_BUSY")
        with collector.snapshot_writer(self.snapshot):
            with self.assertRaisesRegex(ValueError, "already has a collector"):
                with collector.snapshot_writer(self.snapshot):
                    self.fail("second writer")
            proc = subprocess.run([KIT / "usdb-explorer", "server", "collect", "--state-dir", self.state,
                                   "--snapshot", self.snapshot], capture_output=True, timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"already has a collector", proc.stderr)
            self.assertFalse(self.snapshot.exists())

    def test_installed_unit_arguments_and_isolation(self):
        self.apply()
        files = list(self.manager.directory.glob("*.service"))
        self.assertEqual(len(files), 2)
        self.assertNotEqual(units.names(self.root), units.names(self.tmp / "second"))
        for path in files:
            text = path.read_text()
            self.assertIn("ExecStart=:", text)
            self.assertIn(r'\"$FOO\" %%i', text)
            self.assertIn("Type=notify", text)
            self.assertIn("Restart=always", text)
            self.assertIn("UMask=0077", text)
            self.assertNotIn("PRIVATE KEY", text)
            self.assertNotIn("credentials.json", text)
            self.assertNotIn("sh -c", text)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        if shutil.which("systemd-analyze") and os.getenv("EXPLORER_VERIFY_SYSTEMD"):
            subprocess.run(["systemd-analyze", "--user", "--generators=no", "verify", *files],
                           check=True, capture_output=True, timeout=20)

    def test_reinstall_cannot_inherit_grants_for_another_site(self):
        self.apply()
        self.apply("uninstall")
        other = self.tmp / "another"
        with redirect_stdout(io.StringIO()):
            public.prepare(self.source, other)
        self.assertEqual(self.cli("install", "--state-dir", other, ok=False)["error"], "SITE_MISMATCH")
        self.apply()
        self.cli("start")
        link.save(self.paths.pin, b"{}")
        self.assertFalse(self.cli("status")["ready"])
        self.assertEqual(self.cli("restart", ok=False)["error"], "SITE_MISMATCH")
        self.cli("disable")
        self.apply("uninstall")

    def test_changed_chain_rejected_before_probes(self):
        site = service.identity(self.state)
        site["genesis"] = "0x" + "00" * 32
        with patch.object(collector, "observe") as observe, patch.object(collector, "fetch") as fetch:
            doc = collector.collect(self.state, "development", expected_site=site)
        self.assertEqual(doc["deployment"], "changed")
        observe.assert_not_called()
        fetch.assert_not_called()

    def test_worker_processes_notify_and_serve_only_collected_snapshots(self):
        gateway = Gateway(public.read_json(KIT / "networks/usdb-testnet-v1.json"))
        origin = self.stack.enter_context(rpc_server(gateway, api=True))
        config = public.read_json(self.source)
        config["rpc"] = {"mode": "external", "read_url": origin, "transaction": gateway.transaction,
                         "historical_block": 10}
        config["ingress"] = {"mode": "external", "explorer_url": origin}
        self.source.write_text(json.dumps(config))
        self.state = self.tmp / "local"
        with redirect_stdout(io.StringIO()):
            public.prepare(self.source, self.state)
        docker = self.tmp / "docker"
        docker.write_text("#!/bin/sh\nprintf '[]\\n'\n")
        docker.chmod(0o700)
        self.stack.enter_context(patch.object(link, "LAN", (ipaddress.ip_network("127.0.0.0/8"),)))
        self.root = self.tmp / "loopback"
        with socket.socket() as sock:
            sock.bind(("127.0.0.2", 0))
            port = sock.getsockname()[1]
        profile = pair.initialize(self.root, "127.0.0.2", port, "127.0.0.1", self.snapshot, PRINCIPAL)
        self.apply("install", "--interval", 30)
        notify = self.stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        notify.settimeout(20)
        notify.bind(str(self.tmp / "notify"))
        env = dict(os.environ, PATH=str(self.tmp) + os.pathsep + os.environ["PATH"], no_proxy="*",
                   NOTIFY_SOCKET=notify.getsockname())
        bootstrap = ("import ipaddress, server_link as link, usdb_public as cli; "
                     "link.LAN=(ipaddress.ip_network('127.0.0.0/8'),); raise SystemExit(cli.main())")

        def stop(child):
            if child.poll() is None:
                child.terminate()
            return child.communicate(timeout=5)

        def launch(role):
            runtime = os.getenv("EXPLORER_SERVICE_PYTHON", sys.executable)
            process = subprocess.Popen([runtime, "-B", "-c", bootstrap, "server", "pair", "--dir",
                                        self.root, "service", "run", role, "--revision", self.paths.read()["revision"]],
                                       cwd=KIT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.stack.callback(stop, process)
            try:
                self.assertEqual(notify.recv(100), b"READY=1")
            except TimeoutError:
                self.fail(f"{role} failed to signal readiness: {stop(process)}")
            return process

        collector_process = launch("collector")
        self.assertEqual(model.read_snapshot(self.snapshot)["upstream"]["checkpoint"], gateway.height)
        reader_process = launch("reader")
        reader = pair.Reader(self.root)
        client = worker.Connection(profile, self.tmp / "client")
        client.claim(reader.admin("invite")["invitation"])
        proof = client.status()
        reader.admin("approve", key=proof["id"], proof=proof["fingerprint"])
        self.assertEqual(client.status()["report"]["snapshot"]["upstream"]["checkpoint"], gateway.height)
        if os.getenv("EXPLORER_PAIR_LONG_RUN"):
            initial = client.status()["report"]["snapshot"]["captured_at"]
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                time.sleep(1)
                self.assertIsNone(collector_process.poll())
                self.assertIsNone(reader_process.poll())
                current = client.status()["report"]["snapshot"]
                if current["captured_at"] > initial:
                    self.assertGreaterEqual(current["captured_at"] - initial, 30)
                    self.assertEqual(current["upstream"]["checkpoint"], gateway.height)
                    break
            else:
                self.fail("No subsequent snapshot from the continuous collector")
        stop(collector_process)
        model.write_snapshot(self.snapshot, sample("healthy"))
        with self.assertRaises(worker.Fault) as denied:
            client.status()
        self.assertEqual(denied.exception.code, "SNAPSHOT_UNAVAILABLE")
        launch("collector")
        stop(reader_process)
        launch("reader")
        self.assertEqual(client.status()["state"], "active")
        reader.admin("revoke", key=proof["id"])
        self.assertEqual(client.status()["state"], "revoked")


if __name__ == "__main__":
    unittest.main()
