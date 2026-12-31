"""Read-only projections of built-in and owner-registered Explorer origins."""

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


def directory(policy):
    """Validate the whole release directory, including the optional public UI mount."""
    mirrors = policy.get("mirrors", {})
    require(type(mirrors) is dict and len(mirrors) <= 3 and "default" not in mirrors,
            "INVALID_DIRECTORY", 400)
    sources = {"default": policy["origin"], **mirrors}
    targets = set()
    for name, value in sources.items():
        require(re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name) and isinstance(value, str),
                "INVALID_DIRECTORY", 400)
        target = origin(value)
        require(target not in targets, "INVALID_DIRECTORY", 400)
        targets.add(target)
    base = policy.get("public_base")
    classic, faucet = policy.get("classic", False), policy.get("faucet", False)
    require(type(classic) is bool and type(faucet) is bool and (not classic or base is not None)
            and (not faucet or (classic and policy.get("network", {}).get("bundle_id") == "usdb-testnet-v1")),
            "INVALID_DIRECTORY", 400)
    if base is not None:
        require(isinstance(base, str) and len(base) <= 512, "INVALID_PUBLIC_BASE", 400)
        url = urlsplit(base)
        site = "https://" + url.netloc
        host, _ = origin(site)
        require(hostname(host) and url.port != 443 and base == site + url.path and re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*", url.path)
                and host != policy["zone"] and not host.endswith("." + policy["zone"])
                and not host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa"))
                and host.split(".")[-1][0].isalpha(), "INVALID_PUBLIC_BASE", 400)
    return sources


# ipaddress.is_private also covers reserved and documentation addresses.
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                      "127.0.0.0/8", "fc00::/7", "::1/128")))


def local_ip(ip):
    return any(ip in network for network in LAN)


def public_ip(ip):
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_link_local
            and (ip.version == 4 or not (ip.ipv4_mapped or ip.sixtofour or ip.teredo)))


def origin(value):
    """Only explicit, canonical LAN or loopback literals may use cleartext."""
    require(isinstance(value, str) and len(value) <= 512 and "%" not in value, "INVALID_ORIGIN", 400)
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise Fault("INVALID_ORIGIN", 400) from None
    require(host and url.scheme in ("http", "https") and port != 0, "INVALID_ORIGIN", 400)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        require(url.scheme == "https" and hostname(host), "INVALID_ORIGIN", 400)
        authority = host
    else:
        require(local_ip(ip) or (url.scheme == "https" and public_ip(ip)), "INVALID_ORIGIN", 400)
        authority = str(ip) if ip.version == 4 else f"[{ip}]"
    require(value == f"{url.scheme}://{authority}" + (f":{port}" if port else ""), "INVALID_ORIGIN", 400)
    return host, port or (443 if url.scheme == "https" else 80)


DIGEST = re.compile(r"[0-9a-f]{64}")
PASS = re.compile(r"[0-9a-f]{64}i(0|[1-9][0-9]{0,9})")
BTC_CURSOR = re.compile(r"0x[0-9a-f]{64}\.[1-9][0-9]{0,18}")
INTERNAL_LISTS = ("internal-transactions", "address-internal-transactions", "transaction-internal-transactions")
CALL_TYPES = ("call", "callcode", "delegatecall", "staticcall", "create", "create2", "selfdestruct", "stop", "reward", "invalid")
CURSOR_KEYS = {
    **dict.fromkeys(INTERNAL_LISTS, ("block_number", "transaction_index", "index", "items_count")),
    "accounts": ("hash", "fetched_coin_balance", "transactions_count", "items_count"),
    "blocks": ("block_number", "items_count"),
    "transactions": ("block_number", "index", "items_count"),
    "block-transactions": ("block_number", "index", "items_count"),
    "address-transactions": ("block_number", "index", "items_count", "hash", "inserted_at", "value", "fee"),
}
LISTS = CURSOR_KEYS.keys()


def valid_pass(value):
    return isinstance(value, str) and PASS.fullmatch(value) and int(value[65:]) < 2**32


def cursor(operation, params):
    """Only rebuild known Blockscout v9 pagination keys. Never replay URLs or filters."""
    keys = CURSOR_KEYS[operation]
    require(type(params) is dict)
    if operation == "accounts" and "transactions_count" not in params:
        keys = ("hash", "fetched_coin_balance", "items_count")
    require(set(params) == set(keys))
    result = {}
    for key in keys:
        value = params[key]
        if key == "hash":
            result[key] = identifier(value, ADDRESS if operation == "accounts" else HASH)
        elif key == "transactions_count" and value in (None, ""):
            result[key] = ""
        elif key == "inserted_at":
            require(isinstance(value, str) and re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value))
            result[key] = timestamp(value)
        elif key in ("block_number", "index") and operation == "address-transactions" and value in (None, ""):
            result[key] = ""
        else:
            result[key] = decimal(value, 256 if key in ("value", "fee", "fetched_coin_balance") else 64)
    require(int(result["items_count"]) > 0)
    if operation in ("accounts", "address-internal-transactions"):
        require(int(result["items_count"]) <= 50)
    return result


def request_path(target):
    """Map a validated operation to an upstream path with a fixed parameter set."""
    require(len(target) <= (5100 if target.startswith(PREFIX + "passes?") else 768) and target.startswith(PREFIX), "NOT_FOUND", 404)
    operation, sep, query = target[len(PREFIX):].partition("?")
    if operation in ("overview", "trends") and not sep:
        return operation, "", "/api/usdb/v1/" + operation
    require(not sep or query, "INVALID_QUERY", 400)
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
        params = dict(pairs)
        require(len(params) == len(pairs) and urlencode(pairs) == query)
        if operation in ADDRESS_OPS:
            return address_path(operation, params)
        if operation in CORE_OPS:
            return core_path(operation, params)
        if operation == "bitcoin":
            value = params.pop("ref", "")
            if not DIGEST.fullmatch(value):
                decimal(value, 32)
            if params:
                require(DIGEST.fullmatch(value) and set(params) == {"cursor"} and BTC_CURSOR.fullmatch(params["cursor"]))
            return operation, value, "/api/usdb/v1/bitcoin/blocks/" + value + ("?" + urlencode(params) if params else "")
        if operation == "history":
            value = params.pop("id", "")
            require(valid_pass(value) and set(params) in ({"height", "state"}, {"height", "state", "cursor"}))
            decimal(params["height"], 32)
            require(DIGEST.fullmatch(params["state"]) and re.fullmatch(r"0|[1-9][0-9]{0,4}", params.get("cursor", "0")))
            return operation, value, "/api/usdb/v1/passes/" + value + "/history?" + urlencode(params)
        if operation == "passes":
            require(set(params) in (set(), {"height"}, {"height", "state"}, {"height", "state", "cursor"}))
            if "height" in params:
                decimal(params["height"], 32)
            if "state" in params:
                require(DIGEST.fullmatch(params["state"]))
            if "cursor" in params:
                require(valid_cursor(params["cursor"]) and len(query) <= 5000)
            return operation, "", "/api/usdb/v1/passes" + ("?" + urlencode(params) if params else "")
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
        if operation == "accounts":
            path = "addresses/"
        elif operation == "internal-transactions":
            path = "internal-transactions"
        elif operation == "blocks":
            path, fixed = "blocks", {"type": "block"}
        elif operation == "transactions":
            path, fixed = "transactions", {"filter": "validated"}
        elif operation in ("block", "block-transactions"):
            value = params.pop("ref", "")
            require(HASH.fullmatch(value) or
                    (operation == "block" and HEIGHT.fullmatch(value) and int(value) < 2**64))
            path = "blocks/" + value
        elif operation in ("address", "address-transactions", "address-internal-transactions"):
            value = params.pop("address", "")
            require(ADDRESS.fullmatch(value))
            path = "addresses/" + value
        elif operation in ("transaction", "transaction-internal-transactions"):
            value = identifier(params.pop("hash", ""))
            path = "transactions/" + value
        else:
            raise Fault()
        if operation in ("address-internal-transactions", "transaction-internal-transactions"):
            path += "/internal-transactions"
        elif operation in ("block-transactions", "address-transactions"):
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
        require(public_ip(ip), "SOURCE_DENIED", 503)
        ips.append(ip)
    return ips


