"""Opt-in, anonymous acceptance of a deployed Explorer guest site. No real profile or login."""
import argparse
import http.client
import json
import secrets
import ssl
import tempfile
import time

from common.explorer_client import INSTANCE, POLICY, source
from source_manager import Manager, endpoint


def website(host, path):
    """No redirects, cookie jar, environment proxy, or operator-supplied headers."""
    client = source.PublicConnection(host, 443, timeout=12, context=ssl.create_default_context())
    try:
        client.request("GET", path, headers={"Connection": "close"})
        with client.getresponse() as response:
            source.require(response.getheader("Set-Cookie") is None, "UNEXPECTED_COOKIE")
            return response.status, response.read(65536)
    finally:
        client.close()


def anchor_read(read, overview, *, require_tip):
    """Bind the reverse lookup to a concrete covered row. A range alone is not evidence."""
    anchors = overview.get("anchors", {})
    source.require(anchors.get("status") in ("backfilling", "ready"), "ANCHOR_INDEX_NOT_READY")
    limit = anchors["coverage"]
    result = dict(through=limit["through"], sampled_head=limit["head"], reverse="pending")
    if require_tip:
        source.require(anchors["status"] == "ready" and limit["through"] == limit["head"] and
                       0 <= int(overview["chain"]["height"]) - int(limit["through"]) <= 1,
                       "ANCHOR_TIP_PENDING")
    digest = anchors.get("bitcoin_hash")
    if not digest:
        source.require(not require_tip, "ANCHOR_BINDING_PENDING")
        return result
    page = read("bitcoin?ref=" + digest)
    latest = anchors["latest"]
    source.require(page["btc_height"] == latest["btc_height"] and page["items"] and
                   all(page["items"][0][key] == latest[key] for key in ("snapshot_id", "system_state_id")) and
                   int(page["first"]) <= int(latest["height"]) <= int(page["last"]), "STATE_CHANGED")
    # A new batch can push the sampled row off the first page between reads.
    if int(latest["height"]) < int(page["items"][-1]["height"]):
        source.require(not require_tip, "ANCHOR_SAMPLE_MOVED")
        return dict(result, reverse="moved")
    source.require(latest in page["items"], "STATE_CHANGED")
    result.update(reverse="verified", references=page["references"])
    if require_tip:
        report = read("economics?ref=" + latest["hash"])["economics"]
        selector = report.get("selector", {})
        source.require(report["block_number"] == latest["height"] and report["parent_hash"] == latest["parent_hash"]
                       and selector.get("btc_anchor_age_blocks") == latest["age"]
                       and all(selector.get(key) == latest[key] for key in
                               ("btc_height", "snapshot_id", "system_state_id", "pass_id")), "STATE_CHANGED")
        result.update(economics="verified", anchor_btc_height=latest["btc_height"])
    return result


def bitcoin_read(client, passes, *, require_tip=False):
    """Check one public candidate, both pinned BH windows and at most one verified reverse page."""
    def read(op):
        return client.read(source.PREFIX + op)

    overview = read("overview")
    caps = overview.get("bitcoin_address_capabilities", {})
    source.require(all(caps.get(key) for key in ("balance", "balance_history", "miner_passes")) and
                   not any(caps.get(key) for key in ("transactions", "utxos", "mempool")) and
                   "bitcoin_version" not in overview and "bitcoin_stats_version" not in overview, "GUEST_SCOPE")
    anchor = anchor_read(read, overview, require_tip=require_tip)
    source.require(passes["items"], "NO_CANDIDATE")
    ref, sample = passes["external_state"], passes["items"][0]["pass_id"]
    pin = f'&height={ref["btc_height"]}&state={ref["system_state_id"]}'
    profile = read("pass?id=" + sample + pin)
    source.require(profile["external_state"] == ref, "STATE_CHANGED")
    owner = profile["pass"]
    address, script = owner.get("owner_btc_addr"), owner.get("owner_script_hash")
    source.require(address and script and source.ADDRESS_TEXT.fullmatch(address), "NO_OWNER_MAPPING")
    held = read("btc-owner?address=" + address + pin)
    source.require(held["script_hash"] == script and held["snapshot_id"] == ref["snapshot_id"] and
                   held["bitcoin_hash"] == ref["stable_block_hash"] and held["total"] > 0, "STATE_CHANGED")
    source.require(any(row["inscription_id"] == sample for row in held["items"]), "OWNER_SAMPLE_NOT_ON_FIRST_PAGE")
    point = read("btc-balance?address=" + address)
    source.require(point["script_hash"] == script and (point["btc_height"] == held["btc_height"]) ==
                   (point["bitcoin_hash"] == held["bitcoin_hash"]), "BALANCE_MISMATCH")
    windows = {}
    for span in ("144", "1008"):
        history = read(f'btc-history?address={address}&height={point["btc_height"]}&commit={point["commit"]}&window={span}')
        source.require(all(history[k] == value for k, value in point.items()), "STATE_CHANGED")
        windows[span] = len(history["buckets"])
    return dict(btc_height=point["btc_height"], balance_floor=point["balance_floor"],
                history_floor=point["history_floor"], buckets=windows, owner_height=held["btc_height"],
                **anchor)


