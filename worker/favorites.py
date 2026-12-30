"""Small, versioned private collections. No chain or remote service access."""

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from source import Fault, parse, require, valid_pass

MAX_BYTES = 256 * 1024
MAX_ITEMS = 200


def valid_text(value, limit):
    return (isinstance(value, str) and len(value) <= limit and
            not re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", value))


def decode(body):
    """Validate both stored files and replacements without coercing any values."""
    try:
        data = parse(body.decode("utf-8"))
        if (data.keys() != {"version", "revision", "items"} or
                type(data["version"]) is not int or data["version"] != 1 or
                type(data["revision"]) is not int or not 0 <= data["revision"] < 2**53 - 1 or
                type(data["items"]) is not list or len(data["items"]) > MAX_ITEMS):
            raise ValueError()
        seen = set()
        for item in data["items"]:
            if type(item) is not dict or item.keys() != {"kind", "id", "label", "note"}:
                raise ValueError()
            key = item["id"]
            if (not isinstance(key, str) or key in seen or
                    not ((item["kind"] == "address" and re.fullmatch(r"0x[0-9a-f]{40}", key)) or
                         (item["kind"] == "pass" and valid_pass(key))) or
                    not valid_text(item["label"], 40) or not valid_text(item["note"], 160)):
                raise ValueError()
            seen.add(key)
        return data
    except (ValueError, RecursionError):
        raise Fault("INVALID_FAVORITES", 400) from None


class Favorites:
    def __init__(self, directory, policy, instance):
        self.network = {key: policy["network"][key] for key in ("bundle_id", "chain_id", "genesis_hash")}
        scope = [policy["zone_id"], instance, policy["owner"], self.network]
        self.scope = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        self.root = Path(directory) / "explorer-favorites" if directory and Path(directory).is_absolute() else None

    def access(self, expiry, replacement=None):
        require(self.root is not None, "FAVORITES_UNAVAILABLE", 503)
        try:
            self.root.mkdir(mode=0o700, exist_ok=True)
            require(not self.root.is_symlink(), "FAVORITES_UNAVAILABLE", 503)
            path = self.root / (self.scope + ".json")
            lock_path = path.with_suffix(".lock")
            require(not path.is_symlink() and not lock_path.is_symlink(), "FAVORITES_UNAVAILABLE", 503)
            # Lock a stable inode across atomic replacements, including overlapping upgrades.
            with lock_path.open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    with path.open("rb") as stream:
                        body = stream.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        raise ValueError()
                    data = decode(body)
                except FileNotFoundError:
                    data = dict(version=1, revision=0, items=[])
                except (ValueError, Fault):
                    raise Fault("FAVORITES_INVALID_STORE", 503) from None
                require(expiry > time.time(), "LOGIN_REQUIRED", 401)
                if replacement is None:
                    return data
                require(replacement["revision"] == data["revision"], "FAVORITES_CONFLICT", 409)
                require(data["revision"] + 1 < 2**53 - 1, "FAVORITES_UNAVAILABLE", 503)
                data = dict(replacement, revision=data["revision"] + 1)
                with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
                    temp = Path(stream.name)
                    try:
                        stream.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
                        stream.flush()
                        os.fsync(stream.fileno())
                        require(expiry > time.time(), "LOGIN_REQUIRED", 401)
                        os.replace(temp, path)
                    finally:
                        temp.unlink(missing_ok=True)
                return data
        except BlockingIOError:
            raise Fault("FAVORITES_CONFLICT", 409) from None
        except OSError:
            raise Fault("FAVORITES_UNAVAILABLE", 503) from None