class LocalConnection(http.client.HTTPConnection):
    """Never resolve a name, consult proxy settings or follow a redirect on the LAN."""

    def connect(self):
        try:
            ip = ipaddress.ip_address(self.host)
        except ValueError:
            raise Fault("SOURCE_DENIED", 503) from None
        require(local_ip(ip) and "%" not in self.host, "SOURCE_DENIED", 503)
        raw = socket.socket(socket.AF_INET if ip.version == 4 else socket.AF_INET6)
        try:
            raw.settimeout(self.timeout)
            raw.connect((str(ip), self.port))
        except OSError:
            raw.close()
            raise
        self.sock = raw


class PublicConnection(http.client.HTTPSConnection):
    """Pin the socket to an approved IP and verify TLS against the original DNS name."""

    def connect(self):
        try:
            ip = ipaddress.ip_address(self.host)
        except ValueError:
            addresses = public_ips(self.host, self.port)
        else:
            require((public_ip(ip) or local_ip(ip)) and "%" not in self.host, "SOURCE_DENIED", 503)
            addresses = [ip]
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


def fetch(host, port, path, scheme="https", timeout=13):
    """Build a new GET with no session information, redirects or environment proxy."""
    require(scheme in ("https", "http"), "SOURCE_DENIED", 503)
    conn = (LocalConnection(host, port, timeout=timeout) if scheme == "http" else
            PublicConnection(host, port, timeout=timeout, context=ssl.create_default_context()))
    try:
        conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
        with conn.getresponse() as response:
            if response.status == 429:
                raise Fault("RATE_LIMITED", 429)
            if response.status in (400, 404, 409, 502, 503, 504) and path.startswith("/api/usdb/v1/"):
                try:
                    error = parse(response.read(4097)).get("error")
                except (ValueError, RecursionError):
                    error = None
                code = error.get("code") if type(error) is dict else None
                if code in ("BLOCK_NOT_CANONICAL", "STATE_CHANGED", "HISTORY_UNAVAILABLE",
                            "ECONOMICS_HISTORY_UNAVAILABLE", "ECONOMICS_NODE_UPGRADE_REQUIRED",
                            "ECONOMICS_VERIFICATION_FAILED", "ECONOMICS_TIMEOUT", "INDEXER_NOT_READY",
                            "ECONOMICS_POLICY_UNSUPPORTED", "ECONOMICS_REPLAY_LIMIT",
                            "INDEXER_NETWORK_MISMATCH", "CHAIN_IDENTITY_UNAVAILABLE", "BUSY",
                            "ANCHOR_INDEX_DISABLED", "ANCHOR_INDEX_NOT_READY", "ANCHOR_NOT_FOUND",
                            "TRENDS_DISABLED", "TRENDS_UNAVAILABLE", "TRENDS_EMPTY",
                            "BITCOIN_UNAVAILABLE", "BITCOIN_NOT_READY", "BITCOIN_NETWORK_MISMATCH",
                            "BITCOIN_DISABLED", "BITCOIN_TXINDEX_REQUIRED", "BITCOIN_TX_NOT_FOUND",
                            "INDEXER_INCOMPATIBLE", "BALANCE_UNSUPPORTED", "ADDRESS_DISABLED", "BALANCE_NOT_READY", "BALANCE_PRUNED",
                            "ADDRESS_INDEX_UNAVAILABLE", "ADDRESS_INDEX_UNSUPPORTED", "ADDRESS_INDEX_LIMIT",
                            "ADDRESS_SPEND_CONFLICT",
                            "BITCOIN_PRUNED", "BITCOIN_UNCONFIRMED", "BLOCK_NOT_FOUND",
                            "INVALID_QUERY", "INVALID_UPSTREAM_RESPONSE"):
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
    result = dict(schema_version=SCHEMA, network=network, chain=head, explorer=indexed,
                  indexer=btc, updated_at=timestamp(payload.get("updated_at")))
    capabilities = payload.get("bitcoin_address_capabilities")
    if type(capabilities) is dict and type(capabilities.get("version")) is int and capabilities["version"] == 1:
        result["bitcoin_address_capabilities"] = dict(version=1, **{
            name: capabilities.get(name) is True for name in
            ("miner_passes", "balance", "balance_history", "transactions", "utxos", "mempool")})
    if type(payload.get("bitcoin_version")) is int and payload["bitcoin_version"] == 1:
        result["bitcoin_version"] = 1
        if type(payload.get("bitcoin_stats_version")) is int and payload["bitcoin_stats_version"] == 1:
            result["bitcoin_stats_version"] = 1
    if "anchors" in payload:
        try:
            result["anchors"] = anchor_summary(payload["anchors"], network, head)
        except Fault:
            result["anchors"] = {"status": "unavailable", "updated_at": result["updated_at"]}
    return result


def party(value):
    if value is None:
        return None
    require(type(value) is dict)
    return {"hash": identifier(value.get("hash"), ADDRESS)}


def account(row):
    require(type(row) is dict)
    contract = row.get("is_contract")
    require(contract is None or type(contract) is bool)
    count = row.get("transactions_count")
    return dict(hash=identifier(row.get("hash"), ADDRESS), coin_balance=decimal(row.get("coin_balance"), 256),
                transactions_count=None if count in (None, "") else decimal(count), is_contract=contract)


def internal_call(row):
    require(type(row) is dict and row.get("type") in CALL_TYPES)
    success = row.get("success")
    require(success is None or type(success) is bool)
    if row.get("error") is not None:
        require(isinstance(row["error"], str) and success is not True)
        success = False
    result = {key: party(row.get(key)) for key in ("from", "to", "created_contract")}
    for key in ("transaction_index", "block_index", "gas_limit"):
        if row.get(key) is not None:
            result[key] = decimal(row[key])
    return dict(result, transaction_hash=identifier(row.get("transaction_hash")), type=row["type"], success=success,
                timestamp=timestamp(row.get("timestamp")), block_number=decimal(row.get("block_number")),
                index=decimal(row.get("index")), value=decimal(row.get("value"), 256))


