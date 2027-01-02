"""Local, read-only Server observations. Never forward raw CLI or error documents."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import hashlib
from http.client import HTTPException
import json
import os
import re
import shutil
import subprocess
import sys
import time

from ingress_checks import direct_opener, ingress_targets
from public_checks import fetch
from public_config import bitcoin_source, read_json
import node_discovery as discovery
import server_snapshot as model
import usdb_public as public

COMMANDS = {
    "containers": (35, "status", "--json"),
    "check": (85, "check", "--json"),
    "faucet": (35, "faucet", "status", "--limit", "5"),
    "esplora": (30, "esplora", "check"),
}
ERRORS = (OSError, ValueError, TypeError, LookupError, AttributeError, HTTPException, subprocess.SubprocessError, RecursionError)


def observe(root, name):
    timeout, *options = COMMANDS[name]
    selector = "--gateway-state-dir" if name == "esplora" else "--state-dir"
    result = subprocess.run([sys.executable, "-B", str(public.KIT / "usdb-explorer"), *options,
                             selector, str(root)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    # Checks returning 1 can contain valid per-path failures.
    if result.returncode not in (0, 1) or len(result.stdout) > 1024 * 1024:
        raise ValueError("Observation unavailable")
    return json.loads(result.stdout)


def site_identity(config, identity):
    """Keep paired access scoped to the reviewed project and chain through site upgrades."""
    return {"project": config["deployment_id"], "network": config["network"],
            "chain_id": identity["chain_id"], "genesis": identity["genesis_block_hash"]}


def site_info(config, identity, deployment):
    ingress = config["ingress"]
    addresses = config.get("bitcoin_addresses", {})
    features = {"bitcoin": bool(bitcoin_source(config)), "indexer": bool(config["rpc"].get("indexer_url")),
                "bh": bool(addresses.get("balance_history_url")), "anchors": bool(config.get("anchors", {}).get("enabled")),
                "esplora": bool(addresses.get("esplora")), "faucet": bool(config.get("faucet", {}).get("enabled")),
                "preview": bool(ingress.get("client_preview"))}
    return {"network": config["network"], "chain_id": identity["chain_id"], "release": deployment.get("release_version"),
            "origin": ingress["explorer_url"].rstrip("/"), "proxy": ingress["mode"], "exposure": ingress["exposure"],
            "rpc": config["rpc"].get("mode", "external"), "memory_gib": config["resources"]["memory_budget_gib"],
            "features": features}


def overview(config, identity, *, capabilities=None):
    targets, _ = ingress_targets(config)
    target = next(t for t in targets if "connect_to" in t or t["name"] == "configured")
    opener = direct_opener(target["connect_to"]) if "connect_to" in target else None
    value = fetch(target["origin"] + "/api/usdb/v1/overview", timeout=6, opener=opener)
    network = value["network"]
    if (value["schema_version"] != "usdb-explorer-public:v1" or network["bundle_id"] != config["network"]
            or network["chain_id"] != str(identity["chain_id"])
            or network["genesis_hash"] != identity["genesis_block_hash"]
            or network["btc_network"] != identity["btc_network_id"]
            or network["btc_index_origin_height"] != identity["btc_index_origin_height"]):
        raise ValueError("Overview identity mismatch")

    if capabilities is not None:
        raw = value.get("bitcoin_address_capabilities")
        fields = ("miner_passes", "balance", "balance_history")
        if (type(raw) is dict and type(raw.get("version")) is int and raw["version"] == 1
                and all(type(raw.get(key)) is bool for key in fields)):
            capabilities.update({key: raw[key] for key in fields})

    def height(block):
        if not re.fullmatch(r"[0-9]{1,16}", block["height"]) or not re.fullmatch(r"0x[0-9a-f]{64}", block["hash"]):
            raise ValueError("Invalid block observation")
        return int(block["height"])

    chain, explorer, indexer = value["chain"], value["explorer"], value["indexer"]
    head = height(chain)
    indexed = height(explorer) if explorer["status"] == "ready" else None
    comparison = "unknown" if indexed is None else "different_heights"
    if indexed == head:
        comparison = "equal" if explorer["hash"] == chain["hash"] else "mismatch"
    anchors = value.get("anchors") or {}
    status = anchors.get("status")
    if status not in ("ready", "backfilling", "rechecking", "unavailable"):
        status = None
    through = (anchors.get("coverage") or {}).get("through")
    covered = int(through) if isinstance(through, str) and re.fullmatch(r"[0-9]{1,16}", through) else None
    return {"anchors": status, "through": covered, "head": head, "indexed": indexed, "match": comparison, "indexer": indexer["status"],
            "btc_height": indexer.get("btc_height"), "btc_stable": indexer.get("btc_stable_height")}


def bitcoin_reads(config, identity):
    """Read readiness and BH commit only. No user address, historical replay or public egress."""
    rpc = config["rpc"]
    addresses = config.get("bitcoin_addresses", {})
    url = addresses.get("balance_history_url")
    result = dict(indexer="disabled", bh="disabled", stable=None, balance_floor=None, history_floor=None,
                  enabled=dict(miner_passes=bool(addresses.get("miner_passes")),
                               balance=bool(url), balance_history=bool(url)), gateway=None)
    if rpc.get("indexer_url"):
        try:
            result["indexer"] = discovery.indexer(rpc["indexer_url"], identity,
                                                   discovery.Transport(rpc["mode"], budget=6).auxiliary)["status"]
        except discovery.ERRORS:
            result["indexer"] = "unavailable"
    if url:
        try:
            sample = discovery.balance_history(url, discovery.Transport(rpc["mode"], budget=6).auxiliary)
            result.update(bh=sample["status"], stable=sample.get("height"),
                          balance_floor=sample.get("balance_floor"), history_floor=sample.get("history_floor"))
        except discovery.ERRORS:
            result["bh"] = "unavailable"
    return result


def services(root, expected):
    value = observe(root, "containers")
    known = value.get("status") in ("OBSERVED", "NO_CONTAINERS") and "error" not in value
    rows = {row["service"]: row for row in value["containers"]} if known else {}
    result = []
    for name in expected:
        row = rows.get(name, {})
        state = row.get("state", "missing" if known else "unknown")
        health = row.get("health") or ("none" if row else "unknown")
        result.append({"name": name, "state": state if state in model.STATES else "unknown",
                       "health": health if health in model.HEALTH else "unknown"})
    return result


def error_code(row):
    if row["status"] != "FAILED":
        return None
    code = row.get("error", {}).get("category")
    return code if code in model.ERROR_CODES else "UNKNOWN"


def probes(root):
    value = observe(root, "check")
    source = value["upstream"]
    upstream = {"status": source["status"], "error": error_code(source), "duration_ms": source.get("duration_ms"),
                "checkpoint": value.get("checkpoint", {}).get("number"),
                "historical": value.get("historical_state_sample", "unknown"),
                "trace": value.get("trace_sample", "unknown")}
    paths = []
    for row in value["ingress_results"]:
        checks = row.get("checks", {})
        paths.append({"name": row["name"], "error": error_code(row), "status": row["status"], "duration_ms": row.get("duration_ms"),
                      **{key: checks.get(key, "NOT_RUN") for key in ("rpc", "api", "canonical")}})
    return {"upstream": upstream, "paths": paths}


def esplora(root):
    value = observe(root, "esplora")
    status = value["status"]
    if status not in ("OK", "TIP_CHANGED", "ESPLORA_WRONG_NETWORK"):
        status = "unavailable"
    return {"status": status, "height": value["samples"][-1]["height"] if status == "OK" else None}


def faucet(root, identity):
    value = observe(root, "faucet")
    worker, chain = value["faucet"], value["chain"]
    if str(worker["chain_id"]) != str(identity["chain_id"]):
        raise ValueError("Faucet identity mismatch")
    claims = [{"amount": job["amount_usdb"], "at": job["created_at"],
               "status": job["status"] if job["status"] in model.JOBS else "unknown"}
              for job in (value["claims"] or [])[:5]]
    return {"status": worker["status"] if worker["status"] in model.FAUCET_STATUS else "unavailable",
            "balance": chain.get("balance_usdb") if chain["status"] == "ok" else None,
            "daily_budget": worker["daily_budget"], "claim_amount": worker["claim_amount"],
            "cooldown": worker["cooldown_seconds"], "claims": claims}


@contextmanager
def snapshot_writer(path):
    """Serialize foreground and managed writers across atomic snapshot replacements."""
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    directory = path.parent.stat()
    if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
        raise ValueError("Use a private snapshot directory")
    key = hashlib.sha256(os.fsencode(path.name)).hexdigest()[:24]
    fd = os.open(path.parent / (".explorer-writer-" + key), os.O_NOFOLLOW | os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Snapshot already has a collector. Stop the other writer first.") from None
        yield
    finally:
        os.close(fd)


def collect(root, tool, *, expected_site=None):
    if not root.exists():
        return model.empty(tool, "unprepared")
    try:
        deployment = public.verify(root)
        config, identity = read_json(root / "config.json"), read_json(root / "identity.json")
        site = site_info(config, identity, deployment)
        if expected_site is not None and site_identity(config, identity) != expected_site:
            return model.empty(tool, "changed")
        configured = read_json(root / "compose.json")["services"]
        expected = [s for s in model.SERVICES if s in configured]
        doc = model.empty(tool, "prepared")
        doc.update(site=site, services=[{"name": name, "state": "unknown", "health": "unknown"} for name in expected])
        model.validate(doc)
    except ERRORS:
        return model.empty(tool, "invalid")

    capabilities = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        extra = None
        if (config["network"] == discovery.NETWORK and (site["features"]["bh"]
                or config.get("bitcoin_addresses", {}).get("miner_passes"))):
            extra = pool.submit(bitcoin_reads, config, identity)
        tasks = [pool.submit(lambda: {"services": services(root, expected)}),
                 pool.submit(probes, root), pool.submit(lambda: {"overview": overview(config, identity, capabilities=capabilities)}),
                 pool.submit(lambda: {"disk_free_bytes": shutil.disk_usage(root).free})]
        if site["features"]["esplora"]:
            tasks.append(pool.submit(lambda: {"esplora": esplora(root)}))
        if site["features"]["faucet"]:
            tasks.append(pool.submit(lambda: {"faucet": faucet(root, identity)}))
        for task in tasks:
            try:
                doc = model.validate({**doc, **task.result()})
            except ERRORS:
                # Retain the other observations, never a failed provider's text.
                continue
        if extra:
            try:
                reads = extra.result()
                if doc["overview"] and capabilities:
                    reads["gateway"] = capabilities
                doc = model.validate(dict(doc, schema_version=model.BITCOIN_VERSION, bitcoin_reads=reads))
            except ERRORS:
                # Never suppress lifecycle observations because an optional provider failed.
                pass
    try:
        if public.verify(root) == deployment:
            doc["captured_at"] = int(time.time())
            return doc
    except ERRORS:
        pass
    return model.empty(tool, "changed")
