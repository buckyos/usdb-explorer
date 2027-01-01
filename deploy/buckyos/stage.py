"""Assemble a private, single-Worker Explorer candidate for the BuckyOS CLI."""

import argparse
from base64 import b64encode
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


def stage(output, zone, zone_id, owner, endpoint, mirrors=(), public_base=None, classic=False, faucet=False,
          require_signed=False):
    """Pin owner, Zone, network and remote service before building the PIKG."""
    if not (hostname(zone) and len(zone) <= 240 and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,43}", owner)
            and re.fullmatch(r"did:[a-z0-9]+:[A-Za-z0-9._:-]{1,220}", zone_id)):
        raise ValueError("Expected canonical Zone host, Zone DID and BNS owner")
    policy = dict(zone=zone, zone_id=zone_id, owner=owner, origin=endpoint,
                  mirrors={}, public_base=public_base, classic=classic, faucet=faucet)
    for spec in mirrors:
        name, sep, value = spec.partition("=")
        if not sep or name in policy["mirrors"]:
            raise ValueError("Expected a unique mirror ID=ORIGIN")
        policy["mirrors"][name] = value
    app = parse((HERE / "app.json").read_bytes())
    # Desktop must be able to draw the icon before the private Worker starts.
    icon = (ROOT / "frontend/overlay/public/assets/usdb/explorer.svg").read_bytes()
    app["presentation"]["links"]["app_icon_url"] = "data:image/svg+xml;base64," + b64encode(icon).decode("ascii")
    app["owner"] = app["author"] = "did:bns:" + owner
    app["did"] = "did:bns:usdbexplorer." + owner
    app_dir = ROOT / "web/dist-buckyos"
    bundle = list((app_dir / "assets").glob("*.js"))
    script_text = bundle[0].read_text() if len(bundle) == 1 else ""
    if ("/client/v1/" not in script_text or not (app_dir / "NOTICE.txt").is_file() or
            any(key in script_text for key in ("wallet_addEthereumChain", "window.ethereum", "/network.json"))):
        raise ValueError("Build the BuckyOS client first")
    if any(p.is_symlink() for p in app_dir.rglob("*")):
        raise ValueError("Unexpected symlink in Web build")
    catalog = parse((ROOT / "explorer/networks/usdb-testnet-v1.json").read_bytes())
    network = dict(bundle_id=catalog["bundle_id"], chain_id=str(catalog["chain_id"]),
                   chain_id_hex=hex(catalog["chain_id"]), genesis_hash=catalog["genesis_block_hash"],
                   btc_network=catalog["btc_network_id"], btc_index_origin_height=catalog["btc_index_origin_height"])
    policy["network"] = network
    version = app["version"]
    if (parse((ROOT / "web/package.json").read_bytes())["version"] != version or
            parse((HERE / "pikg.json").read_bytes())["pikg_file"] != f"usdbexplorer-{version}.pikg"):
        raise ValueError("Web, App and PIKG versions must match")
    directory(policy)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    meta = output / "dapp_meta"
    meta.mkdir()
    write(meta / "app.json", app)
    shutil.copyfile(HERE / "pikg.json", meta / "pikg.json")
    script = output / "dist"
    script.mkdir()
    write(script / "policy.json", dict(policy, registry=catalog["btc_activation_registry_id"]))
    for name in ("main.py", "owner_session.py", "source.py", "favorites.py", "private_store.py", "source_manager.py"):
        shutil.copyfile(ROOT / "worker" / name, script / name)
    shutil.copytree(app_dir, script / "web")
    for name in ("react", "react-dom", "scheduler", "lucide-react"):
        shutil.copyfile(ROOT / "web/node_modules" / name / "LICENSE", script / f"LICENSE.{name}")
    write(output / "delivery.json", dict(zone=zone, owner=owner, appDid=app["did"], appType="dapp",
          subpackages=["script"], grant=[], requireSigned=require_signed, requireAppDid=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("zone", "zone-id", "owner"):
        parser.add_argument("--" + field, required=True)
    parser.add_argument("--origin", required=True, help="Explorer HTTPS origin or HTTP on an explicit LAN/loopback IP")
    parser.add_argument("--mirror", action="append", default=[], metavar="ID=ORIGIN",
                        help="Additional source with the same address rules as --origin")
    parser.add_argument("--public-base", help="Reviewed HTTPS website mount ending in / for public links")
    parser.add_argument("--classic", action="store_true", help="Enable classic pages at the reviewed public website origin")
    parser.add_argument("--faucet", action="store_true", help="Link to the reviewed classic testnet faucet")
    parser.add_argument("--require-signed", action="store_true", help="Require an author signature during Cookbook verification")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    stage(args.output.resolve(), args.zone, args.zone_id, args.owner, args.origin, args.mirror, args.public_base,
          args.classic, args.faucet, args.require_signed)
