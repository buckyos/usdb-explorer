"""Synthetic public Explorer records and authenticated local test transport."""

import base64
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import subprocess
import sys
import threading
import time
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "worker"))
import source  # noqa: E402

ZONE = "alice.example.test"
HOST = "usdbexplorer." + ZONE
INSTANCE = "usdbexplorer.alice.bns.did@alice"
ORIGIN = "https://explorer.example.test"
NETWORK = {k: v["const"] for k, v in json.loads(
    (ROOT / "docs/client/overview.schema.json").read_text())["properties"]["network"]["properties"].items()}
REGISTRY = json.loads((ROOT / "explorer/networks/usdb-testnet-v1.json").read_text())["btc_activation_registry_id"]
POLICY = dict(owner="alice", zone=ZONE, zone_id="did:bns:alice", network=NETWORK, origin=ORIGIN, registry=REGISTRY)
HASH = "0x" + "a" * 64
TX = "0x" + "b" * 64
ADDRESS = "0x" + "c" * 40
TIME = "2026-12-30T01:02:03Z"
HEAD = dict(schema_version=source.SCHEMA, updated_at=TIME, network=NETWORK,
            chain=dict(hash=HASH, height="154516", timestamp="1798592523"),
            explorer=dict(status="ready", height="154516", hash=HASH),
            indexer=dict(status="ready", query_ready=True, consensus_ready=True,
                         btc_height=967959, btc_stable_height=967961))
PARENT = "0x" + "3" * 64
BLOCK = dict(hash=HASH, height=154516, transactions_count=1, miner=dict(hash=ADDRESS), timestamp=TIME,
             parent_hash=PARENT, gas_used=21000, gas_limit=30000000)
TRANSFER = {"hash": TX, "from": {"hash": ADDRESS}, "to": {"hash": "0x" + "e" * 40},
            "value": "1000000000000000001", "status": "ok", "block_number": 154516,
            "fee": {"value": "21000000000000", "type": "actual"}, "timestamp": TIME,
            "gas_used": "21000", "nonce": 7, "position": 0, "raw_input": "0xaabb", "gas_limit": "23000"}
ACCOUNT = {"hash": ADDRESS, "coin_balance": "9007199254740993000000000001", "metadata": "never-forward"}
PASS = "f" * 64 + "i0"
STATE = dict(btc_height=967957, snapshot_id="1" * 64, system_state_id="2" * 64, activation_registry_id=REGISTRY)
BTC_HASH = "0" * 19 + "123456789" * 5
REPORT = dict(schema_version="usdb-block-economics:v1", status="verified", block_number="154516",
              block_hash=HASH, parent_hash=PARENT, selector=dict(STATE, pass_id=PASS, btc_anchor_age_blocks=26),
              versions=dict(btcAnchorPolicyVersion=1, feeSplitPolicyVersion=1),
              miner=ADDRESS, dividend="0x" + "d"*40,
              transactions=[dict(hash=TX, status=1, gas_used="21000", effective_gas_price_atoms="1000000000",
                                 fee_atoms="21000000000000", miner_fee_atoms="16800000000000",
                                 dao_fee_atoms="4200000000000", fee_route="miner_and_dividend")],
              amounts=dict(emission_atoms="1000000000000001", miner_emission_atoms="1000000000000001",
                           issued_before_atoms="9007199254740993000000000000", issued_after_atoms="9007199254741993000000000001",
                           fees_atoms="21000000000000", miner_fees_atoms="16800000000000", dao_fees_atoms="4200000000000"))
ECONOMICS = "/api/usdb/v1/blocks/" + HASH + "/economics"
HISTORY = "/api/usdb/v1/passes/" + PASS + "?height=967957&state=" + STATE["system_state_id"]
PROFILE = {"schema_version": source.SCHEMA, "external_state": dict(STATE, stable_block_hash=BTC_HASH),
           "pass": dict(pass_id=PASS, state="active", pass_kind="standard", effective_energy="966412839129010209",
                        level=3, difficulty_factor_bps=9876, collab_breakdown_count=2,
                        raw_energy="966412839129010000", collab_contribution="209",
                        usdb_main=ADDRESS, owner_btc_addr="bc1qexample"),
           "inscription": dict(inscription_id=PASS, resolved_height=967957, mint_block_height=964120,
                               state="active", pass_kind="standard", prev=["1"*64+"i0"])}