def consumer(url, *, bitcoin=False, require_anchor_tip=False):
    """Use the personal Worker's registration and selection flow with an isolated test identity."""
    with tempfile.TemporaryDirectory() as directory:
        manager = Manager(directory, POLICY, INSTANCE)
        token, expiry = secrets.token_hex(16), time.time() + 120
        checked = manager.test({"origin": url}, token, expiry)
        state = manager.snapshot(expiry)

        def update(action, key, **fields):
            nonlocal state
            state = manager.update(dict(action=action, id=key, revision=state["revision"], **fields), token, expiry)

        update("save", None, label="Guest site", origin=url, ticket=checked["ticket"])
        key = state["items"][0]["id"]
        update("prefer", key)
        client = manager.resolve(manager.snapshot(expiry)["preferred"], expiry)
        counts = {name: len(client.read(source.PREFIX + name)["items"])
                  for name in ("blocks", "transactions", "accounts", "internal-transactions")}
        passes = client.read(source.PREFIX + "passes")
        counts["passes"] = len(passes["items"])
        extra = {"bitcoin": bitcoin_read(client, passes, require_tip=require_anchor_tip)} if bitcoin else {}
        update("prefer", "default")
        update("remove", key)
        restored = manager.snapshot(expiry)
        source.require(not restored["items"] and restored["preferred"] == "default", "RESTORE_FAILED")
        return dict(head=checked["head"], indexed=checked["indexed"], miner=checked["miner"],
                    trends=checked["trends"], anchors=checked["anchors"], rows=counts, **extra)


def check(zone, *, bitcoin=False, require_anchor_tip=False):
    bitcoin = bitcoin or require_anchor_tip
    host = "explorer." + zone
    source.require(source.hostname(zone) and source.hostname(host), "BAD_ZONE")
    url = "https://" + host
    try:
        endpoint(url, zone)
    except source.Fault as exc:
        if exc.code != "SOURCE_DENIED":
            raise
    else:
        raise source.Fault("ZONE_LOOP")
    code, body = website(host, "/")
    source.require(code == 200 and b"USDB Explorer" in body and
                   f'<meta name="usdb-public-base" content="{url}/">'.encode() in body, "GUEST_HOME")
    for path in ("/rpc", "/api/faucet/v1/claims", "/network.json", "/api/server/v1/snapshot", "/client/v1/session"):
        source.require(website(host, path)[0] == 404, "UNEXPECTED_ROUTE")
    source.require(website(host, "/api/usdb/v1/overview?extra=1")[0] == 400, "UNEXPECTED_QUERY")
    if bitcoin:
        for path in ("status", "stats", "blocks", "block/1"):
            source.require(website(host, "/api/usdb/v1/bitcoin/" + path)[0] == 404, "UNEXPECTED_ROUTE")
    return consumer(url, bitcoin=bitcoin, require_anchor_tip=require_anchor_tip)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zone", required=True, help="Your deployed Zone hostname, without explorer. or scheme")
    parser.add_argument("--bitcoin", action="store_true",
                        help="Read one public candidate's owner, stable balance and history, plus a covered anchor")
    parser.add_argument("--require-anchor-tip", action="store_true",
                        help="Include --bitcoin and require caught-up coverage, reverse lookup and matching block economics")
    try:
        print(json.dumps(check(**vars(parser.parse_args()))))
    except source.Fault as exc:
        raise SystemExit(exc.code) from None
    except (OSError, http.client.HTTPException):
        raise SystemExit("GUEST_TRANSPORT") from None
