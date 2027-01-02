"""Stage the public testnet website as an independent guest Worker."""
import argparse
from base64 import b64encode
import ipaddress
import json
from pathlib import Path
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "worker"))
from source import hostname, local_ip, origin, parse, require  # noqa: E402


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def stage(output, zone, zone_id, owner, upstream, *, allow_lan_http=False):
    """Pin one public origin and one read-only site. Never package operator state."""
    require(hostname(zone) and len(zone) <= 240 and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,43}", owner)
            and re.fullmatch(r"did:[a-z0-9]+:[A-Za-z0-9._:-]{1,220}", zone_id), "BAD_ZONE")
    host, port = origin(upstream)
    require(host != zone and not host.endswith("." + zone), "ZONE_LOOP")
    if upstream.startswith("http://"):
        ip = ipaddress.ip_address(host)
        require(allow_lan_http and local_ip(ip) and not ip.is_loopback and port == 28080, "LAN_OPT_IN")
    else:
        require(not allow_lan_http and port in (443, 28443), "BAD_UPSTREAM")
    app = parse((HERE / "app.json").read_bytes())
    pikg = parse((HERE / "pikg.json").read_bytes())
    require(app["name"] == "explorer" and app["permissions"] == [] and
            app["service_config_tips"]["service_endpoints"]["www"]["expose"] ==
            {"route": {"type": "web"}, "scope": "", "allow_guest": True} and
            pikg["pikg_file"] == f'explorer-{app["version"]}.pikg', "BAD_PACKAGE")
    app["owner"] = app["author"] = "did:bns:" + owner
    app["did"] = "did:bns:explorer." + owner
    mark = (ROOT / "frontend/overlay/public/assets/usdb/explorer.svg").read_bytes()
    app["presentation"]["links"]["app_icon_url"] = "data:image/svg+xml;base64," + b64encode(mark).decode("ascii")
    catalog = parse((ROOT / "explorer/networks/usdb-testnet-v1.json").read_bytes())
    network = dict(bundle_id=catalog["bundle_id"], chain_id=str(catalog["chain_id"]),
                   chain_id_hex=hex(catalog["chain_id"]), genesis_hash=catalog["genesis_block_hash"],
                   btc_network=catalog["btc_network_id"], btc_index_origin_height=catalog["btc_index_origin_height"])
    policy = dict(zone=zone, zone_id=zone_id, owner=owner, origin=upstream, network=network,
                  registry=catalog["btc_activation_registry_id"])
    site = ROOT / "web/dist"
    page = (site / "index.html").read_text()
    scripts = list((site / "assets").glob("*.js"))
    require(not any(p.is_symlink() for p in site.rglob("*")) and len(scripts) == 1 and
            "/api/usdb/v1/overview" in scripts[0].read_text() and
            "/client/v1/session" not in scripts[0].read_text() and
            page.count("</head>") == 1 and "usdb-" not in page and 'src="./assets/' in page, "BUILD_WEBSITE")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    meta, script = output / "dapp_meta", output / "dist"
    web = script / "web"
    meta.mkdir()
    (web / "assets").mkdir(parents=True)
    write(meta / "app.json", app)
    write(meta / "pikg.json", pikg)
    write(output / "delivery.json", dict(zone=zone, owner=owner, appDid=app["did"], appType="dapp",
          subpackages=["script"], grant=[], requireSigned=False, requireAppDid=True,
          serviceConfig=app["service_config_tips"]))
    write(script / "policy.json", policy)
    for name in ("source.py", "owner_session.py"):
        shutil.copyfile(ROOT / "worker" / name, script / name)
    shutil.copyfile(ROOT / "visitor/main.py", script / "main.py")
    # Omit classic, wallet RPC and faucet metadata. Share links use only this guest host.
    base = f'<meta name="usdb-public-base" content="https://explorer.{zone}/">'
    (web / "index.html").write_text(page.replace("</head>", base + "\n  </head>"))
    shutil.copyfile(site / "NOTICE.txt", web / "NOTICE.txt")
    for path in (site / "assets").iterdir():
        require(path.is_file() and re.fullmatch(r"[A-Za-z0-9_-]+\.(js|css|svg|png)", path.name), "BAD_ASSET")
        shutil.copyfile(path, web / "assets" / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("zone", "zone-id", "owner", "upstream"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--allow-lan-http", action="store_true", help="Opt into a trusted LAN site on port 28080")
    parser.add_argument("output", type=Path)
    stage(**vars(parser.parse_args()))
