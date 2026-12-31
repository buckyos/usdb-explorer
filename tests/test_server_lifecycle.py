#!/usr/bin/env python3
"""Accept Explorer-only changes, pre-migration recovery and downgrade safeguards."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "explorer"
sys.path.insert(0, str(KIT))
from common.public_services import PublicRpcFixture, rpc_server
from common.server_lifecycle import Docker
import package_release
from public_config import read_json
import server_lifecycle as lifecycle
import usdb_public as public


class Maintenance(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "custom site"
        self.source = self.tmp / "node-draft.json"
        self.config = read_json(KIT / "config.example.json")
        self.config["rpc"]["indexer_url"] = None
        self.chain = PublicRpcFixture(read_json(KIT / "networks/usdb-testnet-v1.json"))
        self.config["rpc"].update(transaction=self.chain.transaction, historical_block=10)
        self.save()
        self.docker = Docker(self.root, self.chain)
        stack.enter_context(patch.object(public, "docker", self.docker))
        stack.enter_context(patch.dict(os.environ, {"COMPOSE_PROJECT_NAME": "", "DOCKER_HOST": ""}))
        self.check = stack.enter_context(patch.object(public, "check_ingresses", return_value={
            "status": "CHECKED", "ingress_results": [{"name":"loopback", "status":"PASSED"}]}))
        self.discover = stack.enter_context(patch.object(lifecycle.node_discovery, "discover",
                                          return_value={"status": "ready", "checks": {}}))
        stack.enter_context(patch.object(public, "preflight", return_value={
            "checkpoint": {"number": 10, "hash": self.chain.block(10)["hash"]}}))

    def save(self):
        public.write_json(self.source, self.config)

    def prepare(self, *, running=True):
        with redirect_stdout(io.StringIO()):
            public.prepare(self.source, self.root)
        self.docker.attach(running)
        self.old = public.verify(self.root)
        self.credentials = (self.root / "credentials.json").read_bytes()
        self.docker.commands.clear()

    def cli(self, command, *flags, ok=True):
        args = ["server", command, "--state-dir", str(self.root), *flags]
        if command in ("install", "upgrade"):
            args += ["--config", str(self.source)]
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = public.main(args)
        value = stream.getvalue()
        self.assertEqual(code, 0 if ok else 1, value)
        self.assertNotIn("do-not-print-secret", value)
        self.assertNotIn("127.0.0.1", value)
        self.assertNotIn(str(self.tmp), value)
        result = json.loads(value)
        self.assertEqual(result["schema_version"], lifecycle.SCHEMA)
        return result

    def apply(self, command, *flags, ok=True):
        plan = self.cli(command, *flags)
        self.assertEqual(plan["status"], "planned")
        return self.cli(command, *flags, "--apply", plan["plan_id"], *plan["required_flags"], ok=ok)

    def test_install_requires_exact_review_and_does_not_edit_source(self):
        before = self.source.read_bytes()
        plan = self.cli("install")
        self.assertFalse(self.root.exists())
        self.assertEqual(self.docker.mutations, [])
        self.assertEqual(self.cli("install", "--apply", "yes", ok=False)["stage"], "review")
        self.assertFalse(self.root.exists())
        report = self.cli("install", "--apply", plan["plan_id"])
        self.assertEqual(report["status"], "started")
        self.assertTrue(self.docker.running)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(public.verify(self.root)["release_version"], "development")
        self.assertTrue((self.root / "build/gateway/main.go").is_file())
        self.cli("install", ok=False)
        self.assertNotIn(["down"], self.docker.mutations)

    def test_upgrade_backs_up_and_restore_preserves_original_credentials(self):
        self.prepare()
        self.config["ingress"]["http_port"] = 28101
        self.config["ingress"]["client_preview"] = True
        self.save()
        plan = self.cli("upgrade")
        self.assertTrue(plan["stop_required"])
        self.assertIn({"field": "ingress.http_port", "before": 28080, "after": 28101}, plan["changes"])
        self.assertEqual(self.docker.mutations, [])
        report = self.cli("upgrade", "--apply", plan["plan_id"])
        key = report["backup_id"]
        self.assertEqual(public.verify(lifecycle.backup_path(self.root, key), location=self.root), self.old)
        self.assertEqual((self.root / "credentials.json").read_bytes(), self.credentials)
        self.assertEqual(self.cli("backups")["backups"][0]["id"], key)
        plan = self.cli("restore", "--backup", key)
        self.cli("restore", "--backup", key, "--apply", plan["plan_id"], ok=False)
        restored = self.apply("restore", "--backup", key)
        self.assertNotEqual(restored["backup_id"], key)
        self.assertEqual(public.verify(self.root), self.old)
        self.assertEqual(read_json(self.source), self.config)
        for args in self.docker.commands:
            self.assertFalse({"-v", "--volumes", "--remove-orphans", "rm", "usdb-node", "electrs"} & set(args))
        journal = self.tmp / ".custom site.maintenance.jsonl"
        self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(journal.read_text().splitlines()[-1])["status"], "started")
        self.assertNotIn(read_json(self.root / "credentials.json")["database"], journal.read_text())

    def test_uninstall_preserves_volumes_and_recovers_without_source(self):
        self.prepare()
        data = dict(self.docker.volumes)
        self.source.unlink()
        report = self.apply("uninstall")
        self.assertEqual(report["status"], "uninstalled")
        self.assertFalse(self.root.exists())
        self.assertEqual(data, self.docker.volumes)
        self.assertEqual(self.docker.mutations, [["down"]])
        key = report["backup_id"]
        self.assertTrue(lifecycle.backup_path(self.root, key).is_dir())
        self.apply("restore", "--backup", key)
        self.assertEqual(public.verify(self.root), self.old)
        self.assertFalse(self.source.exists())
        self.assertEqual(data, self.docker.volumes)

    def test_backup_is_offline_private_and_validates_legacy_prepared_backup(self):
        self.prepare(running=False)
        key = self.cli("backup")["backup_id"]
        backup = lifecycle.backup_path(self.root, key)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        self.assertEqual((backup / "credentials.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli("backups")["backups"][0]["status"], "verified")
        self.assertFalse(self.docker.commands)
        with redirect_stdout(io.StringIO()):
            public.prepare(self.source, self.root, replace=True)
        entries = self.cli("backups")["backups"]
        self.assertEqual(len(entries), 2)
        legacy = next(r["id"] for r in entries if r["id"] != key)
        self.assertEqual(self.cli("restore", "--backup", legacy)["status"], "planned")
        self.assertFalse(self.docker.mutations)

    def test_corrupt_swapped_or_linked_backups_are_rejected(self):
        self.prepare()
        self.cli("restore", "--backup", "../../unrelated", ok=False)
        for name in ("damage", "symlink", "location", "unexpected"):
            key = self.cli("backup")["backup_id"]
            path = lifecycle.backup_path(self.root, key)
            if name == "damage":
                (path / "compose.json").write_text("{}")
            elif name == "symlink":
                path.rename(self.tmp / "other")
                path.symlink_to(self.tmp / "other")
            elif name == "location":
                manifest = dict(self.old, state_dir=str(self.tmp / "wrong"))
                public.write_json(path / "deployment.json", manifest)
            else:
                (path / ".env").write_text("COMPOSE_PROJECT_NAME=unrelated")
            self.cli("restore", "--backup", key, ok=False)
        self.assertTrue(all(r["status"] == "invalid" for r in self.cli("backups")["backups"]))
        self.assertFalse(self.docker.commands)

    def test_review_expires_on_config_state_and_running_changes(self):
        self.prepare()
        plan = self.cli("upgrade")
        self.config["rpc"]["read_url"] += "/do-not-print-secret"
        self.save()
        self.cli("upgrade", "--apply", plan["plan_id"], ok=False)
        plan = self.cli("upgrade")
        self.docker.running.clear()
        self.cli("upgrade", "--apply", plan["plan_id"], ok=False)
        self.config["deployment_id"] = "another-site"
        self.save()
        self.cli("upgrade", ok=False)
        self.assertEqual(public.verify(self.root), self.old)
        self.assertFalse(self.docker.mutations)

    def test_limits_identity_optional_degradation_and_locks(self):
        self.prepare()
        with public.operation_lock(self.root):
            self.cli("upgrade", ok=False)
        self.docker.workdir = "/other"
        self.cli("uninstall", ok=False)
        self.docker.workdir = str(self.root)
        self.docker.memory = 7
        self.cli("upgrade", ok=False)
        self.docker.memory = 12
        self.docker.api = "1.30"
        self.cli("upgrade", ok=False)
        self.docker.api = "1.55"
        self.discover.return_value = {"status":"blocked", "checks":{}}
        self.cli("upgrade", ok=False)
        self.discover.return_value = {"status":"limited", "checks":{"bitcoin":{"status":"syncing"}}}
        limited = self.cli("upgrade")
        self.assertEqual(limited["required_flags"], ["--accept-limited"])
        self.cli("upgrade", "--apply", limited["plan_id"], ok=False)
        self.assertFalse(self.docker.mutations)
        self.cli("upgrade", "--apply", limited["plan_id"], "--accept-limited")

    def test_volume_guard_and_missing_data_never_recreate_account(self):
        self.prepare()
        name = self.config["deployment_id"] + "_postgres-data"
        self.docker.volumes[name]["io.usdb.credentials-sha256"] = "wrong"
        self.cli("upgrade", ok=False)
        self.docker.volumes[name]["io.usdb.credentials-sha256"] = read_json(
            self.root / "compose.json")["volumes"]["postgres-data"]["labels"]["io.usdb.credentials-sha256"]
        key = self.cli("backup")["backup_id"]
        del self.docker.volumes[name]
        self.cli("upgrade", ok=False)
        self.cli("restore", "--backup", key, ok=False)
        self.assertFalse(self.docker.mutations)
        self.docker.running.clear()
        self.root.rename(self.tmp / "detached")
        self.cli("install", ok=False)
        self.assertFalse(self.docker.mutations)

    def test_retry_first_install_with_relay_socket_only_requires_correct_owner(self):
        project = self.config["deployment_id"]
        socket = project + "_rpc-socket"
        self.docker.volumes[socket] = {"com.docker.compose.project":"wrong",
                                      "com.docker.compose.volume":"rpc-socket"}
        self.cli("install", ok=False)
        self.docker.volumes[socket]["com.docker.compose.project"] = project
        plan = self.cli("install")
        self.assertEqual(plan["existing_volumes"], ["rpc-socket"])
        self.cli("install", "--apply", plan["plan_id"])
        self.assertEqual(self.docker.volumes[socket]["com.docker.compose.project"], project)

    def test_unconfirmed_shutdown_preserves_original_files(self):
        self.prepare()
        with patch.object(lifecycle, "stop"):
            result = self.apply("uninstall", ok=False)
        self.assertEqual(result["rollback"], "manual_review")
        self.assertFalse(result.get("backup_id"))
        self.assertEqual(public.verify(self.root), self.old)

    def test_failed_build_or_relay_restores_old_generation_before_consumers(self):
        self.prepare()
        self.config["trends"] = {"enabled": True}
        self.save()
        for command in ("build", "exec", "run"):
            with self.subTest(command=command):
                self.docker.commands.clear()
                self.docker.failure = lambda args: args[0] == command and sum(
                    row[0] == command for row in self.docker.mutations) == 1
                result = self.apply("upgrade", ok=False)
                self.assertEqual(result["rollback"], "previous_started", result)
                self.assertEqual(public.verify(self.root), self.old)
                self.assertEqual(self.cli("backups")["backups"], [])
                self.assertEqual(len([a for a in self.docker.mutations if a[:2] == ["up","-d"] and "rpc-relay" not in a]), 1)

    def test_failed_start_never_opens_migrated_data_with_old_images(self):
        self.prepare()
        self.config["trends"] = {"enabled": True}
        self.save()
        self.docker.failure = lambda args: args[:2] == ["up", "-d"] and "rpc-relay" not in args
        result = self.apply("upgrade", ok=False)
        self.assertEqual(result["rollback"], "data_review_required")
        self.assertTrue(read_json(self.root / "config.json")["trends"]["enabled"])
        path = lifecycle.backup_path(self.root, result["backup_id"])
        self.assertEqual(public.verify(path, location=self.root), self.old)
        self.assertEqual(self.docker.mutations.count(["down"]), 1)

    def test_check_failure_is_distinct_from_start_failure_and_never_rolls_back(self):
        self.prepare()
        self.check.return_value = {"status": "CHECK_FAILED", "ingress_results": [
            {"name":"configured", "status":"FAILED", "error":"do-not-print-secret"}]}
        result = self.apply("upgrade", ok=False)
        self.assertEqual(result["status"], "started")
        self.assertEqual(result["paths"], {"configured": "FAILED"})
        self.assertEqual(result["site_check"], "CHECK_FAILED")
        self.assertEqual(self.docker.mutations.count(["down"]), 1)
        self.check.side_effect = ValueError("do-not-print-secret")
        self.assertEqual(self.apply("upgrade", ok=False)["site_check"], "unavailable")

    def test_unordered_or_older_version_needs_explicit_review(self):
        self.prepare()
        for previous in ("0.2.17", "0.3.0-rc", None):
            manifest = dict(self.old)
            if previous:
                manifest["release_version"] = previous
            else:
                manifest.pop("release_version")
            public.write_json(self.root / "deployment.json", manifest)
            plan = self.cli("upgrade")
            self.assertIn("--data-compatible", plan["required_flags"])
            self.cli("upgrade", "--apply", plan["plan_id"], ok=False)
        self.assertFalse(self.docker.mutations)
        self.assertTrue(lifecycle.needs_data_review("0.10.0", "0.9.9"))
        self.assertFalse(lifecycle.needs_data_review("0.2.9", "0.2.10"))

    def test_engine_drift_untrusted_context_and_unsafe_journal(self):
        self.prepare()
        plan = self.cli("uninstall")
        self.docker.context = "other-daemon"
        self.cli("uninstall", "--apply", plan["plan_id"], ok=False)
        with patch.dict(os.environ, {"COMPOSE_PROJECT_NAME": "other-site"}):
            self.cli("uninstall", ok=False)
        journal = self.tmp / ".custom site.maintenance.jsonl"
        journal.symlink_to(self.source)
        self.apply("uninstall", ok=False)
        self.assertEqual(read_json(self.source), self.config)
        self.assertFalse(self.docker.mutations)

    def test_partial_down_and_keyboard_interrupt_before_consumer_start(self):
        self.prepare()
        self.docker.failure = lambda a: a == ["down"]
        result = self.apply("uninstall", ok=False)
        self.assertEqual(result["rollback"], "manual_review")
        self.assertFalse(result.get("backup_id"))
        self.assertEqual(public.verify(self.root), self.old)
        self.docker.failure = None
        calls = 0

        def interrupt(command):
            nonlocal calls
            if command[0] == "build" and not calls:
                calls += 1
                raise KeyboardInterrupt()
            return False

        self.docker.failure = interrupt
        result = self.apply("upgrade", ok=False)
        self.assertEqual(result["rollback"], "previous_started")
        self.assertEqual(public.verify(self.root), self.old)

    def test_source_or_host_changes_while_checking_are_blocked(self):
        self.prepare()
        plan = self.cli("upgrade")

        def edit_under_review(*args):
            self.config["trends"] = {"enabled": True}
            self.save()
            return {"status": "ready", "checks": {}}

        self.discover.side_effect = edit_under_review
        report = self.cli("upgrade", "--apply", plan["plan_id"], ok=False)
        self.assertEqual(report["stage"], "recheck")
        self.assertFalse(self.docker.mutations)

    def test_same_directory_and_untrusted_config_paths_rejected(self):
        self.prepare()
        self.source = self.root / "config.json"
        self.cli("upgrade", ok=False)
        link = self.tmp / "unsafe"
        link.symlink_to(self.root)
        self.root = link
        self.cli("uninstall", ok=False)
        self.assertFalse(self.docker.commands)

    def test_interrupted_operator_stop_and_failed_fresh_start(self):
        self.prepare(running=False)
        self.docker.failure = lambda a: a[0] == "run"
        result = self.apply("upgrade", ok=False)
        self.assertEqual(result["rollback"], "previous_stopped")
        self.assertEqual(public.verify(self.root), self.old)
        self.assertFalse(self.docker.running)
        self.docker.volumes.clear()
        self.root.rename(self.tmp / "old")
        result = self.apply("install", ok=False)
        self.assertEqual(result["rollback"], "not_installed")
        self.assertFalse(self.root.exists())


class PackagedMaintenance(unittest.TestCase):
    def test_two_installed_kits_against_local_rpc_and_real_compose_parser(self):
        # Child processes use only a fixture Docker implementation. If available, validate
        # the exact generated config separately with Compose's offline parser.
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            root = home / ".config/usdb-public/default"
            source = root.parent / "config.json"
            source.parent.mkdir(parents=True)
            chain = PublicRpcFixture(read_json(KIT / "networks/usdb-testnet-v1.json"))
            binary = home / "bin"
            binary.mkdir()
            env = {**os.environ, "HOME": str(home), "PATH": str(binary) + os.pathsep + os.environ["PATH"],
                   "PYTHONDONTWRITEBYTECODE": "1", "COMPOSE_PROJECT_NAME": "", "DOCKER_HOST": "",
                   "COMPOSE_ENV_FILES": "", "COMPOSE_REMOVE_ORPHANS": ""}
            from common.server_lifecycle import docker_cli
            docker_cli(binary / "docker", root, KIT)
            from install_release import install, sha256

            def deploy(version, code):
                image = "ghcr.io/buckyos/usdb-explorer-"
                archive = package_release.package(ROOT, home / "dist", version, image + "gateway@sha256:" + code * 32,
                                                  frontend_image=image + "frontend@sha256:" + code * 32)
                with redirect_stdout(io.StringIO()):
                    install(archive, "usdb-explorer-v" + version, sha256(archive), home / "tools", binary, source)

            def cli(*args, fail=False):
                run = subprocess.run([binary / "usdb-public", "server", *args], cwd=home, env=env,
                                     text=True, capture_output=True, timeout=40)
                self.assertEqual(run.returncode, int(fail), (run.stdout, run.stderr))
                self.assertEqual(run.stderr, "")
                return json.loads(run.stdout)

            with rpc_server(chain, api=True) as url:
                deploy("0.2.16", "ab")
                config = read_json(source)
                config["rpc"].update(read_url=url, indexer_url=None, transaction=chain.transaction, historical_block=10)
                config["ingress"].update(explorer_url=url, http_port=int(url.rsplit(":", 1)[1]))
                public.write_json(source, config)
                plan = cli("install")
                self.assertEqual(plan["upstream"], "ready")
                installed = cli("install", "--apply", plan["plan_id"])
                self.assertEqual(installed["status"], "started")
                self.assertEqual(installed["site_check"], "CHECKED")
                previous = public.verify(root)
                if shutil.which("docker") and subprocess.run(["docker", "compose", "version"],
                                                            capture_output=True).returncode == 0:
                    subprocess.run(["docker", "compose", "-f", root / "compose.json", "config", "--quiet"],
                                   check=True, capture_output=True, env={**os.environ, "DOCKER_HOST":"unix:///nonexistent"})
                deploy("0.2.17", "cd")
                self.assertEqual(public.verify(root), previous)
                plan = cli("upgrade")
                self.assertEqual(plan["previous_release"], "0.2.16")
                self.assertEqual(plan["target_release"], "0.2.17")
                self.assertEqual(plan["changed_images"], ["frontend", "gateway"])
                env["FAIL_PULL"] = "1"
                report = cli("upgrade", "--apply", plan["plan_id"], fail=True)
                self.assertEqual(report["stage"], "pull")
                self.assertEqual(public.verify(root), previous)
                self.assertFalse((home / "down").exists())
                del env["FAIL_PULL"]
                report = cli("upgrade", "--apply", plan["plan_id"])
                self.assertEqual(report["status"], "started")
                self.assertEqual(public.verify(root)["release_version"], "0.2.17")
                self.assertEqual(public.verify(root)["files"]["credentials.json"], previous["files"]["credentials.json"])
                args = ["restore", "--backup", report["backup_id"]]
                cli(*args, "--apply", cli(*args)["plan_id"], "--data-compatible")
                self.assertEqual(public.verify(root), previous)
                self.assertEqual(read_json(source), config)


if __name__ == "__main__":
    unittest.main()
