"""Shared endpoint syntax for deployment inputs and sanitized snapshot origins."""
import re
from urllib.parse import urlsplit


def endpoint(value, *, origin=False):
    """Only accept unambiguous HTTP endpoints; keep credentials in the private network layer."""
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value) or any(c in value for c in '$;{}\\"'):
        raise ValueError("invalid HTTP(S) endpoint")
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or re.fullmatch(r"[a-zA-Z0-9.:-]+", parsed.hostname) is None):
        raise ValueError("HTTP(S) endpoint without credentials, query or fragment required")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("invalid endpoint port")
    if origin and parsed.path not in {"", "/"}:
        raise ValueError("explorer_url must be an origin without a subpath")
    return parsed