def blockchain_list(operation, value, path, data):
    """Validate page order, subject binding and continuation before exposing any rows."""
    items = data.get("items")
    require(type(items) is list and len(items) <= 100)
    params = dict(parse_qsl(urlsplit(path).query, keep_blank_values=True))
    raw = data.get("next_page_params")
    following = None if raw is None else cursor(operation, raw)
    offset = int(params.get("items_count", 0))
    if following is not None:
        # The address controller casts items_count and may reset it to the current page size.
        counts = {offset + len(items)}
        if operation in ("accounts", "address-internal-transactions"):
            counts.add(len(items))
        require(items and int(following["items_count"]) in counts)
    if operation == "accounts":
        rows = [account(item) for item in items]
        previous = (-int(params["fetched_coin_balance"]), params["hash"].lower()) if params else None
        seen = {previous[1]} if previous else set()
        for row in rows:
            key = (-int(row["coin_balance"]), row["hash"].lower())
            require(key[1] not in seen and (previous is None or key > previous))
            seen.add(key[1])
            previous = key
        if following:
            last = rows[-1]
            require(following["hash"].lower() == last["hash"].lower() and
                    following["fetched_coin_balance"] == last["coin_balance"] and
                    ("transactions_count" not in following or
                     following["transactions_count"] == (last["transactions_count"] or "")))
    else:
        rows = [internal_call(item) for item in items]
        ascending = operation == "transaction-internal-transactions"
        def position(fields):
            return tuple(int(fields[key]) for key in ("block_number", "transaction_index", "index"))

        def progresses(left, right):
            return (left[:2] == right[:2] and left[2] < right[2]) if ascending else left > right

        previous = position(params) if params else None
        if following and previous:
            require(progresses(previous, position(following)))
        block = previous[0] if previous else None
        indices = {}
        seen = set()
        parents = {}
        locations = {}
        for row in rows:
            tx = row["transaction_hash"]
            if ascending:
                require(tx == value)
            elif operation == "address-internal-transactions":
                require(any(row[k] and row[k]["hash"].lower() == value.lower() for k in ("from", "to", "created_contract")))
            identity = (tx, row["index"])
            require(identity not in seen)
            seen.add(identity)
            pos = (row["block_number"], row.get("transaction_index"))
            require(parents.setdefault(tx, pos) == pos)
            if not ascending:
                require((block is None or int(pos[0]) <= block) and (tx not in indices or int(row["index"]) < indices[tx]))
                indices[tx] = int(row["index"])
                block = int(pos[0])
            if pos[1] is not None:
                require(locations.setdefault(pos, tx) == tx)
                key = position(row)
                if previous is not None:
                    require(progresses(previous, key))
                previous = key
            elif previous is not None:
                require(not ascending or (int(pos[0]) == previous[0] and int(row["index"]) > previous[2]))
            if ascending and pos[1] is None:
                previous = (int(pos[0]), None, int(row["index"]))
        if following:
            last = rows[-1]
            require(following["block_number"] == last["block_number"] and following["index"] == last["index"] and
                    ("transaction_index" not in last or following["transaction_index"] == last["transaction_index"]))
    return {"items": rows, "next_page_params": following}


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
    """Preserve the old totals projection when no transaction report is available."""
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
        if ("transactions" in report or "issued_before_atoms" in amounts or "issued_after_atoms" in amounts
                or "miner" in report or "dividend" in report or "feeSplitPolicyVersion" in versions):
            project_fees(report, result)
    return {"schema_version": SCHEMA, "economics": result}


def project_fees(report, result):
    amounts = result["amounts"]
    for key in ("issued_before_atoms", "issued_after_atoms"):
        amounts[key] = decimal(report["amounts"].get(key), 256)
    require(int(amounts["issued_before_atoms"]) + int(amounts["emission_atoms"]) == int(amounts["issued_after_atoms"]))
    for key in ("miner", "dividend"):
        result[key] = identifier(report.get(key), ADDRESS)
    version = uint32(report["versions"].get("feeSplitPolicyVersion"))
    require(version <= 1, "UNSUPPORTED_VERSION")
    result["versions"]["feeSplitPolicyVersion"] = version
    rows = report.get("transactions")
    require(type(rows) is list and len(rows) <= 2000)
    result["transactions"] = []
    seen = set()
    for row in rows:
        require(type(row) is dict)
        tx = dict(hash=identifier(row.get("hash")), status=uint32(row.get("status")), fee_route=row.get("fee_route"))
        require(tx["hash"] not in seen and tx["status"] <= 1)
        seen.add(tx["hash"])
        for key in ("gas_used", "effective_gas_price_atoms", "fee_atoms", "miner_fee_atoms", "dao_fee_atoms"):
            tx[key] = decimal(row.get(key), 256)
        require(int(tx["gas_used"]) * int(tx["effective_gas_price_atoms"]) == int(tx["fee_atoms"]) ==
                int(tx["miner_fee_atoms"]) + int(tx["dao_fee_atoms"]))
        require((tx["fee_route"] == "miner_only" and tx["dao_fee_atoms"] == "0") or
                (tx["fee_route"] == "miner_and_dividend" and version == 1 and int(result["dividend"], 16) != 0))
        result["transactions"].append(tx)
    for prefix in ("", "miner_", "dao_"):
        require(sum(int(row[prefix + "fee_atoms"]) for row in result["transactions"]) ==
                int(amounts[prefix + "fees_atoms"]))


def pass_state(data, path, policy):
    require(data.get("schema_version") == SCHEMA)
    external = data.get("external_state")
    state = historical_state(external, policy)
    state["stable_block_hash"] = identifier(external.get("stable_block_hash"), DIGEST)
    expected = dict(parse_qsl(urlsplit(path).query))
    if "height" in expected:
        require(expected["height"] == str(state["btc_height"]), "STATE_CHANGED", 409)
    if "state" in expected:
        require(expected["state"] == state["system_state_id"], "STATE_CHANGED", 409)
    return state


def btc_address(value):
    require(value is None or isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9]{1,128}", value))
    return value


def pass_profile(profile, candidate=False):
    require(type(profile) is dict and valid_pass(profile.get("pass_id")))
    kind, status = profile.get("pass_kind"), profile.get("state")
    require(kind in ("standard", "collab") and status in ("active", "dormant", "consumed", "burned", "invalid"))
    require(not candidate or (kind == "standard" and status == "active"))
    reward = profile.get("usdb_main")
    result = dict(pass_id=profile["pass_id"], pass_kind=kind, state=status,
                  owner_btc_addr=btc_address(profile.get("owner_btc_addr")),
                  usdb_main=None if reward is None else identifier(reward, ADDRESS),
                  effective_energy=decimal(profile.get("effective_energy"), 128))
    if "owner_script_hash" in profile:
        result["owner_script_hash"] = identifier(profile["owner_script_hash"], DIGEST)
    if candidate or any(k in profile for k in ("raw_energy", "collab_contribution", "level",
                                                "difficulty_factor_bps", "collab_breakdown_count")):
        count = profile.get("collab_breakdown_count")
        require(type(count) is int and 0 <= count < 2**53)
        require(uint32(profile.get("level")) < 256 and uint32(profile.get("difficulty_factor_bps")) <= 10000)
        result.update(raw_energy=decimal(profile.get("raw_energy"), 128),
                      collab_contribution=decimal(profile.get("collab_contribution"), 128),
                      level=profile["level"], difficulty_factor_bps=profile["difficulty_factor_bps"],
                      collab_breakdown_count=count)
    return result


