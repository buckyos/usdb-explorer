"""Synthetic Indexer, Balance History and Bitcoin Core responses for local tests."""
from copy import deepcopy

from esplora_checks import GENESIS


class Auxiliary:
    def __init__(self, service, identity):
        self.calls = []
        self.hashes = {0:GENESIS}
        height = 964285
        self.responses = {
            "get_rpc_info": {"service":"usdb-indexer", "api_version":"1.0.0", "network":"bitcoin",
                             "activation_registry_id":identity["btc_activation_registry_id"],
                             "economic_state_view_version":"uip-0006-usdb-economic-state-view:v1",
                             "candidate_set_selection_rule":"uip-0006:effective-energy-desc-pass-id-asc:v1",
                             "economic_page_max_limit":100, "features":["candidate_set_view","pass_snapshot",
                                                                        "pass_economic_profile","historical_state_ref"]},
            "get_network_type": "bitcoin",
            "get_readiness": ({"service":"usdb-indexer", "query_ready":True, "consensus_ready":True,
                               "synced_block_height":height, "balance_history_stable_height":height}
                              if service == "indexer" else
                              {"service":"balance-history", "query_ready":True, "stable_height":height,
                               "balance_query_floor":963800, "history_query_floor":963801,
                               "stable_block_hash":"a"*64, "latest_block_commit":"b"*64}),
            "get_block_commit": {"block_height":height, "btc_block_hash":"a"*64, "block_commit":"b"*64},
            "getblockchaininfo": {"chain":"main", "blocks":height, "headers":height,
                                   "initialblockdownload":False, "bestblockhash":"a"*64, "pruned":False},
            "getblockheader": {"hash":"a"*64, "previousblockhash":"c"*64, "height":height,
                               "nTx":30, "confirmations":1, "time":1799999999},
            "getindexinfo": {"txindex":{"synced":True, "best_block_height":height}},
        }

    def __call__(self, method, params):
        self.calls.append((method,params))
        if method == "getblockhash":
            return self.hashes.get(params[0],"a"*64)
        result = deepcopy(self.responses[method])
        if isinstance(result, dict):
            result["private_field"] = "NEVER_FORWARD"
        return result
