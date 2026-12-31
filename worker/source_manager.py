"""Owner-only source registration. Private origins never become public link targets."""

import re
import secrets
import threading
import time

from private_store import PrivateStore, valid_text
from source import Fault, PREFIX, Source, directory, origin, parse, require

MAX_CUSTOM = 8
PORTS = {"http": (80, 8080, 28080, 38080), "https": (443, 8443, 28443, 38443)}
CUSTOM_ID = re.compile(r"user-[a-f0-9]{24}")
PROBE_SECONDS = 12


def endpoint(value, zone):
    host, port = origin(value)
    require(port in PORTS[value.split(":")[0]], "SOURCE_PORT", 400)
    require(host != zone and not host.endswith("." + zone) and
            not host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa")),
            "SOURCE_DENIED", 400)
    return host, port


def label(value):
    require(valid_text(value, 32) and value and value == value.strip(), "SOURCE_LABEL", 400)
    return value


def empty():
    return dict(version=1, revision=0, preferred="default", items=[])


def probe(policy, deadline):
    """Read fixed Explorer projections only, using the same transport as normal browsing."""
    client = Source(policy, deadline=deadline)
    # Allow one more overview for samples taken across a block boundary.
    rechecked = False
    try:
        head = client.read(PREFIX + "overview")
    except Fault as exc:
        if exc.code != "RECHECK_HEAD":
            raise
        head = client.read(PREFIX + "overview")
        rechecked = True
    require(head["explorer"]["status"] == "ready", "INDEX_UNAVAILABLE", 503)
    rows = client.read(PREFIX + "blocks")["items"]
    require(rows, "INDEX_UNAVAILABLE", 503)
    checkpoints = [head["chain"], head["explorer"]]
    if not rechecked and int(rows[0]["height"]) > int(head["chain"]["height"]):
        head = client.read(PREFIX + "overview")
        require(head["explorer"]["status"] == "ready", "INDEX_UNAVAILABLE", 503)
        checkpoints.extend([head["chain"], head["explorer"]])
    by_height = {}
    for block in checkpoints + rows:
        require(by_height.setdefault(block["height"], block["hash"]) == block["hash"], "CHAIN_CONFLICT", 409)
    index = head["explorer"]
    require(int(rows[0]["height"]) <= int(head["chain"]["height"]) and
            any(row["height"] in (index["height"], head["chain"]["height"]) for row in rows),
            "RECHECK_HEAD", 503)
    # Statistics are optional on older gateways. Never send an address or a user query.
    try:
        trends = client.read(PREFIX + "trends")["status"] if deadline - time.monotonic() > 2 else "unavailable"
    except Fault as exc:
        if exc.code in ("CHAIN_CONFLICT", "NETWORK_MISMATCH", "INDEXER_NETWORK_MISMATCH", "SOURCE_DENIED"):
            raise
        trends = "unavailable"
    anchors = head.get("anchors", {})
    # Discovery is cheap. Probe status only for a source advertising the supported contract.
    core = "disabled"
    if head.get("bitcoin_version") == 1:
        core = "unavailable"
        if deadline - time.monotonic() > 2:
            try:
                tip = client.read(PREFIX + "btc-status")["tip"]
                anchor_tip = anchors.get("tip")
                if anchor_tip and tip["height"] == anchor_tip["blocks"]:
                    require(tip["hash"] == anchor_tip["bestblockhash"], "CHAIN_CONFLICT", 409)
                core = "ready"
            except Fault as exc:
                if exc.code in ("CHAIN_CONFLICT", "NETWORK_MISMATCH", "BITCOIN_NETWORK_MISMATCH",
                                "INDEXER_NETWORK_MISMATCH", "SOURCE_DENIED", "STATE_CHANGED"):
                    raise
                if exc.code == "BITCOIN_NOT_READY":
                    core = "syncing"
    return dict(network=policy["network"], head=head["chain"]["height"], indexed=index["height"],
                miner=head["indexer"]["status"], anchors=anchors.get("status", "unavailable"),
                bitcoin_address_capabilities=head.get("bitcoin_address_capabilities"),
                bitcoin=bool(anchors.get("tip")) or core == "ready", bitcoin_browse=core, trends=trends)