def valid_cursor(value):
    return isinstance(value, str) and 0 < len(value) <= 4096 and re.fullmatch(r"[!-~]+", value)


def candidate_page(data, path, policy):
    state = pass_state(data, path, policy)
    require(data.get("selection_rule") == "uip-0006:effective-energy-desc-pass-id-asc:v1", "UNSUPPORTED_VERSION")
    total, items = decimal(data.get("total")), data.get("items")
    require(type(items) is list and len(items) <= min(25, int(total)) and "next_cursor" in data)
    rows = [pass_profile(item, candidate=True) for item in items]
    require(len({r["pass_id"] for r in rows}) == len(rows))
    require(rows == sorted(rows, key=lambda r: (-int(r["effective_energy"]), r["pass_id"])))
    token = data["next_cursor"]
    params = dict(parse_qsl(urlsplit(path).query))
    if token is not None:
        require(rows and valid_cursor(token) and token != params.get("cursor") and len(rows) < int(total))
    elif "cursor" not in params:
        require(len(rows) == int(total))
    return dict(schema_version=SCHEMA, external_state=state, updated_at=timestamp(data.get("updated_at")),
                selection_rule=data["selection_rule"], total=total, items=rows, next_cursor=token)


def pass_detail(data, pass_id, path, policy):
    state = pass_state(data, path, policy)
    profile, inscription = data.get("pass"), data.get("inscription")
    require(data.get("schema_version") == SCHEMA and type(profile) is dict and type(inscription) is dict)
    require(profile.get("pass_id") == inscription.get("inscription_id") == pass_id and
            inscription.get("state") == profile.get("state") and
            inscription.get("pass_kind") == profile.get("pass_kind") and
            uint32(inscription.get("resolved_height")) == state["btc_height"] and
            uint32(inscription.get("mint_block_height")) <= state["btc_height"])
    previous = inscription.get("prev")
    leader = inscription.get("leader_pass_id")
    require(leader is None or valid_pass(leader))
    require(previous is None or (type(previous) is list and len(previous) <= 100 and all(map(valid_pass, previous))))
    return {"schema_version": SCHEMA, "external_state": state, "pass": pass_profile(profile),
            "inscription": dict(inscription_id=pass_id, resolved_height=state["btc_height"],
                                state=profile["state"], pass_kind=profile["pass_kind"],
                                leader_pass_id=leader, leader_btc_addr=btc_address(inscription.get("leader_btc_addr")),
                                prev=previous, mint_block_height=inscription["mint_block_height"])}


class Source:
    """Keep only a short-lived identity check. Never cache user queries or balances."""

    def __init__(self, policy, *, deadline=None):
        self.deadline = deadline
        self.host, self.port = origin(policy["origin"])
        self.scheme = urlsplit(policy["origin"]).scheme
        self.policy = policy
        self.network = policy["network"]
        self.lock = threading.Lock()
        self.expiry = 0
        self.index = None
        self.head = None
        self.generation = 0
        self.bitcoin = False
        self.bitcoin_stats = False
        self.addresses = {}

    def fetch(self, path):
        timeout = 13
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            require(remaining > 0, "SOURCE_UNAVAILABLE", 503)
            # Leave room for an optional capability to fail without losing the basic result.
            timeout = min(remaining, 2 if path in ("/api/usdb/v1/trends", "/api/usdb/v1/bitcoin/status") else 8)
        return fetch(self.host, self.port, path, self.scheme, timeout)

    def read(self, target):
        operation, value, path = request_path(target)
        # Limit lock waits so an unreachable source cannot queue serialized
        # overview requests indefinitely behind the first slow request.
        require(self.lock.acquire(timeout=1), "BUSY", 503)
        try:
            if operation == "overview" or time.monotonic() >= self.expiry:
                self.expiry = 0
                self.generation += 1
                data = overview(self.fetch("/api/usdb/v1/overview"), self.network)
                if data["explorer"]["status"] == "ready":
                    require(int(data["explorer"]["height"]) <= int(data["chain"]["height"]),
                            "RECHECK_HEAD", 503)
                self.bitcoin = data.get("bitcoin_version") == 1
                self.addresses = data.get("bitcoin_address_capabilities", {})
                self.bitcoin_stats = data.get("bitcoin_stats_version") == 1
                self.index = data["explorer"]
                self.head = data["chain"]
                self.expiry = time.monotonic() + 5
                if operation == "overview":
                    return data
            index, head = self.index, self.head
            generation = self.generation
            if operation in ADDRESS_OPS:
                require(self.addresses.get(ADDRESS_OPS[operation][1]), "ADDRESS_DISABLED", 503)
            elif operation in CORE_OPS:
                require(self.bitcoin, "BITCOIN_DISABLED", 503)
                if operation == "btc-stats":
                    require(self.bitcoin_stats, "BITCOIN_STATS_DISABLED", 503)
            elif operation not in ("economics", "pass", "passes", "history", "bitcoin", "trends"):
                require(index["status"] == "ready", "INDEX_UNAVAILABLE", 503)
        finally:
            self.lock.release()
        data = self.fetch(path)
        if operation in ADDRESS_OPS:
            result = address_page(operation, value, path, data, self.network)
        elif operation in CORE_OPS:
            result = core_page(operation, value, path, data, self.network)
        elif operation == "trends":
            result = trend_page(data, head, index, self.network)
        elif operation == "bitcoin":
            result = bitcoin_page(data, value, path, self.network)
        elif operation == "history":
            result = event_page(data, value, path, self.network)
        elif operation == "economics":
            result = economics(data, value, self.policy)
        elif operation == "passes":
            result = candidate_page(data, path, self.policy)
        elif operation == "pass":
            result = pass_detail(data, value, path, self.policy)
        elif operation == "accounts" or operation in INTERNAL_LISTS:
            result = blockchain_list(operation, value, path, data)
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
        require(self.generation == generation or (self.expiry > time.monotonic() and self.index == index
                                                  and (operation != "trends" or self.head == head)
                                                  and (operation not in ADDRESS_OPS or self.addresses.get(ADDRESS_OPS[operation][1]))
                                                  and (operation not in CORE_OPS or self.bitcoin)
                                                  and (operation != "btc-stats" or self.bitcoin_stats)),
                "RECHECK_HEAD", 503)
        return result


TREND_ISSUES = ("ECONOMICS_HISTORY_UNAVAILABLE", "ECONOMICS_NODE_UPGRADE_REQUIRED",
                "ECONOMICS_POLICY_UNSUPPORTED", "ECONOMICS_REPLAY_LIMIT", "ECONOMICS_VERIFICATION_FAILED",
                "ECONOMICS_TIMEOUT", "BUSY", "TRENDS_UNAVAILABLE")