PASSES = "/api/usdb/v1/passes"
PINNED = PASSES + "?" + HISTORY.split("?")[1]
TOKEN = "opaque+/=" + "s"*900
CANDIDATE = {k: v for k, v in PROFILE["pass"].items() if k not in ("owner_btc_addr", "usdb_main")}
CANDIDATES = dict(schema_version=source.SCHEMA, updated_at=TIME, total="26", next_cursor=TOKEN,
                  selection_rule="uip-0006:effective-energy-desc-pass-id-asc:v1",
                  external_state=PROFILE["external_state"], items=[CANDIDATE] + [
                      dict(CANDIDATE, pass_id=f"{n:064x}i0", effective_energy=str(966412839129010209 - n*35000000000000000),
                           raw_energy=str(966412839129010000 - n*35000000000000000))
                      for n in range(1, 25)])
LAST = PINNED + "&" + urlencode({"cursor": TOKEN})
LAST_PAGE = dict(CANDIDATES, next_cursor=None,
                 items=[dict(CANDIDATE, pass_id="a"*64+"i2", effective_energy="500", raw_energy="291")])
BLOCK_CURSOR = dict(block_number=154516, items_count=1)
TX_CURSOR = dict(block_number=154516, index=0, items_count=1)
ADDRESS_CURSOR = dict(TX_CURSOR, hash=TX, inserted_at=TIME, value=TRANSFER["value"], fee=TRANSFER["fee"]["value"])

BTC_TIP = "0" * 19 + "543216789" * 5
BRANCH = [HASH, PARENT] + ["0x" + format(i, "064x") for i in range(2, 28)]
ANCHOR_ROWS = [dict(height=str(154516-i), hash=BRANCH[i],
                    parent_hash=BRANCH[i+1], age=26-i, btc_height=STATE["btc_height"],
                    pass_id=PASS, snapshot_id=STATE["snapshot_id"], system_state_id=STATE["system_state_id"])
               for i in range(27)]
LIMIT = dict(through="154516", hash=HASH, head="154516")
ANCHORS = dict(status="ready", coverage=LIMIT, latest=ANCHOR_ROWS[0], bitcoin_hash=BTC_HASH, updated_at=TIME,
               recent=[dict(btc_height=967957, first="154490", last="154516"),
                       dict(btc_height=967956, first="154421", last="154489"),
                       dict(btc_height=967954, first="154396", last="154420")],
               tip=dict(blocks=967967, headers=967967, bestblockhash=BTC_TIP, chain="main", initialblockdownload=False))
BTC_API = "/api/usdb/v1/bitcoin/blocks/"
BTC_PAGE = dict(schema_version=source.SCHEMA, btc_height=967957, bitcoin_hash=BTC_HASH,
                coverage=LIMIT, references="27", first="154490", last="154516", items=ANCHOR_ROWS[:25],
                next_cursor=HASH + ".154492", header=dict(hash=BTC_HASH, height=967957, time=1798592500,
                previousblockhash="0"*19+"765432189"*5, nTx=1601, confirmations=11))
EVENTS = "/api/usdb/v1/passes/" + PASS + "/history?" + HISTORY.split("?")[1]
EVENT_PAGE = dict(schema_version=source.SCHEMA, pass_id=PASS, total="2", btc_height=967957,
                  system_state_id=STATE["system_state_id"], snapshot_id=STATE["snapshot_id"], bitcoin_hash=BTC_HASH,
                  items=[dict(event_id="9007199254740993", block_height=966402, event_type="owner_transfer", state="active"),
                         dict(event_id="42", block_height=964120, event_type="mint", state="active")])


