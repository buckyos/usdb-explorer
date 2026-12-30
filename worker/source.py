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
from urllib.parse import urlsplit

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


def request_path(target):
    """Map the entire request target to a fixed path without URL passthrough."""
    require(len(target) <= 256 and target.startswith(PREFIX), "NOT_FOUND", 404)
    operation, sep, query = target[len(PREFIX):].partition("?")
    if not sep and operation in ("overview", "blocks", "transactions"):
        return operation, "", {
            "overview": "/api/usdb/v1/overview",
            "blocks": "/api/v2/blocks?type=block",
            "transactions": "/api/v2/transactions?filter=validated",
        }[operation]
    key, _, value = query.partition("=")
    resource = None
    if operation == "block" and key == "ref" and (HASH.fullmatch(value) or (
            HEIGHT.fullmatch(value) and int(value) < 2**64)):
        resource = "blocks"
    if operation == "transaction" and key == "hash" and HASH.fullmatch(value):
        resource = "transactions"
    if operation == "address" and key == "address" and ADDRESS.fullmatch(value):
        resource = "addresses"
    require(resource is not None, "INVALID_QUERY", 400)
    return operation, value, f"/api/v2/{resource}/{value}"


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
        response = conn.getresponse()
        if response.status == 429:
            raise Fault("RATE_LIMITED", 429)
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
    result = dict(hash=identifier(row.get("hash")), timestamp=timestamp(row.get("timestamp")))
    if kind == "block":
        return dict(result, height=decimal(row.get("height")), miner=party(row.get("miner")),
                    transactions_count=decimal(row.get("transactions_count")))
    status = row.get("status")
    require(status in ("ok", "error", None))
    fee = row.get("fee")
    require(fee is None or type(fee) is dict)
    if fee is not None:
        fee = {"value": decimal(fee.get("value"), 256)} if fee.get("type") == "actual" else None
        if fee:
            fee["type"] = "actual"
    return {**result, "from": party(row.get("from")), "to": party(row.get("to")),
            "block_number": decimal(row.get("block_number", row.get("block"))),
            "status": status, "value": decimal(row.get("value"), 256), "fee": fee}


class Source:
    """Keep only a short-lived identity check. Never cache user queries or balances."""

    def __init__(self, policy):
        self.host, self.port = origin(policy["origin"])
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
            require(index["status"] == "ready", "INDEX_UNAVAILABLE", 503)
        finally:
            self.lock.release()
        data = fetch(self.host, self.port, path)
        if operation in ("blocks", "transactions"):
            items = data.get("items")
            require(type(items) is list and len(items) <= 100)
            rows = [record(operation[:-1], item) for item in items]
            result = {"items": rows}
        else:
            result = record(operation, data)
            require(result["hash"].lower() == value.lower() or
                    (operation == "block" and result["height"] == value))
            rows = [result]
        if operation in ("block", "blocks"):
            for row in rows:
                require(row["height"] != index["height"] or row["hash"] == index["hash"],
                        "CHAIN_CONFLICT", 409)
        # A newer identity failure or fork must invalidate concurrent reads.
        require(self.generation == generation or (self.expiry > time.monotonic() and self.index == index),
                "RECHECK_HEAD", 503)
        return result
