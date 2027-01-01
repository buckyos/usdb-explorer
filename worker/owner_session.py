"""Owner session checks shared by the personal and Server BuckyOS Workers."""
import base64
import http.client
import json
import re
import secrets
import threading
import time
from http.server import ThreadingHTTPServer

LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SESSION = "buckyos_session_token="


class Fault(Exception):
    """A controlled code and HTTP status safe to expose to the client."""

    def __init__(self, code="INVALID_RESPONSE", status=502):
        super().__init__(code)
        self.code = code
        self.status = status


def require(condition, code="INVALID_RESPONSE", status=502):
    if not condition:
        raise Fault(code, status)


def parse(data):
    """Reject duplicate fields before inspecting an identity or a response."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate field")
        return result

    def invalid(_):
        raise ValueError("Invalid number")

    result = json.loads(data, object_pairs_hook=unique, parse_constant=invalid)
    if type(result) is not dict:
        raise ValueError("Object required")
    return result


def hostname(value):
    return (isinstance(value, str) and 1 < len(value) <= 253 and "." in value
            and all(LABEL.fullmatch(part) for part in value.split("."))
            and not value.split(".")[-1].isdigit())


def claims(token):
    part = token.split(".")[1]
    return parse(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def runtime(env, policy, name):
    """Match the platform-provided runtime identity to the private package."""
    document = parse(env["BUCKYOS_ZONE_CONFIG"])["zone_document"]
    zone = parse(document) if document.startswith("{") else claims(document)
    owner = policy["owner"]
    app = f"did:bns:{name}.{owner}"
    instance = f"{name}.{owner}.bns.did@{owner}"
    require(hostname(policy["zone"]) and policy["zone"] == zone["hostname"]
            and policy["zone_id"] == zone["id"]
            and env["BUCKYOS_APP_DID"] == app
            and env["BUCKYOS_OWNER_USER_ID"] == owner
            and env["BUCKYOS_APP_INSTANCE_ID"] == instance, "INSTANCE_MISMATCH", 403)
    return instance


class VerifyHub:
    """Only verify-hub may authenticate a cookie for this particular App instance."""

    def __init__(self, gateway):
        self.gateway = gateway

    def __call__(self, token, instance):
        seq = secrets.randbelow(2**48)
        data = {"method": "verify_token", "sys": [seq],
                "params": {"session_token": token, "expected_target": {
                    "kind": "app", "app_instance_id": instance}}}
        conn = http.client.HTTPConnection(self.gateway, 3180, timeout=2)
        try:
            conn.request("POST", "/kapi/verify-hub", json.dumps(data),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            body = response.read(8193)
            require(response.status == 200 and len(body) <= 8192, "AUTH_UNAVAILABLE", 503)
            result = parse(body)
            sys = result.get("sys")
            require(type(sys) is list and sys and sys[0] == seq, "AUTH_UNAVAILABLE", 503)
            return result.get("result") is True and "error" not in result
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise Fault("AUTH_UNAVAILABLE", 503) from None
        finally:
            conn.close()


class OwnerSession:
    def header(self, name):
        values = self.headers.get_all(name, [])
        require(len(values) <= 1, "INVALID_HEADERS", 400)
        return values[0] if values else ""

    def session(self):
        cookies = [c.strip()[len(SESSION):] for c in self.header("Cookie").split(";")
                   if c.strip().startswith(SESSION)]
        require(len(cookies) == 1 and len(cookies[0]) <= 12288 and
                re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", cookies[0], re.ASCII), "LOGIN_REQUIRED", 401)
        token = cookies[0]
        require(self.server.verify(token, self.server.instance) is True, "LOGIN_REQUIRED", 401)
        # Read the claims only after verify-hub has verified the exact token.
        try:
            user = claims(token)
        except (ValueError, RecursionError):
            raise Fault("LOGIN_REQUIRED", 401) from None
        require(type(user.get("exp")) is int and user["exp"] > time.time(), "LOGIN_REQUIRED", 401)
        require(user.get("principal_kind") == "user" and user.get("sub") == self.server.owner
                and user.get("restricted", False) is False, "OWNER_REQUIRED", 403)
        self.verified_token = token
        return user["exp"]


class WorkerServer(ThreadingHTTPServer):
    """Bound concurrent requests and share a small per-App rate budget."""

    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(8)
        self.lock = threading.Lock()
        self.last = time.monotonic()
        self.tokens = 24
        super().__init__(address, handler)

    def allow(self):
        with self.lock:
            now = time.monotonic()
            self.tokens = min(24, self.tokens + (now - self.last) * 4)
            self.last = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True

    def process_request(self, sock, address):
        if not self.slots.acquire(blocking=False):
            try:
                sock.settimeout(0.5)
                sock.sendall(b"HTTP/1.0 503 Busy\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            finally:
                self.shutdown_request(sock)
            return
        try:
            super().process_request(sock, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()
