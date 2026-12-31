"""Bounded read-only probes for the optional Bitcoin address index."""
from base64 import b64encode
from datetime import datetime, timezone
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from public_config import GIB, endpoint

GENESIS = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"


class ProbeError(ValueError):
    """Only stable local categories may reach the report."""


def credentials(path):
    path = Path(path)
    info = path.stat()
    if (not path.is_file() or path.is_symlink() or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or not 3 <= info.st_size <= 512):
        raise ProbeError("CORE_AUTH_FILE_INVALID")
    value = path.read_bytes()
    if not re.fullmatch(rb"[a-zA-Z0-9_.-]+:[!-~]+", value):
        raise ProbeError("CORE_AUTH_FILE_INVALID")
    return "Basic " + b64encode(value).decode("ascii")


def request(base, path, limit, *, body=None, headers=None):
    url = endpoint(base)
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = transport(url.hostname, url.port, timeout=5)
    service = "CORE" if body else "ESPLORA"
    try:
        conn.request("POST" if body else "GET", url.path.rstrip("/") + path, body, headers or {})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ProbeError(f"{service}_HTTP_{response.status}")
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ProbeError(service + "_OVERSIZED")
            return raw.decode("ascii").strip()
    except (OSError, http.client.HTTPException, UnicodeError):
        raise ProbeError(service + "_UNAVAILABLE") from None
    finally:
        conn.close()


def core(config, method, *params):
    try:
        auth = credentials(config["auth_file"])
    except OSError:
        raise ProbeError("CORE_AUTH_FILE_UNAVAILABLE") from None
    raw = request(config["bitcoin_url"], "/", 65536,
                  body=json.dumps(dict(jsonrpc="1.0", id=1, method=method, params=params)),
                  headers={"Authorization": auth, "Content-Type": "application/json"})
    try:
        response = json.loads(raw)
    except (ValueError, RecursionError):
        raise ProbeError("CORE_INVALID_RESPONSE") from None
    if not isinstance(response, dict) or response.get("id") != 1 or response.get("error") or "result" not in response:
        raise ProbeError("CORE_RPC_ERROR")
    return response["result"]


def core_tip(config):
    info = core(config, "getblockchaininfo")
    if not isinstance(info, dict) or info.get("chain") != "main" or core(config, "getblockhash", 0) != GENESIS:
        raise ProbeError("CORE_WRONG_NETWORK")
    height = info.get("blocks")
    if (info.get("initialblockdownload") is not False or type(height) is not int or height <= 0
            or info.get("headers") != height):
        raise ProbeError("CORE_SYNCING")
    if info.get("pruned") is not False:
        raise ProbeError("CORE_PRUNED")
    states = core(config, "getchainstates")
    chains = states.get("chainstates") if isinstance(states, dict) else None
    if (not isinstance(chains, list) or len(chains) != 1 or not isinstance(chains[0], dict)
            or chains[0].get("validated") is not True):
        raise ProbeError("CORE_HISTORY_PENDING")
    best = info.get("bestblockhash")
    if (not isinstance(best, str) or not re.fullmatch("[0-9a-f]{64}", best)
            or chains[0].get("blocks") != height or chains[0].get("bestblockhash") != best):
        raise ProbeError("CORE_TIP_CHANGED")
    return height


def block_hash(url, path):
    value = request(url, path, 128)
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ProbeError("ESPLORA_INVALID_HASH")
    return value


def inspect_tip(url, row, previous, managed):
    if managed:
        row["core_height"] = core_tip(managed)
    if block_hash(url, "/block-height/0") != GENESIS:
        raise ProbeError("ESPLORA_WRONG_NETWORK")
    raw = request(url, "/blocks/tip/height", 32)
    if not re.fullmatch("[1-9][0-9]{0,9}", raw) or int(raw) > 0xffffffff:
        raise ProbeError("ESPLORA_INVALID_HEIGHT")
    height = int(raw)
    tip = block_hash(url, "/blocks/tip/hash")
    if tip == GENESIS or block_hash(url, "/block-height/" + raw) != tip:
        raise ProbeError("TIP_CHANGED")
    changes = {}
    if previous:
        old_height, old_hash = previous
        if height < old_height:
            changes["height_regressed"] = True
        elif block_hash(url, f"/block-height/{old_height}") != old_hash:
            changes["previous_block_replaced"] = True
    if managed:
        if height > row["core_height"]:
            raise ProbeError("TIP_CHANGED")
        canonical = core(managed, "getblockhash", height)
    if block_hash(url, "/blocks/tip/hash") != tip:
        raise ProbeError("TIP_CHANGED")
    row.update(height=height, block_hash=tip, **changes)
    if managed:
        row["lag_blocks"] = row["core_height"] - height
        if canonical != tip:
            raise ProbeError("CORE_BLOCK_MISMATCH")
        if row["lag_blocks"]:
            raise ProbeError("CATCHING_UP")