def trend_page(data, head, indexed, network):
    """Project one contiguous suffix without requesting individual block reports."""
    status, rows = data.get("status"), data.get("items")
    require(data.get("schema_version") == SCHEMA and status in ("ready", "collecting", "partial"))
    require(type(rows) is list and 0 < len(rows) <= 120)
    result = dict(schema_version=SCHEMA, updated_at=timestamp(data.get("updated_at")), status=status, items=[])
    if status == "partial":
        require(data.get("issue") in TREND_ISSUES)
        result["issue"] = data["issue"]
    else:
        require("issue" not in data)
    seen = set()
    for raw in rows:
        require(type(raw) is dict and type(raw.get("amounts")) is dict)
        require(all(type(raw.get(k)) is str for k in ("height", "timestamp", "gas_used")))
        height = decimal(raw["height"])
        stamp, gas = decimal(raw["timestamp"]), decimal(raw["gas_used"])
        block, parent = identifier(raw.get("hash")), identifier(raw.get("parent_hash"))
        count, failed = raw.get("transactions"), raw.get("failed")
        require(type(count) is int and type(failed) is int and 0 <= failed <= count <= 2000)
        require(0 < int(height) and int(stamp) <= 253402300799 and block not in seen)
        seen.add(block)
        require(parent not in seen and block != network["genesis_hash"] and
                (height == "1") == (parent == network["genesis_hash"]))
        require(int(height) <= int(head["height"]), "RECHECK_HEAD", 503)
        require(height != head["height"] or stamp == head["timestamp"], "CHAIN_CONFLICT", 409)
        for snapshot in (head, indexed):
            require(snapshot.get("height") != height or snapshot["hash"] == block, "CHAIN_CONFLICT", 409)
        keys = ("issued_before_atoms", "issued_after_atoms", "emission_atoms", "miner_emission_atoms",
                "fees_atoms", "miner_fees_atoms", "dao_fees_atoms")
        require(all(type(raw["amounts"].get(k)) is str for k in keys))
        amounts = {k: decimal(raw["amounts"][k], 256) for k in keys}
        require(int(amounts["issued_before_atoms"]) + int(amounts["emission_atoms"]) == int(amounts["issued_after_atoms"])
                and amounts["miner_emission_atoms"] == amounts["emission_atoms"]
                and int(amounts["miner_fees_atoms"]) + int(amounts["dao_fees_atoms"]) == int(amounts["fees_atoms"])
                and (count or (gas == "0" and amounts["fees_atoms"] == "0")))
        if result["items"]:
            newer = result["items"][-1]
            require(int(newer["height"]) == int(height)+1 and newer["parent_hash"] == block and
                    int(newer["timestamp"]) > int(stamp) and newer["amounts"]["issued_before_atoms"] ==
                    amounts["issued_after_atoms"], "STATE_CHANGED", 409)
        result["items"].append(dict(height=height, timestamp=stamp, hash=block, parent_hash=parent,
                                    transactions=count, failed=failed, gas_used=gas, amounts=amounts))
    require((status == "ready") == (len(rows) == 120 or result["items"][-1]["height"] == "1"))
    return result


def coverage(raw):
    require(type(raw) is dict)
    through, head = decimal(raw.get("through")), decimal(raw.get("head"))
    require(int(through) <= int(head))
    return dict(through=through, head=head, hash=identifier(raw.get("hash")))


def anchor_row(raw, network):
    require(type(raw) is dict and valid_pass(raw.get("pass_id")))
    height, age, btc = decimal(raw.get("height")), uint32(raw.get("age")), uint32(raw.get("btc_height"))
    require(int(height) > age and age <= 6650 and btc >= network["btc_index_origin_height"])
    return dict(height=height, hash=identifier(raw.get("hash")), parent_hash=identifier(raw.get("parent_hash")),
                btc_height=btc, age=age, pass_id=raw["pass_id"], snapshot_id=identifier(raw.get("snapshot_id"), DIGEST),
                system_state_id=identifier(raw.get("system_state_id"), DIGEST))


def anchor_summary(raw, network, head):
    require(type(raw) is dict and raw.get("status") in ("ready", "backfilling", "unavailable", "rechecking"))
    result = dict(status=raw["status"], updated_at=timestamp(raw.get("updated_at")))
    if raw["status"] in ("ready", "backfilling"):
        limit = coverage(raw.get("coverage"))
        require(int(limit["through"]) <= int(head["height"]) and
                (limit["through"] != head["height"] or limit["hash"] == head["hash"]))
        result["coverage"] = limit
        if limit["through"] != "0":
            latest = anchor_row(raw.get("latest"), network)
            require(latest["height"] == limit["through"] and latest["hash"] == limit["hash"])
            result["latest"] = latest
            if "recent" in raw:
                recent = raw["recent"]
                require(type(recent) is list and 1 <= len(recent) <= 6)
                result["recent"] = []
                through, previous = int(limit["through"]), latest["btc_height"] + 1
                for span in recent:
                    require(type(span) is dict)
                    n = uint32(span.get("btc_height"))
                    start, end = decimal(span.get("first")), decimal(span.get("last"))
                    require(network["btc_index_origin_height"] <= n < previous and
                            0 < int(start) <= int(end) == through and through - int(start) <= 6650)
                    result["recent"].append(dict(btc_height=n, first=start, last=end))
                    through, previous = int(start) - 1, n
                require(result["recent"][0]["btc_height"] == latest["btc_height"] and
                        int(latest["height"]) - int(result["recent"][0]["first"]) == latest["age"])
            if "bitcoin_hash" in raw:
                result["bitcoin_hash"] = identifier(raw["bitcoin_hash"], DIGEST)
        if "tip" in raw:
            tip = raw["tip"]
            require(type(tip) is dict and tip.get("chain") == "main" and tip.get("initialblockdownload") is False)
            blocks = uint32(tip.get("blocks"))
            require(blocks > 0 and uint32(tip.get("headers")) == blocks)
            result["tip"] = dict(blocks=blocks, headers=blocks, chain="main", initialblockdownload=False,
                                 bestblockhash=identifier(tip.get("bestblockhash"), DIGEST))
    return result


def bitcoin_page(data, ref, path, network):
    require(data.get("schema_version") == SCHEMA)
    height, block_hash = uint32(data.get("btc_height")), identifier(data.get("bitcoin_hash"), DIGEST)
    require(ref in (str(height), block_hash), "STATE_CHANGED", 409)
    limit = coverage(data.get("coverage"))
    count = int(decimal(data.get("references")))
    require(type(data.get("items")) is list and len(data["items"]) <= 25 and count <= 6651)
    result = dict(schema_version=SCHEMA, btc_height=height, bitcoin_hash=block_hash, coverage=limit,
                  references=str(count), first=None, last=None, items=[])
    if "header" in data:
        h = data["header"]
        require(type(h) is dict and h.get("hash") == block_hash and uint32(h.get("height")) == height)
        result["header"] = dict(hash=block_hash, height=height, time=uint32(h.get("time")),
                               nTx=uint32(h.get("nTx")), confirmations=uint32(h.get("confirmations")))
        require(all(result["header"][k] > 0 for k in ("nTx", "time", "confirmations")))
        if height:
            result["header"]["previousblockhash"] = identifier(h.get("previousblockhash"), DIGEST)
    incoming = dict(parse_qsl(urlsplit(path).query)).get("cursor")
    if not count:
        require("header" in result and not incoming and not data["items"] and
                all(data.get(k) is None for k in ("first", "last", "next_cursor")))
        return result
    first, last = int(decimal(data.get("first"))), int(decimal(data.get("last")))
    require(0 < first <= last <= int(limit["through"]) and last - first + 1 == count)
    result.update(first=str(first), last=str(last))
    upper = last
    if incoming:
        end, before = incoming.split(".")
        require(end == limit["hash"] and first < int(before) <= last)
        upper = int(before) - 1
    require(len(data["items"]) == min(25, upper - first + 1))
    for item in data["items"]:
        row = anchor_row(item, network)
        require(row["height"] == str(upper) and row["age"] == upper - first and row["btc_height"] == height)
        if result["items"]:
            parent = result["items"][-1]
            require(row["hash"] == parent["parent_hash"] and all(
                row[k] == parent[k] for k in ("snapshot_id", "system_state_id")))
        if row["height"] == limit["through"]:
            require(row["hash"] == limit["hash"])
        result["items"].append(row)
        upper -= 1
    expected = limit["hash"] + "." + str(upper + 1) if upper >= first else None
    require(data.get("next_cursor") == expected)
    if expected:
        result["next_cursor"] = expected
    return result


