"""Check synthetic Gateway responses against the App's actual read adapter."""

import json
import sys

from explorer_client import HEAD, POLICY, ROOT, source


def check(responses, addresses=False):
    name = "bitcoin-address.schema.json" if addresses else "bitcoin.schema.json"
    schema = json.loads((ROOT / "docs/client" / name).read_text())
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        pass  # The minimal Go CI job has only the Python standard library.
    else:
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
        for sample in responses.values():
            validator.validate(sample)
    client = source.Source(POLICY)
    public = dict(responses)
    public["/api/usdb/v1/overview"] = dict(HEAD, bitcoin_version=1, bitcoin_stats_version=1, explorer={"status": "unavailable"})
    client.fetch = public.__getitem__
    if addresses:
        public["/api/usdb/v1/overview"] = dict(HEAD, bitcoin_address_capabilities=dict(
            version=1, balance=True, miner_passes=True, balance_history=True, transactions=True, utxos=True, mempool=True), explorer={"status": "unavailable"})
        for path, sample in responses.items():
            _, address, tail = path.rsplit("/", 2)
            kind, _, params = tail.partition("?")
            op = next(name for name, (route, _) in source.ADDRESS_OPS.items() if route == kind)
            request = source.PREFIX + op + "?address=" + address + ("&" + params if params else "")
            if client.read(request) != sample:
                raise ValueError(f"Gateway and Worker disagree on {kind}")
        return
    block, tx = f"{12:064x}", f"{200:064x}"
    for request in ("btc-status", "btc-stats", "btc-blocks", f"btc-blocks?cursor={block}.12.10", "btc-block?ref=12",
                    f"btc-block?ref={block}&cursor={block}.25", f"btc-tx?ref={tx}",
                    f"btc-tx?ref={tx}&block={block}&cursor={block}.{tx}.25"):
        target = source.PREFIX + request
        path = source.request_path(target)[2]
        if client.read(target) != responses.pop(path):
            raise ValueError(f"Gateway and Worker disagree on {request}")
    if responses:
        raise ValueError("Unconsumed Gateway samples")


if __name__ == "__main__":
    check(json.load(sys.stdin), sys.argv[1:] == ["addresses"])