ACCOUNTS = "/api/v2/addresses/"
CALLS = "/api/v2/internal-transactions"
ADDRESS_CALLS = ACCOUNTS + ADDRESS + "/internal-transactions"
TX_CALLS = "/api/v2/transactions/" + TX + "/internal-transactions"
RANKED = [
    dict(ACCOUNT, transactions_count="9007199254740993", is_contract=False),
    dict(hash="0x" + "d"*40, coin_balance="1000000000000000001", transactions_count="4", is_contract=True),
    dict(hash="0x" + "E"*40, coin_balance="1000000000000000001", transactions_count="0", is_contract=False),
]
RANK_CURSOR = dict(hash=RANKED[-1]["hash"].lower(), fetched_coin_balance=RANKED[-1]["coin_balance"],
                   transactions_count=0, items_count=3)
CALL = {"transaction_hash": TX, "transaction_index": 0, "block_number": 154516, "block_index": 1, "index": 1,
        "type": "call", "success": True, "from": {"hash": ADDRESS, "metadata": "never-forward"},
        "to": {"hash": RANKED[1]["hash"]}, "gas_limit": "70000", "timestamp": TIME,
        "value": "1000000000000000001", "error": None}
TRACE = [dict(CALL, index=3, block_index=3, type="delegatecall", success=False, error="never-forward", value="0"),
         dict(CALL, index=2, block_index=2, type="create2", to=None, created_contract=dict(hash=RANKED[2]["hash"])),
         CALL]
CALL_CURSOR = dict(block_number=154516, transaction_index=0, index=2, items_count=2)


TRENDS = "/api/usdb/v1/trends"


def bitcoin_records():
    base = "/api/usdb/v1/bitcoin/"
    data = dict(schema_version=source.SCHEMA, bitcoin_version=1, network="btc-mainnet", updated_at=TIME,
                genesis=source.BTC_GENESIS, tip=dict(height=967967, hash=BTC_TIP))
    header = BTC_PAGE["header"]
    hashes = [BTC_TIP] + [f"{i:064x}" for i in range(1, 10)] + [BTC_HASH, header["previousblockhash"]]
    hashes += [f"{i:064x}" for i in range(12, 21)]
    items = [dict(header, height=967967-i, hash=hashes[i], previousblockhash=hashes[i+1],
                  confirmations=i+1, time=header["time"] + 600*(10-i), nTx=1601+i%5*243) for i in range(20)]
    checkpoint = BTC_TIP + ".967967."
    ids = ["c"*64, TX[2:]] + [f"{i:064x}" for i in range(100, 148)]
    block = dict(data, header=header, size=1200000, weight=3999000, total_fee_sats="230001",
                 offset=0, txids=ids[:25], next_cursor=BTC_HASH + ".25")
    output = dict(address="bc1q" + "a"*38, type="witness_v0_keyhash", value_sats="100000001")
    tx = dict(data, header=header, size=800, weight=2401, vsize=601, txid=ids[1], offset=0,
              coinbase=False, input_count=1, output_count=26, output_sats="100000026", fee_sats="301",
              inputs=[dict(index=0, txid="d"*64, vout=3, prevout=dict(output, value_sats="100000327"))])
    cursor = BTC_HASH + "." + ids[1] + ".25"
    first = dict(tx, next_cursor=cursor, outputs=[dict(output, index=0)] +
                 [dict(index=i, type="pubkey", value_sats="1") for i in range(1, 25)])
    tx_path = base + "transactions/" + ids[1]
    return {
        "/api/usdb/v1/overview": dict(HEAD, anchors=ANCHORS, bitcoin_version=1, bitcoin_stats_version=1),
        base + "stats": dict(data, bitcoin_stats_version=1,
            mempool=dict(status="ready", transactions=9150, vbytes=3212345,
                         min_sat_kvb="101", total_fee_sats="12345678"),
            fees=[dict(target=2, blocks=2, sat_kvb="2456"), dict(target=6, blocks=5, sat_kvb="1000"),
                  dict(target=12)],
            mining=dict(window=120, difficulty="141720500000000.75", hashes_per_second="1250000000000000000000")),
        base + "status": dict(data, pruned=True, prune_height=967000, txindex="disabled"),
        base + "blocks": dict(data, items=items[:10], next_cursor=checkpoint + "10"),
        base + "blocks?cursor=" + checkpoint + "10": dict(data, items=items[10:], next_cursor=checkpoint + "20"),
        base + "block/967957": block,
        base + "block/" + BTC_HASH: block,
        base + "block/" + BTC_HASH + "?cursor=" + BTC_HASH + ".25":
            dict(block, offset=25, txids=ids[25:], next_cursor=BTC_HASH + ".50"),
        tx_path: (503, {"error": {"code": "BITCOIN_TXINDEX_REQUIRED"}}),
        tx_path + "?block=" + BTC_HASH: first,
        tx_path + "?block=" + BTC_HASH + "&cursor=" + cursor:
            dict(tx, offset=25, inputs=[], outputs=[dict(index=25, type="pubkey", value_sats="1")]),
        base + "transactions/" + ids[0] + "?block=" + BTC_HASH:
            dict(data, header=header, size=200, weight=790, vsize=198, txid=ids[0], offset=0, coinbase=True,
                 input_count=1, output_count=1, output_sats="100000001", inputs=[dict(index=0, coinbase=True)],
                 outputs=[dict(output, index=0)]),
    }


