"""Read-only, bounded checks for the Explorer-to-node contract."""
from __future__ import annotations

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import ipaddress
import json
from pathlib import Path
import re
import socket
import time
import urllib.error
import urllib.request

from esplora_checks import GENESIS
from ingress_checks import direct_opener
from public_checks import ReadRpc, RpcFailure, fetch, preflight
from public_config import bitcoin_source, endpoint

SCHEMA = "usdb-explorer-node-discovery:v1"
NETWORK = "usdb-testnet-v1"
PRIVATE = tuple(ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
DIGEST = re.compile("[0-9a-f]{64}")
REQUIRED = {"historical_state_ref", "pass_economic_profile", "candidate_set_view", "pass_snapshot"}
STAGES = ("identity", "history", "trace", "canonical")
ERRORS = (ValueError, TypeError, LookupError, AttributeError, OverflowError, OSError, HTTPException, RecursionError)


class Rejected(ValueError):
    """Use only locally authored diagnostic codes in the private report."""


def require(condition, code="INVALID_RESPONSE"):
    if not condition:
        raise Rejected(code)


def reason(error):
    if isinstance(error, Rejected):
        return str(error)
    if isinstance(error, RpcFailure):
        return error.category
    if isinstance(error, (OSError, HTTPException)):
        return "UNREACHABLE"
    return "INVALID_RESPONSE"


def destination(url, mode, *, tls=False):
    """Return a pinned numeric destination, preserving the original HTTP Host and TLS name."""
    parsed = endpoint(url)
    require(re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:]+\])(?::[0-9]+)?", parsed.netloc), "INVALID_ENDPOINT")
    require(len(url) <= 512 and re.fullmatch(r"[a-zA-Z0-9._/-]*", parsed.path), "INVALID_ENDPOINT")
    require("?" not in url and "#" not in url and ".." not in parsed.path.split("/"), "INVALID_ENDPOINT")
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if mode == "local-node":
        require(host in ("localhost", "127.0.0.1", "::1") and parsed.scheme == "http", "LOCAL_ONLY")
        return ("127.0.0.1" if host == "localhost" else host, port)
    require(mode == "external" and (not tls or parsed.scheme == "https"), "TLS_REQUIRED")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        require(parsed.scheme == "https" and re.fullmatch(r"[a-z0-9.-]+", host)
                and not re.fullmatch(r"[0-9.]+", host), "PRIVATE_ONLY")
        try:
            addresses = [ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
        except OSError:
            raise Rejected("RPC_DNS") from None
    require(addresses and all(any(ip in net for net in PRIVATE) for ip in addresses), "PRIVATE_ONLY")
    return str(addresses[0]), port


class Transport:
    """Each provider has a separate deadline. No redirects, ambient proxies or caller headers."""

    def __init__(self, mode, budget=25):
        self.mode = mode
        self.end = time.monotonic() + budget
        self.openers = {}

    def connection(self, url, *, tls=False):
        if url not in self.openers:
            self.openers[url] = direct_opener(destination(url, self.mode, tls=tls))
        remaining = self.end - time.monotonic()
        require(remaining > 0, "RPC_TIMEOUT")
        return self.openers[url], min(6, remaining)

    def read(self, url, payload):
        opener, timeout = self.connection(url)
        return fetch(url, payload, opener=opener, timeout=timeout)

    def usdb(self, url):
        # Check and pin *all* routes before issuing the first chain request.
        self.connection(url)
        return ReadRpc(url, fetcher=self.read)

    def auxiliary(self, url, method, params=()):
        require(method in ("get_network_type", "get_rpc_info", "get_readiness", "get_block_commit"))
        result = self.read(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)})
        require(isinstance(result, dict) and result.get("jsonrpc") == "2.0"
                and type(result.get("id")) is int and result["id"] == 1)
        require("error" not in result, "RPC_ERROR")
        return result["result"]

    def bitcoin(self, source):
        # The CLI operator binds this URL and file together before opening the wizard.
        url = source["bitcoin_url"]
        self.connection(url, tls=True)
        try:
            path = Path(source["auth_file"])
            require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 1024, "CORE_AUTH_FILE")
            raw = path.read_bytes().removesuffix(b"\n")
        except OSError:
            raise Rejected("CORE_AUTH_FILE") from None
        require(re.fullmatch(rb"[^:\x00\r\n]+:[^\x00\r\n]+", raw), "CORE_AUTH_FILE")
        headers = {"Authorization": "Basic " + b64encode(raw).decode("ascii"), "Content-Type": "application/json"}

        def rpc(method, *params):
            require(method in ("getblockchaininfo", "getblockhash", "getblockheader", "getindexinfo"))
            payload = json.dumps({"jsonrpc": "1.0", "id": 1, "method": method, "params": params}).encode()
            opener, timeout = self.connection(url, tls=True)
            try:
                with opener.open(urllib.request.Request(url, data=payload, headers=headers), timeout=timeout) as res:
                    body = res.read(65537)
            except urllib.error.HTTPError as error:
                raise Rejected("RPC_AUTH" if error.code in (401, 403) else "RPC_HTTP") from None
            require(len(body) <= 65536)
            result = json.loads(body)
            require(type(result.get("id")) is int and result["id"] == 1 and not result.get("error"))
            return result["result"]

        return rpc


