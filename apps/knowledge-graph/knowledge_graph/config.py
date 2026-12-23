"""Environment configuration for the Neo4j Knowledge Graph service."""
from __future__ import annotations

import os
from dataclasses import dataclass

from .cypher import (
    DEFAULT_MAX_EDGES,
    DEFAULT_MAX_NODES,
    HARD_MAX_EDGES,
    HARD_MAX_NODES,
    validate_reset_epoch,
)


@dataclass(frozen=True)
class KnowledgeGraphConfig:
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: str
    neo4j_database: str
    historian_database_url: str
    sync_interval_seconds: float
    http_host: str
    http_port: int
    max_nodes: int
    max_edges: int
    fixed_reset_epoch: str | None = None

    @classmethod
    def from_env(cls) -> "KnowledgeGraphConfig":
        neo4j_uri = os.getenv("NEO4J_URI", "bolt://neo4j:7687").strip()
        neo4j_user = os.getenv("NEO4J_USER", "neo4j").strip()
        neo4j_password = os.getenv("NEO4J_PASSWORD", "scms-neo4j-local")
        neo4j_database = os.getenv("NEO4J_DATABASE", "neo4j").strip() or "neo4j"
        historian_url = os.getenv("HISTORIAN_DATABASE_URL", "").strip()
        sync_interval = max(0.5, float(os.getenv("KG_SYNC_INTERVAL_SECONDS", "5")))
        http_host = os.getenv("KG_HTTP_HOST", "0.0.0.0").strip() or "0.0.0.0"
        http_port = int(os.getenv("KG_HTTP_PORT", "8000"))
        max_nodes = min(HARD_MAX_NODES, max(1, int(os.getenv("KG_MAX_NODES", str(DEFAULT_MAX_NODES)))))
        max_edges = min(HARD_MAX_EDGES, max(1, int(os.getenv("KG_MAX_EDGES", str(DEFAULT_MAX_EDGES)))))
        raw_epoch = os.getenv("KG_RESET_EPOCH", "").strip()
        fixed_epoch = validate_reset_epoch(raw_epoch) if raw_epoch else None
        return cls(
            neo4j_uri=neo4j_uri,
            neo4j_user=neo4j_user,
            neo4j_password=neo4j_password,
            neo4j_database=neo4j_database,
            historian_database_url=historian_url,
            sync_interval_seconds=sync_interval,
            http_host=http_host,
            http_port=http_port,
            max_nodes=max_nodes,
            max_edges=max_edges,
            fixed_reset_epoch=fixed_epoch,
        )
