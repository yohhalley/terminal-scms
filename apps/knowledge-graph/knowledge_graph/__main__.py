"""Entrypoint for python -m knowledge_graph."""
from __future__ import annotations

import logging
import signal
import threading

from .config import KnowledgeGraphConfig
from .server import create_server
from .store import Neo4jGraphStore
from .sync import GraphSyncWorker

logger = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = KnowledgeGraphConfig.from_env()
    store = Neo4jGraphStore(
        config.neo4j_uri,
        config.neo4j_user,
        config.neo4j_password,
        database=config.neo4j_database,
    )
    worker = GraphSyncWorker(config, store)
    server = create_server(
        (config.http_host, config.http_port),
        store=store,
        default_epoch_fn=worker.active_epoch,
        default_max_nodes=config.max_nodes,
        default_max_edges=config.max_edges,
    )

    sync_thread = threading.Thread(target=worker.run_forever, name="kg-sync", daemon=True)
    sync_thread.start()

    def _shutdown(signum, _frame):
        logger.info("Received signal %s; shutting down KG service", signum)
        worker.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    logger.info("Knowledge Graph service listening on %s:%d", config.http_host, config.http_port)
    try:
        server.serve_forever()
    finally:
        worker.stop()
        server.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
