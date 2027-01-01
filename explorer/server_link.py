"""Shared, closed wire contract for Explorer Server pairing and read-only access."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import tempfile

APP = "usdbexplorerserver"
SCOPE = "explorer.snapshot.read"
PROFILE = "usdb-explorer-pair:v1"
BASE = "/explorer-server/v1/"
CLAIM = BASE + "claim"
READ = BASE + "snapshot"
LEAVE = BASE + "disconnect"
LAN = tuple(ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class Refused(Exception):
    """Only fixed error codes may cross a process boundary."""

    def __init__(self, code="INVALID_REQUEST", status=400):
        super().__init__(code)
        self.code, self.status = code, status


def check(condition, code="INVALID_REQUEST", status=400):
    if not condition:
        raise Refused(code, status)


def encode(doc):
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def parse(data):
    def unique(pairs):
        result = dict(pairs)
        check(len(pairs) == len(result))
        return result

    doc = json.loads(data, object_pairs_hook=unique, parse_constant=lambda _: check(False))
    check(isinstance(doc, dict))
    return doc


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(pem):
    check(isinstance(pem, str) and len(pem) <= 4096 and pem.count("-----BEGIN") == 1)
    der = ssl.PEM_cert_to_DER_cert(pem)
    check(pem == ssl.DER_cert_to_PEM_cert(der), "INVALID_CERTIFICATE")
    return digest(der)


def private_ip(host):
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        raise Refused("PRIVATE_IP_REQUIRED") from None
    check(str(address) == host and any(address in network for network in LAN), "PRIVATE_IP_REQUIRED")
    return host


def principal(zone, zone_id, owner):
    check(isinstance(zone, str) and 3 <= len(zone) <= 253 - len(APP) - 1 and "." in zone
          and all(LABEL.fullmatch(part) for part in zone.split(".")) and not zone.split(".")[-1].isdigit()
          and isinstance(zone_id, str) and isinstance(owner, str)
          and re.fullmatch(r"did:[a-z0-9]+:[A-Za-z0-9._:-]{1,220}", zone_id)
          and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,43}", owner) and not owner.endswith("-"), "INVALID_PRINCIPAL")
    return dict(zone=zone, zone_id=zone_id, owner=owner, app_did=f"did:bns:{APP}.{owner}",
                instance=f"{APP}.{owner}.bns.did@{owner}")


def profile(data):
    """Reject wrong products, additional fields, indirect network targets and scope expansion."""
    check(isinstance(data, dict) and set(data) == {"schema", "host", "port", "ca", "scope", "identity"}
          and data["schema"] == PROFILE and data["scope"] == SCOPE
          and type(data["port"]) is int and 1024 <= data["port"] <= 65535, "PROFILE_INVALID")
    private_ip(data["host"])
    identity = data["identity"]
    check(isinstance(identity, dict)
          and identity == principal(identity.get("zone"), identity.get("zone_id"), identity.get("owner")),
          "INSTANCE_MISMATCH")
    fingerprint(data["ca"])
    return data


def private_dir(path):
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
          "PRIVATE_DIRECTORY_REQUIRED", 503)


def protected(path, limit=16384):
    """Never follow symlinks or read shared, oversized or non-regular key material."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
              and not info.st_mode & 0o077, "UNSAFE_FILE", 503)
        data = file.read(limit + 1)
        check(len(data) <= limit, "OVERSIZED_FILE", 503)
        return data


def save(path, data):
    """Commit a complete private record. A failed write leaves the previous record intact."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            tmp.unlink(missing_ok=True)


def openssl(*args, data=b""):
    """Use system OpenSSL directly. Never pass private key bytes through argv or logs."""
    return subprocess.run(["/usr/bin/openssl", *args], input=data, capture_output=True, check=True,
                          env={}, timeout=8).stdout


def keypair(name):
    key = openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256")
    csr = openssl("req", "-new", "-sha256", "-subj", "/CN=" + name, "-key", "/dev/stdin", data=key)
    return key, csr