def trend_sample(length=120):
    items = []
    after = int(REPORT["amounts"]["issued_after_atoms"])
    ids = [HASH, PARENT] + [f"0x{i:064x}" for i in range(2, length+1)]
    for i in range(length):
        emission = 1000000000000001 + ((i * 17) % 9)*40000000000000
        count = (1+i*7) % 6
        fee = count * 21000000000000
        amounts = dict(issued_after_atoms=str(after), issued_before_atoms=str(after-emission),
                       emission_atoms=str(emission), miner_emission_atoms=str(emission),
                       fees_atoms=str(fee), miner_fees_atoms=str(fee*4//5), dao_fees_atoms=str(fee//5))
        items.append(dict(height=str(154516-i), hash=ids[i], parent_hash=ids[i+1], timestamp=str(1798592523-i*5),
                          transactions=count, failed=int(count > 3), gas_used=str(count*21000), amounts=amounts,
                          untrusted="never-forward"))
        after -= emission
    return dict(schema_version=source.SCHEMA, status="ready" if length == 120 else "collecting",
                items=items, updated_at=TIME)


def records():
    return {
        BTC_API + "967957": BTC_PAGE,
        BTC_API + BTC_HASH: BTC_PAGE,
        BTC_API + BTC_HASH + "?cursor=" + BTC_PAGE["next_cursor"]: {
            **{k: v for k, v in BTC_PAGE.items() if k != "next_cursor"}, "items": ANCHOR_ROWS[25:]},
        EVENTS: EVENT_PAGE,
        ACCOUNTS: dict(items=RANKED, next_page_params=RANK_CURSOR, total_supply="never-forward", exchange_rate=222),
        ACCOUNTS + "?" + urlencode(RANK_CURSOR): dict(items=[
            dict(hash="0x"+"1"*40, coin_balance="1", transactions_count="", is_contract=None)]),
        CALLS: dict(items=TRACE[:2], next_page_params=CALL_CURSOR),
        CALLS + "?" + urlencode(CALL_CURSOR): dict(items=[CALL]),
        ADDRESS_CALLS: dict(items=TRACE[:2], next_page_params=CALL_CURSOR),
        ADDRESS_CALLS + "?" + urlencode(CALL_CURSOR): dict(items=[CALL]),
        TX_CALLS: dict(items=TRACE[:0:-1], next_page_params=CALL_CURSOR),
        TX_CALLS + "?" + urlencode(CALL_CURSOR): dict(items=[TRACE[0]]),
        "/api/usdb/v1/overview": HEAD,
        TRENDS: trend_sample(),
        "/api/v2/blocks?type=block": {"items": [BLOCK], "next_page_params": BLOCK_CURSOR},
        "/api/v2/blocks?type=block&" + urlencode(BLOCK_CURSOR): {
            "items": [dict(BLOCK, hash=PARENT, parent_hash=BRANCH[2], height=154515)]},
        "/api/v2/transactions?filter=validated": {"items": [TRANSFER], "next_page_params": TX_CURSOR},
        "/api/v2/transactions?filter=validated&" + urlencode(TX_CURSOR): {"items": []},
        "/api/v2/blocks/" + HASH + "/transactions": {"items": [TRANSFER]},
        "/api/v2/addresses/" + ADDRESS + "/transactions": {"items": [TRANSFER], "next_page_params": ADDRESS_CURSOR},
        "/api/v2/addresses/" + ADDRESS + "/transactions?" + urlencode(ADDRESS_CURSOR): {
            "items": [dict(TRANSFER, status=None, block_number=None, timestamp=None, fee=None)]},
        "/api/v2/transactions/" + TX: TRANSFER,
        "/api/v2/blocks/154516": BLOCK,
        "/api/v2/blocks/" + HASH: BLOCK,
        "/api/v2/addresses/" + ADDRESS: ACCOUNT,
        ECONOMICS: dict(schema_version=source.SCHEMA, economics=REPORT),
        PASSES: CANDIDATES, PINNED: CANDIDATES, PASSES + "?height=967957": CANDIDATES, LAST: LAST_PAGE,
        HISTORY: PROFILE,
        "/api/usdb/v1/passes/" + PASS: PROFILE,
    }


def cookie(**updates):
    payload = dict(principal_kind="user", sub="alice", exp=int(time.time()) + 3600)
    payload.update(updates)
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return "mock." + body + ".signature"


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def local_tls(folder, *, mirror=False, http=False):
    """Use the real pinned TLS connection, substituting only the resolver and test trust root."""
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.server.seen.append((self.path, dict(self.headers)))
            data = self.server.data.get(self.path)
            if data == "redirect":
                self.send_response(302)
                self.send_header("Location", "https://127.0.0.1/private")
            elif isinstance(data, tuple):
                status, data = data
                self.send_response(status)
            else:
                self.send_response(200 if data else 404)
            body = b"<html>Unavailable</html>" if data == "html" else json.dumps(data).encode()
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", "text/html" if data == "html" else "application/json")
            self.send_header("Set-Cookie", "never-forward=yes")
            self.end_headers()
            self.wfile.write(body)

    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=explorer.example.test", "-addext", "subjectAltName=DNS:explorer.example.test",
                    "-keyout", str(key), "-out", str(cert)], stderr=subprocess.PIPE, check=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=str(cert))
    with ExitStack() as stack:
        def serve(*, cleartext=False):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
            if not cleartext:
                server.socket = tls.wrap_socket(server.socket, server_side=True)
            server.seen, server.data = [], records()
            return stack.enter_context(running(server))

        server = serve(cleartext=http)
        if mirror:
            server.mirror = serve()
        stack.enter_context(patch.object(source, "public_ips", return_value=[source.ipaddress.ip_address("127.0.0.1")]))
        stack.enter_context(patch.object(source.ssl, "create_default_context", return_value=client))
        yield server, ("http://127.0.0.1" if http else ORIGIN) + ":" + str(server.server_port)


