"""Operator-selected node onboarding. A review can only create a new source draft."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time

from node_discovery import ERRORS, NETWORK, SCHEMA, Rejected, discover, require
from public_config import bitcoin_source, endpoint, normalize_config, read_json
from usdb_public import KIT, safe_directory, verify

BASE = Path.home() / ".config/usdb-public"
KEYS = ("mode", "read_url", "trace_url", "broadcast_url", "reference_url", "indexer_url", "balance_history_url")


def add_parser(commands):
    check = commands.add_parser("discover", help="Check a private source configuration before prepare, printing only JSON")
    check.add_argument("--config", type=Path, default=BASE / "config.json")
    wizard = commands.add_parser("connect", help="Open a private node wizard and review a new configuration draft")
    wizard.add_argument("--config", type=Path, help="Explicit existing source, otherwise use the operator config or prepared deployment")
    wizard.add_argument("--state-dir", type=Path, default=BASE / "default")
    wizard.add_argument("--output", type=Path, default=BASE / "node-draft.json", help="New private source file, never overwritten")
    wizard.add_argument("--port", type=int, default=28043, help="Loopback only (default 28043)")
    wizard.add_argument("--bitcoin-url", help="Fixed Core origin, paired with --bitcoin-auth-file by the operator")
    wizard.add_argument("--bitcoin-auth-file", type=Path, help="Dedicated credential file on this host")


def source(path):
    try:
        return normalize_config(read_json(path), KIT)
    except ERRORS:
        raise ValueError("Cannot load the private source configuration; check the file and deployment settings") from None


def run_discovery(path):
    try:
        report = discover(*source(path.expanduser()))
    except ERRORS:
        print(json.dumps({"schema_version": SCHEMA, "status": "blocked", "error": "INVALID_CONFIG"}))
        return 1
    print(json.dumps(report, indent=2))
    return int(report["status"] == "blocked")


def new_draft(path, config):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.stat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "UNSAFE_OUTPUT")
    # Publish only a complete file and never follow or replace an existing destination.
    with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write((json.dumps(config, indent=2, sort_keys=True) + "\n").encode())
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, path)


class Wizard:
    def __init__(self, args):
        self.root = safe_directory(args.state_dir)
        self.path = args.output.expanduser().absolute()
        self.lock = threading.Lock()
        self.review = None
        self.saved = False
        self.config_path = args.config.expanduser() if args.config else BASE / "config.json"
        self.explicit = args.config is not None
        self.manifest = verify(self.root) if self.root.exists() else None
        self.input = self.choose_source()
        self.base, self.identity = source(self.input)
        if self.manifest:
            previous = read_json(self.root / "config.json")
            old = read_json(self.root / "identity.json")
            require(self.base["deployment_id"] == previous["deployment_id"] and self.base["network"] == previous["network"]
                    and self.identity["chain_id"] == old["chain_id"]
                    and self.identity["genesis_block_hash"] == old["genesis_block_hash"], "DEPLOYMENT_MISMATCH")
        require(self.identity["bundle_id"] == NETWORK, "UNSUPPORTED_NETWORK")
        require(not self.path.resolve().is_relative_to(self.root)
                and not self.path.resolve().is_relative_to(KIT.resolve())
                and self.path.resolve() != self.config_path.resolve()
                and not any((parent / "deployment.json").exists() or (parent / "runtime/esplora.json").exists()
                            for parent in self.path.resolve().parents), "UNSAFE_OUTPUT")
        require(not os.path.lexists(self.path), "OUTPUT_EXISTS")
        require(bool(args.bitcoin_url) == bool(args.bitcoin_auth_file), "CORE_PAIR_REQUIRED")
        self.bound = None
        if args.bitcoin_url:
            endpoint(args.bitcoin_url, origin=True)
            self.bound = {"bitcoin_url": args.bitcoin_url, "auth_file": str(args.bitcoin_auth_file.expanduser())}
        elif existing := bitcoin_source(self.base):
            self.bound = {k: existing[k] for k in ("bitcoin_url", "auth_file")}

    def choose_source(self):
        if self.explicit or self.config_path.exists():
            return self.config_path
        return self.root / "config.json" if self.manifest else KIT / "config.example.json"

    def check_source(self):
        try:
            valid = (self.choose_source() == self.input and source(self.input) == (self.base, self.identity)
                     and (verify(self.root) if self.root.exists() else None) == self.manifest)
        except ERRORS:
            valid = False
        require(valid, "SOURCE_CHANGED")

    def options(self):
        rpc = self.base["rpc"]
        fields = {key: rpc.get(key) or "" for key in KEYS}
        for name in ("trace_url", "broadcast_url"):
            if fields[name] == fields["read_url"]:
                fields[name] = ""
        fields["balance_history_url"] = self.base.get("bitcoin_addresses", {}).get("balance_history_url", "")
        fields["bitcoin"] = bool(self.bound)
        return {"network": NETWORK, "chain_id": self.identity["chain_id"], "deployment_id": self.base["deployment_id"],
                "existing": bool(self.manifest), "core_bound": bool(self.bound), "fields": fields,
                "pinned": "historical_block" in rpc or "transaction" in rpc,
                "anchors": self.base.get("anchors", {}).get("enabled", False),
                "passes": self.base.get("bitcoin_addresses", {}).get("miner_passes", False)}

    def candidate(self, fields):
        require(isinstance(fields, dict) and set(fields) == {*KEYS, "bitcoin"} and type(fields["bitcoin"]) is bool
                and all(isinstance(fields[k], str) and len(fields[k]) <= 512 for k in KEYS), "INVALID_FIELDS")
        require(fields["mode"] in ("local-node", "external") and fields["read_url"], "INVALID_ENDPOINT")
        config = deepcopy(self.base)
        rpc = config["rpc"]
        if fields["mode"] == "local-node" and rpc["mode"] != fields["mode"]:
            config["resources"]["other_services_memory_gib"] = "auto"
        rpc["mode"] = fields["mode"]
        for key in ("read_url", "trace_url", "broadcast_url", "reference_url", "indexer_url"):
            if fields[key]:
                rpc[key] = fields[key]
            else:
                rpc.pop(key, None)
        if not fields["indexer_url"]:
            # Explicit null suppresses load_config's implicit local indexer.
            rpc["indexer_url"] = None
            require(not self.options()["passes"] and not self.options()["anchors"], "INDEXER_REQUIRED")
        if fields["balance_history_url"]:
            config.setdefault("bitcoin_addresses", {})["balance_history_url"] = fields["balance_history_url"]
        else:
            config.get("bitcoin_addresses", {}).pop("balance_history_url", None)
        if fields["bitcoin"]:
            require(self.bound, "CORE_PAIR_REQUIRED")
            provider = bitcoin_source(config)
            if not provider:
                provider = config.setdefault("bitcoin", {})
                provider["enabled"] = True
            provider.update(self.bound)
        else:
            for key in ("bitcoin", "anchors"):
                if key in config:
                    config[key].pop("bitcoin_url", None)
                    config[key].pop("auth_file", None)
            if "bitcoin" in config:
                config["bitcoin"]["enabled"] = False
        try:
            return normalize_config(config, KIT)
        except ERRORS:
            raise Rejected("INVALID_CONFIG") from None

    def process(self, action, data):
        if not self.lock.acquire(blocking=False):
            raise Rejected("BUSY")
        try:
            require(not self.saved, "OUTPUT_EXISTS")
            self.check_source()
            if action == "probe":
                self.review = None
                config, identity = self.candidate(data)
                result = discover(config, identity)
                self.check_source()
                if result["status"] != "blocked":
                    ticket = secrets.token_urlsafe(24)
                    self.review = (ticket, time.monotonic(), config, result["status"])
                    result["review"] = ticket
                return result
            require(action == "save" and isinstance(data, dict) and set(data) == {"review", "accept_limited"}
                    and type(data["accept_limited"]) is bool, "INVALID_FIELDS")
            require(self.review and data["review"] == self.review[0] and time.monotonic() - self.review[1] <= 120,
                    "RECHECK_REQUIRED")
            _, _, config, status = self.review
            require(status == "ready" or data["accept_limited"], "REVIEW_LIMITS")
            try:
                normalize_config(deepcopy(config), KIT)
                new_draft(self.path, config)
            except FileExistsError:
                raise Rejected("OUTPUT_EXISTS") from None
            except OSError:
                raise Rejected("UNSAFE_OUTPUT") from None
            self.saved = True
            self.review = None
            return {"status": "saved"}
        finally:
            self.lock.release()
