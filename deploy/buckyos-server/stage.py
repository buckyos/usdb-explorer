"""Stage a private BuckyOS Server App without the Linux tool, data sources or credentials."""
import argparse
from base64 import b64encode
from pathlib import Path
import shutil
import ssl
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
KIT = ROOT / "explorer"
sys.path.insert(0, str(KIT))
import server_link as link


def stage(output, profile, *, require_signed=False):
    """Use an explicitly reviewed public profile exported on the Server host."""
    link.profile(profile)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=profile["ca"])
    link.check(ctx.cert_store_stats()["x509_ca"] == 1, "BAD_CA")
    app = link.parse((HERE / "app.json").read_bytes())
    icon = (KIT / "console/mark.svg").read_bytes()
    app["presentation"]["links"]["app_icon_url"] = "data:image/svg+xml;base64," + b64encode(icon).decode("ascii")
    identity = profile["identity"]
    app["owner"] = app["author"] = "did:bns:" + identity["owner"]
    app["did"] = identity["app_did"]
    pikg = link.parse((HERE / "pikg.json").read_bytes())
    link.check(app["name"] == link.APP and not app["permissions"]
               and pikg["pikg_file"] == f"{link.APP}-{app['version']}.pikg"
               and set(pikg["sub_pkgs"]) == {"script"}, "WRONG_APP")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    meta, script = output / "dapp_meta", output / "dist"
    web = script / "web"
    meta.mkdir()
    web.mkdir(parents=True)
    for folder, name, doc in (
        (meta, "app.json", app), (meta, "pikg.json", pikg), (script, "profile.json", profile),
        (output, "delivery.json", dict(zone=identity["zone"], owner=identity["owner"], appDid=app["did"],
                                     appType="dapp", subpackages=["script"], grant=[],
                                     requireSigned=require_signed, requireAppDid=True)),
    ):
        (folder / name).write_bytes(link.encode(doc) + b"\n")
    for directory, names, dest in (
        (ROOT / "server_app", ("main.py",), script),
        (ROOT / "worker", ("owner_session.py",), script),
        (KIT, ("server_link.py", "server_snapshot.py", "endpoint.py"), script),
        (KIT / "console", ("mark.svg", "rack.svg", "help.js", "console.js"), web),
        (ROOT / "server_app", ("pair.js",), web),
    ):
        for name in names:
            source = directory / name
            link.check(source.is_file() and not source.is_symlink(), "INVALID_INPUT")
            shutil.copyfile(source, dest / name)
    page = (KIT / "console/index.html").read_text()
    page = page.replace("__MODE__", "paired").replace('src="/connect.js"', 'src="/pair.js"')
    form = page.index('<form id="login">')
    page = page[:form] + '<form id="login" aria-live="polite">' + page[page.index("</form>", form):]
    (web / "index.html").write_text(page)
    (web / "console.css").write_bytes((KIT / "console/console.css").read_bytes() +
                                      (ROOT / "server_app/pair.css").read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True, help="Public JSON exported by server pair init")
    parser.add_argument("--require-signed", action="store_true")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        data = args.profile.read_bytes()
        link.check(len(data) <= 8192)
        stage(args.output, link.parse(data), require_signed=args.require_signed)
    except (OSError, ValueError, TypeError, LookupError, link.Refused, RecursionError):
        parser.error("Check the public pairing profile, package inputs and new output directory")