BTC_ADDRESS = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
BTC_SCRIPT = "8b01df4e368ea28f8dc0423bcf7a4923e3a12d307c875e47a0cfbf90b5c39161"
ADDRESS_API = "/api/usdb/v1/bitcoin/addresses/" + BTC_ADDRESS + "/"


def address_records():
    result = bitcoin_records()
    capabilities = dict(version=1, balance=True, balance_history=True, miner_passes=True,
                        mempool=False, transactions=False, utxos=False)
    result["/api/usdb/v1/overview"].update(bitcoin_address_capabilities=capabilities)
    data = dict(schema_version=source.SCHEMA, network="btc-mainnet", address=BTC_ADDRESS, script_hash=BTC_SCRIPT)
    point = dict(data, btc_height=967961, bitcoin_hash="7"*64, commit="2"*64,
                 balance_sat="123456789", history_floor=967800, balance_floor=967799)
    result[ADDRESS_API + "balance"] = point
    for window in (144, 1008):
        buckets, size, end = [], window//24, point["btc_height"] + 1
        left = max(end-window, point["history_floor"])
        while left < end:
            right = min(end, left+size)
            movement = ((left//size) % 5 - 2) * 120000
            buckets.append(dict(start=left, end=right, changes=1,
                                in_sat=str(max(0, movement)), out_sat=str(max(0, -movement))))
            left = right
        balance = int(point["balance_sat"])
        for row in reversed(buckets):
            row["balance_sat"] = str(balance)
            balance += int(row["out_sat"]) - int(row["in_sat"])
        key = ADDRESS_API + f"history?height=967961&commit={point['commit']}&window={window}"
        result[key] = dict(point, window=window, buckets=buckets)
    rows = [dict(inscription_id=PASS if i == 0 else f"{i:064x}i0", pass_kind="standard", state="active",
                 mint_block_height=964120, latest_event_height=967957-i) for i in range(11)]
    owner = dict(data, btc_height=967957, bitcoin_hash=BTC_HASH, system_state_id=STATE["system_state_id"],
                 snapshot_id=STATE["snapshot_id"], total=11, ever_valid_owner=True)
    pin = ADDRESS_API + "passes?" + HISTORY.split("?")[1]
    result[pin] = result[ADDRESS_API + "passes"] = dict(owner, items=rows[:10], next_cursor="1")
    result[pin + "&cursor=1"] = dict(owner, items=rows[10:])
    result[HISTORY] = {**PROFILE, "pass": dict(PROFILE["pass"], owner_btc_addr=BTC_ADDRESS, owner_script_hash=BTC_SCRIPT)}
    tx = result["/api/usdb/v1/bitcoin/transactions/" + TX[2:] + "?block=" + BTC_HASH]
    tx["outputs"][0]["address"] = tx["inputs"][0]["prevout"]["address"] = BTC_ADDRESS
    return result

def activity_records():
    result = address_records()
    result["/api/usdb/v1/overview"]["bitcoin_address_capabilities"].update(transactions=True, utxos=True, mempool=True)
    data = dict(schema_version=source.SCHEMA, network="btc-mainnet", address=BTC_ADDRESS, script_hash=BTC_SCRIPT,
                btc_height=967967, bitcoin_hash=BTC_TIP, genesis=source.BTC_GENESIS)
    confirmed = dict(confirmed=True, block_height=967957, block_hash=BTC_HASH)
    tx = dict(received_sat="420000", spent_sat="12000", fee_sat="1500")
    rows = [dict(tx, **confirmed, txid=f"{i+10:064x}") for i in range(25)]
    cursor = BTC_TIP + "." + rows[-1]["txid"]
    result[ADDRESS_API+"transactions"] = dict(data, kind="transactions", items=rows, next_cursor=cursor)
    result[ADDRESS_API+"transactions?cursor="+cursor] = dict(data, kind="transactions", items=[])
    result[ADDRESS_API+"utxos"] = dict(data, kind="utxos", items=[
        dict(txid=rows[0]["txid"], vout=1, value_sat="420000", **confirmed),
        dict(txid="a"*64, vout=0, value_sat="50000", confirmed=False)])
    result[ADDRESS_API+"mempool"] = dict(data, kind="mempool", limited=True, items=[
        dict(tx, txid=f"{i+100:064x}", confirmed=False, received_sat="0") for i in range(50)])
    return result
