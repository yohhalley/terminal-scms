"""Plan 1 UNS Explorer subscriber process (design v0.2 §3.1-§3.2).

Strictly read-only: both clients are clean-session, non-host clients
(`host_application=False`: no will, no STATE) and never publish, clear or send
a rebirth NCMD. The live client subscribes to `scms/#` and `spBv1.0/#` at
QoS 1. A second short-lived scan client (`<MQTT_CLIENT_ID>-uns-explorer-scan-<ms>`)
collects the broker's retained set (settle 1.5 s, `spBv1.0/STATE/` included)
every UNS_EXPLORER_SCAN_INTERVAL_SECONDS and right after each (re)connect.
"""
from __future__ import annotations

import logging
import threading
import time

from django.conf import settings
from django.db import close_old_connections

from execution.mqtt import connect, create_client

from . import services

logger = logging.getLogger(__name__)

SUBSCRIPTIONS = [("scms/#", 1), ("spBv1.0/#", 1)]
LIVE_CLIENT_SUFFIX = "uns-explorer"
SCAN_CLIENT_PREFIX = "uns-explorer-scan"


class ScanFailed(RuntimeError):
    """The cold scan did not complete; keep the previous retained set."""


def _failed(reason_code):
    return bool(getattr(reason_code, "is_failure", False))


class UnsExplorerSubscriber:
    def __init__(self, *, client_factory=create_client, connect_fn=connect, sleep=time.sleep,
                 settle_seconds=None, scan_interval_seconds=None, heartbeat_interval_seconds=None,
                 suback_timeout_seconds=None):
        self.client_factory = client_factory
        self.connect_fn = connect_fn
        self.sleep = sleep
        self.settle_seconds = float(settle_seconds if settle_seconds is not None else settings.UNS_EXPLORER_SCAN_SETTLE_SECONDS)
        self.scan_interval = float(scan_interval_seconds if scan_interval_seconds is not None else settings.UNS_EXPLORER_SCAN_INTERVAL_SECONDS)
        self.heartbeat_interval = float(heartbeat_interval_seconds if heartbeat_interval_seconds is not None else settings.UNS_EXPLORER_HEARTBEAT_INTERVAL_SECONDS)
        self.suback_timeout = float(suback_timeout_seconds if suback_timeout_seconds is not None else settings.UNS_EXPLORER_SCAN_SUBACK_TIMEOUT_SECONDS)
        self.scan_requested = threading.Event()
        self.connected = threading.Event()
        self.stop_event = threading.Event()
        self.client = None

    def _client(self, suffix):
        return self.client_factory(suffix, persistent_session=False, host_application=False)

    # ---- live client -------------------------------------------------------
    def start(self):
        services.mark_subscriber_started()
        client = self._client(LIVE_CLIENT_SUFFIX)
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        client.on_message = self.on_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client = client
        self.connect_fn(client, retry=True)
        client.loop_start()
        return client

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if _failed(reason_code):
            logger.warning("UNS Explorer: broker refused the connection (%s).", reason_code)
            return
        client.subscribe(SUBSCRIPTIONS)
        self.connected.set()
        services.heartbeat(True)
        self.scan_requested.set()

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected.clear()
        services.heartbeat(False)

    def on_message(self, client, userdata, message):
        try:
            services.record_live_message(
                message.topic, bytes(message.payload or b""), qos=int(message.qos), retain=bool(message.retain),
            )
        except Exception:  # noqa: BLE001 - never kill paho's network thread
            logger.exception("UNS Explorer: failed to store a message on %s.", message.topic)
            close_old_connections()

    # ---- cold retained scan -----------------------------------------------
    def collect_retained(self):
        """One cold scan. Raises `ScanFailed` unless CONNACK, SUBACK and the
        full settle window all succeed (QA M-1 on #185): a failed scan must
        never be applied, or every retained topic would look tombstoned."""
        collected = {}
        subscribed = threading.Event()
        problems = []
        client = self._client(f"{SCAN_CLIENT_PREFIX}-{int(time.time() * 1000)}")

        def on_connect(c, userdata, flags, reason_code, properties=None):
            if _failed(reason_code):
                problems.append(f"connect refused ({reason_code})")
                subscribed.set()
                return
            c.subscribe(SUBSCRIPTIONS)

        def on_subscribe(c, userdata, mid, reason_codes, properties=None):
            if any(_failed(code) for code in (reason_codes or [])):
                problems.append("subscribe refused")
            subscribed.set()

        def on_disconnect(c, userdata, flags, reason_code, properties=None):
            problems.append(f"disconnected during scan ({reason_code})")
            subscribed.set()

        def on_message(c, userdata, message):
            # A fresh subscription gets stored retained messages with retain=1;
            # live traffic during the settle window (retain=0) is ignored.
            if message.retain:
                collected[message.topic] = (bytes(message.payload or b""), int(message.qos))

        client.on_connect = on_connect
        client.on_subscribe = on_subscribe
        client.on_message = on_message
        client.on_disconnect = on_disconnect
        try:
            self.connect_fn(client, retry=False)
        except Exception as exc:  # noqa: BLE001
            raise ScanFailed(f"connect failed: {exc}") from exc
        client.loop_start()
        try:
            if not subscribed.wait(self.suback_timeout):
                raise ScanFailed("no SUBACK in time")
            if problems:
                raise ScanFailed(problems[0])
            self.sleep(self.settle_seconds)
            if problems:
                raise ScanFailed(problems[0])
        finally:
            client.on_disconnect = None
            client.loop_stop()
            client.disconnect()
        return collected

    def scan_once(self):
        retained = self.collect_retained()
        services.apply_retained_scan(retained)
        return retained

    # ---- main loop ---------------------------------------------------------
    def run_forever(self):
        self.start()
        next_scan = 0.0
        next_heartbeat = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if self.connected.is_set() and (self.scan_requested.is_set() or now >= next_scan):
                self.scan_requested.clear()
                try:
                    count = self.scan_once()
                    logger.debug("UNS Explorer: retained scan saw %d topics.", len(count))
                except ScanFailed as exc:  # broker down; keep the previous set, retry next interval
                    logger.warning("UNS Explorer: retained scan failed (%s); previous retained set kept.", exc)
                except Exception:  # noqa: BLE001 - DB trouble; reset the connection
                    logger.warning("UNS Explorer: applying the retained scan failed.", exc_info=True)
                    close_old_connections()
                next_scan = time.monotonic() + self.scan_interval
            if now >= next_heartbeat:
                try:
                    services.heartbeat(self.connected.is_set())
                except Exception:  # noqa: BLE001
                    logger.warning("UNS Explorer: heartbeat write failed.", exc_info=True)
                    close_old_connections()
                next_heartbeat = now + self.heartbeat_interval
            self.sleep(0.25)