def uint(value):
    return type(value) is int and 0 <= value <= 0xffffffff


def digest(value):
    return isinstance(value, str) and bool(DIGEST.fullmatch(value))


def indexer(url, identity, rpc):
    info = rpc(url, "get_rpc_info")
    require(info.get("service") == "usdb-indexer" and info.get("api_version") == "1.0.0"
            and info.get("economic_state_view_version") == "uip-0006-usdb-economic-state-view:v1"
            and info.get("candidate_set_selection_rule") == "uip-0006:effective-energy-desc-pass-id-asc:v1"
            and uint(info.get("economic_page_max_limit")) and info["economic_page_max_limit"] >= 25
            and isinstance(info.get("features"), list) and REQUIRED.issubset(info["features"]), "INDEXER_INCOMPATIBLE")
    require(info.get("network") in ("bitcoin", "mainnet") and identity["btc_network_id"] == "btc-mainnet"
            and info.get("activation_registry_id") == identity["btc_activation_registry_id"], "INDEXER_NETWORK")
    ready = rpc(url, "get_readiness")
    require(ready["service"] == "usdb-indexer")
    height = ready.get("synced_block_height")
    stable = ready.get("balance_history_stable_height")
    require((height is None or uint(height)) and (stable is None or uint(stable)))
    require(type(ready["query_ready"]) is bool and type(ready["consensus_ready"]) is bool)
    ok = ready["query_ready"] and ready["consensus_ready"] and height is not None
    return {"status": "passed" if ok else "syncing", "height": height, "stable": stable}


def balance_history(url, rpc):
    require(rpc(url, "get_network_type") in ("bitcoin", "mainnet"), "BH_NETWORK")
    head = rpc(url, "get_readiness")
    require(head["service"] == "balance-history" and type(head["query_ready"]) is bool)
    if not head["query_ready"] or head.get("stable_height") is None:
        return {"status": "syncing"}
    height = head["stable_height"]
    balance, history = head["balance_query_floor"], head["history_query_floor"]
    require(all(uint(h) for h in (height, balance, history)) and digest(head["stable_block_hash"])
            and digest(head["latest_block_commit"]))
    pin = rpc(url, "get_block_commit", (height,))
    require(uint(pin["block_height"]) and pin["block_height"] == height and pin["btc_block_hash"] == head["stable_block_hash"]
            and pin["block_commit"] == head["latest_block_commit"], "BH_CHANGED")
    return {"status": "passed" if max(balance, history) <= height else "limited", "height": height,
            "_stable_hash": head["stable_block_hash"],
            "balance_floor": balance, "history_floor": history}


def bitcoin(rpc, *, browse):
    info = rpc("getblockchaininfo")
    require(info["chain"] == "main" and rpc("getblockhash", 0) == GENESIS, "BTC_NETWORK")
    height = info["blocks"]
    require(uint(height) and uint(info["headers"]) and type(info["initialblockdownload"]) is bool
            and type(info["pruned"]) is bool)
    if not height or info["initialblockdownload"] or info["headers"] != height:
        return {"status": "syncing", "height": height}
    tip = info["bestblockhash"]
    require(digest(tip) and tip != GENESIS)
    header = rpc("getblockheader", tip, True)
    require(header["hash"] == tip and uint(header["height"]) and header["height"] == height
            and type(header["confirmations"]) is int and header["confirmations"] > 0
            and uint(header["time"]) and header["time"] and uint(header["nTx"]) and 0 < header["nTx"] <= 100000
            and digest(header["previousblockhash"]) and header["previousblockhash"] != tip
            and (height > 1 or header["previousblockhash"] == GENESIS), "BTC_HEADER")
    tx = "not_checked"
    if browse:
        try:
            response = rpc("getindexinfo", "txindex")
            index = response.get("txindex")
            if index is None:
                tx = "disabled"
            else:
                require(type(index["synced"]) is bool and uint(index["best_block_height"]))
                tx = "ready" if index["synced"] and index["best_block_height"] == height else "syncing"
        except ERRORS:
            tx = "unavailable"
    require(rpc("getblockhash", height) == tip, "BTC_CHANGED")
    return {"status": "limited" if info["pruned"] or tx not in ("ready", "not_checked") else "passed",
            "height": height, "pruned": info["pruned"], "txindex": tx}