def event_page(data, pass_id, path, network):
    params = dict(parse_qsl(urlsplit(path).query))
    h = uint32(data.get("btc_height"))
    require(data.get("schema_version") == SCHEMA and data.get("pass_id") == pass_id and
            params["height"] == str(h) and params["state"] == data.get("system_state_id"), "STATE_CHANGED", 409)
    page, total = int(params.get("cursor", "0")), int(decimal(data.get("total")))
    items = data.get("items")
    require(type(items) is list and len(items) == min(25, total - 25 * page))
    result = dict(schema_version=SCHEMA, pass_id=pass_id, btc_height=h, system_state_id=params["state"],
                  snapshot_id=identifier(data.get("snapshot_id"), DIGEST),
                  bitcoin_hash=identifier(data.get("bitcoin_hash"), DIGEST), total=str(total), items=[])
    previous = (h + 1, 0)
    for row in items:
        require(type(row) is dict)
        event_id, height = decimal(row.get("event_id"), 63), uint32(row.get("block_height"))
        require(event_id != "0" and network["btc_index_origin_height"] <= height and (height, int(event_id)) < previous)
        require(row.get("event_type") in ("mint", "invalid_mint", "owner_transfer", "state_update", "satpoint_update"))
        require(row.get("state") in ("active", "consumed", "dormant", "burned", "invalid"))
        previous = (height, int(event_id))
        result["items"].append(dict(event_id=event_id, block_height=height, event_type=row["event_type"], state=row["state"]))
    expected = str(page + 1) if (page + 1) * 25 < total and page < 99999 else None
    require(data.get("next_cursor") == expected)
    if expected:
        result["next_cursor"] = expected
    return result


# Independent of the USDB reverse index. Only the fixed read projections below may be requested.
CORE_OPS = {"btc-status": "status", "btc-stats": "stats", "btc-blocks": "blocks",
            "btc-block": "block", "btc-tx": "transactions"}
BTC_GENESIS = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"
MAX_SATS = 21000000 * 100000000


def core_path(op, params):
    path = "/api/usdb/v1/bitcoin/" + CORE_OPS[op]
    ref = ""
    if op in ("btc-block", "btc-tx"):
        ref = params.pop("ref", "")
        if not DIGEST.fullmatch(ref):
            require(op == "btc-block" and "cursor" not in params)
            decimal(ref, 32)
        path += "/" + ref
    if "block" in params:
        require(op == "btc-tx" and DIGEST.fullmatch(params["block"]))
    if "cursor" in params:
        parts = params["cursor"].split(".")
        offset = int(decimal(parts[-1], 32))
        if op == "btc-blocks":
            require(len(parts) == 3 and DIGEST.fullmatch(parts[0]) and
                    0 < offset <= int(decimal(parts[1], 32)) and offset % 10 == 0)
        else:
            require(0 < offset < 100000 and offset % 25 == 0)
            require(op == "btc-block" and parts[:-1] == [ref] or
                    op == "btc-tx" and parts[:-1] == [params.get("block"), ref])
    require(set(params) <= {"cursor", "block"})
    return op, ref, path + ("?" + urlencode(sorted(params.items())) if params else "")


def core_header(raw, tip):
    require(type(raw) is dict)
    height, block = uint32(raw.get("height")), identifier(raw.get("hash"), DIGEST)
    count, stamp, confirmations = (uint32(raw.get(k)) for k in ("nTx", "time", "confirmations"))
    require(0 < count <= 100000 and stamp and confirmations)
    require(confirmations == tip["height"] - height + 1 and
            (height != tip["height"] or block == tip["hash"]), "STATE_CHANGED", 409)
    row = dict(height=height, hash=block, nTx=count, time=stamp, confirmations=confirmations)
    if height:
        row["previousblockhash"] = identifier(raw.get("previousblockhash"), DIGEST)
        require(block != BTC_GENESIS and row["previousblockhash"] != block and
                (height != 1 or row["previousblockhash"] == BTC_GENESIS))
    else:
        require(block == BTC_GENESIS and "previousblockhash" not in raw, "BITCOIN_NETWORK_MISMATCH", 409)
    return row


def sats(value):
    require(isinstance(value, str) and int(decimal(value)) <= MAX_SATS)
    return value


def core_output(raw):
    require(type(raw) is dict and isinstance(raw.get("type"), str) and re.fullmatch("[a-z][a-z0-9_]{0,39}", raw["type"]))
    item = dict(value_sats=sats(raw.get("value_sats")), type=raw["type"])
    if "address" in raw:
        address = raw["address"]
        require(isinstance(address, str) and re.fullmatch(r"[13][1-9A-HJ-NP-Za-km-z]{24,34}|bc1[0-9a-z]{8,87}", address))
        item["address"] = address
    return item