class Manager:
    """Use immutable source IDs for browsing and a revision for cross-process updates."""

    def __init__(self, data_dir, policy, instance):
        self.policy = policy
        self.builtins = directory(policy)
        self.store = PrivateStore(data_dir, policy, instance, "SOURCES", self.decode, 16384, empty)
        self.lock = threading.Lock()
        self.clients = {}
        self.tickets = {}
        self.slot = threading.BoundedSemaphore(1)
        self.attempts = []

    def decode(self, body):
        data = parse(body.decode("utf-8"))
        require(data.keys() == empty().keys() and type(data["version"]) is int and data["version"] == 1 and
                type(data["revision"]) is int and 0 <= data["revision"] < 2**53 - 1 and
                isinstance(data["preferred"], str) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", data["preferred"])
                and type(data["items"]) is list and
                len(data["items"]) <= MAX_CUSTOM)
        names, ids, targets = set(), set(), set()
        for item in data["items"]:
            require(type(item) is dict and item.keys() == {"id", "label", "origin"} and
                    isinstance(item["id"], str) and CUSTOM_ID.fullmatch(item["id"]) and
                    item["id"] not in ids and item["id"] not in self.builtins)
            name = label(item["label"]).casefold()
            target = endpoint(item["origin"], self.policy["zone"])
            require(name not in names and target not in targets)
            names.add(name)
            targets.add(target)
            ids.add(item["id"])
        return data

    def snapshot(self, expiry):
        """A broken private store must not hide the package's recovery sources."""
        try:
            return self.store.access(expiry)
        except Fault as exc:
            if not exc.code.startswith("SOURCES_"):
                raise
            return dict(empty(), error=exc.code, preferred=None)

    def resolve(self, name, expiry):
        """Check membership for every named read, including after a slow response."""
        with self.lock:
            data = self.store.access(expiry)
            allowed = {item["id"]: item["origin"] for item in data["items"]}
            self.clients = {k: v for k, v in self.clients.items() if allowed.get(k) == v.policy["origin"]}
            require(name in allowed and name not in self.builtins, "SOURCE_UNKNOWN", 404)
            if name not in self.clients:
                self.clients[name] = Source(dict(self.policy, origin=allowed[name]))
            return self.clients[name]

    def test(self, body, token, expiry):
        require(body.keys() == {"origin"}, "INVALID_REQUEST", 400)
        url = body["origin"]
        endpoint(url, self.policy["zone"])
        start = time.monotonic()
        with self.lock:
            self.attempts = [t for t in self.attempts if start - t < 60]
            require(len(self.attempts) < 6, "RATE_LIMITED", 429)
            require(self.slot.acquire(blocking=False), "BUSY", 503)
            self.attempts.append(start)
        # DNS and slow response bodies may outlive a socket timeout. Keep the single
        # slot occupied until the thread exits, even when the caller already timed out.
        result = []

        def run():
            try:
                result.append(probe(dict(self.policy, origin=url), start + PROBE_SECONDS - 0.5))
            except Fault as exc:
                result.append(exc)
            except Exception:
                result.append(Fault("SOURCE_UNAVAILABLE", 503))
            finally:
                self.slot.release()

        thread = threading.Thread(target=run, daemon=True)
        try:
            thread.start()
        except RuntimeError:
            self.slot.release()
            raise Fault("BUSY", 503) from None
        thread.join(PROBE_SECONDS)
        require(not thread.is_alive() and result, "SOURCE_UNAVAILABLE", 503)
        if isinstance(result[0], Fault):
            raise result[0]
        now = time.time()
        require(expiry > now, "LOGIN_REQUIRED", 401)
        ticket = secrets.token_hex(24)
        until = min(expiry, int(now) + 120)
        with self.lock:
            self.tickets = {k: v for k, v in self.tickets.items() if v[2] > now}
            self.tickets[ticket] = (token, url, until)
        return dict(result[0], ticket=ticket, until=until, checked_at=int(now),
                    elapsed_ms=round((time.monotonic()-start)*1000))

    def update(self, body, token, expiry):
        """Apply one operation. A new endpoint always needs its own recent successful test."""
        action, key = body.get("action"), body.get("id")
        fields = {"action", "id", "revision"}
        if action == "save":
            fields.update(("label", "origin", "ticket"))
        require(body.keys() == fields and (isinstance(key, str) or (action == "save" and key is None))
                and type(body["revision"]) is int, "INVALID_REQUEST", 400)
        with self.lock:
            data = self.store.access(expiry)
            require(body["revision"] == data["revision"], "SOURCES_CONFLICT", 409)
            items = data["items"]
            previous = next((row for row in items if row["id"] == key), None)
            if action == "prefer":
                require(previous or key in self.builtins, "SOURCE_UNKNOWN", 404)
                data["preferred"] = key
            elif action == "remove":
                require(previous, "SOURCE_UNKNOWN", 404)
                require(key != data["preferred"], "SOURCE_PREFERRED", 409)
                items.remove(previous)
            elif action == "save":
                require(key is None or previous, "SOURCE_UNKNOWN", 404)
                require(previous or len(items) < MAX_CUSTOM, "SOURCE_LIMIT", 409)
                url = body["origin"]
                target = endpoint(url, self.policy["zone"])
                name = label(body["label"])
                require(all(origin(v) != target for v in self.builtins.values()) and
                        all(origin(row["origin"]) != target for row in items if row != previous),
                        "SOURCE_DUPLICATE", 409)
                require(name.casefold() not in {k.casefold() for k in self.builtins} | {"默认来源", "内置来源"} and
                        all(row["label"].casefold() != name.casefold() for row in items if row != previous),
                        "SOURCE_LABEL", 400)
                ticket = body["ticket"]
                proof = self.tickets.get(ticket) if isinstance(ticket, str) else None
                require(proof and proof[:2] == (token, url) and proof[2] > time.time(), "SOURCE_TEST_REQUIRED", 409)
                if previous and previous["origin"] == url:
                    previous["label"] = name
                else:
                    if previous:
                        require(key != data["preferred"], "SOURCE_PREFERRED", 409)
                        items.remove(previous)
                    key = "user-" + secrets.token_hex(12)
                    require(key not in self.builtins and all(row["id"] != key for row in items), "SOURCES_CONFLICT", 409)
                    items.append(dict(id=key, label=name, origin=url))
            else:
                raise Fault("INVALID_REQUEST", 400)
            saved = self.store.access(expiry, data)
            if action == "save":
                self.tickets.pop(ticket, None)
            return saved
