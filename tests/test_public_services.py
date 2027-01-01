#!/usr/bin/env python3
"""Accept standalone lifecycle, optional ingress, upstream gates and independent releases."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "explorer"
sys.path.insert(0, str(KIT))
import public_config as CONFIG
import public_checks as CHECK
import usdb_public as PUBLIC
import package_release as RELEASE
from common.public_services import PublicRpcFixture, rpc_server, fake_docker


class PublicServicesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = CONFIG.read_json(KIT / "config.example.json")
        # Exercise the legacy contract independently of defaults for new installations.
        self.config["rpc"] = {"read_url": "http://archive.internal:8545"}
        self.config["ingress"] = {"mode": "external", "explorer_url": "http://127.0.0.1:28082"}
        self.config["resources"]["other_services_memory_gib"] = 0
        self.identity = CONFIG.read_json(KIT / "networks/usdb-testnet-v1.json")
        self.rpc = PublicRpcFixture(self.identity)
        self.config["rpc"]["transaction"] = self.rpc.transaction
        self.config["rpc"]["historical_block"] = 10
        self.input = self.root / "operator.json"
        self.state = self.root / "state"

    def save(self):
        self.input.write_text(json.dumps(self.config))

    def prepare(self):
        self.save()
        PUBLIC.prepare(self.input, self.state)
        return CONFIG.read_json(self.state / "compose.json")

    def test_external_mode_has_no_node_or_nginx_dependency(self):
        doc = self.prepare()
        self.assertNotIn("ANCHOR_DB", doc["services"]["gateway"]["environment"])
        self.assertNotIn("anchor-data", doc["volumes"])
        self.assertEqual(set(doc["services"]), {"postgres", "redis", "frontend", "backend", "gateway"})
        self.assertTrue(all("healthcheck" in item for item in doc["services"].values()))
        self.assertTrue(doc["networks"]["database"]["internal"])
        self.assertFalse(any(n.get("external") for n in doc["networks"].values()))
        self.assertEqual(doc["services"]["frontend"]["ports"], ["127.0.0.1:28080:3000"])
        self.assertEqual(doc["services"]["gateway"]["ports"], ["127.0.0.1:28081:8080"])
        for name in ("backend", "postgres", "redis"):
            self.assertNotIn("ports", doc["services"][name])
        for forbidden in ("node.env", "usdb-indexer", "archive-data"):
            self.assertNotIn(forbidden, json.dumps(doc))

    def test_opt_in_client_for_source_build_and_rollback(self):
        self.config["ingress"]["client_preview"] = "false"
        self.save()
        with self.assertRaisesRegex(ValueError, "client_preview"):
            CONFIG.load_config(self.input, KIT)
        self.config["ingress"].update(client_preview=True, exposure="public", explorer_url="https://example.test:28443")
        self.prepare()
        for name in ("web/src/portals.tsx", "web/package-lock.json", "explorer/networks/usdb-testnet-v1.json"):
            self.assertEqual((self.state / "build" / name).read_bytes(), (ROOT / name).read_bytes())
        self.assertFalse((self.state / "build/web/node_modules").exists())
        self.assertFalse((self.state / "build/web/dist").exists())
        config = CONFIG.read_json(self.state / "config.json")
        routes = CONFIG.nginx_config(config, external=True)
        self.assertIn('name="usdb-public-base" content="https://example.test:28443/explorer/"', routes)
        self.assertNotIn('name="usdb-faucet"', routes)
        self.assertNotIn("limit_req zone=", routes)
        self.config["ingress"].pop("client_preview")
        self.save()
        with mock.patch.object(PUBLIC, "project_containers", return_value=[]):
            PUBLIC.prepare(self.input, self.state, replace=True)
        routes = CONFIG.nginx_config(CONFIG.read_json(self.state / "config.json"), external=True)
        self.assertNotIn("X-USDB-Explorer", routes)
        self.assertIn("location ^~ /explorer/ { access_log off; return 404; }", routes)

    def test_trends_are_explicit_and_independent_of_anchors(self):
        self.assertNotIn("USDB_TRENDS", self.prepare()["services"]["gateway"]["environment"])
        for invalid in (None, True, {}, {"enabled": 1}, {"enabled": True, "interval": 0}):
            self.config["trends"] = invalid
            self.save()
            with self.assertRaises(ValueError):
                CONFIG.load_config(self.input, KIT)
        self.config["trends"] = {"enabled": True}
        self.state = self.root / "trend-state"
        doc = self.prepare()
        self.assertEqual(doc["services"]["gateway"]["environment"]["USDB_TRENDS"], "1")
        self.assertNotIn("anchor-data", doc["volumes"])
        for name, service in doc["services"].items():
            if name != "gateway":
                self.assertNotIn("USDB_TRENDS", json.dumps(service))

    def test_address_providers_are_private_and_independent(self):
        self.assertNotIn("BALANCE_HISTORY_UPSTREAM", self.prepare()["services"]["gateway"]["environment"])
        for invalid in (None, True, {"miner_passes": 1}, {"miner_passes": True}, {"url": "https://example.test"},
                        {"balance_history_url": "http://example.test"}, {"balance_history_url": "https://user@example.test"}):
            self.config["bitcoin_addresses"] = invalid
            self.save()
            with self.assertRaises(ValueError):
                CONFIG.load_config(self.input, KIT)
        self.config["bitcoin_addresses"] = {"balance_history_url": "https://private.example.test"}
        self.state = self.root / "external-bh"
        env = self.prepare()["services"]["gateway"]["environment"]
        self.assertEqual(env["BALANCE_HISTORY_UPSTREAM"], "https://private.example.test")
        self.assertNotIn("BITCOIN_MINER_PASSES", env)
        self.assertNotIn("BITCOIN_BROWSE", env)
        self.config["rpc"] = {"mode": "local-node"}
        self.config["bitcoin_addresses"] = {"miner_passes": True, "balance_history_url": "http://192.168.1.1"}
        self.save()
        with self.assertRaisesRegex(ValueError, "loopback"):
            CONFIG.load_config(self.input, KIT)
        self.config["bitcoin_addresses"]["balance_history_url"] = "http://127.0.0.1:28010"
        self.state = self.root / "local-address"
        doc = self.prepare()
        env = doc["services"]["gateway"]["environment"]
        self.assertEqual(env["BALANCE_HISTORY_UPSTREAM"], "http://rpc-relay:8080/balance-history")
        self.assertEqual(env["BITCOIN_MINER_PASSES"], "1")
        self.assertNotIn("anchor-data", doc["volumes"])
        self.assertIn("http://127.0.0.1:28010/", (self.state / "rpc-host.conf").read_text())
        self.assertNotIn("balance-history", (self.state / "nginx.conf").read_text())
        for name, service in doc["services"].items():
            if name != "gateway":
                self.assertNotIn("BALANCE_HISTORY_UPSTREAM", json.dumps(service))

    def test_optional_esplora_configuration(self):
        self.assertNotIn("ESPLORA_UPSTREAM", self.prepare()["services"]["gateway"]["environment"])
        self.state = self.root / "esplora"
        base = "https://private.example.test/api/"
        for invalid in (None, {}, {"url": "http://remote.test"}, {"url": base+"tx"}, {"url": base+"?secret"},
                        {"url": "https://user@host"}, {"url": base, "utxos": 1}, {"url": base, "arbitrary": True},
                        {"url": base, "transactions": False, "utxos": False, "mempool": False}):
            self.config["bitcoin_addresses"] = {"esplora": invalid}
            self.save()
            with self.assertRaises(ValueError):
                CONFIG.load_config(self.input, KIT)
        self.config["bitcoin_addresses"] = {"esplora": {"url": base}}
        doc = self.prepare()
        env = doc["services"]["gateway"]["environment"]
        self.assertEqual(env["ESPLORA_UPSTREAM"], base)
        self.assertEqual(env["ESPLORA_FEATURES"], "transactions,utxos,mempool")
        for key in ("BITCOIN_BROWSE", "BALANCE_HISTORY_UPSTREAM", "BITCOIN_MINER_PASSES", "INDEXER_UPSTREAM"):
            self.assertFalse(env.get(key))
        self.config["rpc"] = {"mode": "local-node"}
        self.state = self.root / "esplora-local"
        self.save()
        with self.assertRaisesRegex(ValueError, "loopback"):
            CONFIG.load_config(self.input, KIT)
        self.config["bitcoin_addresses"]["esplora"] = {"url": "http://127.0.0.1:3001/api", "mempool": False}
        doc = self.prepare()
        env = doc["services"]["gateway"]["environment"]
        self.assertEqual(env["ESPLORA_UPSTREAM"], "http://rpc-relay:8080/esplora")
        self.assertEqual(env["ESPLORA_FEATURES"], "transactions,utxos")
        self.assertNotIn("anchor-data", doc["volumes"])
        for name, service in doc["services"].items():
            if name != "gateway":
                self.assertNotIn("ESPLORA_UPSTREAM", json.dumps(service))
        self.assertNotIn("esplora", (self.state / "nginx.conf").read_text())
        self.assertIn("http://127.0.0.1:3001/api/", (self.state / "rpc-host.conf").read_text())

    def test_private_anchor_volume_and_bitcoin_relay(self):
        secret = self.root / "bitcoin.auth"
        secret.write_text("reader:dummy-secret")
        self.config["rpc"] = {"mode": "local-node"}
        self.config["anchors"] = dict(enabled=True, bitcoin_url="http://127.0.0.1:8332", auth_file=str(secret))
        doc = self.prepare()
        gateway = doc["services"]["gateway"]
        self.assertEqual(gateway["environment"]["BITCOIN_UPSTREAM"], "http://rpc-relay:8080/bitcoin")
        self.assertEqual(gateway["environment"]["ANCHOR_DB"], "/data/anchors.sqlite")
        self.assertIn("anchor-data:/data", gateway["volumes"])
        self.assertNotIn("BITCOIN_BROWSE", gateway["environment"])
        self.assertIn(f"{secret}:/config/bitcoin.auth:ro", gateway["volumes"])
        for name, service in doc["services"].items():
            if name != "gateway":
                self.assertNotIn(str(secret), json.dumps(service))
        self.assertIn("http://127.0.0.1:8332/", (self.state / "rpc-host.conf").read_text())
        self.assertNotIn("/bitcoin", (self.state / "nginx.conf").read_text())
        for path in self.state.glob("*"):
            if path.is_file():
                self.assertNotIn(b"dummy-secret", path.read_bytes())

    def test_bitcoin_browser_standalone_and_shared_core(self):
        secret = self.root / "btc.auth"
        secret.write_text("reader:private-test-password")
        self.config["bitcoin"] = dict(enabled=True, bitcoin_url="https://btc.example.test", auth_file=str(secret))
        doc = self.prepare()
        self.assertNotIn("anchor-data", doc["volumes"])
        env = doc["services"]["gateway"]["environment"]
        self.assertEqual((env["BITCOIN_BROWSE"], env["BITCOIN_UPSTREAM"]), ("1", "https://btc.example.test"))
        self.assertFalse(env["INDEXER_UPSTREAM"])
        self.assertNotIn("private-test-password", json.dumps(doc))
        for name, service in doc["services"].items():
            if name != "gateway":
                self.assertNotIn(str(secret), json.dumps(service))
                self.assertNotIn("BITCOIN_BROWSE", json.dumps(service))
        self.config["rpc"] = {"mode": "local-node"}
        self.config["bitcoin"]["bitcoin_url"] = "http://127.0.0.1:8332"
        self.state = self.root / "local"
        self.assertEqual(self.prepare()["services"]["gateway"]["environment"]["BITCOIN_UPSTREAM"],
                         "http://rpc-relay:8080/bitcoin")
        self.assertIn("http://127.0.0.1:8332/", (self.state / "rpc-host.conf").read_text())
        self.assertNotIn("/bitcoin", (self.state / "nginx.conf").read_text())
        self.config["anchors"] = self.config["bitcoin"]
        self.config["bitcoin"] = dict(enabled=True)
        self.state = self.root / "shared"
        gateway = self.prepare()["services"]["gateway"]
        self.assertEqual(gateway["environment"]["BITCOIN_BROWSE"], "1")
        self.assertEqual(gateway["environment"]["ANCHOR_DB"], "/data/anchors.sqlite")
        self.assertEqual(gateway["volumes"].count(f"{secret}:/config/bitcoin.auth:ro"), 1)
        self.config["bitcoin"] = self.config["anchors"]
        self.save()
        with self.assertRaisesRegex(ValueError, "exactly one"):
            CONFIG.load_config(self.input, KIT)

    def test_bitcoin_browser_rejects_ambiguous_configuration(self):
        secret = self.root / "btc.auth"
        secret.write_text("reader:private-test-password")
        core = dict(enabled=True, bitcoin_url="https://btc.example.test", auth_file=str(secret))
        for invalid in (None, {}, dict(enabled=True), dict(core, enabled=False), dict(core, enabled=1),
                        dict(core, auth_file="relative"), dict(core, bitcoin_url="http://127.0.0.1:8332"),
                        dict(core, bitcoin_url="https://btc.example.test/rpc"), dict(core, method="getblock")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.config["bitcoin"] = invalid
                self.save()
                CONFIG.load_config(self.input, KIT)
        self.config["rpc"] = {"mode": "local-node"}
        self.config["bitcoin"] = dict(core, bitcoin_url="http://192.168.1.1")
        self.save()
        with self.assertRaisesRegex(ValueError, "loopback"):
            CONFIG.load_config(self.input, KIT)

    def test_anchor_options_and_disabled_core(self):
        for invalid in (dict(enabled=True), dict(enabled="true"), dict(enabled=True, bitcoin_url="http://btc")):
            self.config["anchors"] = invalid
            self.save()
            with self.assertRaises(ValueError):
                CONFIG.load_config(self.input, KIT)
        self.config["rpc"]["indexer_url"] = "http://indexer.internal:28020"
        self.config["anchors"] = dict(enabled=True)
        doc = self.prepare()
        self.assertIn("anchor-data", doc["volumes"])
        self.assertNotIn("BITCOIN_UPSTREAM", doc["services"]["gateway"]["environment"])

    def test_reset_network_rejects_v0_config_before_preparing_or_contacting_docker(self):
        self.config["network"] = "usdb-testnet-v0"
        self.save()
        with mock.patch.object(PUBLIC, "docker") as docker:
            with self.assertRaisesRegex(ValueError, "testnet-v1 requires a fresh Explorer deployment"):
                PUBLIC.prepare(self.input, self.state)
            docker.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_v1_identity_reaches_backend_gateway_and_wallet(self):
        doc = self.prepare()
        chain_id = self.identity["chain_id"]
        self.assertEqual(doc["services"]["backend"]["environment"]["CHAIN_ID"], str(chain_id))
        self.assertEqual(doc["services"]["frontend"]["environment"]["NEXT_PUBLIC_NETWORK_ID"], str(chain_id))
        gateway = doc["services"]["gateway"]["environment"]
        self.assertEqual(gateway["CHAIN_ID_HEX"], hex(chain_id))
        self.assertEqual(gateway["GENESIS_HASH"], self.identity["genesis_block_hash"])
        catalog = json.loads(gateway["NETWORK_IDENTITY_JSON"])
        self.assertEqual(catalog["btc_activation_registry_id"], self.identity["btc_activation_registry_id"])
        self.assertEqual(catalog["btc_rules_scope"], "usdb-testnet-v1")
        self.assertEqual(CONFIG.read_json(self.state / "network.json")["chainId"], hex(chain_id))

    def test_public_urls_are_independent_of_local_bindings_and_rpc_destinations(self):
        self.config["ingress"]["explorer_url"] = "https://explorer.example.com"
        self.config["rpc"]["broadcast_url"] = "https://writer.internal/rpc"
        doc = self.prepare()
        frontend = doc["services"]["frontend"]["environment"]
        self.assertEqual(frontend["NEXT_PUBLIC_API_HOST"], "explorer.example.com")
        self.assertEqual(frontend["NEXT_PUBLIC_API_PROTOCOL"], "https")
        self.assertEqual(frontend["NEXT_PUBLIC_API_PORT"], "443")
        self.assertEqual(doc["services"]["gateway"]["environment"]["BROADCAST_UPSTREAM"], "https://writer.internal/rpc")
        self.assertEqual(CONFIG.read_json(self.state / "network.json")["rpcUrls"], ["https://explorer.example.com/rpc"])
        routes = (self.state / "nginx.locations.conf").read_text()
        self.assertIn("127.0.0.1:28081", routes)
        self.assertIn("location /api/ { access_log off; proxy_pass $usdb_gateway$request_uri; }", routes)
        self.assertNotIn("backend:4000", routes)

    def test_frontend_receives_numeric_visitor_ports_for_standard_and_forwarded_origins(self):
        certificates = self.root / "certificates"
        certificates.mkdir()
        for name in ("fullchain.pem", "privkey.pem"):
            (certificates / name).write_text("fixture certificate")
        cases = [("http://explorer.example.com", "80"),
                 ("https://explorer.example.com", "443"),
                 ("http://explorer.example.com:80", "80"),
                 ("https://explorer.example.com:443", "443"),
                 ("http://explorer.example.com:38080", "38080"),
                 ("https://explorer.example.com:38443", "38443")]
        for mode in ("external", "bundled"):
            for index, (origin, port) in enumerate(cases):
                with self.subTest(mode=mode, origin=origin):
                    self.state = self.root / f"{mode}-{index}"
                    self.config["ingress"] = {"mode": mode, "explorer_url": origin,
                                              "http_port": 28080, "https_port": 28443}
                    if mode == "bundled" and origin.startswith("https:"):
                        self.config["ingress"]["tls"] = {"certificate_dir": str(certificates)}
                    doc = self.prepare()
                    frontend = doc["services"]["frontend"]["environment"]
                    # Blockscout rejects empty numeric environment variables at startup.
                    self.assertEqual(frontend["NEXT_PUBLIC_API_PORT"], port)
                    self.assertEqual(frontend["NEXT_PUBLIC_APP_PORT"], port)
                    self.assertEqual(frontend["NEXT_PUBLIC_NETWORK_RPC_URL"], origin + "/rpc")
                    self.assertEqual(CONFIG.read_json(self.state / "network.json")["rpcUrls"], [origin + "/rpc"])
                    self.assertEqual(CONFIG.read_json(self.state / "network.json")["iconUrls"], [origin + "/assets/usdb/logo.png"])

    def test_bundled_tls_mount_and_certificate_rotation(self):
        certificates = self.root / "certificates"
        certificates.mkdir()
        for name in ("fullchain.pem", "privkey.pem"):
            (certificates / name).write_text("fixture certificate")
        self.config["ingress"] = {"mode": "bundled", "explorer_url": "https://explorer.example.com",
                                  "tls": {"certificate_dir": str(certificates)}}
        doc = self.prepare()
        self.assertEqual(doc["services"]["proxy"]["ports"], ["127.0.0.1:28080:8080", "127.0.0.1:28443:8443"])
        self.assertIn(str(certificates) + ":/tls:ro", doc["services"]["proxy"]["volumes"])
        self.assertNotIn("ports", doc["services"]["gateway"])
        self.assertIn("resolver 127.0.0.11", (self.state / "nginx.conf").read_text())
        self.assertIn("return 308 https://explorer.example.com$request_uri", (self.state / "nginx.conf").read_text())
        (certificates / "fullchain.pem").write_text("renewed fixture")
        PUBLIC.verify(self.state)

    def test_testnet_public_https_is_advisory_without_claiming_image_qualification(self):
        self.config["ingress"].update(explorer_url="https://explorer.example.com", exposure="public")
        with mock.patch("builtins.print") as messages:
            document = self.prepare()
        self.assertTrue(any("report-only" in str(call) for call in messages.call_args_list))
        self.assertEqual(CONFIG.read_json(self.state / "security-policy.json"),
                         {"enforcement": "report-only", "qualified_for_public_exposure": False})
        self.assertEqual(document["services"]["gateway"]["ports"], ["127.0.0.1:28081:8080"])
        for name in ("backend", "postgres", "redis"):
            self.assertNotIn("ports", document["services"][name])
        self.config["ingress"]["bind_address"] = "0.0.0.0"
        self.save()
        with self.assertRaisesRegex(ValueError, "external ingress requires loopback"):
            CONFIG.load_config(self.input, KIT)
        self.config["network"] = "usdb-mainnet-v1"
        self.save()
        with self.assertRaisesRegex(ValueError, "supported USDB testnet"):
            CONFIG.load_config(self.input, KIT)

    def test_config_rejects_typos_injection_unsafe_exposure_and_port_collision(self):
        base = deepcopy(self.config)
        changes = [("mode", "unknown"), ("bind_address", "0.0.0.0"), ("exposure", "unknown"),
                   ("gateway_port", 28080), ("explorer_url", "https://explorer.example.com/subpath"),
                   ("explorer_url", "https://example.com;return"), ("typo", "ignored")]
        for key, value in changes:
            with self.subTest(key=key):
                self.config = deepcopy(base)
                self.config["ingress"][key] = value
                self.save()
                with self.assertRaises(ValueError):
                    CONFIG.load_config(self.input, KIT)
        self.input.write_text('{"schema_version":1,"schema_version":2}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            CONFIG.read_json(self.input)

    def test_atomic_prepare_preserves_credentials_and_backup(self):
        self.prepare()
        credentials = (self.state / "credentials.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            PUBLIC.prepare(self.input, self.state)
        with mock.patch.object(PUBLIC, "require_stopped") as stopped:
            PUBLIC.prepare(self.input, self.state, replace=True)
            stopped.assert_called_once_with(self.config["deployment_id"])
        self.assertEqual((self.state / "credentials.json").read_bytes(), credentials)
        self.assertEqual(len(list(self.root.glob("state.backup-*"))), 1)
        self.assertEqual((self.state / "credentials.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.state / "network.json").stat().st_mode & 0o777, 0o644)
        (self.state / "compose.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "file changed"):
            PUBLIC.verify(self.state)

    def test_prepare_replace_refuses_running_stack_and_retains_files(self):
        self.prepare()
        original = (self.state / "compose.json").read_bytes()
        with mock.patch.object(PUBLIC, "project_containers", return_value=[{}]):
            with self.assertRaisesRegex(ValueError, "down before"):
                PUBLIC.prepare(self.input, self.state, replace=True)
        self.assertEqual((self.state / "compose.json").read_bytes(), original)

    def test_missing_credentials_cannot_silently_claim_existing_database(self):
        document = self.prepare()
        with mock.patch.object(PUBLIC, "docker", side_effect=[SimpleNamespace(stdout="volume\n"), SimpleNamespace(stdout='[{"Labels":{}}]')]):
            with self.assertRaisesRegex(ValueError, "identity or credentials differ"):
                PUBLIC.require_database_identity(self.state, document)

    def test_resource_check_uses_only_own_budget_and_explicit_colocation(self):
        doc = self.prepare()
        config = CONFIG.read_json(self.state / "config.json")
        with mock.patch.object(PUBLIC, "docker", side_effect=[SimpleNamespace(stdout=json.dumps({"MemTotal": 8 * CONFIG.GIB})), SimpleNamespace(stdout="")]):
            PUBLIC.require_resources(config, doc)
        other = {"Config": {"Labels": {"com.docker.compose.project": "unrelated"}}, "HostConfig": {"Memory": 2 * CONFIG.GIB}}
        outputs = [SimpleNamespace(stdout=json.dumps({"MemTotal": 16 * CONFIG.GIB})), SimpleNamespace(stdout="one"), SimpleNamespace(stdout=json.dumps([other]))]
        with mock.patch.object(PUBLIC, "docker", side_effect=outputs):
            with self.assertRaisesRegex(ValueError, "other_services_memory_gib"):
                PUBLIC.require_resources(config, doc)

    def test_preflight_probes_all_endpoints_without_privileged_calls(self):
        self.save()
        config, identity = CONFIG.load_config(self.input, KIT)
        report = CHECK.preflight(config, identity, rpc_factory=lambda _: self.rpc)
        self.assertEqual(report["trace_sample"], "passed")
        self.assertEqual(report["reference_check"], "not_configured")
        self.assertEqual(report["archive_replay_qualification"], "not_run")
        self.assertEqual({method for method, _ in self.rpc.calls} - CHECK.READ_METHODS, set())

    def test_preflight_rejects_missing_history_trace_wrong_network_and_stale_archive(self):
        self.save()
        config, identity = CONFIG.load_config(self.input, KIT)
        for method, failure in (("eth_getBalance", ValueError("missing state")), ("debug_traceTransaction", None), ("debug_traceBlockByNumber", []),
                                ("eth_chainId", "0x1"), ("eth_syncing", {})):
            self.rpc.failures = {method: failure}
            with self.subTest(method=method), self.assertRaises(ValueError):
                CHECK.preflight(config, identity, rpc_factory=lambda _: self.rpc)
        self.rpc.failures = {}
        source = PublicRpcFixture(identity)
        source.height += 1
        config["rpc"]["reference_url"] = "http://reference.internal"
        with self.assertRaises(ValueError):
            CHECK.preflight(config, identity, rpc_factory=lambda url: source if url == "http://reference.internal" else self.rpc)

    def test_preflight_rejects_forked_tracing_endpoint(self):
        self.save()
        config, identity = CONFIG.load_config(self.input, KIT)
        config["rpc"]["trace_url"] = "http://trace.internal"
        trace = PublicRpcFixture(identity)
        trace.fork = True
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            CHECK.preflight(config, identity, rpc_factory=lambda url: trace if url == "http://trace.internal" else self.rpc)

    def test_explorer_check_requires_matching_canonical_block_and_receipt(self):
        self.save()
        config, identity = CONFIG.load_config(self.input, KIT)
        result = CHECK.check_explorer(config, identity, rpc_factory=lambda _: self.rpc, api_fetch=self.rpc.api)
        self.assertEqual(result["status"], "CHECKED")
        with self.assertRaisesRegex(ValueError, "not indexed"):
            CHECK.check_explorer(config, identity, rpc_factory=lambda _: self.rpc, api_fetch=lambda _: {"hash": "0x" + "ff" * 32, "height": 300})

    def test_cli_lifecycle_from_extracted_release_without_node_installation(self):
        image = "ghcr.io/buckyos/usdb-explorer-gateway@sha256:" + "ab" * 32
        archive = RELEASE.package(ROOT, self.root / "dist", "0.1.0", image, frontend_image="ghcr.io/buckyos/usdb-explorer-frontend@sha256:" + "cd" * 32)
        install = self.root / "installation"
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                self.assertTrue(member.isfile() or member.isdir())
                self.assertTrue((install / member.name).resolve().is_relative_to(install.resolve()))
            tar.extractall(install)
        kit = install / "usdb-explorer-v0.1.0"
        self.assertFalse((kit / "docker").exists())
        self.assertFalse((kit / "node.env").exists())
        PUBLIC.verify_kit(kit)
        pairing = [kit / "usdb-explorer", "server", "pair", "--dir", self.root / "pair"]
        service_help = subprocess.check_output([*pairing, "service", "install", "--help"], cwd=self.root)
        self.assertIn(b"--apply", service_help)
        self.assertIn(b"--interval", service_help)
        profile = subprocess.check_output([*pairing, "init", "--zone", "alice.example.test", "--zone-id",
                                           "did:bns:alice", "--owner", "alice", "--host", "192.168.20.10",
                                           "--peer", "192.168.20.20"], cwd=self.root)
        self.assertEqual(json.loads(profile)["scope"], "explorer.snapshot.read")
        self.assertEqual(json.loads(subprocess.check_output([*pairing, "list"], cwd=self.root))["grants"], [])
        snapshot = self.root / "private" / "server.json"
        subprocess.run([kit / "usdb-explorer", "server", "collect", "--state-dir", self.root / "unprepared",
                        "--snapshot", snapshot], check=True, capture_output=True, timeout=10)
        self.assertEqual(json.loads(snapshot.read_text())["tool"], "0.1.0")
        subprocess.run([kit / "usdb-explorer", "server", "connect", "--help"],
                       check=True, capture_output=True, timeout=10)
        for asset in ("index.html", "console.js", "help.js", "connect.js", "console.css", "mark.svg", "rack.svg"):
            self.assertEqual((kit / "console" / asset).read_bytes(), (KIT / "console" / asset).read_bytes())
        report = subprocess.run([kit / "usdb-explorer", "esplora", "status", "--state-dir", self.root / "optional"],
                                check=True, text=True, capture_output=True, timeout=10)
        self.assertEqual(json.loads(report.stdout)["status"], "NOT_PREPARED")
        for asset in ("Dockerfile.electrs", "guard-electrs.sh"):
            self.assertEqual((kit / "assets" / asset).read_bytes(), (KIT / "assets" / asset).read_bytes())
        with rpc_server(self.rpc) as url:
            for key in ("read_url", "trace_url", "broadcast_url"):
                self.config["rpc"][key] = url
            self.save()
            binary_dir = self.root / "bin"
            binary_dir.mkdir()
            log = self.root / "docker-commands.jsonl"
            fake_docker(binary_dir / "docker", log)
            environment = {**os.environ, "PATH": str(binary_dir) + os.pathsep + os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
            for action in ("prepare", "preflight", "up", "status", "down"):
                arguments = [str(kit / "usdb-public"), action, "--state-dir", str(self.state)]
                if action == "prepare":
                    arguments += ["--config", str(self.input)]
                completed = subprocess.run(arguments, cwd=self.root, env=environment, capture_output=True, text=True, timeout=30)
                self.assertEqual(completed.returncode, 0, completed.stderr)
            commands = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertTrue(any(c[-2:] == ["up", "-d"] for c in commands))
            self.assertTrue(any(c[-1:] == ["down"] for c in commands))
            self.assertFalse(any("build" in c for c in commands))
            self.assertFalse(any("-v" in c or "admin_nodeInfo" in c or "usdb-node" in c for c in commands))
            self.assertEqual(CONFIG.read_json(self.state / "compose.json")["services"]["gateway"]["image"], image)

    def test_release_rejects_mutable_image(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            RELEASE.package(ROOT, self.root / "out", "0.1.0", "example:latest")

    def test_public_mutations_take_an_independent_operation_lock(self):
        with PUBLIC.operation_lock(self.state):
            with self.assertRaisesRegex(ValueError, "another operation"):
                with PUBLIC.operation_lock(self.state):
                    pass

    def test_external_mode_cannot_reload_host_nginx(self):
        self.prepare()
        with mock.patch.object(PUBLIC, "docker") as docker:
            with self.assertRaisesRegex(ValueError, "server administrator"):
                PUBLIC.execute(PUBLIC.parser().parse_args(["reload-proxy"]), self.state)
            docker.assert_not_called()

    def test_version_commands_work_without_deployment_or_docker(self):
        for arguments in (["version"], ["--version"], ["version", "--json"]):
            with self.subTest(arguments=arguments), mock.patch.object(PUBLIC, "docker") as docker, \
                    mock.patch.object(PUBLIC, "safe_directory", side_effect=AssertionError("version must not access deployment")), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(PUBLIC.main(arguments), 0)
                docker.assert_not_called()
                if "--json" in arguments:
                    self.assertEqual(json.loads(output.getvalue())["tool"]["version"], "development")
                else:
                    self.assertIn("USDB Explorer tool: development", output.getvalue())

    def status(self, *, json_output=True, docker_output="[]", docker_error=None):
        arguments = ["status", "--state-dir", str(self.state), *(["--json"] if json_output else [])]
        with mock.patch.object(PUBLIC, "docker", return_value=SimpleNamespace(stdout=docker_output), side_effect=docker_error) as docker, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            code = PUBLIC.main(arguments)
        return code, json.loads(output.getvalue()) if json_output else output.getvalue(), docker

    def test_status_distinguishes_unprepared_and_stopped_deployments(self):
        code, report, docker = self.status()
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "NOT_PREPARED")
        self.assertIsNone(report["deployment"])
        docker.assert_not_called()
        self.assertFalse(self.state.parent.joinpath(".state.operation.lock").exists())
        self.prepare()
        before = PUBLIC.file_hashes(self.state)
        code, report, docker = self.status()
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "NO_CONTAINERS")
        self.assertEqual(report["deployment"]["chain_id"], self.identity["chain_id"])
        self.assertEqual(PUBLIC.file_hashes(self.state), before)
        self.assertEqual(docker.call_args.args[0][-4:], ["ps", "--all", "--format", "json"])

    def test_status_reports_versions_and_legacy_metadata_without_exposing_secrets(self):
        self.prepare()
        deployment = CONFIG.read_json(self.state / "deployment.json")
        deployment["release_version"] = "0.2.9"
        PUBLIC.write_json(self.state / "deployment.json", deployment)
        kit = self.root / "kit"
        kit.mkdir()
        (kit / "marker").write_text("release fixture")
        PUBLIC.write_json(kit / "release.json", {"schema_version": "usdb-public-release:v1", "version": "0.2.10",
            "source_revision": "ab" * 20, "source_dirty": False, "files": {"marker": PUBLIC.digest(kit / "marker")}})
        with mock.patch.object(PUBLIC, "KIT", kit):
            code, report, _ = self.status()
            self.assertEqual(code, 0)
            self.assertEqual(report["tool"]["version"], "0.2.10")
            self.assertEqual(report["tool"]["source_revision"], "ab" * 20)
            self.assertEqual(report["deployment"]["release_version"], "0.2.9")
            self.assertEqual(report["version_relation"], "different")
            for secret in CONFIG.read_json(self.state / "credentials.json").values():
                self.assertNotIn(secret, json.dumps(report))
            self.assertNotIn("read_url", json.dumps(report))
            _, text, _ = self.status(json_output=False)
            self.assertIn("Prepared release: v0.2.9", text)
            self.assertIn("versions differ", text)
            self.assertIn("prepare --replace", text)
            # Old deployments remain readable without newly introduced metadata fields.
            deployment["release_version"] = "0.2.10"
            PUBLIC.write_json(self.state / "deployment.json", deployment)
            self.assertEqual(self.status()[1]["version_relation"], "same")
            del deployment["release_version"]
            PUBLIC.write_json(self.state / "deployment.json", deployment)
            self.assertEqual(self.status()[1]["version_relation"], "unknown")

    def test_status_accepts_compose_json_formats_and_keeps_output_compact(self):
        self.prepare()
        rows = [{"Service": "proxy", "Name": "example-proxy-1", "State": "running", "Health": "",
                 "Status": "Up 8 days", "Image": "nginx@sha256:" + "ab" * 32, "Command": "hidden-secret",
                 "Publishers": [{"URL": "::", "PublishedPort": 28443, "TargetPort": 8443, "Protocol": "tcp"}]},
                {"Service": "backend", "Name": "example-backend-1", "State": "exited", "Status": "Exited (1)",
                 "Health": "unhealthy", "Publishers": None}]
        for output in (json.dumps(rows), "\n".join(json.dumps(row) for row in rows)):
            with self.subTest(output=output):
                code, report, _ = self.status(docker_output=output)
                self.assertEqual(code, 0)
                self.assertEqual(report["status"], "OBSERVED")
                self.assertEqual(report["containers"][0]["state"], "exited")
                self.assertEqual(report["containers"][1]["image"], rows[0]["Image"])
                self.assertNotIn("hidden-secret", json.dumps(report))
        _, text, _ = self.status(json_output=False, docker_output=json.dumps(rows))
        self.assertLess(text.index("Prepared release:"), text.index("Containers:"))
        self.assertIn("[::]:28443->8443/tcp", text)
        self.assertIn("unhealthy", text)
        self.assertNotIn("sha256", text)

    def test_status_docker_failure_retains_metadata_and_a_nonzero_exit_code(self):
        self.prepare()
        for error in (FileNotFoundError("docker"), subprocess.TimeoutExpired("docker", 30),
                      subprocess.CalledProcessError(1, "docker", stderr="hidden-secret")):
            with self.subTest(error=error):
                code, report, _ = self.status(docker_error=error)
                self.assertEqual(code, 1)
                self.assertEqual(report["status"], "CONTAINERS_UNAVAILABLE")
                self.assertEqual(report["deployment"]["chain_id"], self.identity["chain_id"])
                self.assertNotIn("hidden-secret", json.dumps(report))
        code, report, _ = self.status(docker_output="not JSON")
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "CONTAINERS_UNAVAILABLE")

    def test_status_rejects_modified_prepared_files_before_accessing_docker(self):
        self.prepare()
        (self.state / "config.json").write_text("{}")
        code, report, docker = self.status()
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "FAILED")
        self.assertIn("changed or missing", report["error"]["message"])
        docker.assert_not_called()

    def test_failed_upstream_preflight_cannot_start_or_build_services(self):
        self.prepare()
        replies = [SimpleNamespace(stdout="1.55"), SimpleNamespace(stdout=json.dumps({"MemTotal": 8 * CONFIG.GIB})),
                   SimpleNamespace(stdout=""), SimpleNamespace(stdout="")]
        with mock.patch.object(PUBLIC, "docker", side_effect=replies) as docker, \
                mock.patch.object(PUBLIC, "preflight", side_effect=ValueError("wrong network")):
            with self.assertRaisesRegex(ValueError, "wrong network"):
                PUBLIC.execute(PUBLIC.parser().parse_args(["up"]), self.state)
        self.assertFalse(any(call.args[0][0] == "compose" for call in docker.call_args_list))


if __name__ == "__main__":
    unittest.main()
