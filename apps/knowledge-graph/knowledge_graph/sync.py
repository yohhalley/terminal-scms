"""Periodic Historian -> Neo4j projection sync loop."""
from __future__ import annotations

import logging
import threading

from .config import KnowledgeGraphConfig
from .historian_reader import fetch_epoch_inputs
from .projection import project_epoch_snapshot
from .store import GraphUnavailableError

logger = logging.getLogger(__name__)


class GraphSyncWorker:
    def __init__(self, config: KnowledgeGraphConfig, store) -> None:
        self._config = config
        self._store = store
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._active_epoch: str | None = config.fixed_reset_epoch
        self._last_digest: str | None = None
        self._schema_ready = False

    def active_epoch(self) -> str | None:
        with self._lock:
            return self._active_epoch

    def stop(self) -> None:
        self._stop.set()

    def sync_once(self) -> bool:
        if not self._config.historian_database_url:
            return False
        try:
            if not self._schema_ready:
                self._store.ensure_schema()
                self._schema_ready = True
            epoch, uns_events, che_transitions = fetch_epoch_inputs(
                self._config.historian_database_url,
                reset_epoch=self._config.fixed_reset_epoch,
            )
            if not epoch:
                return False
            snapshot = project_epoch_snapshot(epoch, uns_events, che_transitions)
            with self._lock:
                if epoch == self._active_epoch and snapshot.digest == self._last_digest:
                    return False
            self._store.replace_epoch(snapshot)
            with self._lock:
                self._active_epoch = epoch
                self._last_digest = snapshot.digest
            logger.info(
                "Synced KG epoch=%s nodes=%d edges=%d digest=%s",
                epoch,
                len(snapshot.nodes),
                len(snapshot.edges),
                snapshot.digest[:12],
            )
            return True
        except GraphUnavailableError as exc:
            logger.warning("KG sync skipped (Neo4j unavailable): %s", exc)
            return False
        except Exception:
            logger.exception("KG sync iteration failed")
            return False

    def run_forever(self) -> None:
        while not self._stop.is_set():
            self.sync_once()
            self._stop.wait(self._config.sync_interval_seconds)
