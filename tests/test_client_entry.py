"""Exercise the two generated Nginx modes with a local, unprivileged proxy and built website."""
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import re
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
import unittest

from common.explorer_client import HASH, ROOT, TX, BTC_ADDRESS, ADDRESS_API, activity_records, records, running
from common.live_explorer import PREFIX, PUBLIC, Live
from public_config import local_rpc_config, nginx_config

NGINX = os.environ.get("EXPLORER_NGINX")
CHROME = os.environ.get("EXPLORER_CHROMIUM")
LIVE = os.environ.get("EXPLORER_LIVE_ORIGIN")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.seen.append((self.path, self.headers))
        if self.path.startswith("/explorer/"):
            name = self.path.removeprefix("/explorer/")
            path = ROOT / "web/dist" / name
            if not re.fullmatch(r"(?:assets/[A-Za-z0-9_.-]+|index\.html|NOTICE\.txt)", name) or not path.is_file():
                return self.send_error(404)
            content, mime = path.read_bytes(), mimetypes.guess_type(name)[0]
        elif (len(self.path) <= 1024 and re.fullmatch(r"[a-zA-Z0-9/_.?=&%-]+", self.path)
              and PUBLIC.fullmatch(self.path.partition("?")[0])):
            if self.server.live:
                status, content = self.server.live.fetch(self.path)
                if status != 200:
                    return self.send_error(status)
            else:
                content = json.dumps(self.server.data.get(self.path)).encode()
            mime = "application/json"
        else:
            content, mime = b"Classic", "text/plain"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Set-Cookie", "preview=forbidden")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    do_HEAD = do_GET


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def ingress(*, external=False, enabled=True, live=False):
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with running(upstream), tempfile.TemporaryDirectory() as tmp:
        upstream.data, upstream.seen = records(), []
        upstream.live = Live(LIVE) if live else None
        addr = f"127.0.0.1:{upstream.server_port}"
        listener = f"127.0.0.1:{port()}"
        origin = "https://" + listener
        config = dict(ingress=dict(explorer_url=origin, exposure="public", client_preview=enabled,
                                   bind_address="127.0.0.1", gateway_port=upstream.server_port,
                                   web_port=upstream.server_port, faucet_port=upstream.server_port),
                      faucet={"enabled": True})
        routes = nginx_config(config, external=external, proxy_token="a"*64)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", "privkey.pem", "-out", "fullchain.pem"], cwd=tmp, check=True, capture_output=True)
        if external:
            routes = ("events {} http { access_log off; server { listen " + listener + " ssl; ssl_certificate fullchain.pem; "
                      "ssl_certificate_key privkey.pem;\n" + routes + "} }")
        else:
            routes = (routes.replace("/tls/", tmp + "/").replace("frontend:3000", addr).replace("gateway:8080", addr)
                      .replace("listen 8080;", f"listen 127.0.0.1:{port()};").replace("listen 8443 ssl;", f"listen {listener} ssl;"))
        scratch = "".join(f"{service}_temp_path {tmp}/{service};\n" for service in
                          ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        path = Path(tmp) / "nginx.conf"
        path.write_text("pid nginx.pid; daemon off; master_process off; error_log stderr;\n" +
                        routes.replace("http {", "http {\n" + scratch, 1))
        command = [NGINX, "-e", "stderr", "-p", tmp, "-c", str(path)]
        subprocess.run(command + ["-t"], check=True)
        process = subprocess.Popen(command, stderr=subprocess.PIPE)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError(process.stderr.read().decode())
                try:
                    with socket.create_connection(("127.0.0.1", int(listener.split(":")[1])), .1):
                        break
                except OSError:
                    time.sleep(.02)
            yield origin, upstream, ssl.create_default_context(cafile=tmp + "/fullchain.pem")
        finally:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise


@unittest.skipUnless(NGINX, "set EXPLORER_NGINX to test the generated website mount")
class Entry(unittest.TestCase):
    def test_private_esplora_relay(self):
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        upstream.seen = []
        base = f"127.0.0.1:{upstream.server_port}"
        config = dict(rpc={"read_url": "http://127.0.0.1:8545"},
                      bitcoin_addresses={"esplora": {"url": "http://"+base+"/api/", "mempool": False}})
        listener = f"127.0.0.1:{port()}"
        with running(upstream), tempfile.TemporaryDirectory() as tmp:
            processes = []
            try:
                for host in (True, False):
                    routes = local_rpc_config(config, host=host)
                    scratch = "".join(f"{service}_temp_path {tmp}/{service};\n" for service in
                                      ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
                    routes = (routes.replace("http {", "http {\n"+scratch, 1).replace("/run/usdb-rpc", tmp)
                              .replace("listen 8080;", f"listen {listener};").replace("/tmp/nginx.pid", tmp+f"/{host}.pid"))
                    path = Path(tmp) / f"{host}.conf"
                    path.write_text("daemon off; master_process off;\n" + routes.replace("/dev/stderr", "stderr"))
                    proc = subprocess.Popen([NGINX, "-e", "stderr", "-p", tmp, "-c", str(path)], stderr=subprocess.PIPE)
                    processes.append(proc)
                    for _ in range(100):
                        if proc.poll() is not None:
                            raise RuntimeError(proc.stderr.read().decode())
                        if host and (Path(tmp) / "upstream.sock").exists():
                            break
                        if not host:
                            try:
                                with socket.create_connection(("127.0.0.1", int(listener.split(":")[1])), .1):
                                    break
                            except OSError:
                                pass
                        time.sleep(.02)
                address = "address/" + BTC_ADDRESS + "/"
                paths = ["block-height/0", "blocks/tip/height", "blocks/tip/hash", "block-height/999",
                         address+"utxo", address+"txs/chain", address+"txs/chain/"+"a"*64]
                for route in paths + ["tx", "blocks/tip/height?key=1", address+"txs/mempool", address+"txs/chain/bad"]:
                    conn = http.client.HTTPConnection(listener, timeout=5)
                    try:
                        conn.request("GET", "/esplora/"+route, headers={"Cookie": "private", "Authorization": "secret"})
                        result = conn.getresponse()
                        result.read()
                        self.assertEqual(result.status, 200 if route in paths else 404, route)
                        conn.request("POST", "/esplora/"+route)
                        self.assertEqual(conn.getresponse().status, 405)
                    finally:
                        conn.close()
                self.assertEqual([p for p, _ in upstream.seen], ["/api/"+p for p in paths])
                for _, headers in upstream.seen:
                    self.assertEqual(headers["Host"], base)
                    self.assertNotIn("Cookie", headers)
                    self.assertNotIn("Authorization", headers)
            finally:
                for proc in reversed(processes):
                    proc.terminate()
                    proc.communicate(timeout=5)

    def test_mount_and_rollback(self):
        for external, enabled in ((False, True), (True, True), (False, False)):
            with self.subTest(external=external, enabled=enabled), ingress(external=external, enabled=enabled) as (base, server, ctx):
                conn = http.client.HTTPSConnection(base[8:], context=ctx, timeout=5)
                self.addCleanup(conn.close)

                def get(path, status=200, method="GET"):
                    conn.request(method, path, headers={"Cookie": "secret=yes", "Authorization": "private"})
                    response = conn.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, status, path)
                    return body, response

                self.assertEqual(get("/")[0], b"Classic")
                self.assertEqual(get("/usdb")[0], b"Classic")
                self.assertEqual(get("/api/usdb/v1/overview")[0], json.dumps(server.data["/api/usdb/v1/overview"]).encode())
                get("/explorer/index.html", 404)
                get("/explorer/assets/private.json", 404)
                if not enabled:
                    get("/explorer/", 404)
                    get("/explorer/NOTICE.txt", 404)
                    continue
                get("/explorer/", 405, "POST")
                self.assertEqual(get("/explorer", 302)[1].getheader("Location"), "/explorer/")
                self.assertEqual(get("/explorer/", method="HEAD")[1].getheader("X-USDB-Explorer"), "preview-v1")
                web, response = get("/explorer/?private=redacted")
                self.assertIn(f'content="{base}/explorer/"'.encode(), web)
                self.assertIn(b'name="usdb-faucet"', web)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertEqual(response.getheader("Referrer-Policy"), "no-referrer")
                self.assertIsNone(response.getheader("Set-Cookie"))
                self.assertIn(b"lucide-react", get("/explorer/NOTICE.txt")[0])
                for path in (ROOT / "web/dist/assets").iterdir():
                    self.assertEqual(get("/explorer/assets/" + path.name + "?debug=value")[0], path.read_bytes())
                for path, headers in server.seen:
                    if path.startswith("/explorer/"):
                        self.assertNotIn("?", path)
                        for name in ("Cookie", "Authorization", "X-Forwarded-For"):
                            self.assertNotIn(name, headers)
                if not external:
                    statuses = []
                    for _ in range(40):
                        conn.request("GET", "/explorer/")
                        result = conn.getresponse()
                        result.read()
                        statuses.append(result.status)
                    self.assertIn(429, statuses)
                    self.assertEqual(get("/")[0], b"Classic")

    @unittest.skipUnless(CHROME, "set EXPLORER_CHROMIUM for a browser check")
    def test_website(self):
        from playwright.sync_api import sync_playwright
        with ingress(live=bool(LIVE)) as (base, server, _), sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=CHROME)
            page = browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(12000)
            page.on("pageerror", lambda error: self.fail(str(error)))
            page.goto(base + "/explorer/")
            page.locator(".row").first.wait_for()
            self.assertEqual(page.get_by_role("link", name="测试网水龙头").get_attribute("href"), base + "/usdb/faucet")
            page.get_by_role("button", name="添加测试网到钱包").wait_for()
            for width in (1280, 390, 320):
                page.set_viewport_size({"width": width, "height": 844})
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
                if out := os.getenv("EXPLORER_SCREENSHOTS"):
                    page.screenshot(path=str(Path(out) / f"entry-{width}.png"), full_page=True)
            block = server.live.read("/api/usdb/v1/overview")["explorer"]["hash"] if LIVE else HASH
            routes = [("block/" + block, "/block/" + block), ("passes", "/usdb/passes?")]
            if not LIVE:
                routes += [("transaction/" + TX, "/tx/" + TX), ("accounts", "/accounts"),
                           ("internal-transactions", "/internal-txs"), ("anchor/" + HASH, "/usdb/economics?block=" + HASH)]
            for route, classic in routes:
                with self.subTest(route=route):
                    page.goto(base + "/explorer/" + PREFIX + route)
                    page.wait_for_function("path => document.querySelector('.portals a')?.href.startsWith(path)", arg=base + classic)
                    # Verify full reloads without sending a synthetic burst of static requests.
                    if route.startswith(("block/", "passes")):
                        page.reload()
                        page.wait_for_function("path => document.querySelector('.portals a')?.href.startsWith(path)", arg=base + classic)
            if not LIVE:
                server.data.update(activity_records())
                page.goto(base + "/explorer/" + PREFIX + "bitcoin")
                page.locator(".btc-stats-link").click()
                page.get_by_text("确认费率估算", exact=True).wait_for()
                page.get_by_text("1.25 ZH/s", exact=True).wait_for()
                self.assertEqual([path for path, _ in server.seen].count("/api/usdb/v1/bitcoin/stats"), 1)
                page.goto(base + "/explorer/" + PREFIX + "bitcoin/address/" + BTC_ADDRESS)
                page.locator(".balance-detail").wait_for()
                self.assertEqual([path for path, _ in server.seen].count(ADDRESS_API+"balance"), 1)
                self.assertNotIn(ADDRESS_API+"utxos", [path for path, _ in server.seen])
                page.get_by_role("button", name="未花费输出").click()
                page.get_by_text("UTXO · 2", exact=False).wait_for()
                self.assertEqual([path for path, _ in server.seen].count(ADDRESS_API+"utxos"), 1)
            browser.close()


if __name__ == "__main__":
    unittest.main()
