#!/usr/bin/env python3
"""Exercise generated ingress configurations with real, isolated Nginx containers."""
import http.client
import io
import json
import ipaddress
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
import uuid
from contextlib import ExitStack

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "explorer"))
from public_config import image_lock, nginx_config, proxy_port_bindings, read_json, service_probes
import public_checks as CHECK
import usdb_public as PUBLIC
from common.public_services import PublicRpcFixture, rpc_server


class LocalRpcContainers(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="explorer-local-rpc-")))
        self.config = read_json(ROOT / "explorer/config.example.json")
        self.config["deployment_id"] = "explorer-local-test-" + uuid.uuid4().hex[:10]
        self.identity = read_json(ROOT / "explorer/networks/usdb-testnet-v1.json")
        self.fixtures, self.requests = {}, {}
        for route in ("read", "trace", "broadcast"):
            self.fixtures[route] = PublicRpcFixture(self.identity)
            self.requests[route] = []
            url = self.stack.enter_context(rpc_server(self.fixtures[route], request_observer=lambda path, headers, r=route:
                                                     self.requests[r].append((path, headers["Host"]))))
            self.config["rpc"][route + "_url"] = url + "/node-rpc"
        self.config["rpc"].update(transaction=self.fixtures["read"].transaction, historical_block=10)
        path = root / "operator.json"
        path.write_text(json.dumps(self.config))
        self.state = root / "deployment"
        PUBLIC.prepare(path, self.state)
        self.config = read_json(self.state / "config.json")
        self.image = image_lock(ROOT / "explorer")["images"]["nginx"]["reference"]
        if subprocess.run(["docker", "image", "inspect", self.image], capture_output=True).returncode:
            IngressContainers.docker("pull", self.image)
        # Only this random test project is removed; no real node or deployment is operated.
        self.stack.callback(PUBLIC.compose, self.state, ["down", "--volumes"], capture=True, timeout=60)
        PUBLIC.compose(self.state, ["up", "-d", "--wait", "--wait-timeout", "40", "rpc-host", "rpc-relay"],
                       capture=True, timeout=60)

    def container(self, service):
        return self.config["deployment_id"] + "-" + service + "-1"

    def probe(self, route):
        return IngressContainers.docker("run", "--rm", "--network", self.config["deployment_id"] + "_rpc",
            "--memory", "64m", "--cpus", "0.25", "--entrypoint", "wget", self.image, "-q", "-O", "-", "-T", "3",
            "--header=Content-Type:application/json",
            '--post-data={"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}',
            "http://rpc-relay:8080/" + route)

    def healthcheck(self, service, *, stopped=False):
        name = self.container(service)
        command = json.loads(IngressContainers.docker("inspect", name))[0]["Config"]["Healthcheck"]["Test"]
        self.assertEqual(command[0], "CMD")
        # A helper probes the stopped owner's socket using the exact generated health command.
        arguments = (["run", "--rm", "--network", "none", "--volumes-from", name + ":ro",
                      "--entrypoint", command[1], self.image, *command[2:]] if stopped else
                     ["exec", name, *command[1:]])
        return subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=10)

    def wait_for_rpc(self, *, restarted_after=None):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = json.loads(IngressContainers.docker("inspect", self.container("rpc-host")))[0]
            if restarted_after is None or state["RestartCount"] > restarted_after:
                try:
                    self.assertEqual(json.loads(self.probe("read"))["result"], hex(self.identity["chain_id"]))
                    return
                except subprocess.CalledProcessError:
                    pass
            time.sleep(.2)
        logs = PUBLIC.docker(["logs", "--tail", "10", self.container("rpc-host")])
        self.fail("RPC socket owner did not recover: " + str(state["State"]) + logs.stdout + logs.stderr)

    def test_killed_owner_leaves_unhealthy_socket_and_recovers_after_start(self):
        host, relay = self.container("rpc-host"), self.container("rpc-relay")
        IngressContainers.docker("kill", "--signal", "KILL", host)
        # A pathname alone is not evidence that its server survived an abrupt exit.
        IngressContainers.docker("exec", relay, "test", "-S", "/run/usdb-rpc/upstream.sock")
        self.assertNotEqual(self.healthcheck("rpc-host", stopped=True).returncode, 0)
        self.assertNotEqual(self.healthcheck("rpc-relay").returncode, 0)
        IngressContainers.docker("start", host)
        self.wait_for_rpc()
        for route in self.fixtures:
            self.assertEqual(json.loads(self.probe(route))["result"], hex(self.identity["chain_id"]))
        for service in ("rpc-host", "rpc-relay"):
            self.assertEqual(self.healthcheck(service).returncode, 0)

    def test_process_crash_recovers_with_docker_restart_policy(self):
        host = self.container("rpc-host")
        for _ in range(2):
            info = json.loads(IngressContainers.docker("inspect", host))[0]
            self.assertEqual(info["Name"], "/" + host)
            pid = info["State"]["Pid"]
            self.assertGreater(pid, 1)
            # Signal only this random test container's init from the ancestor PID namespace.
            # docker kill suppresses restart, and PID 1 ignores unhandled in-namespace signals.
            IngressContainers.docker("run", "--rm", "--network", "none", "--pid", "host",
                "--cap-drop", "ALL", "--cap-add", "KILL", "--entrypoint", "kill", self.image, "-KILL", str(pid))
            self.wait_for_rpc(restarted_after=info["RestartCount"])

    def test_duplicate_owner_cannot_unlink_active_socket(self):
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            PUBLIC.compose(self.state, ["run", "--rm", "--no-deps", "-T", "rpc-host"], capture=True, timeout=15)
        self.assertIn("RPC socket is already owned", failed.exception.stderr)
        self.assertEqual(json.loads(self.probe("read"))["result"], hex(self.identity["chain_id"]))

    def test_legacy_owner_without_lock_cannot_be_replaced_while_live(self):
        host = self.container("rpc-host")
        IngressContainers.docker("stop", host)
        legacy = self.config["deployment_id"] + "-legacy-host"
        self.stack.callback(IngressContainers.docker, "rm", "-f", legacy)
        # An older release has neither the lock nor the host health endpoint (HTTP 404).
        configuration = self.state / "legacy-rpc-host.conf"
        configuration.write_text((self.state / "rpc-host.conf").read_text().replace(
            "    location = /healthz { return 200 'host relay ready'; }\n", ""))
        PUBLIC.compose(self.state, ["run", "--rm", "-d", "--no-deps", "--name", legacy,
                                   "-v", str(configuration) + ":/etc/nginx/nginx.conf:ro",
                                   "--entrypoint", "nginx", "rpc-host", "-g", "daemon off;"], capture=True, timeout=15)
        self.wait_for_rpc()
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            PUBLIC.compose(self.state, ["run", "--rm", "--no-deps", "-T", "rpc-host"], capture=True, timeout=15)
        self.assertIn("RPC socket may still be active", failed.exception.stderr)
        self.assertEqual(json.loads(self.probe("read"))["result"], hex(self.identity["chain_id"]))

    def test_cleanup_preserves_unexpected_files_and_symlinks(self):
        host = self.container("rpc-host")
        IngressContainers.docker("stop", host)

        def volume_command(command):
            return IngressContainers.docker("run", "--rm", "--network", "none", "--volumes-from", host,
                                           "--entrypoint", "sh", self.image, "-c", command)

        volume_command("printf retained > /run/usdb-rpc/retained")
        for create in ("cp retained upstream.sock", "ln -s retained upstream.sock"):
            with self.subTest(create=create):
                volume_command("cd /run/usdb-rpc && " + create)
                with self.assertRaises(subprocess.CalledProcessError) as failed:
                    PUBLIC.compose(self.state, ["run", "--rm", "--no-deps", "-T", "rpc-host"], capture=True, timeout=15)
                self.assertIn("RPC socket path is not a socket", failed.exception.stderr)
                self.assertEqual(volume_command("cat /run/usdb-rpc/upstream.sock"), "retained")
                self.assertEqual(volume_command("cat /run/usdb-rpc/retained"), "retained")
                volume_command("rm /run/usdb-rpc/upstream.sock")

    def test_host_loopback_vhosts_and_separate_routes_from_an_isolated_container(self):
        report = CHECK.preflight(self.config, self.identity)
        PUBLIC.check_local_relay(self.state, self.config, self.identity, report)
        for route, fixture in self.fixtures.items():
            fixture.calls.clear()
            self.requests[route].clear()
            self.assertEqual(json.loads(self.probe(route))["result"], hex(self.identity["chain_id"]))
            self.assertEqual(fixture.calls, [("eth_chainId", [])])
            self.assertEqual(self.requests[route], [("/node-rpc", self.config["rpc"][route + "_url"].split("/")[2])])
        with self.assertRaises(subprocess.CalledProcessError):
            self.probe("unconfigured-route")
        # Keep graceful restart coverage separate from the abrupt-exit regressions.
        PUBLIC.compose(self.state, ["restart", "rpc-host"], capture=True, timeout=30)
        self.wait_for_rpc()


