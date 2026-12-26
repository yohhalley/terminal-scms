"""Plain-Python MQTT subscriber with persistent session and ack-after-commit."""
from __future__ import annotations

import json
import logging
import signal
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable

import paho.mqtt.client as mqtt
import psycopg

from historian.config import HistorianConfig
from historian.ingest import HistorianIngestor
from historian.schema import apply_migrations

logger = logging.getLogger(__name__)


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/healthz":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):  # noqa: A002
        return


class HistorianSubscriber:
    """Subscribes to scms/v2/# and spBv1.0/#, persists to TimescaleDB, then acks."""

    def __init__(
        self,
        config: HistorianConfig,
        *,
        ingestor: HistorianIngestor | None = None,
        conn_factory: Callable[[], object] | None = None,
    ) -> None:
        self.config = config
        self.ingestor = ingestor or HistorianIngestor()
        self._conn_factory = conn_factory or (
            lambda: psycopg.connect(config.database_url, autocommit=True)
        )
        self._conn = None
        self._stop_event = threading.Event()
        self._health_server: HTTPServer | None = None

    def _get_conn(self):
        if self._conn is None or getattr(self._conn, "closed", False):
            self._conn = self._conn_factory()
        return self._conn

    def _handle_connect(self, client, userdata, flags, reason_code, properties=None):
        logger.info("Connected to MQTT broker (%s); subscribing to %s", reason_code, self.config.topics)
        for topic in self.config.topics:
            client.subscribe(topic, qos=1)

    def _handle_message(self, client, msg):
        """Ingest one MQTT message and ack ONLY after the DB transaction commits."""
        try:
            conn = self._get_conn()
            self.ingestor.ingest_message(
                conn,
                topic=msg.topic,
                payload_bytes=bytes(msg.payload),
                retained=bool(msg.retain),
            )
        except Exception:
            logger.exception("Failed to ingest message mid=%s topic=%s; leaving unacked", msg.mid, msg.topic)
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
            return
        # paho-mqtt 2.x Client.ack(mid, qos) requires qos (manual ack).
        client.ack(msg.mid, msg.qos)

    def _start_health_server(self) -> None:
        if self.config.health_port <= 0:
            return
        server = HTTPServer(("0.0.0.0", self.config.health_port), _HealthHandler)
        self._health_server = server
        thread = threading.Thread(target=server.serve_forever, daemon=True, name="historian-health")
        thread.start()
        logger.info("Health endpoint listening on :%d/healthz", self.config.health_port)

    def run_forever(self) -> None:
        conn = self._get_conn()
        mig = apply_migrations(conn, require_timescaledb=self.config.require_timescaledb)
        logger.info(
            "Historian schema ready (timescaledb=%s, hypertables=%s)",
            mig.timescaledb_enabled,
            mig.hypertables,
        )

        self._start_health_server()

        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.config.mqtt_client_id,
            clean_session=False,
            protocol=mqtt.MQTTv311,
        )
        client.manual_ack_set(True)
        client.on_connect = self._handle_connect
        client.on_message = lambda cli, _ud, message: self._handle_message(cli, message)

        def _stop(_signum, _frame):
            self._stop_event.set()
            client.disconnect()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        client.connect(self.config.mqtt_host, self.config.mqtt_port, keepalive=60)
        try:
            client.loop_forever()
        finally:
            if self._health_server is not None:
                self._health_server.shutdown()
                self._health_server.server_close()
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
