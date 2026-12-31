"""Loopback fixtures for the private management API and the public upstream."""
from contextlib import contextmanager
import threading

from common.public_services import PublicRpcFixture
import server_console


@contextmanager
def console(path=None, token=None, *, wizard=None):
    with server_console.listener(0, snapshot=path, token=token, wizard=wizard) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port)
        finally:
            server.shutdown()
            thread.join()


class Gateway(PublicRpcFixture):
    def api(self, url):
        if url != "/api/usdb/v1/overview":
            return super().api(url)
        block = {"height": str(self.height), "hash": self.block(self.height)["hash"]}
        return {"schema_version": "usdb-explorer-public:v1",
                "network": {"bundle_id": self.identity["bundle_id"], "chain_id": str(self.identity["chain_id"]),
                            "genesis_hash": self.identity["genesis_block_hash"],
                            "btc_network": self.identity["btc_network_id"],
                            "btc_index_origin_height": self.identity["btc_index_origin_height"]},
                "chain": block, "explorer": {"status": "ready", **block},
                "indexer": {"status": "unavailable"}, "internal": "NEVER_FORWARD"}
