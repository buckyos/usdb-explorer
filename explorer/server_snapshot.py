"""Closed read model shared by the private collector, HTTP reader and demo."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from endpoint import endpoint

VERSION = "usdb-explorer-server:v1"
BITCOIN_VERSION = "usdb-explorer-server:v2"
ACCEPT_BITCOIN = "X-Explorer-Accept-Bitcoin"
LIMIT = 128 * 1024
TTL = 120
SERVICES = ("gateway", "backend", "frontend", "postgres", "redis", "proxy", "rpc-host", "rpc-relay", "faucet")
STATES = ("running", "restarting", "paused", "exited", "dead", "created", "removing", "missing", "unknown")
HEALTH = ("healthy", "unhealthy", "starting", "none", "unknown")
CHECKS = ("PASSED", "FAILED", "NOT_RUN")
ERROR_CODES = ("RPC_CONNECTION", "RPC_CONNECTION_REFUSED", "RPC_DNS", "RPC_TLS", "RPC_TIMEOUT", "RPC_AUTH",
               "RPC_HTTP", "RPC_RATE_LIMIT", "RPC_INVALID_RESPONSE", "RPC_METHOD_UNAVAILABLE", "RPC_EXECUTION_ERROR",
               "RPC_ERROR", "SAMPLE_ABOVE_HEAD", "EXPLORER_SAMPLE_UNAVAILABLE", "VALIDATION_ERROR", "UNKNOWN")
PATH_NAME = re.compile(r"(?:configured|loopback(?:-ipv6)?|(?:lan|host-ipv6)(?:-[0-9]{1,4})?)")
FAUCET_STATUS = ("ready", "STARTING", "INSUFFICIENT_FUNDS", "DAILY_BUDGET_EXHAUSTED", "unavailable")
JOBS = ("queued", "pending", "confirming", "confirmed", "failed", "unknown")


def natural(value):
    return type(value) is int and 0 <= value < 2**53


def origin(value):
    return isinstance(value, str) and len(value) <= 300 and bool(endpoint(value, origin=True))


def optional(rule):
    return lambda value: value is None or matches(value, rule)


def rows(rule, maximum):
    return lambda value: isinstance(value, list) and len(value) <= maximum and all(matches(row, rule) for row in value)


def matches(value, rule):
    if isinstance(rule, dict):
        return isinstance(value, dict) and value.keys() == rule.keys() and all(
            matches(value[key], field) for key, field in rule.items())
    if isinstance(rule, tuple):
        return value in rule
    if isinstance(rule, re.Pattern):
        return isinstance(value, str) and rule.fullmatch(value) is not None
    return rule(value)


RELEASE = re.compile(r"development|[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.]+)?")
AMOUNT = re.compile(r"[0-9]{1,78}(?:\.[0-9]{1,18})?")
SITE = {
    "network": re.compile(r"usdb-(?:testnet|mainnet)-v[0-9]+"), "chain_id": natural,
    "release": optional(RELEASE), "origin": origin, "proxy": ("bundled", "external"),
    "exposure": ("public", "private"), "rpc": ("local-node", "external"), "memory_gib": natural,
    "features": {key: lambda value: type(value) is bool for key in
                 ("bitcoin", "indexer", "bh", "anchors", "esplora", "faucet", "preview")},
}
UPSTREAM = {
    "status": ("PASSED", "FAILED"), "error": optional(ERROR_CODES), "duration_ms": optional(natural), "checkpoint": optional(natural),
    "historical": ("passed", "genesis_only", "unknown"), "trace": ("passed", "pending_no_transaction_sample", "unknown"),
}
PATH = {"name": PATH_NAME, "status": ("PASSED", "FAILED", "SKIPPED"), "duration_ms": optional(natural),
        "rpc": CHECKS, "api": CHECKS, "canonical": CHECKS, "error": optional(ERROR_CODES)}
SERVICE = {"name": SERVICES, "state": STATES, "health": HEALTH}
OVERVIEW = {
    "head": natural, "indexed": optional(natural), "match": ("equal", "mismatch", "different_heights", "unknown"),
    "indexer": ("ready", "syncing", "unavailable"), "btc_height": optional(natural), "btc_stable": optional(natural),
    "anchors": optional(("ready", "backfilling", "rechecking", "unavailable")), "through": optional(natural),
}
ESPLORA = {"status": ("OK", "TIP_CHANGED", "ESPLORA_WRONG_NETWORK", "unavailable"), "height": optional(natural)}
FAUCET = {
    "status": FAUCET_STATUS, "balance": optional(AMOUNT), "daily_budget": AMOUNT, "claim_amount": AMOUNT,
    "cooldown": natural, "claims": rows({"amount": AMOUNT, "at": natural, "status": JOBS}, 5),
}
SCHEMA = {
    "schema_version": (VERSION,), "captured_at": natural, "tool": RELEASE,
    "deployment": ("unprepared", "invalid", "changed", "prepared"), "site": optional(SITE),
    "upstream": optional(UPSTREAM), "paths": rows(PATH, 64), "services": rows(SERVICE, len(SERVICES)),
    "disk_free_bytes": optional(natural), "overview": optional(OVERVIEW),
    "esplora": optional(ESPLORA), "faucet": optional(FAUCET),
}


BITCOIN = {
    "indexer": ("passed", "syncing", "unavailable", "disabled"),
    "bh": ("passed", "syncing", "limited", "unavailable", "disabled"),
    "stable": optional(natural), "balance_floor": optional(natural), "history_floor": optional(natural),
    "enabled": {key: lambda v: type(v) is bool for key in ("miner_passes", "balance", "balance_history")},
    "gateway": optional({key: lambda v: type(v) is bool for key in ("miner_passes", "balance", "balance_history")}),
}
SCHEMA_V2 = dict(SCHEMA, schema_version=(BITCOIN_VERSION,), bitcoin_reads=BITCOIN)


def project(doc, *, bitcoin):
    """Only an updated paired reader may receive the extra observations."""
    validate(doc)
    if bitcoin or doc["schema_version"] == VERSION:
        return doc
    legacy = dict(doc, schema_version=VERSION)
    del legacy["bitcoin_reads"]
    return validate(legacy)


def empty(tool, state):
    return {"schema_version": VERSION, "captured_at": int(time.time()), "tool": tool, "deployment": state,
            "site": None, "upstream": None, "paths": [], "services": [], "disk_free_bytes": None,
            "overview": None, "esplora": None, "faucet": None}


def validate(doc):
    if not (matches(doc, SCHEMA) or matches(doc, SCHEMA_V2)) or doc["captured_at"] > time.time() + 5:
        raise ValueError("Invalid server snapshot")
    prepared = doc["deployment"] == "prepared"
    if prepared != bool(doc["site"]) or (not prepared and any(doc[k] for k in
            ("upstream", "paths", "services", "disk_free_bytes", "overview", "esplora", "faucet"))):
        raise ValueError("Inconsistent server deployment")
    if "bitcoin_reads" in doc:
        read = doc["bitcoin_reads"]
        enabled = read["enabled"]
        if (not prepared or enabled["balance"] != enabled["balance_history"]
                or enabled["balance"] != doc["site"]["features"]["bh"]
                or (enabled["miner_passes"] and not doc["site"]["features"]["indexer"])
                or (read["bh"] == "disabled") == enabled["balance"]
                or (read["indexer"] == "disabled") == doc["site"]["features"]["indexer"]
                or any((read[key] is not None) != (read["bh"] in ("passed", "limited"))
                       for key in ("stable", "balance_floor", "history_floor"))
                or (read["stable"] is not None and (read["bh"] == "passed") !=
                    (max(read["balance_floor"], read["history_floor"]) <= read["stable"]))
                or (read["gateway"] is not None and not doc["overview"])):
            raise ValueError("Inconsistent Bitcoin observations")
    for key in ("paths", "services"):
        if len({item["name"] for item in doc[key]}) != len(doc[key]):
            raise ValueError("Duplicate server observations")
    return doc


def issues_for(doc):
    if doc["deployment"] != "prepared":
        return [doc["deployment"]]
    issues = []
    upstream = doc["upstream"]
    if not upstream:
        issues.append("check_missing")
    elif upstream["status"] == "FAILED":
        issues.append("upstream_failed")
    else:
        visitor = next((r for r in doc["paths"] if r["name"] == "configured"), None)
        if not visitor or visitor["status"] != "PASSED":
            issues.append("visitor_failed")
        if any(r["status"] == "FAILED" and r["name"] != "configured" for r in doc["paths"]):
            issues.append("local_failed")
    if not doc["services"] or any(s["state"] != "running" or s["health"] in ("unhealthy", "starting", "unknown")
                                  for s in doc["services"]):
        issues.append("containers")
    overview = doc["overview"]
    features = doc["site"]["features"]
    if not overview:
        issues.append("overview_missing")
    else:
        if overview["match"] == "mismatch":
            issues.append("fork")
        elif overview["indexed"] is None or abs(overview["head"] - overview["indexed"]) > 1:
            issues.append("index_gap")
        if features["indexer"] and overview["indexer"] != "ready":
            issues.append("indexer")
        if features["anchors"] and overview["anchors"] != "ready":
            issues.append("anchors")
    reads = doc.get("bitcoin_reads")
    if reads and (reads["bh"] not in ("disabled", "passed") or reads["indexer"] not in ("disabled", "passed")
                  or (overview and (reads["gateway"] is None or reads["gateway"] != reads["enabled"]))):
        issues.append("bitcoin_reads")
    if features["esplora"] and (not doc["esplora"] or doc["esplora"]["status"] != "OK"):
        issues.append("esplora")
    if features["faucet"] and (not doc["faucet"] or doc["faucet"]["status"] != "ready"
                               or doc["faucet"]["balance"] is None):
        issues.append("faucet")
    return issues


def report(doc, mode):
    issues = issues_for(validate(doc))
    if time.time() - doc["captured_at"] > TTL:
        health = "stale"
        issues.insert(0, "stale")
    elif doc["deployment"] == "unprepared":
        health = "unprepared"
    elif {"invalid", "changed", "visitor_failed", "upstream_failed", "fork"}.intersection(issues):
        health = "failed"
    else:
        health = "degraded" if issues else "healthy"
    return {"mode": mode, "health": health, "issues": issues, "snapshot": doc}


def read_snapshot(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise ValueError("Snapshot must be a private file owned by this user")
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Oversized server snapshot")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Ambiguous snapshot")
        return result

    return validate(json.loads(data, object_pairs_hook=unique))


def write_snapshot(path: Path, doc):
    data = json.dumps(validate(doc), separators=(",", ":")).encode()
    if len(data) > LIMIT:
        raise ValueError("Oversized server snapshot")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    parent = path.parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise ValueError("Use a private snapshot directory")
    try:
        # Never overwrite unrelated files, including prepared operator configuration.
        read_snapshot(path)
    except FileNotFoundError:
        pass
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
