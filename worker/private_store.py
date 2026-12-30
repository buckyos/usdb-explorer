"""Instance-scoped storage for the Explorer Worker."""

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from source import Fault, require


def valid_text(value, limit):
    return (isinstance(value, str) and len(value) <= limit and
            not re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", value))


class PrivateStore:
    """Atomic, revision-checked JSON files isolated by instance, owner and network."""
    def __init__(self, directory, policy, instance, kind, decode, limit, empty):
        self.kind, self.decode, self.limit, self.empty = kind, decode, limit, empty
        self.network = {key: policy["network"][key] for key in ("bundle_id", "chain_id", "genesis_hash")}
        scope = [policy["zone_id"], instance, policy["owner"], self.network]
        self.scope = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        self.root = Path(directory) / ("explorer-" + kind.lower()) if directory and Path(directory).is_absolute() else None

    def access(self, expiry, replacement=None):
        require(self.root is not None, self.kind + "_UNAVAILABLE", 503)
        try:
            self.root.mkdir(mode=0o700, exist_ok=True)
            require(not self.root.is_symlink(), self.kind + "_UNAVAILABLE", 503)
            path = self.root / (self.scope + ".json")
            lock_path = path.with_suffix(".lock")
            require(not path.is_symlink() and not lock_path.is_symlink(), self.kind + "_UNAVAILABLE", 503)
            # Lock a stable inode across atomic replacements, including overlapping upgrades.
            with lock_path.open("a") as lock:
                mode = fcntl.LOCK_SH if replacement is None else fcntl.LOCK_EX
                fcntl.flock(lock, mode | fcntl.LOCK_NB)
                try:
                    with path.open("rb") as stream:
                        body = stream.read(self.limit + 1)
                    if len(body) > self.limit:
                        raise ValueError()
                    data = self.decode(body)
                except FileNotFoundError:
                    data = self.empty()
                except (ValueError, Fault):
                    raise Fault(self.kind + "_INVALID_STORE", 503) from None
                require(expiry > time.time(), "LOGIN_REQUIRED", 401)
                if replacement is None:
                    return data
                require(replacement["revision"] == data["revision"], self.kind + "_CONFLICT", 409)
                require(data["revision"] + 1 < 2**53 - 1, self.kind + "_UNAVAILABLE", 503)
                data = dict(replacement, revision=data["revision"] + 1)
                with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
                    temp = Path(stream.name)
                    try:
                        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                        require(len(encoded) <= self.limit, self.kind + "_UNAVAILABLE", 503)
                        stream.write(encoded)
                        stream.flush()
                        os.fsync(stream.fileno())
                        require(expiry > time.time(), "LOGIN_REQUIRED", 401)
                        os.replace(temp, path)
                    finally:
                        temp.unlink(missing_ok=True)
                return data
        except BlockingIOError:
            raise Fault(self.kind + "_CONFLICT", 409) from None
        except OSError:
            raise Fault(self.kind + "_UNAVAILABLE", 503) from None