class IngressContainers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="usdb-public-ingress-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.prefix = "usdb-public-ingress-" + uuid.uuid4().hex[:10]
        cls.image = image_lock(ROOT / "explorer")["images"]["nginx"]["reference"]
        if subprocess.run(["docker", "image", "inspect", cls.image], capture_output=True).returncode:
            cls.docker("pull", cls.image)
        cls.docker("network", "create", "--ipv6", cls.prefix)
        cls.addClassCleanup(cls.docker, "network", "rm", cls.prefix)
        fixture = cls.root / "fixture.conf"
        fixture.write_text('events {}\nhttp { server { listen 8080; location = /api/client-ip { return 200 "$http_x_forwarded_for"; } '
                           'location / { return 200 "$request_uri"; } } '
                           'server { listen 3000; location / { return 200 "frontend:$request_uri"; } } }\n')
        cls.fixture = cls.start("fixture", ["--network-alias", "frontend", "--network-alias", "gateway"], fixture)
        cls.fixture_ip = json.loads(cls.docker("inspect", cls.fixture))[0]["NetworkSettings"]["Networks"][cls.prefix]["IPAddress"]
        cls.certificates = cls.root / "tls"
        cls.certificates.mkdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1",
                        "-keyout", str(cls.certificates / "privkey.pem"), "-out", str(cls.certificates / "fullchain.pem")],
                       check=True, capture_output=True)

    @staticmethod
    def docker(*args):
        return subprocess.run(["docker", *args], check=True, capture_output=True, text=True, timeout=60).stdout.strip()

    @classmethod
    def start(cls, suffix, extra, configuration):
        name = cls.prefix + "-" + suffix
        cls.docker("run", "--rm", "-d", "--name", name, "--network", cls.prefix,
                   "--memory", "128m", "--cpus", "0.25", "--security-opt", "no-new-privileges:true",
                   "-v", str(configuration) + ":/etc/nginx/nginx.conf:ro", *extra, cls.image)
        cls.addClassCleanup(cls.docker, "rm", "-f", name)
        return name

    def request(self, url, *, method="GET", context=None):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), NoRedirect)
        request = urllib.request.Request(url, method=method, data=b"{}" if method == "POST" else None)
        for attempt in range(30):
            try:
                with opener.open(request, timeout=3) as response:
                    return response.status, response.read().decode(), response.headers
            except urllib.error.HTTPError as error:
                return error.code, error.read().decode(), error.headers
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                # Published ports can reset connections before Nginx is ready;
                # urllib does not wrap every response-read failure in URLError.
                if attempt == 29:
                    raise
                time.sleep(.1)

    def assert_proxy_probe(self, name):
        command = service_probes()["proxy"][1].replace("$$", "$")
        self.docker("exec", name, "sh", "-ec", command)
        self.assertNotIn("8081/tcp", self.docker("port", name))

    def test_bundled_http_resolves_private_services_and_preserves_routes(self):
        config = {"ingress": {"mode": "bundled", "exposure": "public", "bind_address": "0.0.0.0",
                              "explorer_url": "http://192.0.2.10:38080"}}
        config["ingress"]["client_preview"] = True
        path = self.root / "bundled-http.conf"
        path.write_text(nginx_config(config))
        name = self.start("http", ["-p", "127.0.0.1::8080"], path)
        port = self.docker("port", name, "8080/tcp").rsplit(":", 1)[1]
        origin = "http://127.0.0.1:" + port
        self.docker("exec", name, "nginx", "-t")
        self.assert_proxy_probe(name)
        for route, expected in (("/rpc", "/"), ("/network.json", "/network.json"),
                                ("/api/v2/blocks?test=1", "/api/v2/blocks?test=1"),
                                ("/api/v2/addresses/?items_count=50", "/api/v2/addresses/?items_count=50"),
                                ("/api/v2/internal-transactions?index=2&block_number=154402",
                                 "/api/v2/internal-transactions?index=2&block_number=154402"),
                                ("/explorer/?private=discard", "frontend:/explorer/index.html"),
                                ("/explorer/assets/test.js?private=discard", "frontend:/explorer/assets/test.js"),
                                ("/blocks/35", "frontend:/blocks/35")):
            status, body, _ = self.request(origin + route, method="POST" if route == "/rpc" else "GET")
            self.assertEqual((status, body), (200, expected))
        self.assertEqual(self.request(origin + "/socket")[0], 404)

    def test_external_locations_work_in_an_existing_server_block(self):
        config = {"ingress": {"mode": "external", "bind_address": self.fixture_ip, "web_port": 3000, "gateway_port": 8080,
                              "explorer_url": "https://explorer.example.com"}}
        path = self.root / "external.conf"
        self.assertNotIn("listen 127.0.0.1:8081", nginx_config(config, external=True))
        path.write_text("events {}\nhttp { server { listen 8080;\n" + nginx_config(config, external=True) + "} }\n")
        name = self.start("external", ["-p", "127.0.0.1::8080"], path)
        port = self.docker("port", name, "8080/tcp").rsplit(":", 1)[1]
        self.docker("exec", name, "nginx", "-t")
        self.assertEqual(self.request("http://127.0.0.1:" + port + "/explorer/")[0], 404)
        self.assertEqual(self.request("http://127.0.0.1:" + port + "/rpc", method="POST")[:2], (200, "/"))
        self.assertEqual(self.request("http://127.0.0.1:" + port + "/api/v2/transactions")[1], "/api/v2/transactions")

    def test_dual_stack_published_http_https_and_ipv6_forwarded_address(self):
        # Reserve both families together, then let Docker bind the same port.
        with ExitStack() as reservations:
            ports = []
            for _ in range(4):
                v4 = reservations.enter_context(socket.socket(socket.AF_INET))
                v4.bind(("127.0.0.1", 0))
                port = v4.getsockname()[1]
                v6 = reservations.enter_context(socket.socket(socket.AF_INET6))
                v6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                v6.bind(("::1", port))
                ports.append(port)
        reserved_ports = ports
        for index, tls in enumerate((False, True)):
            ports = reserved_ports[index * 2:index * 2 + 2]
            ingress = {"mode": "bundled", "bind_address": "127.0.0.1", "bind_address_ipv6": "::1",
                       "explorer_url": "https://localhost:28443" if tls else "http://localhost:28080"}
            path = self.root / f"dual-{tls}.conf"
            path.write_text(nginx_config({"ingress": ingress}))
            extra = []
            for published, target in zip(ports, (8080, 8443) if tls else (8080,)):
                for binding in proxy_port_bindings(ingress, published, target):
                    extra.extend(["-p", binding])
            if tls:
                extra.extend(["-v", str(self.certificates) + ":/tls:ro"])
            name = self.start(f"dual-{tls}", extra, path)
            self.docker("exec", name, "nginx", "-t")
            context = ssl.create_default_context(cafile=str(self.certificates / "fullchain.pem"))
            scheme, port = ("https", ports[1]) if tls else ("http", ports[0])
            for host in ("127.0.0.1", "[::1]"):
                origin = f"{scheme}://{host}:{port}"
                self.assertEqual(self.request(origin + "/rpc", method="POST", context=context)[:2], (200, "/"))
                self.assertEqual(self.request(origin + "/usdb", context=context)[:2], (200, "frontend:/usdb"))
                self.assertEqual(self.request(origin + "/api/v2/blocks", context=context)[:2], (200, "/api/v2/blocks"))
                self.assertEqual(self.request(origin + "/socket/v2/websocket", context=context)[0], 404)
                if tls:
                    status, _, headers = self.request(f"http://{host}:{ports[0]}/usdb")
                    self.assertEqual((status, headers["Location"]), (308, "https://localhost:28443/usdb"))
            # A native IPv6 client reaches Nginx without being represented as IPv4.
            proxy_ip = json.loads(self.docker("inspect", name))[0]["NetworkSettings"]["Networks"][self.prefix]["GlobalIPv6Address"]
            if not tls:
                forwarded = self.docker("run", "--rm", "--network", self.prefix, "--entrypoint", "wget", self.image,
                                        "-qO-", "-T", "3", "--header=X-Forwarded-For:192.0.2.1",
                                        f"http://[{proxy_ip}]:8080/api/client-ip")
                self.assertEqual(ipaddress.ip_address(forwarded).version, 6)

    def test_bundled_https_certificate_and_checked_reload(self):
        config = {"ingress": {"mode": "bundled", "bind_address": "127.0.0.1", "explorer_url": "https://localhost:28443"}}
        path = self.root / "bundled-tls.conf"
        path.write_text(nginx_config(config))
        name = self.start("tls", ["-p", "127.0.0.1::8080", "-p", "127.0.0.1::8443", "-v", str(self.certificates) + ":/tls:ro"], path)
        port = self.docker("port", name, "8443/tcp").rsplit(":", 1)[1]
        http_port = self.docker("port", name, "8080/tcp").rsplit(":", 1)[1]
        context = ssl.create_default_context(cafile=str(self.certificates / "fullchain.pem"))
        self.assertEqual(self.request("https://127.0.0.1:" + port + "/network.json", context=context)[:2], (200, "/network.json"))
        status, _, headers = self.request("http://127.0.0.1:" + http_port + "/blocks/35")
        self.assertEqual((status, headers["Location"]), (308, "https://localhost:28443/blocks/35"))
        self.docker("exec", name, "nginx", "-t")
        self.docker("exec", name, "nginx", "-s", "reload")
        self.assert_proxy_probe(name)
        self.assertEqual(self.request("https://127.0.0.1:" + port + "/rpc", method="POST", context=context)[:2], (200, "/"))


