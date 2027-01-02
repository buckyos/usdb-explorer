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


def consumer(url):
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
                  for name in ("blocks", "transactions", "accounts", "internal-transactions", "passes")}
        update("prefer", "default")
        update("remove", key)
        restored = manager.snapshot(expiry)
        source.require(not restored["items"] and restored["preferred"] == "default", "RESTORE_FAILED")
        return dict(head=checked["head"], indexed=checked["indexed"], miner=checked["miner"],
                    trends=checked["trends"], anchors=checked["anchors"], rows=counts)


def check(zone):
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
    return consumer(url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zone", required=True, help="Your deployed Zone hostname, without explorer. or scheme")
    try:
        print(json.dumps(check(parser.parse_args().zone)))
    except source.Fault as exc:
        raise SystemExit(exc.code) from None
    except (OSError, http.client.HTTPException):
        raise SystemExit("GUEST_TRANSPORT") from None
