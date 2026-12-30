"""Read-only projection of one release-pinned public Explorer origin."""

import datetime
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

HASH = re.compile(r"0x[0-9a-f]{64}")
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
HEIGHT = re.compile(r"0|[1-9][0-9]{0,19}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
MAX_BYTES = 8 << 20
SCHEMA = "usdb-explorer-public:v1"
PREFIX = "/client/v1/usdb-testnet-v1/"


class Fault(Exception):
    """A controlled code and HTTP status safe to expose to the client."""

    def __init__(self, code="INVALID_RESPONSE", status=502):
        super().__init__(code)
        self.code = code
        self.status = status


def require(condition, code="INVALID_RESPONSE", status=502):
    if not condition:
        raise Fault(code, status)


def parse(data):
    """Reject duplicate fields before inspecting an identity or a response."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate field")
        return result

    def invalid(_):
        raise ValueError("Invalid number")

    result = json.loads(data, object_pairs_hook=unique, parse_constant=invalid)
    if type(result) is not dict:
        raise ValueError("Object required")
    return result


def hostname(value):
    return (isinstance(value, str) and 1 < len(value) <= 253 and "." in value
            and all(LABEL.fullmatch(part) for part in value.split("."))
            and not value.split(".")[-1].isdigit())


def origin(value):
    """Accept a canonical HTTPS origin only at package assembly and startup."""
    url = urlsplit(value)
    require(hostname(url.hostname) and url.scheme == "https" and url.port != 0
            and value == "https://" + url.hostname + (f":{url.port}" if url.port else ""),
            "INVALID_ORIGIN", 400)
    return url.hostname, url.port or 443


DIGEST = re.compile(r"[0-9a-f]{64}")
PASS = re.compile(r"[0-9a-f]{64}i(0|[1-9][0-9]{0,9})")
LISTS = {"blocks", "transactions", "block-transactions", "address-transactions"}
CURSOR_KEYS = {
    "blocks": ("block_number", "items_count"),
    "transactions": ("block_number", "index", "items_count"),
    "block-transactions": ("block_number", "index", "items_count"),
    "address-transactions": ("block_number", "index", "items_count", "hash", "inserted_at", "value", "fee"),
}


def valid_pass(value):
    return isinstance(value, str) and PASS.fullmatch(value) and int(value[65:]) < 2**32


def cursor(operation, params):
    """Only rebuild known Blockscout v9 pagination keys. Never replay URLs or filters."""
    keys = CURSOR_KEYS[operation]
    require(type(params) is dict and set(params) == set(keys))
    result = {}
    for key in keys:
        value = params[key]
        if key == "hash":
            result[key] = identifier(value)
        elif key == "inserted_at":
            require(isinstance(value, str) and re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value))
            result[key] = timestamp(value)
        elif key in ("block_number", "index") and operation == "address-transactions" and value in (None, ""):
            result[key] = ""
        else:
            result[key] = decimal(value, 256 if key in ("value", "fee") else 64)
    require(int(result["items_count"]) > 0)
    return result


def request_path(target):
    """Map a validated operation to an upstream path with a fixed parameter set."""
    require(len(target) <= 768 and target.startswith(PREFIX), "NOT_FOUND", 404)
    operation, sep, query = target[len(PREFIX):].partition("?")
    if operation == "overview" and not sep:
        return operation, "", "/api/usdb/v1/overview"
    require(not sep or query, "INVALID_QUERY", 400)
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
        params = dict(pairs)
        require(len(params) == len(pairs) and urlencode(pairs) == query)
        if operation == "pass":
            value = params.pop("id", "")
            require(valid_pass(value))
            if params:
                require(set(params) == {"height", "state"} and DIGEST.fullmatch(params["state"]))
                decimal(params["height"], 32)
            return operation, value, "/api/usdb/v1/passes/" + value + ("?" + urlencode(params) if params else "")
        if operation == "economics":
            value = params.pop("ref", "")
            require(HASH.fullmatch(value) and not params)
            return operation, value, f"/api/usdb/v1/blocks/{value}/economics"
        value = ""
        fixed = {}
        if operation == "blocks":
            path, fixed = "blocks", {"type": "block"}
        elif operation == "transactions":
            path, fixed = "transactions", {"filter": "validated"}
        elif operation in ("block", "block-transactions"):
            value = params.pop("ref", "")
            require(HASH.fullmatch(value) or
                    (operation == "block" and HEIGHT.fullmatch(value) and int(value) < 2**64))
            path = "blocks/" + value
        elif operation in ("address", "address-transactions"):
            value = params.pop("address", "")
            require(ADDRESS.fullmatch(value))
            path = "addresses/" + value
        elif operation == "transaction":
            value = identifier(params.pop("hash", ""))
            path = "transactions/" + value
        else:
            raise Fault()
        if operation.endswith("-transactions"):
            path += "/transactions"
        if params:
            require(operation in LISTS)
            fixed.update(cursor(operation, params))
        return operation, value, "/api/v2/" + path + ("?" + urlencode(fixed) if fixed else "")
    except (Fault, ValueError):
        raise Fault("INVALID_QUERY", 400) from None


def public_ips(host, port):
    # Inspect the complete answer, then connect to a validated numeric address.
    results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    require(results, "SOURCE_UNAVAILABLE", 503)
    ips = []
    for _, _, _, _, sockaddr in results:
        ip = ipaddress.ip_address(sockaddr[0])
        require(ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_link_local
                and (ip.version == 4 or not (ip.ipv4_mapped or ip.sixtofour or ip.teredo)),
                "SOURCE_DENIED", 503)
        ips.append(ip)
    return ips


class PublicConnection(http.client.HTTPSConnection):
    """Pin the socket to an approved IP and verify TLS against the original DNS name."""

    def connect(self):
        addresses = public_ips(self.host, self.port)
        deadline = time.monotonic() + self.timeout
        for ip in addresses[:4]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            raw = socket.socket(socket.AF_INET if ip.version == 4 else socket.AF_INET6)
            try:
                raw.settimeout(min(remaining, 3))
                raw.connect((str(ip), self.port))
            except OSError:
                raw.close()
                continue
            with raw:
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                self.sock.settimeout(max(0.1, deadline - time.monotonic()))
            return
        raise Fault("SOURCE_UNAVAILABLE", 503)


def fetch(host, port, path):
    """Build a new GET with no session information, redirects or environment proxy."""
    conn = PublicConnection(host, port, timeout=13, context=ssl.create_default_context())
    try:
        conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
        with conn.getresponse() as response:
            if response.status == 429:
                raise Fault("RATE_LIMITED", 429)
            if response.status in (404, 409, 503, 504) and path.startswith("/api/usdb/v1/"):
                try:
                    error = parse(response.read(4097)).get("error")
                except (ValueError, RecursionError):
                    error = None
                code = error.get("code") if type(error) is dict else None
                if code in ("BLOCK_NOT_CANONICAL", "STATE_CHANGED", "HISTORY_UNAVAILABLE",
                            "ECONOMICS_HISTORY_UNAVAILABLE", "ECONOMICS_NODE_UPGRADE_REQUIRED",
                            "ECONOMICS_VERIFICATION_FAILED", "ECONOMICS_TIMEOUT", "INDEXER_NOT_READY",
                            "ECONOMICS_POLICY_UNSUPPORTED", "ECONOMICS_REPLAY_LIMIT",
                            "INDEXER_NETWORK_MISMATCH", "CHAIN_IDENTITY_UNAVAILABLE", "BUSY"):
                    raise Fault(code, response.status)
            if response.status == 404:
                raise Fault("NOT_FOUND", 404)
            require(response.status == 200, "SOURCE_UNAVAILABLE", 503)
            require(response.headers.get_content_type() == "application/json")
            require(response.getheader("Content-Encoding", "identity") == "identity")
            body = response.read(MAX_BYTES + 1)
            require(len(body) <= MAX_BYTES)
            return parse(body)
    except (OSError, http.client.HTTPException):
        raise Fault("SOURCE_UNAVAILABLE", 503) from None
    except (ValueError, RecursionError):
        raise Fault() from None
    finally:
        conn.close()


def decimal(value, bits=64):
    require(type(value) in (str, int) and re.fullmatch(r"0|[1-9][0-9]{0,77}", str(value))
            and int(value) < (1 << bits))
    return str(value)


def identifier(value, pattern=HASH):
    require(isinstance(value, str) and pattern.fullmatch(value))
    return value


def timestamp(value):
    require(type(value) is str and len(value) <= 40 and value.endswith("Z"))
    try:
        datetime.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Fault() from None
    return value


def overview(payload, network):
    require(payload.get("schema_version") == SCHEMA, "UNSUPPORTED_VERSION")
    received = payload.get("network")
    require(type(received) is dict and all(type(received.get(k)) is type(v) and received[k] == v
                                          for k, v in network.items()), "NETWORK_MISMATCH", 409)
    chain, explorer, indexer = (payload.get(k) for k in ("chain", "explorer", "indexer"))
    require(all(type(section) is dict for section in (chain, explorer, indexer)))
    require(type(chain.get("height")) is str and type(chain.get("timestamp")) is str)
    head = dict(height=decimal(chain["height"]), hash=identifier(chain.get("hash")),
                timestamp=decimal(chain["timestamp"]))
    indexed = dict(status=explorer.get("status"))
    require(indexed["status"] in ("ready", "empty", "unavailable"))
    if indexed["status"] == "ready":
        require(type(explorer.get("height")) is str)
        indexed.update(height=decimal(explorer["height"]), hash=identifier(explorer.get("hash")))
        require(indexed["height"] != head["height"] or indexed["hash"] == head["hash"],
                "CHAIN_CONFLICT", 409)
    btc = dict(status=indexer.get("status"))
    require(btc["status"] in ("ready", "syncing", "unavailable"))
    if btc["status"] != "unavailable":
        for key in ("query_ready", "consensus_ready"):
            require(type(indexer.get(key)) is bool)
            btc[key] = indexer[key]
        for key in ("btc_height", "btc_stable_height"):
            require(key in indexer and (indexer[key] is None or
                    (type(indexer[key]) is int and 0 <= indexer[key] < 2**32)))
            btc[key] = indexer[key]
        if btc["status"] == "ready":
            require(btc["query_ready"] and btc["consensus_ready"] and btc["btc_height"] is not None)
    return dict(schema_version=SCHEMA, network=network, chain=head, explorer=indexed,
                indexer=btc, updated_at=timestamp(payload.get("updated_at")))


def party(value):
    if value is None:
        return None
    require(type(value) is dict)
    return {"hash": identifier(value.get("hash"), ADDRESS)}


def record(kind, row):
    """Project fields needed for read-only pages, dropping metadata and arbitrary nested data."""
    require(type(row) is dict)
    if kind == "address":
        balance = row.get("coin_balance")
        return dict(hash=identifier(row.get("hash"), ADDRESS),
                    coin_balance=None if balance is None else decimal(balance, 256))
    result = dict(hash=identifier(row.get("hash")))
    for key in ("gas_used", "gas_limit"):
        if row.get(key) is not None:
            result[key] = decimal(row[key])
    if kind == "block":
        if row.get("parent_hash") is not None:
            result["parent_hash"] = identifier(row["parent_hash"])
        return dict(result, height=decimal(row.get("height")), miner=party(row.get("miner")),
                    transactions_count=decimal(row.get("transactions_count")), timestamp=timestamp(row.get("timestamp")))
    status = row.get("status")
    require(status in ("ok", "error", None))
    fee = row.get("fee")
    require(fee is None or type(fee) is dict)
    if fee is not None:
        fee = {"value": decimal(fee.get("value"), 256), "type": "actual"} if fee.get("type") == "actual" else None
    for key in ("nonce", "position", "gas_price"):
        if row.get(key) is not None:
            result[key] = decimal(row[key], 256 if key == "gas_price" else 64)
    if row.get("block_hash") is not None:
        result["block_hash"] = identifier(row["block_hash"])
    if row.get("raw_input") is not None:
        raw = row["raw_input"]
        require(isinstance(raw, str) and re.fullmatch(r"0x(?:[a-fA-F0-9]{2})*", raw))
        result["raw_input"] = raw
    n = row.get("block_number", row.get("block"))
    require(n is not None or "block_number" in row and status is None and row.get("timestamp") is None)
    return {**result, "from": party(row.get("from")), "to": party(row.get("to")),
            "created_contract": party(row.get("created_contract")),
            "block_number": decimal(n) if n is not None else None,
            "timestamp": timestamp(row.get("timestamp")) if n is not None else None,
            "status": status, "value": decimal(row.get("value"), 256), "fee": fee}


def uint32(value):
    require(type(value) is int and 0 <= value < 2**32)
    return value


def historical_state(value, policy):
    require(type(value) is dict)
    require(value.get("activation_registry_id") == policy["registry"], "NETWORK_MISMATCH", 409)
    require(uint32(value.get("btc_height")) >= policy["network"]["btc_index_origin_height"])
    return dict(btc_height=value["btc_height"], snapshot_id=identifier(value.get("snapshot_id"), DIGEST),
                system_state_id=identifier(value.get("system_state_id"), DIGEST),
                activation_registry_id=policy["registry"])


def economics(data, block_hash, policy):
    """Only expose the selected historical state and gateway-verified block totals."""
    report = data.get("economics")
    require(data.get("schema_version") == SCHEMA and type(report) is dict
            and report.get("schema_version") == "usdb-block-economics:v1")
    require(report.get("block_hash") == block_hash, "BLOCK_NOT_CANONICAL", 409)
    number = decimal(report.get("block_number"))
    result = dict(schema_version=report["schema_version"], block_number=number,
                  block_hash=block_hash, parent_hash=identifier(report.get("parent_hash")),
                  status=report.get("status"))
    if number == "0":
        require(result["status"] == "genesis_not_applicable" and
                report.get("selector") is None and report.get("amounts") is None)
    else:
        require(result["status"] == "verified")
        selected = report.get("selector")
        state = historical_state(selected, policy)
        require(valid_pass(selected.get("pass_id")))
        result["selector"] = dict(state, pass_id=selected["pass_id"],
                                  btc_anchor_age_blocks=uint32(selected.get("btc_anchor_age_blocks")))
        amounts, versions = report.get("amounts"), report.get("versions")
        require(type(amounts) is dict and type(versions) is dict and uint32(versions.get("btcAnchorPolicyVersion")) == 1)
        result["versions"] = {"btcAnchorPolicyVersion": 1}
        result["amounts"] = {k: decimal(amounts.get(k), 256) for k in (
            "emission_atoms", "miner_emission_atoms", "fees_atoms", "miner_fees_atoms", "dao_fees_atoms")}
        a = result["amounts"]
        require(a["emission_atoms"] == a["miner_emission_atoms"] and
                int(a["miner_fees_atoms"]) + int(a["dao_fees_atoms"]) == int(a["fees_atoms"]))
    return {"schema_version": SCHEMA, "economics": result}


def pass_detail(data, pass_id, path, policy):
    external = data.get("external_state")
    state = historical_state(external, policy)
    state["stable_block_hash"] = identifier(external.get("stable_block_hash"), DIGEST)
    expected = dict(parse_qsl(urlsplit(path).query))
    if expected:
        require(expected["height"] == str(state["btc_height"]) and expected["state"] == state["system_state_id"],
                "STATE_CHANGED", 409)
    profile, inscription = data.get("pass"), data.get("inscription")
    require(data.get("schema_version") == SCHEMA and type(profile) is dict and type(inscription) is dict)
    require(profile.get("pass_id") == inscription.get("inscription_id") == pass_id and
            inscription.get("state") == profile.get("state") and
            inscription.get("pass_kind") == profile.get("pass_kind") and
            uint32(inscription.get("resolved_height")) == state["btc_height"] and
            uint32(inscription.get("mint_block_height")) <= state["btc_height"])
    owner, reward = profile.get("owner_btc_addr"), profile.get("usdb_main")
    require(owner is None or isinstance(owner, str) and len(owner) <= 128)
    require(reward is None or isinstance(reward, str) and ADDRESS.fullmatch(reward))
    require(profile.get("pass_kind") in ("standard", "collab") and
            profile.get("state") in ("active", "dormant", "consumed", "burned", "invalid"))
    return {"schema_version": SCHEMA, "external_state": state,
            "pass": dict(pass_id=pass_id, state=profile["state"], pass_kind=profile["pass_kind"],
                         owner_btc_addr=owner, usdb_main=reward, effective_energy=decimal(profile.get("effective_energy"), 128)),
            "inscription": dict(inscription_id=pass_id, resolved_height=state["btc_height"],
                                state=profile["state"], pass_kind=profile["pass_kind"],
                                mint_block_height=inscription["mint_block_height"])}


class Source:
    """Keep only a short-lived identity check. Never cache user queries or balances."""

    def __init__(self, policy):
        self.host, self.port = origin(policy["origin"])
        self.policy = policy
        self.network = policy["network"]
        self.lock = threading.Lock()
        self.expiry = 0
        self.index = None
        self.generation = 0

    def read(self, target):
        operation, value, path = request_path(target)
        # Limit lock waits so an unreachable source cannot queue serialized
        # overview requests indefinitely behind the first slow request.
        require(self.lock.acquire(timeout=1), "BUSY", 503)
        try:
            if operation == "overview" or time.monotonic() >= self.expiry:
                self.expiry = 0
                self.generation += 1
                data = overview(fetch(self.host, self.port, "/api/usdb/v1/overview"), self.network)
                if data["explorer"]["status"] == "ready":
                    require(int(data["explorer"]["height"]) <= int(data["chain"]["height"]),
                            "RECHECK_HEAD", 503)
                self.index = data["explorer"]
                self.expiry = time.monotonic() + 5
                if operation == "overview":
                    return data
            index = self.index
            generation = self.generation
            if operation not in ("economics", "pass"):
                require(index["status"] == "ready", "INDEX_UNAVAILABLE", 503)
        finally:
            self.lock.release()
        data = fetch(self.host, self.port, path)
        if operation == "economics":
            result = economics(data, value, self.policy)
        elif operation == "pass":
            result = pass_detail(data, value, path, self.policy)
        elif operation in LISTS:
            items = data.get("items")
            require(type(items) is list and len(items) <= 100)
            rows = [record("block" if operation == "blocks" else "transaction", item) for item in items]
            if operation == "block-transactions":
                require(all(row["block_number"] is not None and row.get("block_hash", value) == value
                            for row in rows), "CHAIN_CONFLICT", 409)
            if operation == "address-transactions":
                require(all(any(row[k] and row[k]["hash"].lower() == value.lower()
                                for k in ("from", "to", "created_contract")) for row in rows))
            following = data.get("next_page_params")
            result = {"items": rows, "next_page_params": cursor(operation, following) if following is not None else None}
        else:
            result = record(operation, data)
            require(result["hash"].lower() == value.lower() or
                    (operation == "block" and result["height"] == value))
            rows = [result]
        if operation in ("block", "blocks"):
            for row in rows:
                require(row["height"] != "0" or row["hash"] == self.network["genesis_hash"],
                        "NETWORK_MISMATCH", 409)
                require(row["height"] != index["height"] or row["hash"] == index["hash"],
                        "CHAIN_CONFLICT", 409)
        # A newer identity failure or fork must invalidate concurrent reads.
        require(self.generation == generation or (self.expiry > time.monotonic() and self.index == index),
                "RECHECK_HEAD", 503)
        return result
