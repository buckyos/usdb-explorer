"""Explorer Worker contract tests. All integration traffic stays on loopback."""

from base64 import b64decode
from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from urllib.parse import urlencode
from unittest.mock import Mock, patch

from common.explorer_client import (
    ADDRESS, BLOCK, HASH, HEAD, HOST, INSTANCE, NETWORK, POLICY, ROOT, TX, ZONE,
    ACCOUNTS, RANKED, RANK_CURSOR, ADDRESS_CALLS, CALLS, TX_CALLS, TRACE, CALL, CALL_CURSOR,
    ADDRESS_CURSOR, BTC_HASH, ECONOMICS, HISTORY, PASS, PROFILE, REPORT, STATE, TRANSFER, TX_CURSOR,
    CANDIDATES, PASSES, PINNED, LAST, LAST_PAGE, ANCHORS, BTC_API, BTC_PAGE, EVENTS, EVENT_PAGE,
    TRENDS, trend_sample, bitcoin_records, address_records, activity_records, ADDRESS_API, BTC_ADDRESS, cookie, local_tls, running, source,
)
import favorites
import main as worker
import source_manager

PREFIX = source.PREFIX
PUBLIC = "https://public.example.test/preview/"
OVERVIEW = "/api/usdb/v1/overview"


class PolicyTest(unittest.TestCase):
    def test_collection_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            def store(instance=INSTANCE, **changes):
                return favorites.Favorites(directory, {**POLICY, **changes}, instance)

            expiry = time.time() + 60
            record = dict(kind="pass", id=PASS, label="我的矿工证", note="测试")
            data = dict(version=1, items=[record], revision=0)
            saved = store().access(expiry, data)
            self.assertEqual(saved["revision"], 1)
            self.assertEqual(store().access(expiry), saved)
            for other in (store("other"), store(owner="bob"), store(zone_id="did:bns:other"),
                          *(store(network={**NETWORK, k: "other"}) for k in ("bundle_id", "chain_id", "genesis_hash"))):
                self.assertEqual(other.access(expiry)["items"], [])
            with self.assertRaisesRegex(source.Fault, "FAVORITES_CONFLICT"):
                store().access(expiry, data)
            with self.assertRaisesRegex(source.Fault, "LOGIN_REQUIRED"):
                store().access(0, saved)
            with self.assertRaisesRegex(source.Fault, "FAVORITES_UNAVAILABLE"):
                favorites.Favorites(None, POLICY, INSTANCE).access(expiry)
            path, = Path(directory).glob("explorer-favorites/*.json")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            future = json.dumps(dict(saved, version=2))
            path.write_text(future)
            for replacement in (None, saved):
                with self.assertRaisesRegex(source.Fault, "FAVORITES_INVALID_STORE"):
                    store().access(expiry, replacement)
                self.assertEqual(path.read_text(), future)
            # Simulate a clean installation after the platform removes App data.
            path.unlink()
            self.assertEqual(store().access(expiry)["items"], [])

    def test_private_schema(self):
        item = dict(kind="address", id=ADDRESS, label="X", note="test")
        valid = dict(version=1, revision=1, items=[item])
        for invalid in (dict(valid, version=True), dict(valid, revision=-1), dict(valid, revision=1.0),
                        dict(valid, token="x"), dict(valid, items=[item, item]),
                        dict(valid, items=[dict(item, id=f"0x{i:040x}") for i in range(201)]),
                        *(dict(valid, items=[dict(item, **changes)]) for changes in (
                            dict(kind="pass"), dict(kind="pass", id="f"*64 + "i4294967296"),
                            dict(id=ADDRESS.upper()), dict(id="invalid"), dict(note="a"*161),
                            dict(label="a"*41), dict(label="bad\nlabel"), dict(extra="x")))):
            with self.assertRaisesRegex(source.Fault, "INVALID_FAVORITES"):
                favorites.decode(json.dumps(invalid).encode())

    def test_runtime(self):
        env = dict(BUCKYOS_ZONE_CONFIG=json.dumps(dict(zone_document=json.dumps(
            {"hostname": ZONE, "id": POLICY["zone_id"]}))), BUCKYOS_OWNER_USER_ID="alice",
            BUCKYOS_APP_DID="did:bns:usdbexplorer.alice", BUCKYOS_APP_INSTANCE_ID=INSTANCE)
        self.assertEqual(worker.runtime(env, POLICY), INSTANCE)
        for key in ("BUCKYOS_APP_DID", "BUCKYOS_APP_INSTANCE_ID", "BUCKYOS_OWNER_USER_ID"):
            with self.assertRaisesRegex(source.Fault, "INSTANCE_MISMATCH"):
                worker.runtime({**env, key: "other"}, POLICY)
        for key in ("zone_id", "zone"):
            with self.assertRaisesRegex(source.Fault, "INSTANCE_MISMATCH"):
                worker.runtime(env, {**POLICY, key: "other"})

    def test_managed_source_ports(self):
        # Exercise the production policy without the loopback server's ephemeral test port.
        for base, ports in (("http://192.168.20.11", (80, 8080, 28080, 38080)),
                            ("https://explorer.example.test", (443, 8443, 28443, 38443))):
            self.assertEqual(source_manager.endpoint(base, ZONE)[1], ports[0])
            for port in ports:
                with self.subTest(base=base, port=port):
                    self.assertEqual(source_manager.endpoint(f"{base}:{port}", ZONE)[1], port)
        for value in ("http://192.168.20.11:28041", "http://127.0.0.1:28443",
                      "https://explorer.example.test:28080", "https://[::1]:8545"):
            with self.subTest(origin=value), self.assertRaisesRegex(source.Fault, "SOURCE_PORT"):
                source_manager.endpoint(value, ZONE)

    def test_bitcoin_activity_contract(self):
        samples = activity_records()
        client = source.Source(POLICY)
        samples[OVERVIEW]["explorer"] = {"status": "unavailable"}
        client.fetch = samples.__getitem__
        for op, kind in source.ACTIVITY_OPS.items():
            target = PREFIX + op + "?address=" + BTC_ADDRESS
            data = samples[ADDRESS_API+kind]
            self.assertEqual(client.read(target), data)
            for suffix in ("&limit=100", "&cursor=1", "&url=https://private.invalid"):
                with self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                    source.request_path(target+suffix)
            args = source.request_path(target)
            row = data["items"][0]
            for patch in (dict(items=[row, row]), dict(items=None), dict(genesis="1"*64), dict(kind="balance"),
                          dict(items=[dict(row, confirmed="false")]), dict(items=[dict(row, block_hash="0"*64,
                               block_height=data["btc_height"])]), dict(next_cursor="bogus"),
                          dict(items=[dict(row, received_sat="-1", value_sat="-1")])):
                with self.assertRaises(source.Fault):
                    source.address_page(*args, dict(data, **patch), NETWORK)
            if kind == "transactions":
                path = target + "&cursor=" + data["next_cursor"]
                self.assertEqual(client.read(path)["items"], [])
                with self.assertRaisesRegex(source.Fault, "STATE_CHANGED"):
                    source.address_page(*source.request_path(path), dict(data, bitcoin_hash="5"*64), NETWORK)

    def test_bitcoin_address_contract(self):
        samples = address_records()
        unique = "btc-balance?address=" + BTC_ADDRESS
        for suffix in ("&address=test", "&height=0", "/history", "&script=abc"):
            with self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + unique + suffix)
        for op in ("btc-owner?address=" + BTC_ADDRESS + "&cursor=1",
                   "btc-history?address=" + BTC_ADDRESS + "&height=99&commit=" + BTC_HASH + "&window=500",
                   "btc-balance?address=tb1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs"):
            with self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + op)
        client = source.Source(POLICY)
        client.fetch = Mock(return_value=HEAD)
        with self.assertRaisesRegex(source.Fault, "ADDRESS_DISABLED"):
            client.read(PREFIX + unique)
        self.assertEqual(client.fetch.call_count, 1)
        client = source.Source(POLICY)
        samples["/api/usdb/v1/overview"]["explorer"] = {"status": "unavailable"}
        client.fetch = samples.__getitem__
        for key, data in samples.items():
            if not key.startswith(ADDRESS_API):
                continue
            kind, _, params = key[len(ADDRESS_API):].partition("?")
            op = dict(balance="btc-balance", history="btc-history", passes="btc-owner")[kind]
            target = PREFIX + op + "?address=" + BTC_ADDRESS + ("&" + params if params else "")
            self.assertEqual(client.read(target), data)
            args = source.request_path(target)
            self.assertEqual(source.address_page(*args, dict(data, private="secret"), NETWORK), data)
            bad = [dict(data, address="another"), dict(data, network="btc-testnet")]
            if kind == "history":
                bad += [dict(data, buckets=data["buckets"][1:]), dict(data, commit="a"*64),
                        dict(data, buckets=[dict(data["buckets"][0], in_sat="999999999")] + data["buckets"][1:])]
            elif kind == "passes":
                bad += [dict(data, total=0), dict(data, ever_valid_owner=1), dict(data, items=[])]
            else:
                bad += [dict(data, balance_sat=0), dict(data, balance_sat="2100000000000001")]
            for invalid in bad:
                with self.assertRaises(source.Fault):
                    source.address_page(*args, invalid, NETWORK)

    def test_bitcoin_stats_contract(self):
        for params in ("?target=1", "?cursor=5", "?mode=conservative", "?block=" + BTC_HASH, "?"):
            with self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + "btc-stats" + params)
        for version in (None, True, 2, "1"):
            result = source.overview(dict(HEAD, bitcoin_version=1, bitcoin_stats_version=version), NETWORK)
            self.assertNotIn("bitcoin_stats_version", result)
        self.assertNotIn("bitcoin_stats_version", source.overview(dict(HEAD, bitcoin_stats_version=1), NETWORK))
        args = source.request_path(PREFIX + "btc-stats")
        sample = bitcoin_records()[args[2]]
        self.assertEqual(source.core_page(*args, sample, NETWORK), sample)
        pool = sample["mempool"]
        for change in (
                dict(bitcoin_stats_version=True), dict(genesis=BTC_HASH), dict(next_cursor="25"),
                dict(mempool=dict(pool, transactions=0)), dict(mempool=dict(pool, status="loading")),
                dict(mempool=dict(pool, total_fee_sats="2100000000000001")),
                dict(mempool=dict(pool, vbytes=2**53)), dict(mempool=dict(pool, min_sat_kvb=0)),
                dict(mining=dict(window=120, difficulty="NaN")), dict(mining=dict(window=30)),
                dict(mining=dict(window=120, hashes_per_second="1e30")),
                dict(fees=sample["fees"][::-1]), dict(fees=sample["fees"][:2]),
                dict(fees=[dict(target=2, blocks=2)] + sample["fees"][1:]),
                dict(fees=[dict(target=2, blocks=2, sat_kvb="-1")] + sample["fees"][1:])):
            with self.subTest(change=change), self.assertRaises(source.Fault):
                source.core_page(*args, dict(sample, **change), NETWORK)
        partial = dict(sample, mempool=dict(status="loading"), mining=dict(window=120))
        self.assertEqual(source.core_page(*args, partial, NETWORK), partial)

    def test_bitcoin_browse_contract(self):
        for path in ("btc-block?ref=01", "btc-block?ref=1&cursor=" + BTC_HASH + ".25",
                     "btc-blocks?cursor=" + BTC_HASH + ".8.10", "btc-blocks?cursor=" + BTC_HASH + ".10.1",
                     "btc-tx?ref=" + HASH, "btc-tx?ref=" + BTC_HASH + "&cursor=" + BTC_HASH + ".25",
                     "btc-tx?ref=" + BTC_HASH + "&block=" + BTC_HASH + "&cursor=" + BTC_HASH + "." + TX[2:] + ".25",
                     "btc-status?url=local", "btc-status?block=" + BTC_HASH, "btc-status?cursor=1"):
            with self.subTest(path=path), self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + path)
        for version in (None, True, 2, "1"):
            self.assertNotIn("bitcoin_version", source.overview(dict(HEAD, bitcoin_version=version), NETWORK))
        sample = dict(schema_version=source.SCHEMA, updated_at=HEAD["updated_at"], bitcoin_version=1,
                      network="btc-mainnet", genesis=source.BTC_GENESIS, tip=dict(height=1, hash=BTC_HASH))
        head = dict(height=1, hash=BTC_HASH, previousblockhash=source.BTC_GENESIS, time=12345, nTx=1, confirmations=1)
        genesis = dict(height=0, hash=source.BTC_GENESIS, time=123, nTx=1, confirmations=2)
        page = dict(sample, items=[head, genesis])
        read = lambda target, body: source.core_page(*source.request_path(PREFIX + target), body, NETWORK)
        self.assertEqual(read("btc-blocks", page)["items"], page["items"])
        for change in (dict(network="regtest"), dict(genesis=BTC_HASH), dict(next_cursor="x"),
                       dict(items=[head]), dict(items=[head, dict(genesis, confirmations=1)]),
                       dict(items=[dict(head, previousblockhash=TX[2:]), genesis])):
            with self.assertRaises(source.Fault):
                read("btc-blocks", dict(page, **change))
        block = dict(sample, header=head, size=250, weight=990, offset=0, txids=[TX[2:]])
        self.assertEqual(read("btc-block?ref=1", block)["txids"], [TX[2:]])
        for change in (dict(offset=True), dict(header=dict(head, nTx=2)), dict(weight=1001),
                       dict(txids=[]), dict(header=dict(head, nTx=2), txids=[TX[2:]]*2)):
            with self.assertRaises(source.Fault):
                read("btc-block?ref=1", dict(block, **change))
        tx = dict(block, txid=TX[2:], vsize=248, input_count=1, output_count=1, coinbase=False,
                  output_sats="26", fee_sats="1", inputs=[dict(index=0, txid=HASH[2:], vout=0,
                  prevout=dict(type="pubkeyhash", value_sats="27", hex="PRIVATE"))],
                  outputs=[dict(index=0, value_sats="26", type="pubkeyhash", hex="PRIVATE")], hex="PRIVATE")
        path = "btc-tx?ref=" + TX[2:] + "&block=" + BTC_HASH
        self.assertNotIn("PRIVATE", json.dumps(read(path, tx)))
        for change in (dict(txid=HASH[2:]), dict(output_sats=26), dict(fee_sats="0"),
                       dict(input_count=2), dict(outputs=[dict(index=1, value_sats="26", type="pubkeyhash")])):
            with self.assertRaises(source.Fault):
                read(path, dict(tx, **change))
        more = dict(tx, offset=25, inputs=[], output_count=26, output_sats="52",
                    outputs=[dict(index=25, value_sats="2", type="pubkeyhash")])
        cursor = BTC_HASH + "." + TX[2:] + ".25"
        self.assertEqual(read(path + "&cursor=" + cursor, more)["offset"], 25)

    def test_approved_origin(self):
        self.assertEqual(source.origin("https://explorer.example.test:28443"), ("explorer.example.test", 28443))
        for value in ("https://user@demo.example.test",
                      "http://one.example", "https://one.example/path", "https://one.example?x=1",
                      "https://one.example#fragment", "https://one.example:0"):
            with self.subTest(origin=value), self.assertRaises((source.Fault, ValueError)):
                source.origin(value)
        for ip in ("10.0.0.1", "127.0.0.1", "::1", "::ffff:127.0.0.1", "169.254.169.254", "ff02::1"):
            replies = [(0, 0, 0, "", ("1.1.1.1", 443)), (0, 0, 0, "", (ip, 443))]
            with patch.object(socket, "getaddrinfo", return_value=replies), self.assertRaises(source.Fault):
                source.public_ips("example.test", 443)

    def test_numeric_source_policy(self):
        for host in ("10.0.0.1", "172.16.0.1", "172.31.255.254", "192.168.1.1", "127.0.0.1",
                     "127.2.3.4", "[::1]", "[fd42::a]", "[fc00::1]"):
            with self.subTest(host=host):
                self.assertEqual(source.origin("http://" + host), (host.strip("[]"), 80))
                self.assertEqual(source.origin("https://" + host + ":28443"), (host.strip("[]"), 28443))
                with self.assertRaises(source.Fault):
                    source.directory(dict(POLICY, public_base="https://" + host + "/"))
        self.assertEqual(source.origin("https://1.1.1.1"), ("1.1.1.1", 443))
        self.assertEqual(source.origin("https://[2606:4700:4700::1111]"), ("2606:4700:4700::1111", 443))
        for host in ("1.1.1.1", "172.15.1.1", "172.32.0.1", "192.169.1.1", "10.example.test", "localhost",
                     "localhost.local", "example.test", "0.0.0.0", "127.1", "2130706433", "0x7f000001",
                     "127.00.0.1", "100.64.1.1", "169.254.169.254", "192.0.2.1", "224.0.0.1",
                     "255.255.255.255", "[::]", "[fe80::1]", "[fd42::1%25eth0]", "[::ffff:7f00:1]",
                     "[2606:4700:4700::1111]", "user@127.0.0.1", "127.0.0.1:0", "10.0.0.1:65536",
                     "127.0.0.1/rpc", "127.0.0.1?", "127.0.0.1#fragment", "127.0.0.1:"):
            with self.subTest(host=host), self.assertRaisesRegex(source.Fault, "INVALID_ORIGIN"):
                source.directory(dict(POLICY, mirrors={"lan": "http://" + host}))
        for host in ("example.test", "169.254.169.254", "1.1.1.1", "::ffff:7f00:1"):
            with self.subTest(host=host), patch.object(socket, "socket") as sock:
                with self.assertRaisesRegex(source.Fault, "SOURCE_DENIED"):
                    source.fetch(host, 80, "/api/usdb/v1/overview", "http")
                sock.assert_not_called()

    def test_release_directory(self):
        self.assertEqual(source.directory(POLICY), {"default": POLICY["origin"]})
        address = "https://west.example.test"
        policy = dict(POLICY, public_base=PUBLIC, mirrors={"west": address})
        self.assertEqual(source.directory(policy)["west"], address)
        for bad in (dict(classic=True), dict(classic="true", public_base=PUBLIC), dict(faucet=True, public_base=PUBLIC),
                    dict(classic=True, faucet=True, public_base=PUBLIC, network={"bundle_id": "usdb-mainnet-v1"})):
            with self.assertRaises(source.Fault):
                source.directory(dict(POLICY, **bad))
        for mirrors in ({"default": address}, {"bad/id": address}, {"a": "http://other.test"},
                        {"west": address, "east": address + ":443"}, {"west": POLICY["origin"]}, [],
                        {f"n{i}": f"https://node{i}.test" for i in range(4)}):
            with self.subTest(mirrors=mirrors), self.assertRaises(source.Fault):
                source.directory(dict(policy, mirrors=mirrors))
        for base in (PUBLIC[:-1], PUBLIC + "../", PUBLIC + "//", PUBLIC + "?token=a", PUBLIC + "#/saved",
                     "https://user@public.test/", "http://public.test/", "https://10.0.0.1/",
                     "https://public.test:443/", "https://private.local/", "https://" + HOST + "/", "https://" + ZONE + "/"):
            with self.subTest(base=base), self.assertRaises(source.Fault):
                source.directory(dict(policy, public_base=base))

    def test_targets(self):
        for path in ("overview?foo=1", "blocks?type=invalid", "transactions?filter=pending",
                     "transaction?hash=" + TX + "&url=x", "block?ref=-1", "block?ref=00", "block?ref=1?",
                     "block?ref=" + str(2**64), "../rpc", "%2f", "address?address=" + ADDRESS + "#"):
            with self.subTest(path=path), self.assertRaises(source.Fault):
                source.request_path(PREFIX + path)
        self.assertEqual(source.request_path(PREFIX + "block?ref=0")[-1], "/api/v2/blocks/0")

    def test_verify_hub_binding(self):
        with patch.object(http.client, "HTTPConnection") as connection, patch.object(worker.secrets, "randbelow", return_value=42):
            verifier = worker.VerifyHub("gateway")
            reply = connection.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b'{"sys":[42],"result":true}'
            self.assertTrue(verifier("test-token", INSTANCE))
            request = connection.return_value.request.call_args.args
            self.assertEqual(request[:2], ("POST", "/kapi/verify-hub"))
            self.assertEqual(json.loads(request[2])["params"]["expected_target"],
                             {"kind": "app", "app_instance_id": INSTANCE})
            reply.read.return_value = b'{"sys":[99],"result":true}'
            with self.assertRaisesRegex(source.Fault, "AUTH_UNAVAILABLE"):
                verifier("token", INSTANCE)
            reply.read.return_value = b'{"sys":[42],"result":true,"error":"failed"}'
            self.assertFalse(verifier("token", INSTANCE))

    def test_candidate_snapshot_and_order(self):
        path = lambda url: source.request_path(PREFIX + "passes" + url[len(PASSES):])[2]
        for url in (PASSES, PASSES + "?height=967957", PINNED, LAST):
            self.assertEqual(path(url), url)
        for url in ("?state=" + "0"*64, "?cursor=x", "?height=-1", "?height=1&height=1", "?height=4294967296",
                    "?height=1&state=" + "1"*64 + "&cursor=" + "a"*4097, "?limit=100"):
            with self.assertRaises(source.Fault):
                path(PASSES + url)
        self.assertEqual(source.candidate_page(LAST_PAGE, LAST, POLICY)["items"][0]["effective_energy"], "500")
        empty = dict(CANDIDATES, total="0", items=[], next_cursor=None)
        self.assertEqual(source.candidate_page(empty, PINNED, POLICY)["items"], [])
        item = PROFILE["pass"]
        for changes in (dict(items=[item, item]), dict(items=[dict(item, state="burned")]),
                        dict(items=[dict(item, pass_kind="collab")]), dict(items=[dict(item, level=256)]),
                        dict(items=[dict(item, raw_energy=str(2**128))]), dict(items=[dict(item, difficulty_factor_bps=10001)]),
                        dict(items=CANDIDATES["items"][::-1]), dict(items=[item, dict(item, pass_id="0"*64+"i0")]),
                        dict(items=[]), dict(next_cursor=None), dict(selection_rule="other"),
                        dict(external_state=dict(PROFILE["external_state"], system_state_id="4"*64))):
            with self.assertRaises(source.Fault):
                source.candidate_page(dict(CANDIDATES, **changes), PINNED, POLICY)
        with self.assertRaises(source.Fault):
            source.candidate_page(CANDIDATES, LAST, POLICY)

    def test_miner_relationships(self):
        data = dict(PROFILE, **{"pass": dict(PROFILE["pass"], pass_kind="collab", state="consumed")},
                    inscription=dict(PROFILE["inscription"], pass_kind="collab", state="consumed",
                                     leader_pass_id="7"*64+"i0", leader_btc_addr="bc1qleader"))
        self.assertEqual(source.pass_detail(data, PASS, HISTORY, POLICY)["inscription"], data["inscription"])
        for changes in (dict(prev=[PASS]*101), dict(prev=["bad"]), dict(leader_pass_id="not-a-pass")):
            with self.assertRaises(source.Fault):
                source.pass_detail(dict(data, inscription=dict(data["inscription"], **changes)), PASS, HISTORY, POLICY)

    def test_transaction_allocations(self):
        def read(**changes):
            return source.economics(dict(schema_version=source.SCHEMA, economics=dict(REPORT, **changes)), HASH, POLICY)["economics"]
        tx = REPORT["transactions"][0]
        self.assertEqual(read(transactions=[dict(tx, status=0, private="hidden")])["transactions"], [dict(tx, status=0)])
        for changes in (dict(gas_used="1"), dict(status=2), dict(dao_fee_atoms="1"), dict(fee_route="miner_only"),
                        dict(effective_gas_price_atoms=str(2**256)), dict(fee_route="other")):
            with self.assertRaises(source.Fault):
                read(transactions=[dict(tx, **changes)])
        for changes in (dict(amounts=dict(REPORT["amounts"], issued_after_atoms="0")),
                        dict(transactions=[]), dict(transactions=[tx, tx]), dict(dividend="0x"+"0"*40),
                        dict(versions=dict(REPORT["versions"], feeSplitPolicyVersion=0))):
            with self.assertRaises(source.Fault):
                read(**changes)
        zero = dict(REPORT["amounts"], fees_atoms="0", miner_fees_atoms="0", dao_fees_atoms="0")
        self.assertEqual(read(transactions=[], amounts=zero)["transactions"], [])

    def test_trend_projection(self):
        self.assertEqual(source.request_path(PREFIX + "trends")[-1], TRENDS)
        for suffix in ("?limit=120", "?height=1", "/1", "?", "?cursor=abc"):
            with self.assertRaises(source.Fault):
                source.request_path(PREFIX + "trends" + suffix)

        def read(data):
            return source.trend_page(data, HEAD["chain"], HEAD["explorer"], NETWORK)

        self.assertEqual(read(trend_sample())["items"][0]["amounts"], REPORT["amounts"])
        self.assertEqual(read(trend_sample(1))["status"], "collecting")
        for invalid in (dict(height="154516"), dict(timestamp=1), dict(timestamp=HEAD["chain"]["timestamp"]),
                        dict(hash=TX), dict(parent_hash=HASH), dict(transactions=True), dict(failed=3),
                        dict(gas_used="-1"), dict(transactions=0), dict(amounts=REPORT["amounts"])):
            data = trend_sample(3)
            data["items"][1].update(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(source.Fault):
                read(data)
        for key in REPORT["amounts"]:
            data = trend_sample(3)
            data["items"][0]["amounts"][key] = "999"
            with self.assertRaises(source.Fault):
                read(data)
        for data in (trend_sample(0), trend_sample(121), dict(trend_sample(1), status="ready"),
                     dict(trend_sample(1), status="partial", issue="unexpected")):
            with self.assertRaises(source.Fault):
                read(data)
        data = trend_sample(3)
        with self.assertRaisesRegex(source.Fault, "RECHECK_HEAD"):
            source.trend_page(data, dict(HEAD["chain"], height="154515"), HEAD["explorer"], NETWORK)
        data["items"][0]["hash"] = TX
        with self.assertRaisesRegex(source.Fault, "CHAIN_CONFLICT"):
            read(data)

    def test_chain_routes_and_continuations(self):
        for operation, target in (("accounts", ACCOUNTS), ("internal-transactions", CALLS),
                                  ("address-internal-transactions?address=" + ADDRESS, ADDRESS_CALLS),
                                  ("transaction-internal-transactions?hash=" + TX, TX_CALLS)):
            self.assertEqual(source.request_path(PREFIX + operation)[2], target)
            query = urlencode(RANK_CURSOR if operation == "accounts" else CALL_CURSOR)
            self.assertEqual(source.request_path(PREFIX + operation + ("&" if "?" in operation else "?") + query)[2],
                             target + "?" + query)
        for operation in ("accounts?sort=balance", "accounts?" + urlencode(CALL_CURSOR),
                          "accounts?" + urlencode(dict(RANK_CURSOR, hash=TX)),
                          "accounts?" + urlencode(dict(RANK_CURSOR, fetched_coin_balance=str(2**256))),
                          "internal-transactions?" + urlencode(dict(CALL_CURSOR, index="-1")),
                          "internal-transactions?" + urlencode(dict(CALL_CURSOR, transaction_hash=TX)),
                          "internal-transactions?filter=to", "address-internal-transactions?address=" + HASH,
                          "transaction-internal-transactions?hash=" + ADDRESS, "transaction-internal-transactions",
                          "address-internal-transactions?address=" + ADDRESS + "&address=" + ADDRESS):
            with self.subTest(operation=operation), self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + operation)
        legacy = {k: v for k, v in RANK_CURSOR.items() if k != "transactions_count"}
        self.assertEqual(source.request_path(PREFIX + "accounts?" + urlencode(legacy))[2], ACCOUNTS + "?" + urlencode(legacy))
        self.assertEqual(source.cursor("accounts", dict(RANK_CURSOR, transactions_count=None))["transactions_count"], "")

    def test_account_order_and_cursor_binding(self):
        def rank(items, next_page_params=None, path=ACCOUNTS):
            return source.blockchain_list("accounts", "", path, dict(items=items, next_page_params=next_page_params))
        self.assertEqual(rank(RANKED, RANK_CURSOR)["items"][0]["transactions_count"], "9007199254740993")
        self.assertFalse(rank([])["items"])
        for items in (RANKED[::-1], RANKED[:1] + RANKED[:1], [RANKED[2], RANKED[1]], [dict(RANKED[0], coin_balance="-1")],
                      [dict(RANKED[0], transactions_count=False)], [dict(RANKED[0], is_contract=1)]):
            with self.assertRaises(source.Fault):
                rank(items)
        for changes in (dict(hash=ADDRESS), dict(fetched_coin_balance="3"), dict(items_count=5), dict(transactions_count=7)):
            with self.assertRaises(source.Fault):
                rank(RANKED, dict(RANK_CURSOR, **changes))
        with self.assertRaises(source.Fault):
            rank(RANKED, path=ACCOUNTS + "?" + urlencode(RANK_CURSOR))

    def test_internal_identity_order_and_subject(self):
        def calls(items, op="internal-transactions", value="", next_page_params=None):
            return source.blockchain_list(op, value, CALLS, dict(items=items, next_page_params=next_page_params))
        self.assertEqual([r["index"] for r in calls(TRACE)["items"]], ["3", "2", "1"])
        unknown = [dict(row, transaction_index=None) for row in TRACE]
        self.assertEqual(len(calls(unknown)["items"]), 3)
        with self.assertRaises(source.Fault):
            calls(unknown[::-1])
        with self.assertRaises(source.Fault):
            source.blockchain_list("internal-transactions", "", CALLS + "?" + urlencode(CALL_CURSOR),
                                   dict(items=[unknown[1]], next_page_params=dict(CALL_CURSOR, items_count=3)))
        self.assertEqual(len(calls(TRACE[::-1], "transaction-internal-transactions", TX)["items"]), 3)
        self.assertEqual(len(calls([TRACE[1]], "address-internal-transactions", RANKED[2]["hash"])["items"]), 1)
        for items in ([CALL, CALL], TRACE[::-1], [dict(CALL, index=-1)], [dict(CALL, transaction_hash=ADDRESS)],
                      [dict(TRACE[0], transaction_hash=HASH), CALL], [dict(CALL, type="other")], [dict(CALL, success=0)], [dict(CALL, error="failed")],
                      [dict(CALL, value=str(2**256))], [dict(TRACE[0], transaction_index=1), CALL]):
            with self.assertRaises(source.Fault):
                calls(items)
        for op, value in (("address-internal-transactions", "0x"+"0"*40), ("transaction-internal-transactions", HASH)):
            with self.assertRaises(source.Fault):
                calls([CALL], op, value)
        with self.assertRaises(source.Fault):
            calls(TRACE[:2], next_page_params=dict(CALL_CURSOR, index=1))

    def test_paging_boundaries(self):
        for path in ("blocks?items_count=1", "blocks?block_number=1&items_count=0",
                     "transactions?block_number=1&items_count=1&index=0&filter=pending",
                     "blocks?block_number=1&block_number=2&items_count=1",
                     "address-transactions?address=" + ADDRESS + "&" + urlencode({**ADDRESS_CURSOR, "fee": -1}),
                     "block-transactions?ref=123", "economics?ref=123", "pass?id=" + PASS + "&height=1",
                     "pass?id=" + PASS + "&state=" + STATE["system_state_id"],
                     "pass?id=" + PASS + "&height=967957&state=" + HASH):
            with self.subTest(path=path), self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + path)
        for operation in ("transactions", "block-transactions"):
            ref = "ref=" + HASH + "&" if operation == "block-transactions" else ""
            _, _, path = source.request_path(PREFIX + operation + "?" + ref + urlencode(TX_CURSOR))
            self.assertTrue(path.endswith(urlencode(TX_CURSOR)))
        self.assertEqual(source.cursor("address-transactions", ADDRESS_CURSOR)["value"], TRANSFER["value"])

    def test_reject_bad_historical_evidence(self):
        for changes in ({"block_hash": TX}, {"block_number": "0"}, {"status": "pending"},
                        {"selector": dict(REPORT["selector"], activation_registry_id="0"*64)},
                        {"amounts": dict(REPORT["amounts"], fees_atoms="0")}):
            report = dict(schema_version=source.SCHEMA, economics={**REPORT, **changes})
            with self.assertRaises(source.Fault):
                source.economics(report, HASH, POLICY)
        for field, value in (("system_state_id", "7"*64), ("activation_registry_id", "0"*64),
                             ("btc_height", 967958), ("stable_block_hash", HASH)):
            invalid = dict(PROFILE, external_state={**PROFILE["external_state"], field: value})
            with self.assertRaises(source.Fault):
                source.pass_detail(invalid, PASS, HISTORY, POLICY)

    def test_bad_data(self):
        with self.assertRaises(ValueError):
            source.parse('{"height":"0","height":"1"}')
        for value in (True, -1, 1.1, "00", str(2**256)):
            with self.assertRaises(source.Fault):
                source.decimal(value, 256)
        for invalid in ({"schema_version": "v2"}, {"network": {**NETWORK, "chain_id": 1}},
                        {"indexer": {**HEAD["indexer"], "query_ready": False}},
                        {"explorer": {**HEAD["explorer"], "hash": TX}}):
            with self.assertRaises(source.Fault):
                source.overview({**HEAD, **invalid}, NETWORK)

    def test_reverse_bindings(self):
        for path in ("bitcoin?ref=4294967296", "bitcoin?ref=10&cursor=x", "bitcoin?ref=" + HASH,
                     "bitcoin?ref=" + BTC_HASH + "&height=8", "history?id=" + PASS,
                     "history?id=" + PASS + "&height=100&state=" + "1"*64 + "&cursor=-1"):
            with self.assertRaisesRegex(source.Fault, "INVALID_QUERY"):
                source.request_path(PREFIX + path)
        for invalid in (dict(references="2"), dict(first="1"), dict(next_cursor="1"),
                        dict(header=dict(BTC_PAGE["header"], hash="2"*64)),
                        dict(items=[dict(BTC_PAGE["items"][0], age=2)] + BTC_PAGE["items"][1:])):
            with self.assertRaises(source.Fault):
                source.bitcoin_page({**BTC_PAGE, **invalid}, BTC_HASH, BTC_API + BTC_HASH, NETWORK)
        with self.assertRaises(source.Fault):
            source.event_page(dict(EVENT_PAGE, items=list(reversed(EVENT_PAGE["items"]))), PASS, EVENTS, NETWORK)
        wrong = dict(ANCHORS, latest=dict(ANCHORS["latest"], hash=TX))
        result = source.overview(dict(HEAD, anchors=wrong), NETWORK)
        self.assertEqual(result["anchors"]["status"], "unavailable")
        self.assertEqual(result["chain"], HEAD["chain"])

    def test_empty_pending_failed_and_created(self):
        pending = source.record("transaction", dict(TRANSFER, block_number=None, timestamp=None,
                                                    status=None, fee={"type": "maximum", "value": "1"}))
        self.assertIsNone(pending["fee"])
        self.assertIsNone(pending["block_number"])
        failed = source.record("transaction", dict(TRANSFER, status="error"))
        self.assertEqual(failed["fee"], TRANSFER["fee"])
        created = source.record("transaction", dict(TRANSFER, to=None, created_contract={"hash": ADDRESS}))
        self.assertEqual(created["created_contract"]["hash"], ADDRESS)
        self.assertIsNone(source.record("address", {"hash": ADDRESS})["coin_balance"])
        self.assertEqual(source.record("address", {"hash": ADDRESS, "coin_balance": 0})["coin_balance"], "0")
        with self.assertRaises(source.Fault):
            source.record("transaction", dict(TRANSFER, block_number=None))
        with self.assertRaises(source.Fault):
            source.pass_detail(dict(PROFILE, inscription=dict(PROFILE["inscription"], state="consumed")),
                               PASS, HISTORY, POLICY)

    def test_inflight_read_cannot_cross_identity_failure(self):
        client = source.Source(POLICY)

        def fixture(*_):
            with patch.object(source, "fetch", return_value={**HEAD, "network": {}}):
                with self.assertRaisesRegex(source.Fault, "NETWORK_MISMATCH"):
                    client.read(PREFIX + "overview")
            return {"items": [BLOCK]}

        with patch.object(source, "fetch", return_value=HEAD):
            client.read(PREFIX + "overview")
        with patch.object(source, "fetch", side_effect=fixture), self.assertRaisesRegex(source.Fault, "RECHECK_HEAD"):
            client.read(PREFIX + "blocks")


