"""Assemble a private, single-Worker Explorer candidate for the BuckyOS CLI."""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "worker"))
from source import directory, hostname, parse  # noqa: E402


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def stage(output, zone, zone_id, owner, endpoint, mirrors=(), public_base=None):
    """Pin owner, Zone, network and remote service before building the PIKG."""
    if not (hostname(zone) and len(zone) <= 240 and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,43}", owner)
            and re.fullmatch(r"did:[a-z0-9]+:[A-Za-z0-9._:-]{1,220}", zone_id)):
        raise ValueError("Expected canonical Zone host, Zone DID and BNS owner")
    policy = dict(zone=zone, zone_id=zone_id, owner=owner, origin=endpoint,
                  mirrors={}, public_base=public_base)
    for spec in mirrors:
        name, sep, value = spec.partition("=")
        if not sep or name in policy["mirrors"]:
            raise ValueError("Expected unique mirror ID=https://host")
        policy["mirrors"][name] = value
    directory(policy)
    app = parse((HERE / "app.json").read_bytes())
    app["owner"] = app["author"] = "did:bns:" + owner
    app["did"] = "did:bns:usdbexplorer." + owner
    app_dir = ROOT / "web/dist-buckyos"
    bundle = list((app_dir / "assets").glob("*.js"))
    if len(bundle) != 1 or "/client/v1/" not in bundle[0].read_text():
        raise ValueError("Build the BuckyOS client first")
    if any(p.is_symlink() for p in app_dir.rglob("*")):
        raise ValueError("Unexpected symlink in Web build")
    catalog = parse((ROOT / "explorer/networks/usdb-testnet-v1.json").read_bytes())
    network = dict(bundle_id=catalog["bundle_id"], chain_id=str(catalog["chain_id"]),
                   chain_id_hex=hex(catalog["chain_id"]), genesis_hash=catalog["genesis_block_hash"],
                   btc_network=catalog["btc_network_id"], btc_index_origin_height=catalog["btc_index_origin_height"])
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    meta = output / "dapp_meta"
    meta.mkdir()
    write(meta / "app.json", app)
    shutil.copyfile(HERE / "pikg.json", meta / "pikg.json")
    script = output / "dist"
    script.mkdir()
    write(script / "policy.json", dict(policy, network=network,
                                       registry=catalog["btc_activation_registry_id"]))
    for name in ("main.py", "source.py", "favorites.py"):
        shutil.copyfile(ROOT / "worker" / name, script / name)
    shutil.copytree(app_dir, script / "web")
    for name in ("react", "react-dom", "scheduler", "lucide-react"):
        shutil.copyfile(ROOT / "web/node_modules" / name / "LICENSE", script / f"LICENSE.{name}")
    write(output / "delivery.json", dict(zone=zone, owner=owner, appDid=app["did"], appType="dapp",
          subpackages=["script"], grant=[], requireSigned=False, requireAppDid=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("zone", "zone-id", "owner", "origin"):
        parser.add_argument("--" + field, required=True)
    parser.add_argument("--mirror", action="append", default=[], metavar="ID=HTTPS_ORIGIN")
    parser.add_argument("--public-base", help="Reviewed HTTPS website mount ending in / for public links")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    stage(args.output.resolve(), args.zone, args.zone_id, args.owner, args.origin, args.mirror, args.public_base)
