"""Small, versioned private collections. No chain or remote service access."""

import re

from private_store import PrivateStore, valid_text
from source import Fault, parse, valid_pass


MAX_BYTES = 256 * 1024
MAX_ITEMS = 200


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


class Favorites(PrivateStore):
    def __init__(self, directory, policy, instance):
        super().__init__(directory, policy, instance, "FAVORITES", decode, MAX_BYTES,
                         lambda: dict(version=1, revision=0, items=[]))