def core_tx(data, result, ref, offset):
    require(data.get("txid") == ref and type(data.get("coinbase")) is bool)
    ni, no = uint32(data.get("input_count")), uint32(data.get("output_count"))
    require(0 < ni <= 100000 and 0 < no <= 100000 and offset < max(ni, no))
    coinbase = data["coinbase"]
    require(not coinbase or ni == 1 and "fee_sats" not in data)
    vsize = uint32(data.get("vsize"))
    require(vsize == (result["weight"] + 3) // 4)
    result.update(txid=ref, vsize=vsize, input_count=ni, output_count=no, coinbase=coinbase,
                  output_sats=sats(data.get("output_sats")), inputs=[], outputs=[])
    available = not coinbase
    spent = 0
    for key, count in (("inputs", ni), ("outputs", no)):
        rows = data.get(key)
        require(type(rows) is list and len(rows) == max(0, min(25, count-offset)))
        for i, raw in enumerate(rows, offset):
            require(type(raw) is dict and uint32(raw.get("index")) == i)
            if key == "outputs":
                row = core_output(raw)
            elif coinbase:
                require(raw.get("coinbase") is True and not {"txid", "vout", "prevout"}.intersection(raw))
                row = dict(coinbase=True)
            else:
                require("coinbase" not in raw)
                row = dict(txid=identifier(raw.get("txid"), DIGEST), vout=uint32(raw.get("vout")))
                if "prevout" in raw:
                    row["prevout"] = core_output(raw["prevout"])
                    spent += int(row["prevout"]["value_sats"])
                else:
                    available = False
            result[key].append(dict(row, index=i))
    total = int(result["output_sats"])
    partial = sum(int(row["value_sats"]) for row in result["outputs"])
    require(spent <= MAX_SATS and partial <= total and (no > 25 or offset or partial == total))
    if "fee_sats" in data:
        result["fee_sats"] = sats(data["fee_sats"])
        require(available and total + int(result["fee_sats"]) <= MAX_SATS)
    if not offset and ni <= 25 and available:
        require("fee_sats" in result and spent == total + int(result["fee_sats"]))
    return max(ni, no)


def core_stats(data, result):
    require(type(data.get("bitcoin_stats_version")) is int and data["bitcoin_stats_version"] == 1,
            "UNSUPPORTED_VERSION")
    pool, fees, mining = (data.get(key) for key in ("mempool", "fees", "mining"))
    require(type(pool) is dict and pool.get("status") in ("ready", "loading", "unavailable"))
    projected = dict(status=pool["status"])
    if pool["status"] == "ready":
        count, size = uint32(pool.get("transactions")), pool.get("vbytes")
        require(type(size) is int and count <= size < 2**53)
        total = sats(pool.get("total_fee_sats"))
        require(count or (not size and total == "0"))
        projected.update(transactions=count, vbytes=size, total_fee_sats=total,
                         min_sat_kvb=sats(pool.get("min_sat_kvb")))
    else:
        require(not {"transactions", "vbytes", "total_fee_sats", "min_sat_kvb"}.intersection(pool))
    require(type(fees) is list and len(fees) == 3)
    estimates = []
    for target, fee in zip((2, 6, 12), fees):
        require(type(fee) is dict and uint32(fee.get("target")) == target)
        item = dict(target=target)
        if "sat_kvb" in fee or "blocks" in fee:
            blocks = uint32(fee.get("blocks"))
            require(2 <= blocks <= 1008)
            item.update(blocks=blocks, sat_kvb=sats(fee.get("sat_kvb")))
        estimates.append(item)
    window = min(result["tip"]["height"], 120)
    require(type(mining) is dict and uint32(mining.get("window")) == window)
    stats = dict(window=window)
    if "difficulty" in mining:
        stats["difficulty"] = identifier(mining["difficulty"], re.compile(r"[1-9][0-9]{0,31}(?:\.[0-9]{1,3})?"))
    if "hashes_per_second" in mining:
        stats["hashes_per_second"] = identifier(mining["hashes_per_second"], re.compile(r"[1-9][0-9]{0,31}"))
    result.update(bitcoin_stats_version=1, mempool=projected, fees=estimates, mining=stats)


def core_page(op, ref, path, data, network):
    require(data.get("schema_version") == SCHEMA and type(data.get("bitcoin_version")) is int and
            data["bitcoin_version"] == 1, "UNSUPPORTED_VERSION")
    require(data.get("network") == network["btc_network"] == "btc-mainnet" and
            data.get("genesis") == BTC_GENESIS, "BITCOIN_NETWORK_MISMATCH", 409)
    require(type(data.get("tip")) is dict)
    tip = dict(height=uint32(data["tip"].get("height")), hash=identifier(data["tip"].get("hash"), DIGEST))
    require(tip["height"] > 0 and tip["hash"] != BTC_GENESIS)
    result = dict(schema_version=SCHEMA, bitcoin_version=1, network="btc-mainnet", genesis=BTC_GENESIS,
                  updated_at=timestamp(data.get("updated_at")), tip=tip)
    query = dict(parse_qsl(urlsplit(path).query))
    cursor = query.get("cursor")
    offset = int(cursor.split(".")[-1]) if cursor else 0
    following = None
    if op == "btc-stats":
        core_stats(data, result)
    elif op == "btc-status":
        pruned, oldest, index = data.get("pruned"), data.get("prune_height"), data.get("txindex")
        require(type(pruned) is bool and (uint32(oldest) <= tip["height"] if pruned else oldest is None))
        require(index in ("ready", "disabled", "syncing", "unavailable"))
        result.update(pruned=pruned, prune_height=oldest, txindex=index)
    elif op == "btc-blocks":
        checkpoint, height = cursor.split(".")[:2] if cursor else (tip["hash"], str(tip["height"]))
        start = int(height) - offset
        require(int(height) <= tip["height"] and (int(height) != tip["height"] or checkpoint == tip["hash"]),
                "STATE_CHANGED", 409)
        rows = data.get("items")
        require(type(rows) is list and len(rows) == min(10, start+1))
        items = result["items"] = []
        for i, raw in enumerate(rows):
            row = core_header(raw, tip)
            require(row["height"] == start-i and (not i or items[-1]["previousblockhash"] == row["hash"]),
                    "STATE_CHANGED", 409)
            items.append(row)
        require(len({row["hash"] for row in items}) == len(items))
        if start >= 10:
            following = f"{checkpoint}.{height}.{offset+10}"
    else:
        header = core_header(data.get("header"), tip)
        block = header["hash"]
        size, weight = uint32(data.get("size")), uint32(data.get("weight"))
        require(uint32(data.get("offset")) == offset and 0 < size <= weight <= min(4000000, size*4))
        result.update(header=header, offset=offset, size=size, weight=weight)
        if op == "btc-block":
            require(ref in (str(header["height"]), block), "STATE_CHANGED", 409)
            if "total_fee_sats" in data:
                result["total_fee_sats"] = sats(data["total_fee_sats"])
            total, prefix = header["nTx"], block
            ids = data.get("txids")
            require(type(ids) is list and len(ids) == min(25, total-offset) and ids)
            result["txids"] = [identifier(value, DIGEST) for value in ids]
            require(len(set(ids)) == len(ids))
        else:
            require(query.get("block", block) == block, "STATE_CHANGED", 409)
            total, prefix = core_tx(data, result, ref, offset), block+"."+ref
        if offset+25 < total:
            following = f"{prefix}.{offset+25}"
    require(data.get("next_cursor") == following)
    if following:
        result["next_cursor"] = following
    return result


ACTIVITY_OPS = {"btc-address-txs": "transactions", "btc-utxos": "utxos", "btc-mempool": "mempool"}
ADDRESS_OPS = {**{op: (kind, kind) for op, kind in ACTIVITY_OPS.items()},
               "btc-owner": ("passes", "miner_passes"), "btc-balance": ("balance", "balance"),
               "btc-history": ("history", "balance_history")}
ADDRESS_TEXT = re.compile(r"(?:[13][a-km-zA-HJ-NP-Z1-9]{25,34}|bc1[ac-hj-np-z02-9]{11,87})")


def address_path(op, params):
    # The client and Gateway check the full mainnet checksum. Limit the private
    # read adapter to canonical address text and explicitly supported selectors.
    address = identifier(params.pop("address", ""), ADDRESS_TEXT)
    path = "/api/usdb/v1/bitcoin/addresses/" + address + "/" + ADDRESS_OPS[op][0]
    if op == "btc-history":
        require(set(params) == {"height", "commit", "window"} and params["window"] in ("144", "1008"))
        identifier(params["commit"], DIGEST)
        decimal(params["height"], 32)
    elif op == "btc-address-txs" and params:
        require(set(params) == {"cursor"} and re.fullmatch(r"[0-9a-f]{64}\.[0-9a-f]{64}", params["cursor"]))
    elif op == "btc-owner" and params:
        require(set(params) in ({"height", "state"}, {"height", "state", "cursor"}))
        decimal(params["height"], 32)
        identifier(params["state"], DIGEST)
        if "cursor" in params:
            require(re.fullmatch(r"[1-9][0-9]{0,4}", params["cursor"]))
    else:
        require(not params)
    return op, address, path + ("?" + urlencode(params) if params else "")


def address_page(op, address, path, data, network):
    require(data.get("schema_version") == SCHEMA and data.get("network") == network["btc_network"] == "btc-mainnet",
            "BITCOIN_NETWORK_MISMATCH", 409)
    require(data.get("address") == address)
    h = uint32(data.get("btc_height"))
    params = dict(parse_qsl(urlsplit(path).query))
    require(params.get("height", str(h)) == str(h), "STATE_CHANGED", 409)
    result = dict(schema_version=SCHEMA, network="btc-mainnet", address=address, btc_height=h,
                  script_hash=identifier(data.get("script_hash"), DIGEST),
                  bitcoin_hash=identifier(data.get("bitcoin_hash"), DIGEST))
    if op in ACTIVITY_OPS:
        return activity_page(ACTIVITY_OPS[op], params.get("cursor", ""), data, result)
    if op == "btc-owner":
        state = identifier(data.get("system_state_id"), DIGEST)
        require(params.get("state", state) == state, "STATE_CHANGED", 409)
        origin, total, page = network["btc_index_origin_height"], uint32(data.get("total")), int(params.get("cursor", 0))
        require(h >= origin and total <= 1000000 and (not page or page * 10 < total))
        require(type(data.get("ever_valid_owner")) is bool and type(data.get("items")) is list
                and len(data["items"]) == min(10, total - page * 10))
        result.update(system_state_id=state, snapshot_id=identifier(data.get("snapshot_id"), DIGEST),
                      ever_valid_owner=data["ever_valid_owner"], total=total, items=[])
        previous, seen = h, set()
        for row in data["items"]:
            require(type(row) is dict and valid_pass(row.get("inscription_id")) and row["inscription_id"] not in seen)
            seen.add(row["inscription_id"])
            mint, event = uint32(row.get("mint_block_height")), uint32(row.get("latest_event_height"))
            require(origin <= mint <= event <= previous and row.get("pass_kind") in ("standard", "collab")
                    and row.get("state") in ("active", "dormant", "consumed", "burned", "invalid"))
            previous = event
            result["items"].append(dict(inscription_id=row["inscription_id"], pass_kind=row["pass_kind"],
                                        state=row["state"], mint_block_height=mint, latest_event_height=event))
        expected = str(page + 1) if (page + 1) * 10 < total else None
        require(data.get("next_cursor") == expected)
        if expected:
            result["next_cursor"] = expected
        return result
    result.update(commit=identifier(data.get("commit"), DIGEST), balance_floor=uint32(data.get("balance_floor")),
                  history_floor=uint32(data.get("history_floor")), balance_sat=sats(data.get("balance_sat")))
    require(h >= result["balance_floor"])
    if op == "btc-balance":
        return result
    require(result["commit"] == params["commit"], "STATE_CHANGED", 409)
    window = uint32(data.get("window"))
    require(str(window) == params["window"] and h >= result["history_floor"])
    left = max(h + 1 - window, result["history_floor"])
    rows, size = data.get("buckets"), window // 24
    require(type(rows) is list and len(rows) == (h + size - left) // size)
    result.update(window=window, buckets=[])
    previous = None
    for row in rows:
        right = min(left + size, h + 1)
        require(type(row) is dict and uint32(row.get("start")) == left and uint32(row.get("end")) == right)
        count, balance = uint32(row.get("changes")), sats(row.get("balance_sat"))
        incoming, outgoing = row.get("in_sat"), row.get("out_sat")
        require(count <= right - left and all(type(n) is str and int(decimal(n)) <= MAX_SATS * count
                                             for n in (incoming, outgoing)))
        initial = int(balance) - int(incoming) + int(outgoing)
        require(0 <= initial <= MAX_SATS and (previous is None or previous == initial))
        result["buckets"].append(dict(start=left, end=right, changes=count, balance_sat=balance,
                                      in_sat=incoming, out_sat=outgoing))
        previous, left = int(balance), right
    require(str(previous) == result["balance_sat"], "STATE_CHANGED", 409)
    return result

def activity_page(kind, cursor, data, result):
    tip, height = result["bitcoin_hash"], result["btc_height"]
    require(data.get("genesis") == BTC_GENESIS and height and tip != BTC_GENESIS,
            "BITCOIN_NETWORK_MISMATCH", 409)
    require(not cursor or cursor.startswith(tip + "."), "STATE_CHANGED", 409)
    limit = {"transactions": 25, "utxos": 1000, "mempool": 50}[kind]
    rows = data.get("items")
    require(data.get("kind") == kind and type(rows) is list and len(rows) <= limit)
    result.update(kind=kind, genesis=BTC_GENESIS, items=[])
    blocks, hashes = {0: BTC_GENESIS, height: tip}, {BTC_GENESIS: 0, tip: height}
    states, seen, previous, total = {}, set(), height, 0
    for raw in rows:
        require(type(raw) is dict and type(raw.get("confirmed")) is bool)
        txid = identifier(raw.get("txid"), DIGEST)
        confirmed = raw["confirmed"]
        row = dict(txid=txid, confirmed=confirmed)
        if confirmed:
            h, block = uint32(raw.get("block_height")), identifier(raw.get("block_hash"), DIGEST)
            require(kind != "mempool" and h <= previous and blocks.setdefault(h, block) == block
                    and hashes.setdefault(block, h) == h, "STATE_CHANGED", 409)
            row.update(block_height=h, block_hash=block)
            if kind == "transactions":
                previous = h
        else:
            require(kind != "transactions" and "block_height" not in raw and "block_hash" not in raw)
        if kind == "utxos":
            row.update(vout=uint32(raw.get("vout")), value_sat=sats(raw.get("value_sat")))
            total += int(row["value_sat"])
            require(total <= MAX_SATS and states.setdefault(txid, row.get("block_hash")) == row.get("block_hash"))
        else:
            row.update(received_sat=sats(raw.get("received_sat")), spent_sat=sats(raw.get("spent_sat")),
                       fee_sat=sats(raw.get("fee_sat")))
            require(int(row["received_sat"]) + int(row["fee_sat"]) <= MAX_SATS)
        key = (txid, row.get("vout"))
        require(key not in seen and not cursor.endswith(txid))
        seen.add(key)
        result["items"].append(row)
    if kind == "transactions" and len(rows) == limit:
        result["next_cursor"] = tip + "." + result["items"][-1]["txid"]
        require(data.get("next_cursor") == result["next_cursor"])
    else:
        require("next_cursor" not in data)
    if kind == "mempool":
        require(data.get("limited") is (len(rows) == limit))
        result["limited"] = data["limited"]
    else:
        require("limited" not in data)
    return result