def chain(config, identity, factory):
    steps = {name: {"status": "not_run"} for name in STAGES}
    active = "identity"
    identity_code = "INVALID_RESPONSE"

    def start(name):
        nonlocal active, identity_code
        if name in ("network_mismatch", "syncing", "checkpoint"):
            identity_code = {"network_mismatch": "CHAIN_MISMATCH", "syncing": "CHAIN_SYNCING",
                             "checkpoint": "CHECKPOINT_MISMATCH"}[name]
        elif name == "genesis_only":
            steps["history"]["status"] = "genesis_only"
        elif name == "pending_trace":
            steps["trace"]["status"] = "pending_no_transaction_sample"
        else:
            if active != name and steps[active]["status"] == "not_run":
                steps[active]["status"] = "passed"
            active = name

    try:
        value = preflight(config, identity, rpc_factory=factory, stage=start)
        steps["canonical"] = {"status": "passed", "height": value["checkpoint"]["number"]}
        steps["history"] = {"status": value["historical_state_sample"], "height": value["historical_sample"]["number"]}
        steps["trace"]["status"] = value["trace_sample"]
    except ERRORS as error:
        code = reason(error)
        if code == "INVALID_RESPONSE" and active == "identity":
            code = identity_code
        if active == "canonical" and code == "INVALID_RESPONSE":
            code = "CHECKPOINT_MISMATCH"
        steps[active] = {"status": "failed", "code": code}
    return steps


def discover(config, identity):
    require(identity["bundle_id"] == NETWORK and identity["btc_network_id"] == "btc-mainnet", "UNSUPPORTED_NETWORK")
    mode = config["rpc"]["mode"]
    ix = config["rpc"].get("indexer_url")
    bh = config.get("bitcoin_addresses", {}).get("balance_history_url")
    btc = bitcoin_source(config)
    checks = {}
    btc_transport = Transport(mode)

    def check_core():
        return bitcoin(btc_transport.bitcoin(btc), browse=config.get("bitcoin", {}).get("enabled", False))

    with ThreadPoolExecutor(max_workers=4) as pool:
        core = pool.submit(chain, config, identity, Transport(mode, budget=45).usdb)
        extra = {}
        if ix:
            extra["indexer"] = pool.submit(indexer, ix, identity, Transport(mode).auxiliary)
        if bh:
            extra["bh"] = pool.submit(balance_history, bh, Transport(mode).auxiliary)
        if btc:
            extra["bitcoin"] = pool.submit(check_core)
        checks.update(core.result())
        for key in ("indexer", "bh", "bitcoin"):
            try:
                checks[key] = extra[key].result() if key in extra else {"status": "disabled"}
            except ERRORS as error:
                checks[key] = {"status": "failed", "code": reason(error)}
    # Compare the same BTC height. Never compare the two providers' moving heads.
    stable_hash = checks["bh"].pop("_stable_hash", None)
    if bh and btc:
        cross = {"status": "not_run"}
        if stable_hash and checks["bitcoin"]["status"] in ("passed", "limited"):
            height = checks["bh"]["height"]
            try:
                require(height <= checks["bitcoin"]["height"], "BTC_BEHIND_BH")
                observed = btc_transport.bitcoin(btc)("getblockhash", height)
                require(digest(observed) and observed == stable_hash, "BTC_BH_MISMATCH")
                cross = {"status": "passed", "height": height}
            except ERRORS as error:
                cross = {"status": "failed", "code": reason(error)}
        checks["bitcoin_bh"] = cross
    # An unavailable optional source can recover. A source on a different network must be corrected or removed.
    forbidden = {"PRIVATE_ONLY", "LOCAL_ONLY", "TLS_REQUIRED", "INVALID_ENDPOINT", "INDEXER_NETWORK",
                 "BH_NETWORK", "BTC_NETWORK", "BTC_BH_MISMATCH"}
    blocked = (any(checks[key]["status"] == "failed" for key in STAGES)
               or any(row.get("code") in forbidden for row in checks.values()))
    warnings = any(row["status"] not in ("passed", "disabled") for row in checks.values())
    return {"schema_version": SCHEMA, "network": NETWORK, "chain_id": identity["chain_id"],
            "status": "blocked" if blocked else "limited" if warnings else "ready",
            "checked_at": int(time.time()), "checks": checks}
