"""Synthetic console examples. No deployment access or live requests."""
from __future__ import annotations

import time

from server_snapshot import empty

SCENARIOS = ("healthy", "degraded", "stale", "empty")


def sample(scenario):
    if scenario not in SCENARIOS:
        raise ValueError("Unknown demo scenario")
    if scenario == "empty":
        return empty("development", "unprepared")
    doc = empty("development", "prepared")
    if scenario == "stale":
        doc["captured_at"] -= 600
    degraded = scenario == "degraded"
    doc["site"] = {
        "network": "usdb-testnet-v1", "chain_id": 202610030, "release": "development",
        "origin": "https://explorer.example.test", "proxy": "bundled", "exposure": "public",
        "rpc": "local-node", "memory_gib": 8,
        "features": {"bitcoin": True, "indexer": True, "bh": True, "anchors": True,
                     "esplora": True, "faucet": True, "preview": True},
    }
    doc["services"] = [{"name": name, "state": "running", "health": "healthy" if name == "postgres" else "none"}
                       for name in ("gateway", "backend", "frontend", "postgres", "redis", "proxy", "faucet")]
    doc["paths"] = [{"name": name, "status": "PASSED", "error": None, "duration_ms": ms, "rpc": "PASSED",
                     "api": "PASSED", "canonical": "PASSED"}
                    for name, ms in (("loopback", 86), ("lan", 112), ("configured", 148))]
    doc["upstream"] = {"status": "PASSED", "error": None, "duration_ms": 58, "checkpoint": 479910,
                       "historical": "passed", "trace": "passed"}
    doc["esplora"] = {"status": "OK", "height": 964285}
    doc["overview"] = {"anchors": "ready", "through": 479911, "head": 479912, "indexed": 479911, "match": "different_heights", "indexer": "ready",
                       "btc_height": 964285, "btc_stable": 964279}
    doc["disk_free_bytes"] = 368 * 1024**3
    doc["faucet"] = {"status": "ready", "balance": "10.74982", "claim_amount": "0.01", "daily_budget": "1",
                     "cooldown": 86400, "claims": [{"amount": "0.01", "at": doc["captured_at"] - age,
                                                  "status": "pending" if age == 24 else "confirmed"}
                                                 for age in (24, 1200, 9370)]}
    if degraded:
        doc["services"][1].update(state="restarting", health="unhealthy")
        doc["paths"][1].update(status="FAILED", error="RPC_HTTP", api="FAILED", canonical="NOT_RUN")
        doc["overview"].update(indexed=479865, indexer="syncing")
        doc["faucet"].update(status="INSUFFICIENT_FUNDS", balance="0.0012")
    return doc