def metrics(config):
    """electrs serves Prometheus data before its HTTP address API starts."""
    allowed = {"initial_sync_height", "initial_sync_progress_pct", "tip_height",
               "stale_cleanup_failing", "process_memory_rss", "process_fs_fds"}
    values = {}
    try:
        raw = request(config["metrics_url"], "/metrics", 1024 * 1024)
    except ProbeError as error:
        return dict(status=str(error))
    for line in raw.splitlines():
        name, _, value = line.partition(" ")
        if name in allowed:
            try:
                number = float(value)
            except ValueError:
                continue
            if math.isfinite(number) and number >= 0:
                values[name] = number
    return values or dict(status="METRICS_UNAVAILABLE")


def storage(root, config, *, allocated=False, preparing=False):
    data = root.parent if preparing and not root.exists() else root / "index"
    free = shutil.disk_usage(data).free
    reserve = config["min_free_gib"] * GIB
    result = dict(free_bytes=free, reserve_bytes=reserve, below_reserve=free <= reserve)
    if allocated:
        try:
            du = subprocess.run(["du", "-sx", "-B1", "--", str(data)], check=True,
                                text=True, capture_output=True, timeout=30)
            result["allocated_bytes"] = int(du.stdout.split()[0])
        except (OSError, ValueError, subprocess.SubprocessError):
            result["allocated_bytes"] = None
    return result


def observe(url, *, managed=None, root=None, phase="check", samples=1, interval=0):
    """Report tip consistency separately from Core agreement and index resource growth."""
    start = time.monotonic()
    previous = None
    rows = []
    for i in range(samples):
        if i:
            time.sleep(interval)
        row = {"at": datetime.now(timezone.utc).isoformat(), "status": "OK"}
        if managed:
            row.update(storage(root, managed, allocated=phase != "check" and i in (0, samples - 1)))
            row["metrics"] = metrics(managed)
        before = time.monotonic()
        try:
            inspect_tip(url, row, previous, managed)
            if row.get("metrics", {}).get("stale_cleanup_failing"):
                raise ProbeError("STALE_CLEANUP_PENDING")
        except ProbeError as error:
            row["status"] = str(error)
        if "block_hash" in row:
            previous = (row["height"], row["block_hash"])
        row["probe_ms"] = round((time.monotonic() - before) * 1000, 2)
        row["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        rows.append(row)

    successes = [r for r in rows if r["status"] == "OK"]
    report = dict(phase=phase, core_comparison_enabled=bool(managed), samples=rows, failures=len(rows) - len(successes),
                  status=rows[-1]["status"], previous_blocks_replaced=sum(
                      bool(r.get("previous_block_replaced")) for r in rows))
    if successes:
        report["first_ok_ms"] = successes[0]["elapsed_ms"]
        report["probe_p95_ms"] = sorted(r["probe_ms"] for r in successes)[math.ceil(len(successes) * .95) - 1]
    if managed:
        report["mode"] = managed.get("mode", "full")
        report["below_reserve"] = any(r["below_reserve"] for r in rows)
        rss = [r["metrics"]["process_memory_rss"] for r in rows if "process_memory_rss" in r["metrics"]]
        if rss:
            report["max_sampled_rss_bytes"] = max(rss)
        if rows[0].get("allocated_bytes") is not None and rows[-1].get("allocated_bytes") is not None:
            report["growth_bytes"] = rows[-1]["allocated_bytes"] - rows[0]["allocated_bytes"]
    return report