class IngressRequestTests(unittest.TestCase):
    def setUp(self):
        opener_patch = mock.patch.object(urllib.request, "build_opener")
        self.opener = opener_patch.start().return_value
        self.addCleanup(opener_patch.stop)
        sleep_patch = mock.patch.object(time, "sleep")
        self.sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def test_transport_failure_retries_until_a_response_arrives(self):
        # urllib can expose socket failures directly while reading response headers.
        for error in (urllib.error.URLError(ConnectionRefusedError()), ConnectionResetError(),
                      http.client.RemoteDisconnected(), TimeoutError()):
            with self.subTest(error=type(error).__name__):
                self.opener.reset_mock()
                self.sleep.reset_mock()
                response = mock.MagicMock(status=200, headers={})
                response.read.return_value = b"/"
                response.__enter__.return_value = response
                self.opener.open.side_effect = [error, response]
                self.assertEqual(IngressContainers().request("http://127.0.0.1/rpc", method="POST")[:2],
                                 (200, "/"))
                self.assertEqual(self.opener.open.call_count, 2)
                self.sleep.assert_called_once_with(.1)

    def test_persistent_connection_reset_still_fails_with_bounded_retries(self):
        self.opener.open.side_effect = ConnectionResetError("fixture never became ready")
        with self.assertRaisesRegex(ConnectionResetError, "fixture never became ready"):
            IngressContainers().request("http://127.0.0.1/rpc", method="POST")
        self.assertEqual(self.opener.open.call_count, 30)
        self.assertEqual(self.sleep.call_count, 29)

    def test_http_errors_reach_route_assertions_without_retry(self):
        for status in (404, 502):
            with self.subTest(status=status):
                self.opener.reset_mock()
                self.opener.open.side_effect = urllib.error.HTTPError(
                    "http://127.0.0.1/rpc", status, "fixture error", {}, io.BytesIO(b"route failure"))
                self.assertEqual(IngressContainers().request("http://127.0.0.1/rpc")[:2],
                                 (status, "route failure"))
                self.opener.open.assert_called_once()
                self.sleep.assert_not_called()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


if __name__ == "__main__":
    unittest.main()