@unittest.skipUnless(os.environ.get("EXPLORER_WORKER_INTEGRATION") == "1", "opt in to local TLS tests")
class IntegrationTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        multiple = self._testMethodName in ("test_directory", "test_network_and_links", "test_bitcoin_browser")
        http = self._testMethodName in ("test_http_transport", "test_network_and_links")
        managed = self._testMethodName.startswith("test_owner_source")
        self.upstream, self.origin = stack.enter_context(local_tls(tmp, mirror=multiple or managed, http=http or managed))
        if managed:
            self.custom, self.endpoint = self.upstream, self.origin
            self.upstream = self.custom.mirror
            self.origin = POLICY["origin"] + ":" + str(self.upstream.server_port)
            stack.enter_context(patch.dict(source_manager.PORTS, http=(self.custom.server_port, 28080)))
        policy = dict(POLICY, origin=self.origin)
        if multiple:
            self.mirror = self.upstream.mirror
            self.west = POLICY["origin"] + ":" + str(self.mirror.server_port)
            policy.update(mirrors={"west": self.west}, public_base=PUBLIC, classic=True, faucet=True)
        self.verify = Mock(return_value=True)
        (tmp / "index.html").write_text("Explorer")
        web = ROOT / "web/dist-buckyos"
        server = worker.create(("127.0.0.1", 0), policy,
                               INSTANCE, self.verify, web if web.is_dir() else tmp, tmp / "private")
        (tmp / "private").mkdir()
        self.app = stack.enter_context(running(server))
        self.cookie = cookie()

    def call(self, path="overview", method="GET", headers=None, body=None):
        target = path if path.startswith("/") else PREFIX + path
        defaults = {"Host": HOST, "Cookie": worker.SESSION + self.cookie}
        conn = http.client.HTTPConnection(*self.app.server_address, timeout=5)
        try:
            conn.request(method, target, body=body, headers={**defaults, **(headers or {})})
            response = conn.getresponse()
            self.assertIsNone(response.getheader("Set-Cookie"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_private_favorites(self):
        status, response = self.call("favorites")
        self.assertEqual(status, 200)
        self.assertEqual(response["collection"], dict(version=1, revision=0, items=[]))
        data = dict(response["collection"], items=[dict(kind="address", id=ADDRESS, label="private", note="")])
        headers = {"Content-Type": "application/json", "Origin": "https://" + HOST, "X-Explorer-CSRF": response["csrf"]}

        def put(expected, body=json.dumps(data), **changes):
            status, result = self.call("favorites", "PUT", {**headers, **changes}, body)
            self.assertEqual(status, expected, result)
            return result

        for changes in ({"Origin": ""}, {"Origin": "https://evil.example.test"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Cookie": worker.SESSION + cookie(sub="bob")}, {"Cookie": worker.SESSION + cookie(jti="other")},
                        {"X-Explorer-CSRF": ""}, {"X-Explorer-CSRF": "x"}):
            put(403, **changes)
        put(400, **{"Content-Type": "text/plain"})
        put(400, body='{"version":1,"version":1,"revision":0,"items":[]}')
        put(400, **{"Content-Length": str(favorites.MAX_BYTES + 1)})
        self.assertEqual(self.call("favorites?x=1", "PUT", headers)[0], 405)
        self.assertEqual(self.call("overview", "PUT", headers)[0], 405)
        self.verify.side_effect = [True, False]
        put(401)
        self.verify.side_effect = None
        saved = put(200)["collection"]
        self.assertEqual(saved, dict(data, revision=1))
        put(409)
        self.assertEqual(self.call("favorites")[1]["collection"], saved)
        self.assertEqual(self.call("/client/v1/session", headers=headers)[0], 200)
        self.app.secret = b"new process"
        self.assertEqual(self.call("/client/v1/session", headers=headers)[0], 403)
        put(403)
        self.assertEqual(self.call("favorites")[1]["collection"], saved)
        self.assertEqual(self.upstream.seen, [])
        self.app.tokens = 24
        self.app.favorites.root = None
        self.assertEqual(self.call("favorites")[1]["error"]["code"], "FAVORITES_UNAVAILABLE")
        self.assertEqual(self.call("overview")[0], 200)

    def source_headers(self):
        settings = self.call("/client/v1/session")[1]
        return {"Content-Type": "application/json", "Origin": "https://" + HOST,
                "X-Explorer-CSRF": settings["source_csrf"]}

    def change_sources(self, headers, body, status=200, *, test=False):
        code, result = self.call("source-test" if test else "source-settings", "POST" if test else "PUT",
                                 headers, json.dumps(body))
        self.assertEqual(code, status, result)
        return result

    def test_owner_source_bitcoin_probe(self):
        headers, body = self.source_headers(), {"origin": self.endpoint}
        caps = address_records()[OVERVIEW]["bitcoin_address_capabilities"]
        self.custom.data[OVERVIEW] = dict(HEAD, bitcoin_version=1, bitcoin_address_capabilities=caps)
        status = "/api/usdb/v1/bitcoin/status"
        self.custom.data[status] = dict(schema_version=source.SCHEMA, bitcoin_version=1, genesis=source.BTC_GENESIS,
            network="btc-mainnet", updated_at=HEAD["updated_at"], tip=dict(height=123, hash=BTC_HASH),
            pruned=False, prune_height=None, txindex="disabled")
        probe = self.change_sources(headers, body, test=True)
        self.assertEqual(probe["bitcoin_browse"], "ready")
        self.assertEqual(probe["bitcoin_address_capabilities"], caps)
        self.custom.data[status]["network"] = "regtest"
        error = self.change_sources(headers, body, 409, test=True)
        self.assertEqual(error["error"]["code"], "BITCOIN_NETWORK_MISMATCH")
        self.custom.data[status] = (503, {"error": {"code": "BITCOIN_NOT_READY"}})
        self.assertEqual(self.change_sources(headers, body, test=True)["bitcoin_browse"], "syncing")

    def test_owner_source_auth(self):
        headers = self.source_headers()
        other = self.call("favorites")[1]["csrf"]
        for changes in ({"X-Explorer-CSRF": ""}, {"X-Explorer-CSRF": other}, {"Origin": ""},
                        {"Cookie": worker.SESSION + cookie(sub="bob")}, {"Cookie": worker.SESSION + cookie(jti="new")},
                        {"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://evil.test"}):
            for test in (True, False):
                self.change_sources({**headers, **changes}, {"origin": self.endpoint}, 403, test=test)
        self.app.tokens = 24
        for path, method in (("source-test", "GET"), ("source-settings", "POST"), ("source-test?extra", "POST"),
                             ("sources/west/source-test", "POST"), ("source-test", "PUT")):
            self.assertEqual(self.call(path, method, headers)[0], 405)
        invalid = [dict(url=self.endpoint), dict(origin=self.endpoint, path="/rpc"),
                   dict(origin="http://example.org"), dict(origin="https://" + HOST),
                   dict(origin="http://169.254.169.254:28080"), dict(origin="http://192.168.1.1:22"),
                   dict(origin="https://admin:password@site.example.test"), dict(origin=self.endpoint + "/rpc")]
        for body in invalid:
            self.change_sources(headers, body, 400, test=True)
        self.assertFalse(self.custom.seen or self.upstream.seen)
        self.verify.side_effect = [True, True, False]
        self.change_sources(headers, {"origin": self.endpoint}, 401, test=True)
        self.verify.side_effect = None
        self.assertEqual(self.call("/client/v1/session")[1]["source_revision"], 0)

    def test_owner_source_checks(self):
        headers = self.source_headers()
        def probe(status):
            return self.change_sources(headers, {"origin": self.endpoint}, status, test=True)

        for field, wrong in [("chain_id", "1"), ("genesis_hash", TX), ("btc_network", "testnet")]:
            self.custom.data[OVERVIEW] = dict(HEAD, network=dict(NETWORK, **{field: wrong}))
            self.assertEqual(probe(409)["error"]["code"], "NETWORK_MISMATCH")
        self.assertEqual([p for p, _ in self.custom.seen], [OVERVIEW]*3)
        self.custom.data[OVERVIEW] = "redirect"
        self.assertEqual(probe(503)["error"]["code"], "SOURCE_UNAVAILABLE")
        self.custom.data[OVERVIEW] = HEAD
        blocks = "/api/v2/blocks?type=block"
        self.custom.data[blocks] = dict(items=[dict(BLOCK, hash=TX)])
        self.assertEqual(probe(409)["error"]["code"], "CHAIN_CONFLICT")
        self.custom.data[blocks] = dict(items=[])
        self.assertEqual(probe(503)["error"]["code"], "INDEX_UNAVAILABLE")
        seen = len(self.custom.seen)
        self.assertEqual(probe(429)["error"]["code"], "RATE_LIMITED")
        self.assertEqual(len(self.custom.seen), seen)
        self.assertFalse(self.upstream.seen)

    def test_owner_source_lifecycle(self):
        headers = self.source_headers()
        test = {"origin": self.endpoint}
        self.custom.data[OVERVIEW] = dict(HEAD, anchors=ANCHORS)
        self.custom.data.pop(TRENDS)
        checked = self.change_sources(headers, test, test=True)
        self.assertEqual(checked["network"], NETWORK)
        self.assertEqual((checked["anchors"], checked["bitcoin"], checked["trends"]), ("ready", True, "unavailable"))
        self.assertEqual([p for p, _ in self.custom.seen], [OVERVIEW, "/api/v2/blocks?type=block", TRENDS])
        for _, forwarded in self.custom.seen:
            self.assertFalse({"cookie", "origin", "authorization", "referer", "x-explorer-csrf"} &
                             {k.lower() for k in forwarded})
        save = dict(action="save", revision=0, id=None, label="My node", origin=self.endpoint, ticket=checked["ticket"])
        self.change_sources(headers, dict(save, origin="http://10.0.0.1:28080"), 409)
        self.change_sources(headers, dict(save, ticket=""), 409)
        self.change_sources(headers, dict(save, label="bad\nlabel"), 400)
        self.change_sources(headers, dict(save, id="default"), 404)
        self.change_sources(headers, dict(save, action="remove"), 400)
        settings = self.change_sources(headers, save)
        self.assertEqual((settings["source_revision"], settings["preferred"]), (1, "default"))
        custom = settings["sources"][-1]
        key = custom["id"]
        self.assertEqual(custom["label"], "My node")
        self.assertNotIn("ticket", json.dumps(settings))
        self.assertEqual(self.change_sources(headers, save, 409)["error"]["code"], "SOURCES_CONFLICT")
        self.assertEqual(self.change_sources(headers, dict(save, revision=1), 409)["error"]["code"], "SOURCE_DUPLICATE")
        path = "sources/" + key + "/"
        self.assertEqual(self.call(path + "overview")[1]["client_session"]["source"], self.endpoint)
        self.assertEqual(self.call(path + "blocks")[1]["items"][0]["hash"], HASH)
        self.assertEqual(self.call(path + "source-settings")[0], 400)
        self.assertFalse(self.upstream.seen)
        prefer = dict(action="prefer", id=key, revision=1)
        self.assertEqual(self.change_sources(headers, prefer)["preferred"], key)
        remove = dict(action="remove", id=key, revision=2)
        self.assertEqual(self.change_sources(headers, remove, 409)["error"]["code"], "SOURCE_PREFERRED")
        self.change_sources(headers, dict(prefer, revision=2, id="default"))
        self.app.tokens = 24
        self.custom.data[OVERVIEW] = dict(HEAD, network=dict(NETWORK, genesis_hash=TX))
        self.assertEqual(self.call(path + "overview")[1]["error"]["code"], "NETWORK_MISMATCH")
        self.assertFalse(self.upstream.seen)
        self.custom.data[OVERVIEW] = HEAD
        again = self.change_sources(headers, test, test=True)
        self.change_sources(headers, dict(save, id=key, revision=3, label="Renamed", ticket=again["ticket"]))
        self.assertEqual(self.change_sources(headers, dict(save, id=key, revision=4), 409)["error"]["code"],
                         "SOURCE_TEST_REQUIRED")
        old = self.app.manager.resolve(key, time.time()+10)
        def remove_inflight(target):
            self.change_sources(headers, dict(remove, revision=4))
            return HEAD.copy()
        with patch.object(old, "read", side_effect=remove_inflight):
            self.assertEqual(self.call(path + "overview")[1]["error"]["code"], "SOURCE_UNKNOWN")
        self.assertEqual(self.call(path + "overview")[0], 404)
        self.assertFalse(self.upstream.seen)
        self.assertEqual(self.call("overview")[0], 200)

    def test_owner_source_store(self):
        headers = self.source_headers()
        checked = self.change_sources(headers, {"origin": self.endpoint}, test=True)
        save = dict(action="save", id=None, revision=0, label="Local", origin=self.endpoint, ticket=checked["ticket"])
        result = self.change_sources(headers, save)
        key = result["sources"][-1]["id"]
        self.change_sources(headers, dict(action="prefer", id=key, revision=1))
        store = self.app.manager.store
        def reopen(instance=INSTANCE, **changes):
            manager = source_manager.Manager(store.root.parent, {**self.app.manager.policy, **changes}, instance)
            return manager.snapshot(time.time()+10)
        self.assertEqual(reopen()["preferred"], key)
        for other in (reopen("another-instance"), reopen(owner="other"), reopen(zone_id="did:bns:other"),
                      reopen(network=dict(NETWORK, genesis_hash=TX))):
            self.assertEqual(other, source_manager.empty())
        path, = store.root.glob("*.json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(checked["ticket"], path.read_text())
        self.assertNotIn(headers["X-Explorer-CSRF"], path.read_text())
        for bad in (dict(reopen(), version=2), {"version":1}, {"revision":False}):
            raw = json.dumps(bad)
            path.write_text(raw)
            self.assertEqual(reopen()["error"], "SOURCES_INVALID_STORE")
            self.assertIsNone(self.call("/client/v1/session")[1]["preferred"])
            self.assertEqual(self.call("overview")[0], 200)
            self.change_sources(headers, dict(action="prefer", id="default", revision=0), 503)
            self.assertEqual(path.read_text(), raw)

    def test_owner_source_replace(self):
        headers = self.source_headers()
        def tested(url):
            return self.change_sources(headers, {"origin": url}, test=True)["ticket"]

        first = dict(action="save", id=None, revision=0, label="Node", origin=self.endpoint, ticket=tested(self.endpoint))
        settings = self.change_sources(headers, first)
        old = settings["sources"][-1]["id"]
        new = "https://explorer.example.test:28443"
        # Pin the second candidate to a real TLS fixture, retaining certificate and Host checks.
        connect = source.PublicConnection.connect
        def fixture(conn):
            self.assertEqual((conn.host, conn.port), ("explorer.example.test", 28443))
            conn.port = self.upstream.server_port
            connect(conn)

        with patch.object(source.PublicConnection, "connect", fixture):
            changed = dict(first, id=old, origin=new, revision=1, ticket=tested(new))
            other = dict(headers, Cookie=worker.SESSION + cookie(jti="different"))
            other["X-Explorer-CSRF"] = self.call("/client/v1/session", headers={"Cookie": other["Cookie"]})[1]["source_csrf"]
            self.assertEqual(self.change_sources(other, changed, 409)["error"]["code"], "SOURCE_TEST_REQUIRED")
            with patch.object(source_manager.time, "time", return_value=time.time() + 121):
                self.assertEqual(self.change_sources(headers, changed, 409)["error"]["code"], "SOURCE_TEST_REQUIRED")
            settings = self.change_sources(headers, dict(changed, ticket=tested(new)))
            updated = settings["sources"][-1]
            self.assertNotEqual(updated["id"], old)
            self.assertEqual(updated["origin"], new)
            self.assertEqual(self.call("sources/" + old + "/overview")[0], 404)
            self.assertEqual(self.call("sources/" + updated["id"] + "/overview")[0], 200)

    def test_directory(self):
        self.assertEqual(self.call("/client/v1/session", headers={"Cookie": ""})[0], 401)
        directory = self.call("/client/v1/session")[1]
        self.assertEqual(directory["public_base"], PUBLIC)
        self.assertTrue(directory["classic"] and directory["faucet"])
        self.assertEqual(directory["sources"], [{"id": "default", "origin": self.origin},
                                                {"id": "west", "origin": self.west}])
        for target in ("sources/default/overview", "sources/missing/overview", "sources/w%65st/overview",
                       "sources/west/../overview", "sources/west/favorites", "sources/west/session",
                       "sources/west/overview?url=http://evil", "sources/west/sources/west/overview"):
            with self.subTest(target=target):
                self.assertIn(self.call(target)[0], (400, 404))
        self.assertEqual(self.call("sources/west/favorites", method="PUT")[0], 405)
        self.assertFalse(self.upstream.seen or self.mirror.seen)
        self.assertEqual(self.call()[1]["client_session"]["source_id"], "default")
        self.mirror.data[OVERVIEW] = dict(HEAD, network=dict(NETWORK, genesis_hash=TX))
        self.assertEqual(self.call("sources/west/block?ref=154516")[1]["error"]["code"], "NETWORK_MISMATCH")
        self.assertEqual([path for path, _ in self.mirror.seen], [OVERVIEW])
        self.mirror.data[OVERVIEW] = HEAD
        session = self.call("sources/west/overview")[1]["client_session"]
        self.assertEqual((session["source"], session["source_id"]), (self.west, "west"))
        self.assertEqual(self.call("sources/west/block?ref=154516")[1]["hash"], HASH)
        self.assertEqual(len(self.upstream.seen), 1)
        for path, headers in self.mirror.seen:
            self.assertTrue(path.startswith("/api/"))
            self.assertTrue({"cookie", "origin", "referer", "authorization"}.isdisjoint(k.lower() for k in headers))

    def test_authentication(self):
        self.assertEqual(self.call("/client/v1/session")[1]["source"], self.origin)
        self.verify.assert_called_with(self.cookie, INSTANCE)
        for headers, status in (({"Cookie": ""}, 401), ({"Host": "direct.test"}, 403),
                                ({"Origin": "https://other.example.test"}, 403),
                                ({"Sec-Fetch-Site": "cross-site"}, 403),
                                ({"Cookie": worker.SESSION + self.cookie + "; " + worker.SESSION + self.cookie}, 401),
                                ({"Cookie": worker.SESSION + cookie(sub="bob")}, 403),
                                ({"Cookie": worker.SESSION + cookie(exp=0)}, 401),
                                ({"Cookie": worker.SESSION + cookie(restricted=True)}, 403)):
            self.assertEqual(self.call(headers=headers)[0], status)
        self.verify.return_value = False
        self.assertEqual(self.call()[0], 401)
        self.assertFalse(self.upstream.seen)

    def test_contract_and_privacy(self):
        for path in ("overview", "blocks", "transactions", "block?ref=154516",
                     "block?ref=" + HASH, "transaction?hash=" + TX, "address?address=" + ADDRESS):
            status, data = self.call(path, headers={"Authorization": "test", "Referer": "private"})
            self.assertEqual(status, 200, (path, data))
        self.assertEqual(data, {"hash": ADDRESS, "coin_balance": "9007199254740993000000000001"})
        for path, headers in self.upstream.seen:
            self.assertIn(path, self.upstream.data)
            self.assertTrue(set(headers) <= {"Host", "Accept", "Accept-Encoding", "Connection"})
        self.verify.side_effect = [True, False]
        self.assertEqual(self.call("blocks"), (401, {"error": {"code": "LOGIN_REQUIRED", "retryable": False}}))

    def test_stats_requires_explicit_discovery(self):
        self.upstream.data[OVERVIEW] = dict(HEAD, bitcoin_version=1)
        self.assertEqual(self.call("btc-stats")[1]["error"]["code"], "BITCOIN_STATS_DISABLED")
        self.assertEqual([p for p, _ in self.upstream.seen], [OVERVIEW])
        records = bitcoin_records()
        path = "/api/usdb/v1/bitcoin/stats"
        sample = records[path]
        self.upstream.data.update(records)
        self.upstream.data[path] = dict(sample, mempool=dict(sample["mempool"], txids=["PRIVATE"]),
            mining=dict(sample["mining"], warnings="PRIVATE"), errors=["PRIVATE"])
        self.assertEqual(self.call("overview")[1]["bitcoin_stats_version"], 1)
        self.assertEqual(self.call("btc-stats"), (200, sample))
        self.upstream.data[OVERVIEW] = dict(HEAD, bitcoin_version=1)
        self.assertNotIn("bitcoin_stats_version", self.call("overview")[1])
        self.assertEqual(self.call("btc-stats")[1]["error"]["code"], "BITCOIN_STATS_DISABLED")
        self.assertEqual([p for p, _ in self.upstream.seen].count(path), 1)

    def test_independent_bitcoin_routes(self):
        # Never speculate against an old source or let it redirect the request.
        self.assertEqual(self.call("btc-status")[1]["error"]["code"], "BITCOIN_DISABLED")
        self.assertEqual([path for path, _ in self.upstream.seen], [OVERVIEW])
        self.upstream.data[OVERVIEW] = dict(HEAD, bitcoin_version=1, explorer={"status": "unavailable"},
                                            indexer={"status": "unavailable"})
        self.assertEqual(self.call("overview")[1]["bitcoin_version"], 1)
        base = "/api/usdb/v1/bitcoin/"
        self.upstream.data[base + "status"] = dict(schema_version=source.SCHEMA, bitcoin_version=1,
            network="btc-mainnet", genesis=source.BTC_GENESIS, tip=dict(height=12, hash=BTC_HASH),
            updated_at=HEAD["updated_at"], pruned=True, prune_height=8, txindex="syncing", credentials="PRIVATE")
        code, result = self.call("btc-status")
        self.assertEqual((code, result["prune_height"], result["txindex"]), (200, 8, "syncing"))
        self.assertNotIn("PRIVATE", json.dumps(result))
        for target, path, status, error in (
                ("btc-blocks", "blocks", 503, "BITCOIN_NOT_READY"),
                ("btc-block?ref=5", "block/5", 503, "BITCOIN_PRUNED"),
                ("btc-tx?ref=" + TX[2:], "transactions/" + TX[2:], 503, "BITCOIN_TXINDEX_REQUIRED"),
                ("btc-tx?ref=" + TX[2:] + "&block=" + BTC_HASH, "transactions/" + TX[2:] + "?block=" + BTC_HASH,
                 404, "BITCOIN_TX_NOT_FOUND")):
            self.upstream.data[base + path] = (status, {"error": {"code": error, "debug": "PRIVATE"}})
            code, result = self.call(target)
            self.assertEqual((code, result["error"]["code"]), (status, error))
            self.assertNotIn("PRIVATE", json.dumps(result))
            remote, headers = self.upstream.seen[-1]
            self.assertEqual(remote, base + path)
            self.assertFalse({"Authorization", "Cookie"}.intersection(headers))
        self.upstream.data[OVERVIEW] = HEAD
        self.assertEqual(self.call("overview")[0], 200)
        self.assertEqual(self.call("btc-status")[1]["error"]["code"], "BITCOIN_DISABLED")
        self.assertEqual(self.upstream.seen[-1][0], OVERVIEW)

    def test_trends_are_a_single_public_read(self):
        with patch.dict(self.upstream.data, {"/api/usdb/v1/overview": dict(HEAD, explorer=dict(status="unavailable"))}):
            status, data = self.call("trends")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 120)
        self.assertNotIn("never-forward", json.dumps(data))
        self.assertEqual([request[0] for request in self.upstream.seen], ["/api/usdb/v1/overview", TRENDS])
        for code in ("TRENDS_DISABLED", "TRENDS_EMPTY", "TRENDS_UNAVAILABLE"):
            with patch.dict(self.upstream.data, {TRENDS: (503, {"error": {"code": code}})}):
                self.assertEqual(self.call("trends")[1]["error"]["code"], code)

    def test_chain_lists_and_field_projection(self):
        for op, cursor, target in (("accounts", RANK_CURSOR, ACCOUNTS), ("internal-transactions", CALL_CURSOR, CALLS),
                                   ("address-internal-transactions?address=" + ADDRESS, CALL_CURSOR, ADDRESS_CALLS),
                                   ("transaction-internal-transactions?hash=" + TX, CALL_CURSOR, TX_CALLS)):
            status, data = self.call(op)
            self.assertEqual(status, 200)
            self.assertNotIn("never-forward", json.dumps(data))
            self.assertNotIn("exchange_rate", data)
            query = urlencode(data["next_page_params"])
            self.assertEqual(query, urlencode(cursor))
            status, last = self.call(op + ("&" if "?" in op else "?") + query)
            self.assertEqual((status, len(last["items"]), last["next_page_params"]), (200, 1, None))
            self.assertEqual(self.upstream.seen[-1][0], target + "?" + query)
        self.upstream.data[CALLS] = dict(items=[CALL, CALL])
        self.assertEqual(self.call("internal-transactions")[0], 502)

    def test_pinned_history_and_activity(self):
        status, report = self.call("economics?ref=" + HASH)
        self.assertEqual(status, 200)
        self.assertEqual(report["economics"]["selector"], REPORT["selector"])
        status, data = self.call("pass?id=" + PASS + "&" + HISTORY.split("?")[1])
        self.assertEqual(status, 200)
        self.assertEqual(data["external_state"]["stable_block_hash"], BTC_HASH)
        self.assertEqual([path for path, _ in self.upstream.seen][-2:], [ECONOMICS, HISTORY])
        status, body = self.call("address-transactions?address=" + ADDRESS + "&" + urlencode(ADDRESS_CURSOR))
        self.assertEqual(status, 200)
        self.assertIsNone(body["items"][0]["block_number"])
        self.upstream.data["/api/v2/blocks/" + HASH + "/transactions"] = {
            "items": [dict(TRANSFER, block_hash=TX)]}
        self.assertEqual(self.call("block-transactions?ref=" + HASH)[0], 409)

    def test_unavailable_and_replaced_history(self):
        for status, code in ((409, "BLOCK_NOT_CANONICAL"), (503, "ECONOMICS_HISTORY_UNAVAILABLE"),
                             (503, "ECONOMICS_REPLAY_LIMIT"), (503, "ECONOMICS_POLICY_UNSUPPORTED")):
            self.upstream.data[ECONOMICS] = (status, {"error": {"code": code, "message": "private"}})
            actual, data = self.call("economics?ref=" + HASH)
            self.assertEqual((actual, data["error"]["code"]), (status, code))
            self.assertNotIn("private", str(data))
        self.upstream.data["/api/v2/blocks/0"] = dict(BLOCK, height=0)
        self.assertEqual(self.call("block?ref=0")[0], 409)

    def test_list_bindings_and_unsupported_data(self):
        block = "/api/v2/blocks/" + HASH + "/transactions"
        self.upstream.data[block] = {"items": [TRANSFER], "next_page_params": TX_CURSOR}
        self.upstream.data[block + "?" + urlencode(TX_CURSOR)] = {"items": []}
        for route in ("transactions", "block-transactions?ref=" + HASH):
            status, page = self.call(route)
            self.assertEqual(status, 200)
            cursor = urlencode(page["next_page_params"])
            self.assertEqual(cursor, urlencode(TX_CURSOR))
            status, page = self.call(route + ("&" if "?" in route else "?") + cursor)
            self.assertEqual((status, page), (200, {"items": [], "next_page_params": None}))
        self.upstream.data[block] = {"items": [TRANSFER], "next_page_params": {**TX_CURSOR, "filter": "pending"}}
        self.assertEqual(self.call("block-transactions?ref=" + HASH)[0], 502)
        self.upstream.data["/api/v2/transactions/" + TX] = "html"
        self.assertEqual(self.call("transaction?hash=" + TX)[0], 502)

    def test_bitcoin_and_pass_history(self):
        self.upstream.data["/api/usdb/v1/overview"] = dict(HEAD, anchors=ANCHORS)
        self.assertEqual(self.call()[1]["anchors"], ANCHORS)
        self.assertEqual(self.call("bitcoin?ref=967957"), (200, BTC_PAGE))
        path = "bitcoin?ref=" + BTC_HASH + "&cursor=" + BTC_PAGE["next_cursor"]
        status, data = self.call(path)
        self.assertEqual((status, len(data["items"])), (200, 2))
        self.assertNotIn("next_cursor", data)
        history = "history?id=" + PASS + "&" + EVENTS.split("?")[1]
        self.assertEqual(self.call(history), (200, EVENT_PAGE))
        self.upstream.data[EVENTS] = dict(EVENT_PAGE, system_state_id="9"*64)
        self.assertEqual(self.call(history)[0], 409)

    def test_denied_routes(self):
        for path in ("/rpc", "/api/faucet/v1/claims", "/policy.json", "/main.py", "/../policy.json",
                     "/client/v1/other/overview", "blocks?url=https://example.test", "address?address=bad"):
            self.assertIn(self.call(path)[0], (400, 404))
        for method in ("POST", "PUT", "DELETE", "OPTIONS"):
            self.assertEqual(self.call(method=method)[0], 405)
        self.assertFalse(self.upstream.seen)
        self.app.tokens = 0
        self.assertEqual(self.call()[0], 429)

    def test_http_transport(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            with patch.object(socket, "getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")):
                result = self.app.sources["default"].read(PREFIX + "overview")
                self.assertEqual(result["network"]["genesis_hash"], NETWORK["genesis_hash"])
            status, data = self.call()
            self.assertEqual(status, 200)
            self.assertEqual(data["client_session"]["source"], self.origin)
            self.assertIsNone(data["client_session"]["public_base"])
            self.assertEqual(self.call("accounts")[0], 200)
        for path, headers in self.upstream.seen:
            self.assertTrue(path.startswith("/api/"))
            self.assertEqual(headers["Host"], self.origin.removeprefix("http://"))
            self.assertFalse({"cookie", "authorization", "origin", "referer"} & {k.lower() for k in headers})
        self.upstream.data[OVERVIEW] = "redirect"
        n = len(self.upstream.seen)
        self.assertEqual(self.call()[0], 503)
        self.assertEqual(len(self.upstream.seen), n + 1)
        self.upstream.data[OVERVIEW] = dict(HEAD, network=dict(NETWORK, chain_id="1"))
        self.assertEqual(self.call("transactions")[0], 409)
        self.assertEqual(self.upstream.seen[-1][0], OVERVIEW)

    def test_source_validation(self):
        self.upstream.data["/api/v2/blocks/" + HASH] = {**BLOCK, "hash": TX}
        self.assertEqual(self.call("block?ref=" + HASH)[0], 502)
        self.upstream.data["/api/v2/blocks?type=block"] = "redirect"
        self.assertEqual(self.call("blocks")[0], 503)
        self.assertEqual(self.upstream.seen[-1][0], "/api/v2/blocks?type=block")
        self.upstream.data["/api/usdb/v1/overview"] = {**HEAD, "network": {**NETWORK, "genesis_hash": HASH}}
        self.assertEqual(self.call()[0], 409)
        self.assertEqual(self.call("transactions")[0], 409)
        self.assertEqual(self.upstream.seen[-1][0], "/api/usdb/v1/overview")
        with self.assertRaisesRegex(source.Fault, "SOURCE_UNAVAILABLE"):
            source.fetch("other.example.test", self.upstream.server_port, "/api/usdb/v1/overview")

    @unittest.skipUnless(os.getenv("EXPLORER_SCRIPT_ARCHIVE"), "requires the script archive from pikg build")
    def test_isolated_worker_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "candidate"
            stage = [sys.executable, "-B", str(ROOT / "deploy/buckyos/stage.py"),
                     "--owner", "alice", "--zone", ZONE, "--zone-id", "did:bns:alice",
                     "--origin", POLICY["origin"], "--classic", "--faucet", "--require-signed", str(target)]
            self.assertNotEqual(subprocess.run(stage, capture_output=True).returncode, 0)
            self.assertFalse(target.exists())
            approved = stage + ["--public-base", PUBLIC]
            denied = approved + ["--mirror", "backup=http://10.example.test"]
            self.assertNotEqual(subprocess.run(denied, capture_output=True).returncode, 0)
            self.assertFalse(target.exists())
            subprocess.run(approved + ["--mirror", "backup=http://192.168.20.11:28080"], check=True)
            app = json.loads((target / "dapp_meta/app.json").read_bytes())
            mime, data = app["presentation"]["links"]["app_icon_url"].split(",", 1)
            self.assertEqual(mime, "data:image/svg+xml;base64")
            icon = (ROOT / "frontend/overlay/public/assets/usdb/explorer.svg").read_bytes()
            self.assertEqual(b64decode(data, validate=True), icon)
            self.assertIn(icon, [p.read_bytes() for p in (target / "dist/web/assets").glob("*.svg")])
            self.assertTrue(json.loads((target / "delivery.json").read_bytes())["requireSigned"])
            packed = json.loads((target / "dist/policy.json").read_bytes())
            self.assertTrue(packed["classic"] and packed["faucet"])
            self.assertEqual(packed["public_base"], PUBLIC)
            self.assertEqual(packed["mirrors"], {"backup": "http://192.168.20.11:28080"})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with tarfile.open(os.environ["EXPLORER_SCRIPT_ARCHIVE"]) as archive:
                archive.extractall(root, filter="data")
            policy = source.parse((root / "policy.json").read_bytes())
            self.assertEqual(policy["network"], NETWORK)
            self.assertEqual(policy["registry"], POLICY["registry"])
            self.assertFalse(list(root.rglob("*.key")))
            notice = (root / "web/NOTICE.txt").read_text()
            for pkg in ("react", "react-dom", "scheduler", "lucide-react"):
                self.assertIn((root / f"LICENSE.{pkg}").read_text(), notice)
            script = next((root / "web/assets").glob("*.js")).read_text()
            for method in ("window.ethereum", "wallet_addEthereumChain", "eth_getBlockByNumber", "/network.json"):
                self.assertNotIn(method, script)
            for name in ("main.py", "owner_session.py", "source.py", "favorites.py", "private_store.py", "source_manager.py"):
                self.assertEqual((root / name).read_bytes(), (ROOT / "worker" / name).read_bytes())
            owner = policy["owner"]
            zone = json.dumps(dict(hostname=policy["zone"], id=policy["zone_id"]))
            env = dict(BUCKYOS_SERVICE_PORT="0", BUCKYOS_HOST_GATEWAY="127.0.0.1",
                       BUCKYOS_ZONE_CONFIG=json.dumps(dict(zone_document=zone)),
                       BUCKYOS_OWNER_USER_ID=owner, BUCKYOS_APP_DID=f"did:bns:usdbexplorer.{owner}",
                       BUCKYOS_APP_INSTANCE_ID=f"usdbexplorer.{owner}.bns.did@{owner}")
            # Run with no checkout, environment credentials or site packages.
            program = ("import main; main.Server.serve_forever = lambda server: "
                       "print(len(server.assets['/'][1])); main.main()")
            output = subprocess.check_output([sys.executable, "-B", "-S", "-c", program],
                                             env=env, cwd=root, timeout=5, text=True)
            self.assertIn("Worker ready", output)
            self.assertGreater(int(output.splitlines()[-1]), 0)
            # Two fresh packaged processes share only the platform data directory.
            probe = """
import main, time
def run(server):
    expiry = time.time() + 60
    data = server.favorites.access(expiry)
    settings = server.manager.snapshot(expiry)
    assert settings["revision"] == data["revision"]
    print(data["revision"])
    if data["revision"] == 0:
        data["items"].append(dict(kind="address", id="0x"+"b"*40, label="Test", note=""))
        server.favorites.access(expiry, data)
        key = "user-" + "c"*24
        settings["items"].append(dict(id=key, label="Private", origin="http://127.0.0.1:28080"))
        settings["preferred"] = key
        server.manager.store.access(expiry, settings)
    else:
        assert data["items"][0]["label"] == "Test"
        assert settings["items"][0]["label"] == "Private"
        assert server.manager.resolve(settings["preferred"], expiry).port == 28080
main.Server.serve_forever = run
main.main()
"""
            with tempfile.TemporaryDirectory() as directory:
                env["BUCKYOS_DATA_DIR"] = directory
                for revision in ("0", "1"):
                    output = subprocess.check_output([sys.executable, "-B", "-S", "-c", probe],
                                                     env=env, cwd=root, timeout=5, text=True)
                    self.assertEqual(output.splitlines()[-1], revision)

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_desktop_and_web(self):
        self.browsers()

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_network_and_links(self):
        self.browsers("directory")

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_navigation_and_index_status(self):
        self.browsers("navigation")

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_owner_sources_browser(self):
        self.browsers("manage")

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_bitcoin_browser(self):
        self.browsers("bitcoin")

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_bitcoin_stats_browser(self):
        self.browsers("stats")

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_bitcoin_address_browser(self):
        self.browsers("addresses")

    @unittest.skipUnless(os.environ.get("EXPLORER_CHROMIUM"), "opt in to browser checks")
    def test_bitcoin_activity_browser(self):
        self.browsers("activity")

    def browsers(self, scenario="browsing"):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=os.environ["EXPLORER_CHROMIUM"], timeout=10000)
            try:
                for mode in ("app", "website"):
                    self.review(browser, mode, scenario)
            finally:
                browser.close()

    def review(self, browser, mode, scenario):
        directory = scenario in ("directory", "bitcoin")
        context = browser.new_context(viewport={"width": 538, "height": 346})
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        base = "https://" + HOST
        page.context.add_cookies([dict(name=worker.SESSION[:-1], value=self.cookie, url=base)])

        wallet = {"wrong": True}
        page.add_init_script("window.operations = []; window.ethereum = {request: async value => window.operations.push(value)}")
        def proxy(route):
            request = route.request
            if mode == "website" and request.url in (base + "/rpc", base + "/network.json"):
                self.assertNotIn("cookie", request.all_headers())
                if request.method == "GET":
                    return route.fulfill(json=dict(chainId=NETWORK["chain_id_hex"], chainName="USDB Testnet",
                        nativeCurrency=dict(name="USDB", symbol="USDB", decimals=18), rpcUrls=[base + "/rpc"], blockExplorerUrls=[base],
                        iconUrls=["https://other.example.test/never"]))
                payload = request.post_data_json
                self.assertIn(payload["method"], ("eth_chainId", "eth_getBlockByNumber"))
                result = NETWORK["chain_id_hex"] if payload["method"] == "eth_chainId" else {
                    "hash": HASH if wallet["wrong"] else NETWORK["genesis_hash"]}
                return route.fulfill(json=dict(jsonrpc="2.0", result=result, id=payload["id"]))
            if request.method != "GET":
                self.assertEqual(mode, "app")
                self.assertIn((request.method, request.url), [
                    ("PUT", base + PREFIX + "favorites"), ("POST", base + PREFIX + "source-test"),
                    ("PUT", base + PREFIX + "source-settings")])
            if request.url == f"https://desktop.{ZONE}/":
                route.fulfill(content_type="text/html", body=f'<iframe width="538" height="346" src="{base}/#bfp=0fa912ec-44b9-4c5c-bbe7-bbbfe8a3f6ff"></iframe>')
                return
            self.assertTrue(request.url.startswith(base + "/"))
            path = request.url[len(base):]
            requests.append(path)
            if mode == "app":
                self.assertFalse(path.startswith("/api/"))
                conn = http.client.HTTPConnection(*self.app.server_address, timeout=4)
                try:
                    conn.request(request.method, path, body=request.post_data_buffer,
                                 headers={**request.all_headers(), "host": HOST})
                    response = conn.getresponse()
                    route.fulfill(status=response.status, body=response.read(), headers=dict(response.getheaders()))
                finally:
                    conn.close()
            elif path.startswith(("/api/", "/sources/west/api/")):
                self.assertNotIn("cookie", request.all_headers())
                backend = self.mirror if path.startswith("/sources/") else self.upstream
                payload = backend.data.get(path.removeprefix("/sources/west"))
                status, body = payload if isinstance(payload, tuple) else (200 if payload else 404, payload)
                route.fulfill(status=status, json=body or {})
            else:
                self.assertTrue(path.startswith("/preview/assets/") or path == "/preview/")
                path = path.removeprefix("/preview")
                if directory and path == "/":
                    index = (ROOT / "web/dist/index.html").read_text()
                    config = f'<meta name="usdb-mirrors" content="west"><meta name="usdb-public-base" content="{PUBLIC}">'
                    config += f'<meta name="usdb-classic" content="{base}"><meta name="usdb-faucet" content="enabled">'
                    route.fulfill(content_type="text/html", body=index.replace("</head>", config + "</head>"))
                else:
                    route.fulfill(path=ROOT / "web/dist" / ("index.html" if path == "/" else path[1:]))

        page.route("**/*", proxy)
        page.goto(base + ("/" if mode == "app" else "/preview/"))
        page.locator(".row").filter(has_text="1.000000000000000001 USDB").wait_for()
        self.assertEqual(sum(p.startswith(("/client/", "/api/")) for p in requests), 4 if mode == "app" else 3)
        if mode == "app":
            self.assertEqual([p for p in requests if p.startswith("/client/")][0], "/client/v1/session")
        if scenario in ("bitcoin", "stats", "addresses", "activity"):
            fixture = {"addresses": address_records, "activity": activity_records}.get(scenario, bitcoin_records)
            with patch.dict(self.upstream.data, fixture()):
                if scenario == "activity":
                    self.review_activity(page, mode, requests)
                elif scenario == "addresses":
                    self.review_addresses(page, mode, requests)
                elif scenario == "stats":
                    self.review_stats(page, mode, requests)
                else:
                    self.review_bitcoin(page, mode, requests)
            context.close()
            self.assertEqual(errors, [])
            return
        if scenario == "manage":
            self.review_sources(page, mode, requests)
            context.close()
            self.assertEqual(errors, [])
            return
        if scenario == "navigation":
            self.review_navigation(page, mode)
            self.review_index(page, mode, requests)
            context.close()
            self.assertEqual(errors, [])
            return
        if directory:
            if mode == "app":
                self.assertIn("HTTP 未加密", page.locator("footer").inner_text())
                self.assertIn(self.origin, page.locator("footer").inner_text())
            site = "https://public.example.test" if mode == "app" else base
            faucet = page.get_by_role("link", name="测试网水龙头")
            self.assertEqual(faucet.get_attribute("href"), site + "/usdb/faucet")
            self.assertEqual(faucet.get_attribute("rel"), "noopener noreferrer")
            self.assertEqual(page.evaluate("operations"), [])
            if mode == "app":
                self.assertEqual(page.get_by_role("link", name="前往网站添加网络").get_attribute("href"), site + "/usdb")
                self.assertEqual(page.get_by_role("button", name="添加测试网到钱包").count(), 0)
            else:
                button = page.get_by_role("button", name="添加测试网到钱包")
                button.click()
                page.get_by_text("无法核实 RPC", exact=False).wait_for()
                self.assertEqual(page.evaluate("operations"), [])
                wallet["wrong"] = False
                button.click()
                page.get_by_text("请求已完成", exact=False).wait_for()
                self.assertEqual(page.evaluate("operations"), [{"method": "wallet_addEthereumChain", "params": [{
                    "chainId": NETWORK["chain_id_hex"], "chainName": "USDB Testnet",
                    "nativeCurrency": dict(name="USDB", symbol="USDB", decimals=18), "rpcUrls": [base + "/rpc"],
                    "blockExplorerUrls": [base], "iconUrls": [base + "/assets/usdb/logo.png"]}]}])
            self.review_network(page, requests, mode)
            context.close()
            self.assertEqual(errors, [])
            return
        self.assertEqual(page.locator(".portals").count(), 0)
        self.assertNotIn("模拟", page.locator("body").inner_text())
        for width in (320, 390, 538, 960, 1280):
            page.set_viewport_size({"width": width, "height": 346 if width == 538 else 850})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        if folder := os.getenv("EXPLORER_SCREENSHOTS"):
            page.screenshot(path=str(Path(folder) / f"{mode}.png"), full_page=True)
        page.locator("input").fill(TX)
        page.locator("input").press("Enter")
        page.get_by_text("交易详情", exact=True).wait_for()
        page.get_by_text(ADDRESS, exact=True).click()
        page.get_by_text("9,007,199,254.740993000000000001 USDB", exact=True).wait_for()
        page.get_by_text("转出 · 执行成功", exact=True).wait_for()
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("转出 · 待打包", exact=True).wait_for()
        page.get_by_text("上一页", exact=True).click()
        page.get_by_text("转出 · 执行成功", exact=True).wait_for()
        self.app.tokens = 24
        toggle = page.get_by_role("button", name="USDB", exact=True)
        toggle.click()
        toggle.press("Escape")
        self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
        toggle.click()
        page.locator("nav").get_by_text("区块", exact=True).click()
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("#154,515", exact=True).wait_for()
        self.app.tokens = 24  # Separate navigation scenarios from the dedicated rate-limit test.
        page.reload()
        page.get_by_text("#154,515", exact=True).wait_for()
        page.get_by_text("第一页", exact=True).click()
        page.get_by_text("#154,516", exact=True).click()
        page.get_by_text("块内交易", exact=True).wait_for()
        page.get_by_role("button", name="公开链接未配置").click()
        page.get_by_text("尚未配置公开分享站点", exact=False).wait_for()
        page.get_by_role("dialog").get_by_text("关闭").click()
        self.assertFalse(any("economics" in path for path in requests))
        self.app.tokens = 24
        page.get_by_text("Bitcoin 锚点", exact=True).click()
        page.get_by_text(BTC_HASH, exact=True).wait_for()
        page.get_by_text("966,412,839,129,010,209", exact=True).wait_for()
        self.assertEqual(sum("economics" in path for path in requests), 1)
        self.assertIn("height=967957&state=" + STATE["system_state_id"], requests[-1])
        for width in (1280, 538, 320):
            page.set_viewport_size({"width": width, "height": 850})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder:
                page.screenshot(path=str(Path(folder) / f"{mode}-anchor-{width}.png"), full_page=True)
        self.upstream.data[HISTORY] = dict(PROFILE, external_state=dict(PROFILE["external_state"], snapshot_id="6"*64))
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("历史状态不匹配", exact=False).wait_for()
        self.assertNotIn(BTC_HASH, page.locator("body").inner_text())
        self.upstream.data[HISTORY] = (503, {"error": {"code": "HISTORY_UNAVAILABLE"}})
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("数据源未保留所选矿工证的历史状态", exact=False).wait_for()
        page.get_by_text("本块发行与手续费", exact=True).wait_for()
        self.assertNotIn(BTC_HASH, page.locator("body").inner_text())
        self.upstream.data[HISTORY] = PROFILE
        report = self.upstream.data[ECONOMICS]
        self.upstream.data[ECONOMICS] = (409, {"error": {"code": "BLOCK_NOT_CANONICAL"}})
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("区块已不在规范链上", exact=False).wait_for()
        self.assertNotIn("本块发行与手续费", page.locator("body").inner_text())
        self.upstream.data[ECONOMICS] = report
        page.locator("nav").get_by_text("Bitcoin", exact=True).click()
        page.locator("input").fill(PASS)
        page.locator("input").press("Enter")
        page.get_by_text("当前矿工证", exact=True).wait_for()
        self.app.tokens = 24
        self.review_edge_cases(page, requests)
        self.app.tokens = 24
        self.review_dual_chain(page, requests, mode, folder)
        self.app.tokens = 24
        self.review_miner_and_economics(page, requests, mode, folder)
        self.app.tokens = 24
        self.review_chain_lists(page, requests, mode, folder)
        self.app.tokens = 24
        self.review_trends(page, requests, mode, folder)
        self.app.tokens = 24
        self.review_favorites(page, requests, mode, folder, proxy)
        self.app.tokens = 24
        if mode == "app":
            page.goto(f"https://desktop.{ZONE}/")
            frame = page.frame_locator("iframe")
            frame.get_by_text("探索 USDB 网络", exact=True).wait_for()
            self.assertLess(frame.locator("input").evaluate("el => el.getBoundingClientRect().bottom"), 346)
            self.upstream.data["/api/usdb/v1/overview"] = {**HEAD, "explorer": {**HEAD["explorer"], "hash": TX}}
            frame.get_by_text("刷新", exact=True).click()
            frame.get_by_text("同一高度的区块哈希不一致，已暂停展示。", exact=True).wait_for()
            self.assertNotIn("154,516", frame.locator("body").inner_text())
            self.upstream.data["/api/usdb/v1/overview"] = HEAD
            frame.get_by_text("重新查询", exact=True).click()
            frame.get_by_text("探索 USDB 网络", exact=True).wait_for()
            self.verify.return_value = False
            frame.get_by_text("刷新", exact=True).click()
            frame.get_by_text("BuckyOS 会话已失效，请从桌面重新登录后再试。", exact=True).wait_for()
            self.assertNotIn("154,516", frame.locator("body").inner_text())
            self.verify.return_value = True
            before = len(requests)
            page.frames[-1].evaluate("location.hash = '#bfp=invalid'")
            frame.get_by_text("该链接的网络尚未开放或已停用", exact=False).wait_for()
            self.assertFalse(any(path.startswith("/client/") for path in requests[before:]))
        context.close()
        self.assertEqual(errors, [])

    def review_sources(self, page, mode, requests):
        picker = page.locator("button.network")
        dialog = page.get_by_role("dialog", name="网络与数据源")
        def action(name):
            return dialog.get_by_role("button", name=name, exact=True)
        def card(name):
            return dialog.locator(".source-card").filter(has_text=name)
        def capture(step):
            self.assertTrue(dialog.evaluate("el => el.scrollWidth <= el.clientWidth"))
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
            if folder := os.getenv("EXPLORER_SCREENSHOTS"):
                page.screenshot(path=str(Path(folder) / f"app-sources-{step}.png"))

        picker.click()
        if mode == "website":
            self.assertEqual(action("添加数据源").count(), 0)
            self.assertEqual(action("设为默认").count(), 0)
            self.assertFalse(any(path.startswith("/client/") for path in requests))
            return

        action("添加数据源").click()
        label = dialog.get_by_label("名称", exact=True)
        origin = dialog.get_by_label("Explorer 源站地址", exact=True)
        label.fill("家里的节点")
        origin.fill("http://example.test")
        action("检测连接").click()
        dialog.get_by_text("地址格式有误", exact=False).wait_for()
        self.assertFalse(self.custom.seen)
        origin.fill(self.endpoint + "/")
        self.custom.data[OVERVIEW] = dict(HEAD, schema_version="unsupported")
        action("检测连接").click()
        dialog.get_by_text("接口版本不兼容", exact=False).wait_for()
        self.assertTrue(action("保存").is_disabled())
        self.custom.data[OVERVIEW] = dict(HEAD, network=dict(NETWORK, chain_id="1"))
        action("检测连接").click()
        dialog.get_by_text("链身份不匹配", exact=False).wait_for()
        self.assertTrue(action("保存").is_disabled())
        self.custom.data[OVERVIEW] = dict(HEAD, bitcoin_version=1)
        self.custom.data["/api/usdb/v1/bitcoin/status"] = (503, {"error": {"code": "BITCOIN_NOT_READY"}})
        action("检测连接").click()
        dialog.get_by_text("检测通过", exact=False).wait_for()
        self.assertIn("已索引 #154,516", dialog.locator(".source-result").inner_text())
        self.assertIn("Bitcoin 浏览接口 · 节点尚未就绪", dialog.locator(".source-result").inner_text())
        self.assertTrue(action("保存").is_enabled())
        page.set_viewport_size({"width": 320, "height": 620})
        action("保存").scroll_into_view_if_needed()
        capture("test-320")
        origin.fill("http://192.168.1.100:28080")
        self.assertTrue(action("保存").is_disabled())
        origin.fill(self.endpoint)
        action("检测连接").click()
        dialog.get_by_text("检测通过", exact=False).wait_for()
        page.set_viewport_size({"width": 1280, "height": 820})
        dialog.evaluate("el => el.scrollTop = 0")
        capture("test-1280")
        before = len(self.custom.seen)
        action("保存").click()
        home = card("家里的节点")
        home.wait_for()
        self.assertEqual(before, len(self.custom.seen))
        self.assertTrue(card("内置来源").locator(".source-option").is_disabled())
        self.assertNotIn("家里的节点", page.locator("aside").inner_text())
        home.get_by_text("编辑").click()
        label.fill("家中测试节点")
        action("检测连接").click()
        action("保存").click()
        custom = card("家中测试节点")
        custom.get_by_text("设为默认").click()
        action("确认设为默认").click()
        custom.get_by_text("默认来源", exact=True).wait_for()
        self.assertTrue(custom.get_by_text("移除").is_disabled())
        self.assertTrue(card("内置来源").locator(".source-option").is_disabled())
        page.set_viewport_size({"width": 538, "height": 346})
        custom.scroll_into_view_if_needed()
        capture("choose-538")
        action("关闭").click()
        page.reload()
        page.get_by_text("探索 USDB 网络", exact=True).wait_for()
        self.assertNotIn("家中测试节点", page.locator("aside").inner_text())
        # Simulate a new tab without a source preference. No traffic to the packaged origin.
        self.app.tokens = 24
        original = len(self.upstream.seen)
        page.evaluate("sessionStorage.clear()")
        page.reload()
        page.locator(".source-badge").get_by_text("家中测试节点", exact=True).wait_for()
        self.assertEqual(original, len(self.upstream.seen))
        self.assertIn("HTTP 未加密", page.locator("footer").inner_text())
        self.assertNotIn(self.endpoint, page.url)
        self.assertNotIn(self.endpoint, page.evaluate("JSON.stringify(sessionStorage)"))
        self.custom.data[OVERVIEW] = (503, {})
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("暂时无法连接数据源", exact=False).wait_for()
        self.assertEqual(original, len(self.upstream.seen))
        picker.click()
        card("内置来源").get_by_text("设为默认").click()
        action("确认设为默认").click()
        card("内置来源").get_by_text("默认来源", exact=True).wait_for()
        self.assertTrue(custom.get_by_text("移除").is_disabled())
        card("内置来源").get_by_text("切换").click()
        page.get_by_role("heading", name="探索 USDB 网络").wait_for()
        self.assertEqual(page.locator(".source-badge").count(), 0)
        picker.click()
        custom.get_by_text("移除").click()
        action("确认移除").click()
        dialog.get_by_text("已移除数据源。", exact=True).wait_for()
        self.assertEqual(custom.count(), 0)
        action("关闭").click()
        page.reload()
        page.get_by_role("heading", name="探索 USDB 网络").wait_for()
        picker.click()
        action("添加数据源").wait_for()
        self.assertEqual(dialog.locator(".source-option").count(), 1)
        self.assertEqual(page.evaluate("operations"), [])
        self.assertFalse(any(self.endpoint in p for p in requests))

    def review_navigation(self, page, mode):
        site = page.url.split("#")[0]
        root = site + "#/" + NETWORK["bundle_id"] + "/"
        back = page.locator(".back")
        crumbs = page.locator(".breadcrumbs")
        self.assertNotIn("链上数据只读", page.locator("body").inner_text())
        page.locator("button.network").click()
        about = page.locator(".about-client")
        self.assertIn("BuckyOS App" if mode == "app" else "公开网站", about.inner_text())
        self.assertIn("链上数据只读", about.inner_text())
        page.keyboard.press("Escape")
        page.locator("input").fill(ADDRESS)
        page.locator("input").press("Enter")
        page.get_by_text("转出 · 执行成功", exact=True).wait_for()
        self.assertEqual(back.get_attribute("aria-label"), "返回概览")
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("转出 · 待打包", exact=True).wait_for()
        self.assertEqual(back.get_attribute("aria-label"), "返回上一页")
        second = page.url
        row = page.locator(".activity a[href*='/transaction/']").first
        row.scroll_into_view_if_needed()
        y = page.evaluate("scrollY")
        self.assertGreater(y, 0)
        row.click()
        page.get_by_role("heading", name="交易详情").wait_for()
        self.assertEqual(back.get_attribute("aria-label"), "返回地址详情")
        self.assertFalse(crumbs.is_visible())
        self.assertTrue(back.locator("svg").is_visible())
        for width in (320, 538, 1280):
            page.set_viewport_size({"width": width, "height": 346 if width < 800 else 760})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder := os.getenv("EXPLORER_SCREENSHOTS"):
                page.screenshot(path=str(Path(folder) / f"{mode}-m5-return-{width}.png"))
        self.assertTrue(crumbs.is_visible())
        self.assertEqual(crumbs.locator("a").get_attribute("href"), "#/" + NETWORK["bundle_id"] + "/transactions")
        page.set_viewport_size({"width": 538, "height": 346})
        back.press("Enter")
        page.get_by_text("转出 · 待打包", exact=True).wait_for()
        self.assertEqual(page.url, second)
        page.wait_for_function("y => Math.abs(scrollY - y) <= 1", arg=y)
        self.assertTrue(page.evaluate("document.activeElement === document.querySelector('main')"))
        self.app.tokens = 24
        page.goto(root + "block/154516")
        page.get_by_text("块内交易", exact=True).wait_for()
        self.assertEqual(back.get_attribute("href"), "#/" + NETWORK["bundle_id"] + "/blocks")
        length = page.evaluate("history.length")
        back.click()
        page.get_by_text("最新区块", exact=True).wait_for()
        self.assertEqual(page.url, root + "blocks")
        self.assertEqual(page.evaluate("history.length"), length)
        page.set_viewport_size({"width": 1280, "height": 760})
        page.get_by_text("#154,516", exact=True).click()
        page.get_by_text("块内交易", exact=True).wait_for()
        crumbs.get_by_text("区块列表", exact=True).click()
        page.get_by_text("最新区块", exact=True).wait_for()
        self.assertEqual(back.get_attribute("aria-label"), "返回区块详情")
        page.locator("nav").get_by_text("概览", exact=True).click()
        page.locator(".index-status").wait_for()

    def review_index(self, page, mode, requests):
        # Only advance the monotonic observation clock, leaving SSO expiry and polling real.
        page.evaluate("performance.now = () => window.sampleTime")
        height = int(HEAD["chain"]["height"])
        data = self.upstream.data
        count = 0

        def observe(gap, seconds, expected, warning=False, overview=None, reads=1):
            nonlocal count
            count += 1
            stamp = f"2026-12-30T01:04:{count:02}"
            chain = dict(HEAD["chain"], height=str(height + gap), hash=TX if gap else HASH)
            data[OVERVIEW] = dict(overview or dict(HEAD, chain=chain), updated_at=stamp + "Z")
            self.app.tokens = 24
            before = len(requests)
            page.evaluate("value => window.sampleTime = value", seconds * 1000)
            page.get_by_text("刷新", exact=True).click()
            page.locator("footer").get_by_text(stamp.replace("T", " ") + " UTC").wait_for()
            self.assertEqual(page.locator(".index-status").inner_text(), expected)
            self.assertEqual(page.locator(".index-delay").count(), int(warning))
            self.assertEqual(sum(p.endswith("/overview") for p in requests[before:]), reads)

        self.assertEqual(page.locator(".index-status").inner_text(), "已同步")
        for gap in (1, 2, 3, 10):
            observe(gap, gap, ("正常" if gap <= 2 else "同步中") + f" · 相差 {gap} 块")
            self.assertTrue(page.get_by_text("#154,516", exact=True).is_visible())
        if folder := os.getenv("EXPLORER_SCREENSHOTS"):
            observe(1, 12, "正常 · 相差 1 块")
            page.screenshot(path=str(Path(folder) / f"{mode}-m5-normal.png"))
        syncing = "同步中 · 相差 11 块"
        for seconds in (20, 50, 79):
            observe(11, seconds, syncing)
        observe(11, 80, "索引延迟 · 相差 11 块", warning=True)
        if folder := os.getenv("EXPLORER_SCREENSHOTS"):
            page.screenshot(path=str(Path(folder) / f"{mode}-m5-delay.png"))
        page.locator("nav").get_by_text("Bitcoin", exact=True).click()
        page.get_by_role("heading", name="探索 Bitcoin 与 USDB").wait_for()
        self.assertEqual(page.locator(".index-delay").count(), 0)
        page.locator("nav").get_by_text("概览", exact=True).click()
        page.locator(".index-delay").wait_for()
        page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {value:true, configurable:true})
            document.dispatchEvent(new Event('visibilitychange'))
            delete document.hidden
            document.dispatchEvent(new Event('visibilitychange'))
        }""")
        page.locator(".index-status").get_by_text(syncing, exact=True).wait_for()
        observe(11, 110, syncing)
        observe(11, 162, syncing)
        observe(2, 182, "正常 · 相差 2 块")
        observe(11, 202, syncing)
        observe(11, 226, syncing)
        data[OVERVIEW] = (503, {"error": {"code": "SOURCE_UNAVAILABLE"}})
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("暂时无法连接数据源", exact=False).wait_for()
        self.assertEqual(page.locator(".index-status").count(), 0)
        observe(11, 264, syncing)
        observe(0, 266, "已同步")
        observe(0, 268, "尚未索引", overview=dict(HEAD, explorer=dict(status="empty")))
        observe(0, 270, "暂不可用", overview=dict(HEAD, explorer=dict(status="unavailable")))
        stale = dict(HEAD["explorer"], height=str(height-1), hash=BLOCK["parent_hash"])
        observe(0, 272, "已同步", overview=dict(HEAD, explorer=stale))
        self.assertEqual(page.locator(".numbers strong").nth(1).inner_text(), "154,516")
        intermediate = dict(HEAD, explorer=stale, chain=dict(HEAD["chain"], height=str(height+1), hash=TX))
        observe(0, 274, "采样更新中", overview=intermediate, reads=2)
        self.assertEqual(page.locator(".numbers strong").nth(1).inner_text(), "154,515")
        # A block mined between the two upstream reads can put the index ahead.
        old_head = dict(HEAD["chain"], height=str(height-1), hash=BLOCK["parent_hash"])
        ahead = dict(HEAD, chain=old_head)
        samples = iter([ahead, dict(HEAD, updated_at="2026-12-30T01:05:00Z")])

        def sample(route):
            data[OVERVIEW] = next(samples)
            route.fallback()

        page.route("**/overview", sample, times=2)
        before = len(requests)
        page.get_by_text("刷新", exact=True).click()
        page.locator("footer").get_by_text("01:05:00 UTC", exact=False).wait_for()
        self.assertEqual(page.locator(".index-status").inner_text(), "已同步")
        self.assertEqual(sum(p.endswith("/overview") for p in requests[before:]), 2)
        before = len(requests)
        data[OVERVIEW] = ahead
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("浏览器索引高于当前链头", exact=False).wait_for()
        self.assertEqual(len(requests) - before, 2)
        data[OVERVIEW] = dict(HEAD, explorer=stale, chain=dict(HEAD["chain"], hash=TX))
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("同一高度的区块哈希不一致，已暂停展示。", exact=True).wait_for()
        self.assertEqual(page.locator(".row").count(), 0)
        data[OVERVIEW] = HEAD
        self.app.tokens = 24

    def review_network(self, page, requests, mode):
        site = page.url.split("#")[0]
        prefix = "#/" + NETWORK["bundle_id"] + "/"
        root = site + prefix
        picker = page.locator("button.network")
        options = page.locator(".source-option")
        west = options.filter(has_text="west")
        default = options.filter(has_text="默认来源")
        mirror = PREFIX + "sources/west/" if mode == "app" else "/sources/west/api/"
        folder = os.getenv("EXPLORER_SCREENSHOTS")
        self.mirror.data[OVERVIEW] = dict(HEAD, network=dict(NETWORK, chain_id="1"))
        self.app.tokens = 24
        picker.click()
        self.assertTrue(page.get_by_role("button", name="USDB 主网", exact=False).is_disabled())
        self.assertTrue(default.is_disabled())
        if mode == "app":
            self.assertIn("仅适合可信内网", page.locator(".directory").inner_text())
        for width in (320, 538, 1024):
            page.set_viewport_size({"width": width, "height": 346 if width == 538 else 820})
            self.assertTrue(page.locator(".directory").evaluate("e => e.scrollWidth <= e.clientWidth"))
            if folder:
                page.screenshot(path=str(Path(folder) / f"{mode}-directory-{width}.png"))
        before = len(requests)
        west.click()
        page.get_by_text("数据源不属于当前网络（USDB 测试网），已停止展示。", exact=True).wait_for()
        self.assertNotIn("154,516", page.locator("body").inner_text())
        def reads(paths):
            return [p for p in paths if p.startswith(("/api/", "/client/", "/sources/"))]
        self.assertEqual(reads(requests[before:]), [mirror + ("overview" if mode == "app" else "usdb/v1/overview")])
        self.assertEqual(page.locator(".portals").count(), 0)
        self.mirror.data[OVERVIEW] = (503, {"error": {"code": "SOURCE_UNAVAILABLE"}})
        page.reload()
        page.get_by_text("暂时无法连接数据源", exact=False).wait_for()
        self.assertEqual(len([p for p in requests[before:] if p.startswith(mirror)]), 2)
        self.assertNotIn("154,516", page.locator("body").inner_text())
        picker.click()
        default.click()
        page.get_by_text("探索 USDB 网络", exact=True).wait_for()
        self.assertEqual(page.url, root)
        self.mirror.data[OVERVIEW] = dict(HEAD, anchors=ANCHORS)
        self.mirror.data[PINNED] = CANDIDATES
        self.mirror.data[LAST] = LAST_PAGE
        self.app.tokens = 24
        page.goto(root + "address/" + ADDRESS)
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("转出 · 待打包", exact=True).wait_for()
        page.locator("nav").get_by_text("概览", exact=True).click()
        page.get_by_text("探索 USDB 网络", exact=True).wait_for()
        picker.click()
        west.click()
        page.get_by_text("#967,967", exact=True).wait_for()
        self.assertEqual(page.get_by_role("button", name="添加测试网到钱包").count(), 0)
        self.assertIsNone(page.evaluate("history.state"))
        page.go_back()
        page.get_by_text("转出 · 执行成功", exact=True).wait_for()
        self.assertEqual(page.url, root + "address/" + ADDRESS)
        page.reload()
        page.get_by_text("转出 · 执行成功", exact=True).wait_for()
        self.assertIn("west", page.locator("aside").inner_text())
        self.assertNotIn("west", page.url)

        page.evaluate("""() => {
          Object.defineProperty(navigator, "clipboard", {value: {
            writeText: async value => {window.copied = value}
          }})
        }""")
        share = page.get_by_role("button", name="复制公开链接", exact=True)
        links = {}

        def copied(expected):
            share.wait_for()
            before = len(requests)
            share.click()
            links[expected] = page.evaluate("window.copied")
            self.assertEqual(links[expected], PUBLIC + prefix + expected)
            self.assertEqual(reads(requests[before:]), [])

        start = len(requests)
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("转出 · 待打包", exact=True).wait_for()
        copied("address/" + ADDRESS.lower())
        snapshot = "/".join(["967957", STATE["system_state_id"], STATE["snapshot_id"], BTC_HASH])
        for route, expected in [
                ("block/154516", "block/" + HASH), ("anchor/154516", "anchor/" + HASH),
                ("economics/154516", "economics/" + HASH), ("search/" + TX, "transaction/" + TX),
                ("address/" + ADDRESS + "/internal-transactions", "address/" + ADDRESS.lower() + "/internal-transactions"),
                ("btc/967957", "btc/" + BTC_HASH), ("pass/" + PASS, "pass/" + PASS + "/" + snapshot),
                ("history/" + PASS + "/" + snapshot, "history/" + PASS + "/" + snapshot),
                ("passes/" + snapshot + "?cursor=" + LAST.split("&cursor=")[-1], "passes/" + snapshot)]:
            self.app.tokens = 24
            with self.subTest(mode=mode, route=route[:20]):
                page.goto(root + route)
                copied(expected)
        self.assertTrue(all(p.startswith(mirror) for p in reads(requests[start:])))
        if mode == "app":
            self.review_anonymous_links(page.context.browser, [
                (links["block/" + HASH], "块内交易", "/api/v2/blocks/" + HASH),
                (links["pass/" + PASS + "/" + snapshot], "历史矿工证", HISTORY),
            ])
        page.set_viewport_size({"width": 320, "height": 760})
        page.goto(root + "block/154516")
        page.get_by_text("块内交易", exact=True).wait_for()
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        page.evaluate("() => {navigator.clipboard.writeText = () => Promise.reject()}")
        share.click()
        manual = page.get_by_label("公开链接地址")
        self.assertEqual(manual.input_value(), PUBLIC + prefix + "block/" + HASH)
        if folder:
            page.screenshot(path=str(Path(folder) / f"{mode}-manual.png"))
        page.get_by_role("dialog").get_by_text("关闭").click()
        page.goto(root + "saved")
        page.locator("main").get_by_text("个人收藏", exact=True).first.wait_for()
        self.assertFalse(share.count())
        before = len(requests)
        page.goto(site + "#/usdb-mainnet-v1/address/" + ADDRESS)
        page.get_by_text("该链接的网络尚未开放或已停用", exact=False).wait_for()
        self.assertEqual(reads(requests[before:]), [])
        self.assertFalse(share.count())

        # A delayed mirror reply must never replace the newly selected source.
        self.app.tokens = 24
        page.set_viewport_size({"width": 1024, "height": 820})
        held = []
        def pause(route):
            held.append(route)
        match = "**/sources/west/**/overview" if mode == "website" else "**/sources/west/overview"
        page.route(match, pause)
        with page.expect_request(lambda req: req.url.endswith("/overview")):
            page.goto(root)
        picker.click()
        default.click()
        page.get_by_text("探索 USDB 网络", exact=True).wait_for()
        self.assertEqual(len(held), 1)
        held[0].fulfill(status=503, json={"error": {"code": "SOURCE_UNAVAILABLE"}})
        page.unroute(match, pause)
        page.wait_for_timeout(100)
        self.assertTrue(page.get_by_text("探索 USDB 网络", exact=True).is_visible())
        self.assertNotIn("west", page.locator("aside").inner_text())

        # A retired preference cannot implicitly select the default source.
        key = page.evaluate("Object.keys(sessionStorage).find(k => k.startsWith('usdb-explorer:'))")
        self.assertIn(NETWORK["genesis_hash"], key)
        page.evaluate("key => sessionStorage.setItem(key, 'retired')", key)
        before = len(requests)
        page.reload()
        page.get_by_text("此来源已不可用", exact=False).wait_for()
        self.assertEqual(reads(requests[before:]), [PREFIX + "sources/retired/overview"] if mode == "app" else [])
        picker.click()
        default.click()
        page.get_by_text("探索 USDB 网络", exact=True).wait_for()
        before = len(requests)
        page.goto(root + "block/154516?source=west")
        page.get_by_text("查询标识或分页参数无效", exact=False).wait_for()
        self.assertFalse(share.count())
        self.assertFalse(any("west" in p for p in requests[before:]))

        if mode == "app":
            # Even corrupt display metadata must not label a DNS name as a LAN IP.
            original = self.app.directory
            try:
                self.app.directory = [original[0], dict(id="west", origin="http://10.example.test")]
                self.app.tokens = 24
                page.goto(root)
                page.reload()
                page.get_by_text("来源目录配置无效，请联系管理员。", exact=True).wait_for()
                self.assertNotIn("10.example.test", page.locator("body").inner_text())
            finally:
                self.app.directory = original

    def review_anonymous_links(self, browser, cases):
        # Open actual clipboard values in a fresh, anonymous website context.
        origin = PUBLIC.removesuffix("/preview/")
        seen = []

        def public_site(route):
            request = route.request
            self.assertEqual(request.method, "GET")
            self.assertTrue(request.url.startswith(origin + "/"))
            self.assertNotIn("cookie", request.all_headers())
            path = request.url.removeprefix(origin)
            if path.startswith("/api/"):
                seen.append(path)
                route.fulfill(json=self.upstream.data[path])
            else:
                self.assertTrue(path == "/preview/" or path.startswith("/preview/assets/"))
                asset = path.removeprefix("/preview/") or "index.html"
                route.fulfill(path=ROOT / "web/dist" / asset)

        public = browser.new_context()
        try:
            recipient = public.new_page()
            recipient.set_default_timeout(5000)
            recipient.route("**/*", public_site)
            for url, title, path in cases:
                recipient.goto(url)
                recipient.get_by_text(title, exact=True).wait_for()
                self.assertIn(path, seen)
            self.assertFalse(any("cursor=" in p or "west" in p for p in seen))
        finally:
            public.close()

    def review_trends(self, page, requests, mode, folder):
        nav = page.locator("nav")
        start = len(requests)
        nav.get_by_role("button", name="USDB", exact=True).click()
        nav.get_by_text("统计与趋势", exact=True).click()
        page.get_by_text("覆盖 24 / 24 块", exact=True).wait_for()
        page.get_by_text("平均出块间隔 5.00 秒", exact=True).wait_for()
        self.assertTrue(page.url.endswith("/trends"))
        self.assertIn("9,007,199,254.741993000000000001 USDB", page.locator(".trends").inner_text())
        self.assertEqual(page.locator(".trend-totals b").first.inner_text(), "≈ 0.02808")
        page.get_by_text("0.028080000000000024 USDB", exact=True).wait_for()
        self.assertEqual(page.locator(".trend-totals b").nth(2).inner_text(), "60")
        self.assertEqual(page.locator(".trend-totals b").nth(3).inner_text(), "1,260,000")
        page.locator(".trend-totals button").nth(1).click()
        page.get_by_text("每块交易手续费", exact=True).wait_for()
        page.get_by_role("button", name="定位峰值 #154,512").click()
        self.assertEqual(page.get_by_role("slider").input_value(), "19")
        page.get_by_role("slider").press("End")
        page.get_by_role("slider").press("ArrowLeft")
        self.assertEqual(page.locator(".trend-position a").get_attribute("title"), BLOCK["parent_hash"])
        page.get_by_role("button", name="后一个统计区块").click()
        self.assertTrue(page.get_by_text("核对本块经济").get_attribute("href").endswith(HASH))
        for size in (60, 120, 24):
            page.get_by_role("button", name=f"{size} 块", exact=True).click()
            self.assertEqual(page.locator(".plot svg g").count(), size)
        self.assertFalse(any("economics" in path for path in requests[start:]))
        self.assertEqual(sum(path.endswith("/trends") for path in requests[start:]), 1)
        for width in (1280, 921, 538, 320):
            page.set_viewport_size({"width": width, "height": 850})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder:
                page.screenshot(path=str(Path(folder) / f"{mode}-trends-{width}.png"), full_page=True)
        data = self.upstream.data
        refresh = page.get_by_text("刷新", exact=True)
        with patch.dict(data, {TRENDS: dict(trend_sample(3), status="partial", issue="ECONOMICS_HISTORY_UNAVAILABLE")}):
            refresh.click()
            page.get_by_text("仅统计已有的 3 个连续区块", exact=False).wait_for()
            self.assertEqual(page.locator(".plot svg g").count(), 3)
        with patch.dict(data, {TRENDS: trend_sample(1)}):
            refresh.click()
            page.get_by_text("仅有一个区块", exact=True).wait_for()
            self.assertTrue(page.get_by_role("slider").is_disabled())
        zeros = trend_sample(3)
        for row in zeros["items"]:
            row.update(transactions=0, failed=0, gas_used="0")
            row["amounts"].update(fees_atoms="0", miner_fees_atoms="0", dao_fees_atoms="0")
        with patch.dict(data, {TRENDS: zeros}):
            refresh.click()
            page.get_by_text("覆盖 3 / 24 块", exact=True).wait_for()
            page.locator(".trend-totals button").nth(1).click()
            page.get_by_text("所选区块的交易手续费均为 0。", exact=True).wait_for()
        bad = trend_sample(3)
        bad["items"][1]["hash"] = TX
        with patch.dict(data, {TRENDS: bad}):
            refresh.click()
            page.get_by_text("历史状态不匹配", exact=False).wait_for()
            self.assertEqual(page.locator(".plot").count(), 0)
        self.app.tokens = 24
        for status, code, message in ((404, "NOT_FOUND", "没有提供统计接口"),
                                      (503, "TRENDS_DISABLED", "未启用统计采样"),
                                      (409, "STATE_CHANGED", "历史状态不匹配")):
            with patch.dict(data, {TRENDS: (status, {"error": {"code": code}})}):
                refresh.click()
                page.get_by_text(message, exact=False).wait_for()
                self.assertEqual(page.locator(".plot").count(), 0)
        page.get_by_text("查询单块经济", exact=True).click()
        page.locator("main").get_by_text("统计与趋势", exact=True).click()
        page.get_by_text("核对本块经济", exact=True).click()
        page.get_by_text("分账已核对", exact=True).wait_for()
        self.assertIn("economics/" + HASH, page.url)

    def review_favorites(self, page, requests, mode, folder, proxy):
        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        def edit(label, note):
            page.get_by_label("标签（选填）").fill(label)
            page.get_by_label("备注（选填）").fill(note)
            button("保存").click()
            page.get_by_role("dialog").wait_for(state="hidden")

        root = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/"
        page.goto(root + "address/" + ADDRESS)
        button("收藏地址").click()
        edit("测试钱包", "我的测试账户")
        page.goto(root + "pass/" + PASS)
        button("关注矿工证").click()
        edit("第一张矿工证", "观察能量变化")
        before = len(requests)
        upstream = len(self.upstream.seen)
        page.locator("nav").get_by_text("收藏", exact=True).click()
        page.get_by_text("测试钱包", exact=True).wait_for()
        page.reload()
        page.get_by_text("观察能量变化", exact=True).wait_for()
        self.assertEqual(page.url, root + "saved")
        self.assertEqual(page.locator(".saved-list li").count(), 2)
        for width in (1280, 921, 538, 421, 320):
            page.set_viewport_size({"width": width, "height": 850})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder:
                page.screenshot(path=str(Path(folder) / f"{mode}-saved-{width}.png"), full_page=True)
        page.get_by_label("搜索收藏").fill("账户")
        self.assertEqual(page.locator(".saved-list li").count(), 1)
        button("编辑").click()
        edit("奖励钱包", "我的测试账户")
        page.get_by_label("搜索收藏").fill("")
        page.locator(".saved-filters button").last.click()
        self.assertEqual(page.locator(".saved-list li").count(), 1)
        self.assertEqual(page.locator(".saved-list a").get_attribute("href"), "#/" + NETWORK["bundle_id"] + "/pass/" + PASS)
        button("导出").click()
        with page.expect_download() as download:
            button("下载 JSON").click()
        exported = json.loads(download.value.path().read_text())
        self.assertEqual(exported.keys(), {"version", "revision", "items", "network"})
        self.assertEqual(exported["network"]["genesis_hash"], NETWORK["genesis_hash"])
        self.assertEqual([row["id"] for row in exported["items"]], [ADDRESS, PASS])
        button("移除").click()
        button("确认移除").click()
        button("重置筛选").click()
        button("添加收藏").click()
        entry = page.get_by_label("USDB 地址或矿工证铭文 ID")
        entry.fill("0x123")
        button("保存").click()
        page.get_by_text("请输入完整的 USDB 地址", exact=False).wait_for()
        entry.fill(ADDRESS.upper())
        button("保存").click()
        page.get_by_text("此对象已收藏", exact=False).wait_for()
        entry.fill(PASS)
        edit("矿工证", "")
        button("清空收藏").click()
        button("取消").click()
        self.assertEqual(page.locator(".saved-list li").count(), 2)
        self.assertEqual(len(self.upstream.seen), upstream)
        for path in requests[before:]:
            if path.startswith(("/client/", "/api/")):
                self.assertEqual((mode, path), ("app", PREFIX + "favorites"))
        self.app.tokens = 24
        page.get_by_text("奖励钱包", exact=True).click()
        page.get_by_text("地址详情", exact=True).wait_for()
        self.assertEqual(page.url, root + "address/" + ADDRESS)
        button("收藏地址").click()
        self.assertEqual(page.get_by_label("标签（选填）").input_value(), "奖励钱包")
        button("取消").click()
        page.locator("nav").get_by_text("收藏", exact=True).click()
        self.app.tokens = 24
        page.get_by_text("奖励钱包", exact=True).wait_for()
        other = page.context.new_page()
        other.set_default_timeout(5000)
        other.route("**/*", proxy)
        other.goto(root + "saved")
        other.locator("li").filter(has_text="奖励钱包").get_by_text("编辑", exact=True).click()
        other.get_by_label("备注（选填）").fill("新版备注")
        other.get_by_role("button", name="保存", exact=True).click()
        other.get_by_text("新版备注", exact=True).wait_for()
        other.close()
        button("清空收藏").click()
        button("确认清空").click()
        page.get_by_text("收藏已在其他窗口中更新", exact=False).wait_for()
        button("重新载入").click()
        page.get_by_text("新版备注", exact=True).wait_for()
        if mode == "app":
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide'))")
            page.get_by_text("收藏已隐藏", exact=False).wait_for()
            self.assertNotIn("奖励钱包", page.locator("body").inner_text())
            button("重新载入").click()
        button("清空收藏").click()
        if mode == "app":
            self.verify.return_value = False
            button("确认清空").click()
            page.get_by_text("BuckyOS 会话已变化", exact=False).wait_for()
            self.assertNotIn("奖励钱包", page.locator("body").inner_text())
            self.verify.return_value = True
            button("重新载入").click()
            page.get_by_text("奖励钱包", exact=True).wait_for()
            button("清空收藏").click()
        button("确认清空").click()
        page.get_by_text("还没有收藏", exact=True).wait_for()
        page.reload()
        page.get_by_text("还没有收藏", exact=True).wait_for()
        if mode == "website":
            page.evaluate("""() => new Promise((resolve, reject) => {
              const open = indexedDB.open("usdb-explorer-favorites")
              open.onsuccess = () => {
                const tx = open.result.transaction("networks", "readwrite")
                const store = tx.objectStore("networks")
                const keys = store.getAllKeys()
                keys.onsuccess = () => store.put({version: 2, revision: 9, items: []}, keys.result[0])
                tx.oncomplete = () => { open.result.close(); resolve() }
                tx.onabort = () => reject()
              }
            })""")
            page.reload()
            page.get_by_text("收藏格式异常", exact=False).wait_for()
            self.assertEqual(button("添加收藏").count(), 0)
            self.assertNotIn("/client/v1/", next((ROOT / "web/dist/assets").glob("*.js")).read_text())
        else:
            self.assertNotIn("indexedDB", next((ROOT / "web/dist-buckyos/assets").glob("*.js")).read_text())

    def review_chain_lists(self, page, requests, mode, folder):
        nav = page.locator("nav")
        text = lambda label: page.get_by_text(label, exact=True)
        data = self.upstream.data
        root = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/"

        def inspect(name):
            for width in (1280, 921, 538, 320):
                page.set_viewport_size({"width": width, "height": 850})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                if folder:
                    page.screenshot(path=str(Path(folder) / f"{mode}-{name}-{width}.png"), full_page=True)

        nav.get_by_role("button", name="USDB", exact=True).click()
        nav.get_by_text("账户排行", exact=True).click()
        text("余额排名").wait_for()
        self.assertIn("9,007,199,254,740,993", page.locator(".accounts tbody tr").first.inner_text())
        self.assertIn("9,007,199,254.740993000000000001 USDB", page.locator("table").inner_text())
        self.assertNotIn("never-forward", page.locator("body").inner_text())
        self.assertEqual(page.locator(".accounts tbody tr").count(), 3)
        inspect("accounts")
        text("下一页").click()
        page.locator(".accounts td b").get_by_text("4", exact=True).wait_for()
        self.assertIn("transactions_count=0", requests[-1])
        page.reload()
        page.locator(".accounts tbody").get_by_text("未知", exact=False).wait_for()
        self.assertIn("0.000000000000000001 USDB", page.locator("table").inner_text())
        page_two = ACCOUNTS + "?" + urlencode(RANK_CURSOR)
        next_params = dict(hash="0x" + "1"*40, fetched_coin_balance="1", transactions_count="", items_count=1)
        page_three = ACCOUNTS + "?" + urlencode(next_params)
        with patch.dict(data, {page_two: dict(data[page_two], next_page_params=next_params),
                               page_three: dict(items=[dict(hash="0x"+"2"*40, coin_balance="1", transactions_count="0")])}):
            text("刷新").click()
            text("下一页").click()
            page.locator(".accounts td b").get_by_text("5", exact=True).wait_for()
            page.reload()
            page.locator(".accounts td b").get_by_text("5", exact=True).wait_for()
            text("上一页").click()
            page.locator(".accounts td b").get_by_text("4", exact=True).wait_for()
        text("上一页").click()
        self.app.tokens = 24
        page.locator(".accounts a").first.click()
        text("地址详情").wait_for()
        self.assertNotIn("internal-transactions", requests[-1])
        text("查看地址内部交易").click()
        text("地址内部交易").wait_for()
        self.assertEqual(page.locator(".calls tbody tr").count(), 2)
        text("下一页").click()
        page.locator(".call-index").get_by_text("#1", exact=True).wait_for()
        self.assertIn("transaction_index=0&index=2", requests[-1])
        page.get_by_role("link", name="查看地址详情", exact=True).click()
        text("地址详情").wait_for()
        self.app.tokens = 24
        nav.get_by_role("button", name="USDB", exact=True).click()
        nav.get_by_text("内部交易", exact=True).click()
        text("调用失败").wait_for()
        self.assertEqual(page.locator(".call-index").all_text_contents(), ["#3", "#2"])
        self.assertEqual(page.locator(".calls .call-path a").last.get_attribute("href").split("/")[-1], RANKED[2]["hash"])
        page.locator(".calls summary").first.click()
        page.locator(".calls details[open]").get_by_text("Gas 上限 70,000").wait_for()
        inspect("calls")
        page.locator(".calls td:first-child > a").first.click()
        text("查看交易内部调用").click()
        text("交易内部调用").wait_for()
        self.assertEqual(page.locator(".call-index").all_text_contents(), ["#1", "#2"])
        text("下一页").click()
        text("调用失败").wait_for()
        self.assertEqual(page.locator(".call-index").all_text_contents(), ["#3"])
        text("全部内部交易").click()
        page.get_by_role("heading", name="内部交易", exact=True).wait_for()
        page.get_by_label("查询内部交易").fill(ADDRESS)
        page.get_by_label("查询内部交易").press("Enter")
        text("地址内部交易").wait_for()
        page.get_by_label("查询内部交易").fill(TX)
        page.get_by_label("查询内部交易").press("Enter")
        text("交易内部调用").wait_for()
        self.app.tokens = 24
        with patch.dict(data, {"/api/v2/transactions/" + TX: dict(TRANSFER, status="error"),
                               TX_CALLS: {"items": [dict(CALL, transaction_index=None)]}}):
            text("刷新").click()
            page.get_by_text("父交易执行失败，内部调用产生的状态变更已回滚", exact=False).wait_for()
            text("调用成功").wait_for()
        with patch.dict(data, {TX_CALLS: {"items": [dict(CALL, block_number=123)]}}):
            text("刷新").click()
            text("内部调用与父交易的区块或位置不一致，请重新查询。").wait_for()
            self.assertEqual(page.locator("table").count(), 0)
        with patch.dict(data, {CALLS: {"items": []}}):
            page.goto(root + "internal-transactions")
            page.get_by_text("当前索引未返回内部交易", exact=False).wait_for()
        with patch.dict(data, {CALLS: {"items": [CALL, CALL]}}):
            text("刷新").click()
            page.get_by_text("返回内容无法核对", exact=False).wait_for()
            self.assertNotIn("当前索引未返回内部交易", page.locator("body").inner_text())
        with patch.dict(data, {ACCOUNTS: {"items": RANKED[::-1]}}):
            page.goto(root + "accounts")
            page.get_by_text("返回内容无法核对", exact=False).wait_for()
        with patch.dict(data, {ACCOUNTS: {"items": []}}):
            text("刷新").click()
            text("当前索引未返回更多账户。").wait_for()
        page.goto(root + "accounts?" + urlencode(RANK_CURSOR))
        text("页内 1").wait_for()
        before = len(requests)
        page.goto(root + "accounts?sort=other")
        page.locator("main [role=alert]").wait_for()
        self.assertFalse(any("sort=" in path for path in requests[before:]))
        with patch.dict(data, {"/api/v2/transactions/" + TX: dict(TRANSFER, block_number=None, status=None, timestamp=None)}):
            before = len(requests)
            page.goto(root + "transaction/" + TX + "/internal-transactions")
            text("交易尚未打包，暂无内部调用。").wait_for()
            self.assertFalse(any("internal-transactions" in path for path in requests[before:]))

    def review_miner_and_economics(self, page, requests, mode, folder):
        def inspect(name):
            for width in (1280, 538, 320):
                page.set_viewport_size({"width": width, "height": 850})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                if folder:
                    page.screenshot(path=str(Path(folder) / f"{mode}-{name}-{width}.png"), full_page=True)

        nav = page.locator("nav")
        nav.get_by_text("矿工证", exact=True).click()
        page.get_by_text("26 张 · 活跃标准证", exact=True).wait_for()
        self.assertEqual(page.locator(".rank-row > div:last-child").filter(has_text="9,876 bps").count(), 25)
        inspect("passes")
        data = self.upstream.data
        page.get_by_text("下一页", exact=True).click()
        page.locator(".rank-row b").get_by_text("26", exact=True).wait_for()
        data[PASSES] = dict(CANDIDATES, total="0", items=[], next_cursor=None)
        page.get_by_text("上一页", exact=True).click()
        page.get_by_text("26 张 · 活跃标准证", exact=True).wait_for()
        self.assertIn(BTC_HASH, page.url)
        page.get_by_text("返回当前候选集", exact=True).click()
        page.get_by_text("此快照没有活跃标准证。", exact=True).wait_for()
        data[PASSES] = (404, {})
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("数据源没有提供候选列表", exact=False).wait_for()
        page.locator("input").fill(PASS)
        page.locator("input").press("Enter")
        page.get_by_text("当前矿工证", exact=True).wait_for()
        data[PASSES] = CANDIDATES
        self.app.tokens = 24
        nav.get_by_text("矿工证", exact=True).click()
        page.locator("input").fill("967957")
        page.locator("input").press("Enter")
        page.get_by_text("返回当前候选集", exact=True).wait_for()
        self.assertIn(BTC_HASH, page.url)
        page.get_by_text("下一页", exact=True).click()
        page.locator(".rank-row b").get_by_text("26", exact=True).wait_for()
        self.assertIn("cursor=opaque%2B%2F%3D", requests[-1])
        self.upstream.data[LAST] = dict(LAST_PAGE, external_state=dict(PROFILE["external_state"], snapshot_id="9"*64))
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("历史状态不匹配", exact=False).wait_for()
        self.assertEqual(page.locator(".rank-row").count(), 0)
        self.upstream.data[LAST] = LAST_PAGE
        page.get_by_text("第一页", exact=True).click()
        page.locator(".rank-row > a").first.click()
        page.get_by_text("历史矿工证", exact=True).wait_for()
        self.assertIn("height=967957&state=", requests[-1])
        self.assertIn(BTC_HASH, page.locator("dd .neighbors a").get_attribute("href"))
        page.get_by_text("9,876 bps", exact=True).wait_for()
        page.get_by_text(ADDRESS, exact=True).wait_for()
        inspect("pass")
        historical_url = page.url
        page.get_by_role("button", name="关注矿工证").click()
        page.get_by_text("不保存历史快照", exact=False).wait_for()
        page.get_by_role("button", name="取消").click()
        self.assertEqual(page.url, historical_url)
        self.app.tokens = 24
        previous = sum("economics" in path for path in requests)
        nav.get_by_text("经济", exact=True).click()
        page.get_by_role("heading", name="区块经济", exact=True).wait_for()
        self.assertEqual(sum("economics" in path for path in requests), previous)
        page.locator("input").fill("154516")
        page.locator("input").press("Enter")
        page.get_by_text("分账已核对", exact=True).wait_for()
        self.assertIn("economics/" + HASH, page.url)
        page.get_by_text("9,007,199,254.741993000000000001 USDB", exact=True).wait_for()
        inspect("economics")
        data = self.upstream.data
        report = data[ECONOMICS]
        data[ECONOMICS] = dict(report, economics=dict(REPORT, transactions=[dict(REPORT["transactions"][0], status=0)]))
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("失败 · 矿工与 Dividend", exact=True).wait_for()
        data[ECONOMICS] = dict(report, economics=dict(REPORT, transactions=[dict(REPORT["transactions"][0], gas_used="12")]))
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("返回内容无法核对", exact=False).wait_for()
        self.assertNotIn("逐笔分账", page.locator("body").inner_text())
        minimal = {key: REPORT[key] for key in ("schema_version", "block_number", "block_hash",
                                                "parent_hash", "selector", "status")}
        minimal.update(versions=dict(btcAnchorPolicyVersion=1),
                       amounts={k: v for k, v in REPORT["amounts"].items() if not k.startswith("issued_")})
        data[ECONOMICS] = dict(report, economics=minimal)
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("当前数据源仅提供汇总", exact=False).wait_for()
        self.assertNotIn("分账已核对", page.locator("body").inner_text())
        data[ECONOMICS] = report
        page.get_by_text("刷新", exact=True).click()
        self.app.tokens = 24
        page.locator(".fee-row a").click()
        page.get_by_text("查看本块分账", exact=True).click()
        page.get_by_text("历史矿工证", exact=True).click()
        page.get_by_text("前序铭文", exact=True).wait_for()
        self.app.tokens = 24
        root = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/"
        page.goto(root + "economics/0")
        page.get_by_text("创世块不适用协议增发和交易分账。", exact=True).wait_for()
        zero = dict(REPORT["amounts"], fees_atoms="0", miner_fees_atoms="0", dao_fees_atoms="0")
        data["/api/v2/blocks/" + HASH] = dict(BLOCK, gas_used=0, transactions_count=0)
        data[ECONOMICS] = dict(report, economics=dict(REPORT, amounts=zero, transactions=[]))
        page.get_by_text("核验最新已索引区块", exact=False).click()
        page.get_by_text("本块没有交易，无手续费分配。", exact=True).wait_for()
        data["/api/v2/blocks/" + HASH] = BLOCK
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("返回内容无法核对", exact=False).wait_for()
        data[ECONOMICS] = (409, {"error": {"code": "BLOCK_NOT_CANONICAL"}})
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("区块已不在规范链上", exact=False).wait_for()
        data[ECONOMICS] = report

    def review_activity(self, page, mode, requests):
        self.app.tokens = 24
        base = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/bitcoin/address/" + BTC_ADDRESS
        page.goto(base)
        panel = page.locator(".btc-activity")
        panel.get_by_text("选择一项查询", exact=False).wait_for()
        self.assertFalse(any("btc-address-txs" in path or ADDRESS_API+"transactions" in path for path in requests))

        def click(label):
            panel.get_by_role("button", name=label, exact=True).click()

        click("已确认交易")
        rows = panel.locator(".btc-activity-row")
        rows.first.wait_for()
        self.assertEqual(rows.count(), 25)
        self.assertIn("+408,000 sat", rows.first.inner_text())
        self.assertIn("/bitcoin/tx/", rows.first.locator("a").first.get_attribute("href"))
        click("下一页")
        panel.get_by_text("没有更早的交易。").wait_for()
        self.assertEqual(page.url, base)
        click("上一页")
        rows.first.wait_for()
        click("未花费输出")
        panel.get_by_text("UTXO · 2", exact=False).wait_for()
        self.assertIn("待确认", rows.last.inner_text())
        self.assertFalse(rows.last.locator("a").count())
        for width in (320, 538, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder := os.environ.get("EXPLORER_SCREENSHOTS"):
                Path(folder).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(folder) / f"{mode}-activity-{width}.png"))
        click("待确认交易")
        panel.get_by_text("已达到 50", exact=False).wait_for()
        self.assertIn("−12,000 sat", rows.first.inner_text())
        click("下一页")
        panel.get_by_text("第 2 页").wait_for()
        self.app.tokens = 24
        with patch.dict(self.upstream.data, {ADDRESS_API+"mempool": dict(kind="wrong")}):
            click("重新查询")
            panel.get_by_role("alert").wait_for()
            self.assertFalse(rows.count())
            self.assertIn("1.23456789 BTC", page.locator("main").inner_text())
        click("重新查询")
        rows.first.wait_for()

        # A single Esplora endpoint must work independently of Core, BH and the owner index.
        self.app.tokens = 24
        head = dict(HEAD, bitcoin_address_capabilities=dict(version=1, utxos=True))
        with patch.dict(self.upstream.data, {OVERVIEW: head}):
            page.reload()
            panel.get_by_text("此来源未提供已确认交易、待确认交易。").wait_for()
            self.assertEqual(panel.locator(".switch button").count(), 1)
            click("未花费输出")
            rows.first.wait_for()
            self.assertEqual(rows.count(), 2)
            self.assertFalse(panel.locator("a").count())

    def review_addresses(self, page, mode, requests):
        base = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/bitcoin"
        data = self.upstream.data
        main = page.locator("main")
        folder = os.environ.get("EXPLORER_SCREENSHOTS")
        page.locator("nav").get_by_text("Bitcoin", exact=True).click()
        page.locator(".btc-search").wait_for()
        search = page.get_by_label("搜索链上数据")
        for invalid in (BTC_ADDRESS.lower(), "tb1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs",
                        "bc1Qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs"):
            search.fill(invalid)
            search.press("Enter")
            page.get_by_role("alert").wait_for()
        self.assertFalse(any(BTC_ADDRESS in path for path in requests))
        search.fill(BTC_ADDRESS)
        search.press("Enter")
        page.locator(".balance-detail").wait_for()
        self.assertEqual(page.url, base + "/address/" + BTC_ADDRESS)
        for value in ("1.23456789 BTC", "持有 11 张", "967,957", "967,961", "UTXO"):
            self.assertIn(value, main.inner_text())
        self.assertEqual(page.locator(".balance-plot button").count(), 24)
        page.locator(".balance-plot button").first.focus()
        self.assertIn("967,818", page.locator(".balance-detail").inner_text())
        page.locator(".balance-plot button").last.focus()
        for width in (320, 538, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(folder) / f"{mode}-address-{width}.png"), full_page=True)
        page.get_by_text("1008 块", exact=True).click()
        page.get_by_text("历史已裁剪", exact=False).wait_for()
        page.get_by_text("下一页", exact=False).click()
        page.get_by_text("第一页", exact=True).wait_for()
        self.assertIn(STATE["system_state_id"], page.url)
        self.assertTrue(page.url.endswith("?cursor=1"))
        page.go_back()
        page.get_by_text("查看最新", exact=True).wait_for()
        self.assertIn(STATE["system_state_id"], page.url)
        self.app.tokens = 24
        page.locator(f'a[title="{PASS}"]').click()
        page.get_by_text("历史矿工证", exact=True).first.wait_for()
        page.get_by_text("查看地址", exact=True).click()
        page.get_by_text("查看最新", exact=True).wait_for()
        self.assertIn(STATE["system_state_id"], page.url)
        data[ADDRESS_API+"balance"] = (503, {"error":{"code":"BALANCE_NOT_READY"}})
        page.get_by_text("查看最新", exact=True).click()
        page.get_by_text("余额历史服务正在同步", exact=False).wait_for()
        self.assertIn("持有 11 张", main.inner_text())
        self.app.tokens = 24
        zero = dict(address_records()[ADDRESS_API+"balance"], balance_sat="0", history_floor=967962)
        data[ADDRESS_API+"balance"] = zero
        owner = data[ADDRESS_API+"passes"]
        data[ADDRESS_API+"passes"] = dict(owner, items=[], total=0, ever_valid_owner=True, next_cursor=None)
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("曾有效持有，此高度已无矿工证。", exact=True).wait_for()
        self.assertIn("0.00000000 BTC", main.inner_text())
        self.assertIn("尚未保留可查询", main.inner_text())
        data[ADDRESS_API+"passes"] = dict(owner, script_hash="0"*64)
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("返回内容无法核对", exact=False).wait_for()
        self.assertNotIn("持有 11 张", main.inner_text())
        self.app.tokens = 24
        page.goto(base + "/tx/" + TX[2:] + "/" + BTC_HASH)
        page.get_by_text("查看地址", exact=True).first.wait_for()
        self.assertEqual(page.get_by_text("查看地址", exact=True).count(), 2)
        data["/api/usdb/v1/overview"] = HEAD
        start = len(requests)
        page.get_by_text("查看地址", exact=True).first.click()
        page.get_by_text("当前来源未提供稳定余额", exact=False).wait_for()
        self.assertIn("未提供按地址查询", main.inner_text())
        self.assertFalse(any(BTC_ADDRESS in path for path in requests[start:]))
        page.goto(base + "/address/BC1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ9E75RS")
        page.locator("h1").get_by_text("bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs").wait_for()
        self.assertFalse(any("bc1q" in path for path in requests[start:]))
        self.app.tokens = 24

    def review_stats(self, page, mode, requests):
        data = self.upstream.data
        api = "/api/usdb/v1/bitcoin/"
        sample = data[api + "stats"]
        base = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/bitcoin"
        endpoint = PREFIX + "btc-stats" if mode == "app" else api + "stats"
        folder = os.environ.get("EXPLORER_SCREENSHOTS")
        page.locator("nav").get_by_text("Bitcoin", exact=True).click()
        link = page.locator(".btc-stats-link")
        link.wait_for()
        self.assertNotIn(endpoint, requests)
        link.click()
        page.get_by_text("全网算力估计 · 近 120 块").wait_for()
        self.assertEqual(page.url, base + "/stats")
        self.assertEqual(requests.count(endpoint), 1)
        self.assertFalse(page.get_by_text("复制公开链接", exact=True).count())
        main = page.locator("main")
        for value in ("2.456 sat/vB", "344 sat", "按 5 块估算", "未知", "1.25 ZH/s", "9,150 笔",
                      "3,212,345 vB", "0.101 sat/vB", "12,345,678 sat", "约 4 块", "141,720,500,000,000.75",
                      "采样于 2026-12-30 01:02:03 UTC", "已确认链头 #967,967",
                      f"还差 {2016 - 967967 % 2016:,} 块"):
            self.assertIn(value, main.inner_text())
        for width in (320, 538, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(folder) / f"{mode}-stats-{width}.png"), full_page=True)
        start = len(requests)
        size = page.get_by_label("交易虚拟大小")
        size.fill("1000001")
        page.get_by_role("alert").wait_for()
        self.assertNotIn("344 sat", main.inner_text())
        size.fill("250")
        page.get_by_text("614 sat", exact=True).wait_for()
        self.assertEqual(requests[start:], [])

        def refresh(expected):
            self.app.tokens = 24
            page.get_by_text("刷新", exact=True).click()
            main.get_by_text(expected, exact=False).first.wait_for()

        data[api + "stats"] = dict(sample, mempool=dict(status="loading"), mining=dict(window=120))
        refresh("节点正在加载内存池")
        self.assertNotIn("1.25 ZH/s", main.inner_text())
        self.assertNotIn("9,150 笔", main.inner_text())
        self.assertEqual(size.input_value(), "250")
        data[api + "stats"] = dict(sample, mempool=dict(status="ready", transactions=0, vbytes=0,
                                                       min_sat_kvb="0", total_fee_sats="0"))
        refresh("约 0 块")
        self.assertIn("0 sat/vB", main.inner_text())
        data[api + "stats"] = dict(sample, updated_at="2026-12-29T01:02:03Z")
        refresh("采样时间相差超过两分钟")
        self.assertNotIn("2.456 sat/vB", main.inner_text())
        data[api + "stats"] = dict(sample, fees=sample["fees"][::-1])
        refresh("返回内容无法核对")
        data[api + "stats"] = dict(sample, tip=dict(height=967967, hash="a"*64))
        refresh("同一高度的区块哈希不一致")
        data[api + "stats"] = sample
        refresh("确认费率估算")
        page.locator(".back").click()
        page.get_by_text("最新区块", exact=True).wait_for()
        pending = "e"*64
        data[api + "transactions/" + pending] = (409, dict(error=dict(code="BITCOIN_UNCONFIRMED")))
        page.goto(base + "/tx/" + pending)
        page.get_by_text("Bitcoin 交易待确认").wait_for()
        self.assertNotIn("次确认", main.inner_text())
        self.assertFalse(page.locator(".btc-flow").count())
        data[api + "transactions/" + pending] = dict(data[api + "transactions/" + TX[2:] + "?block=" + BTC_HASH],
                                                     txid=pending, output_count=1, output_sats="100000026",
                                                     outputs=[dict(index=0, value_sats="100000026", type="pubkey")])
        del data[api + "transactions/" + pending]["next_cursor"]
        refresh("实际费率 ≈ 0.501 sat/vB")
        self.assertEqual(page.url, base + "/tx/" + pending + "/" + BTC_HASH)
        self.assertNotIn("待确认", main.inner_text())
        data[OVERVIEW] = dict(HEAD, bitcoin_version=1)
        previous = requests.count(endpoint)
        page.goto(base)
        page.get_by_text("最新区块", exact=True).wait_for()
        self.assertFalse(link.count())
        page.goto(base + "/stats")
        page.get_by_text("此来源尚未提供 Bitcoin 网络统计", exact=False).wait_for()
        self.assertEqual(requests.count(endpoint), previous)

    def review_bitcoin(self, page, mode, requests):
        prefix = "#/" + NETWORK["bundle_id"] + "/"
        base = page.url.split("#")[0] + prefix
        core = "/api/usdb/v1/bitcoin/"
        block = "bitcoin/block/" + BTC_HASH
        tx = "bitcoin/tx/" + TX[2:]
        pinned = tx + "/" + BTC_HASH
        data = self.upstream.data
        folder = os.environ.get("EXPLORER_SCREENSHOTS")
        page.evaluate("""() => Object.defineProperty(navigator, "clipboard", {value: {
            writeText: async value => {window.copied = value}
        }})""")

        def show(name):
            for width in (320, 538, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width, name)
                if folder:
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(Path(folder) / f"{mode}-bitcoin-{name}-{width}.png"))

        links = {}

        def share(path):
            page.get_by_role("button", name="复制公开链接", exact=True).click()
            links[path] = page.evaluate("window.copied")
            self.assertEqual(links[path], PUBLIC + prefix + path)

        def visit(path, expected):
            self.app.tokens = 24
            page.goto(base + path)
            page.get_by_text(expected, exact=False).first.wait_for()

        page.locator("nav").get_by_text("Bitcoin", exact=True).click()
        page.locator(".btc-entry").first.wait_for()
        self.assertEqual(page.locator(".btc-entry").count(), 10)
        for expected in ("#967,967", "#967,961", "#967,959", "#967,000 起", "未启用", "27 个区块"):
            self.assertIn(expected, page.locator("main").inner_text())
        self.assertEqual(page.locator(".btc-entry").first.get_attribute("href"),
                         prefix + "bitcoin/block/" + ANCHORS["tip"]["bestblockhash"])
        show("dashboard")
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("历史区块", exact=True).wait_for()
        page.locator(".btc-entry").first.click()
        page.get_by_text("区块内交易", exact=True).wait_for()
        self.assertEqual(page.url, base + block)
        self.assertIn("230,001 sat", page.locator("main").inner_text())
        show("block")
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("26 – 50 / 1,601", exact=True).wait_for()
        share(block)
        page.get_by_text("上一页", exact=True).click()
        page.get_by_text("1 – 25 / 1,601", exact=True).wait_for()
        self.app.tokens = 24
        page.locator(".btc-id").nth(1).click()
        page.get_by_text("301 sat", exact=True).wait_for()
        self.assertEqual(page.url, base + pinned)
        for expected in ("1.00000026 BTC", "1.00000001 BTC", "0.00000001 BTC", "11 次确认", "601 vB"):
            self.assertIn(expected, page.locator("main").inner_text())
        show("transaction")
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("输入已在前页列完").wait_for()
        share(pinned)
        if mode == "app":
            self.review_anonymous_links(page.context.browser, [
                (links[block], "区块内交易", core + "block/" + BTC_HASH),
                (links[pinned], "301 sat", core + "transactions/" + TX[2:] + "?block=" + BTC_HASH),
            ])
        page.get_by_text("查看所在区块的 USDB 引用").click()
        page.get_by_text("27 个区块", exact=True).wait_for()
        self.assertEqual(page.url, base + "btc/" + BTC_HASH)
        page.get_by_text("查看 Bitcoin 区块与交易").click()
        page.locator(".btc-id").first.click()
        page.get_by_text("Coinbase · 出块奖励").wait_for()
        page.get_by_text("不适用", exact=True).wait_for()

        visit("bitcoin", "最新区块")
        search = page.get_by_role("search").locator("input")
        search.fill("967957")
        search.press("Enter")
        page.get_by_text("区块内交易", exact=True).wait_for()
        self.assertEqual(page.url, base + block)
        page.locator(".back").click()
        page.locator(".btc-entry").first.wait_for()
        start = len(requests)
        search.fill(TX[2:].upper())
        search.press("Enter")
        page.get_by_text("选择 Bitcoin 查询类型").wait_for()
        self.assertFalse(any("btc-tx" in p or "btc-block?" in p or core in p for p in requests[start:]))
        page.get_by_text("查询 BTC 交易").click()
        page.get_by_text("此来源的交易索引尚不可用", exact=False).wait_for()
        self.assertEqual(page.url, base + tx)
        lookup = page.get_by_label("所在区块哈希")
        lookup.fill("bad")
        lookup.press("Enter")
        page.get_by_text("请输入完整的 Bitcoin 区块哈希。").wait_for()
        lookup.fill(BTC_HASH)
        lookup.press("Enter")
        page.get_by_text("301 sat", exact=True).wait_for()
        self.assertEqual(page.url, base + pinned)
        data[core + "status"] = dict(data[core + "status"], txindex="ready")
        data[core + "transactions/" + TX[2:]] = data[core + "transactions/" + TX[2:] + "?block=" + BTC_HASH]
        visit("bitcoin", "最新区块")
        visit(tx, "301 sat")
        self.assertEqual(page.url, base + pinned)
        with page.expect_response(lambda r: r.url.endswith(TX[2:] + ("&" if mode == "app" else "?") +
                                                         "block=" + BTC_HASH)) as refresh:
            page.get_by_text("刷新", exact=True).click()
        self.assertTrue(refresh.value.ok)

        start = len(requests)
        visit(block + "?cursor=" + "0"*64 + ".25", "查询标识或分页参数无效")
        self.assertFalse(any("btc-block?" in p or core in p for p in requests[start:]))
        status = data[core + "status"]
        tx_path = core + "transactions/" + TX[2:] + "?block=" + BTC_HASH
        original = data[tx_path]
        data[tx_path] = dict(original, fee_sats="300")
        visit(pinned, "返回内容无法核对")
        self.assertFalse(page.locator(".btc-flow").count())
        data[tx_path] = dict(original, inputs=[dict(index=0, txid="d"*64, vout=3)])
        del data[tx_path]["fee_sats"]
        data[OVERVIEW] = dict(HEAD, bitcoin_version=1)
        visit(block, "此来源未启用双链索引")
        visit(pinned, "前序输出金额未知")
        self.assertIn("未提供", page.locator("main").inner_text())
        self.assertNotIn("0 sat", page.locator("main").inner_text())
        data[OVERVIEW] = dict(HEAD, anchors=ANCHORS, bitcoin_version=1)
        data[core + "status"] = dict(status, genesis="e"*64)
        visit("bitcoin", "Bitcoin 网络或创世哈希不匹配")
        self.assertEqual(page.locator(".btc-entry").count(), 0)
        data[core + "status"] = dict(status, tip=dict(height=967967, hash="d"*64))
        visit(block, "区块内交易")
        visit("bitcoin", "同一高度的区块哈希不一致")
        data[core + "status"] = status
        data[core + "block/" + BTC_HASH] = (503, {"error": {"code": "BITCOIN_PRUNED"}})
        visit(block, "已裁剪该区块")
        for op in ("status", "blocks"):
            data[core + op] = (503, {"error": {"code": "BITCOIN_NOT_READY"}})
        visit("bitcoin", "Bitcoin 节点尚未就绪")
        self.assertIn("27 个区块", page.locator("main").inner_text())
        data[OVERVIEW] = dict(HEAD, bitcoin_version=1, network=dict(NETWORK, genesis_hash=HASH))
        start = len(requests)
        visit(block, "数据源不属于当前网络")
        data[OVERVIEW] = HEAD
        visit("bitcoin", "探索 Bitcoin 与 USDB")
        visit(block, "尚未启用 Bitcoin 浏览")
        self.assertFalse(any("btc-" in p or core in p for p in requests[start:]))

    def review_dual_chain(self, page, requests, mode, folder):
        origin = page.url.split("#")[0]
        overview = "/api/usdb/v1/overview"
        self.upstream.data[overview] = dict(HEAD, anchors=ANCHORS)
        page.set_viewport_size({"width": 1280, "height": 900})
        start = len(requests)
        page.goto(origin + "#/" + NETWORK["bundle_id"] + "/")
        page.get_by_text("#967,967", exact=True).wait_for()
        page.locator(".row").filter(has_text="1.000000000000000001 USDB").wait_for()
        self.assertEqual(sum(p.startswith(("/client/", "/api/")) for p in requests[start:]), 3, requests[start:])
        if folder:
            page.screenshot(path=str(Path(folder) / f"{mode}-overview.png"), full_page=True)
        page.locator("nav").get_by_text("Bitcoin", exact=True).click()
        page.get_by_text("BTC 查引用", exact=True).wait_for()
        page.get_by_text("最近引用的 BTC 高度", exact=True).wait_for()
        if folder:
            page.screenshot(path=str(Path(folder) / f"{mode}-bitcoin.png"), full_page=True)
        page.locator("input").fill("967957")
        page.locator("input").press("Enter")
        page.get_by_text("27 个区块", exact=True).wait_for()
        page.get_by_text("1,601", exact=True).wait_for()
        self.assertTrue(page.url.endswith("/btc/" + BTC_HASH))
        for width in (1280, 538, 320):
            page.set_viewport_size({"width": width, "height": 940})
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            if folder:
                page.screenshot(path=str(Path(folder) / f"{mode}-reverse-{width}.png"))
        page.get_by_text("下一页", exact=True).click()
        page.get_by_text("首次使用", exact=True).wait_for()
        self.assertIn(BTC_HASH, page.url)
        page.get_by_text("上一页", exact=True).click()
        page.get_by_text("连续复用 26 块", exact=True).wait_for()
        self.assertFalse(any("economics" in p for p in requests[start:]))
        self.app.tokens = 24
        self.upstream.data[ECONOMICS] = dict(schema_version=source.SCHEMA,
            economics=dict(REPORT, selector=dict(REPORT["selector"], btc_anchor_age_blocks=2)))
        page.get_by_text("核对本块锚点", exact=True).first.click()
        page.get_by_text("历史状态不匹配", exact=False).wait_for()
        self.assertNotIn("矿工证历史事件", page.locator("body").inner_text())
        self.upstream.data[ECONOMICS] = dict(schema_version=source.SCHEMA, economics=REPORT)
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("矿工证历史事件", exact=True).click()
        page.get_by_text("所有权转移", exact=True).wait_for()
        page.get_by_text("铸造", exact=True).wait_for()
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        if folder:
            page.screenshot(path=str(Path(folder) / f"{mode}-history.png"), full_page=True)
        self.upstream.data[EVENTS] = dict(EVENT_PAGE, snapshot_id="0"*64)
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text("历史状态不匹配", exact=False).wait_for()
        self.assertNotIn("所有权转移", page.locator("body").inner_text())
        self.upstream.data[EVENTS] = EVENT_PAGE
        self.upstream.data[overview] = HEAD

    def review_edge_cases(self, page, requests):
        root = page.url.split("#")[0] + "#/" + NETWORK["bundle_id"] + "/"
        data = self.upstream.data
        data["/api/v2/blocks/0"] = dict(BLOCK, hash=NETWORK["genesis_hash"], height=0, transactions_count=0)
        start = len(requests)
        page.goto(root + "block/0")
        page.get_by_text("暂无交易", exact=True).wait_for()
        page.goto(root + "anchor/0")
        page.get_by_text("创世块不适用", exact=False).wait_for()
        self.assertTrue(page.url.endswith("anchor/" + NETWORK["genesis_hash"]))
        self.assertFalse(any("economics" in p or "transactions" in p for p in requests[start:]))
        data["/api/v2/transactions/" + TX] = dict(TRANSFER, status="error")
        page.goto(root + "transaction/" + TX)
        page.get_by_text("执行失败", exact=True).wait_for()
        page.get_by_text("请求金额", exact=True).wait_for()
        page.get_by_text("0.000021 USDB", exact=True).wait_for()
        data["/api/v2/transactions/" + TX] = TRANSFER
        data["/api/usdb/v1/overview"] = dict(HEAD, indexer={"status": "unavailable"})
        start = len(requests)
        page.goto(root + "anchor/154516")
        page.get_by_text("矿工证索引尚未就绪", exact=False).wait_for()
        self.assertTrue(page.url.endswith("anchor/" + HASH))
        self.assertFalse(any("/pass" in p for p in requests[start:]))
        data["/api/usdb/v1/overview"] = HEAD
        page.get_by_text("刷新", exact=True).click()
        page.get_by_text(BTC_HASH, exact=True).wait_for()
        self.assertTrue(any(HASH in p and "block" in p for p in requests[-3:]))


if __name__ == "__main__":
    unittest.main()
