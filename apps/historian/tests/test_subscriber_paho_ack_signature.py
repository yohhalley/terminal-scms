"""Regression: Historian ack must match the real paho-mqtt 2.x Client.ack signature.

Live D-143 deploy: historian crash-looped on the first message with
TypeError: Client.ack() missing 1 required positional argument: 'qos'
(paho-mqtt 2.1.0). The previous unit fake accepted ack(mid), so bind every
ack call made by subscriber.py against the REAL installed
paho.mqtt.client.Client.ack signature and replay it on a real Client.
"""
from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import paho.mqtt.client as mqtt

REPO_ROOT = Path(__file__).resolve().parents[3]
HISTORIAN_ROOT = REPO_ROOT / "apps" / "historian"
for _p in (str(REPO_ROOT), str(HISTORIAN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _config():
    from historian.config import HistorianConfig

    return HistorianConfig(
        database_url="postgresql://unused",
        mqtt_host="hivemq",
        mqtt_port=1883,
        mqtt_client_id="scms-historian",
        topics=("scms/v2/#", "spBv1.0/#"),
        health_port=0,
    )


class _OkIngestor:
    def ingest_message(self, conn, *, topic, payload_bytes, retained=False, received_at=None):
        return SimpleNamespace(duplicate=False, validation_status="ok")


class _SignatureCheckingClient:
    """Records ack calls and binds them to the real paho Client.ack signature."""

    def __init__(self):
        self.ack_calls: list[tuple[tuple, dict]] = []
        self.bind_errors: list[str] = []

    def ack(self, *args, **kwargs):
        self.ack_calls.append((args, kwargs))
        sig = inspect.signature(mqtt.Client.ack)
        try:
            sig.bind(self, *args, **kwargs)
        except TypeError as exc:
            self.bind_errors.append(str(exc))
            raise
        return mqtt.MQTTErrorCode.MQTT_ERR_SUCCESS


class SubscriberRealPahoAckSignatureTests(unittest.TestCase):
    def test_installed_paho_ack_requires_qos(self):
        params = list(inspect.signature(mqtt.Client.ack).parameters)
        self.assertEqual(params[:3], ["self", "mid", "qos"])
        real = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, manual_ack=True)
        with self.assertRaises(TypeError):
            real.ack(1)

    def _deliver(self, qos: int):
        from historian.subscriber import HistorianSubscriber

        client = _SignatureCheckingClient()
        sub = HistorianSubscriber(_config(), ingestor=_OkIngestor(), conn_factory=lambda: object())
        msg = SimpleNamespace(mid=77, qos=qos, topic="scms/v2/a/b/t", payload=b"{}", retain=False)
        sub._handle_message(client, msg)
        return client

    def test_ack_after_commit_binds_to_real_paho_signature(self):
        for qos in (1, 0):
            with self.subTest(qos=qos):
                client = self._deliver(qos)
                self.assertEqual(client.bind_errors, [])
                self.assertEqual(len(client.ack_calls), 1)
                args, kwargs = client.ack_calls[0]
                bound = inspect.signature(mqtt.Client.ack).bind(object(), *args, **kwargs)
                self.assertEqual(bound.arguments["mid"], 77)
                self.assertEqual(bound.arguments["qos"], qos)

    def test_ack_arguments_accepted_by_real_paho_client(self):
        client = self._deliver(1)
        self.assertEqual(len(client.ack_calls), 1)
        args, kwargs = client.ack_calls[0]
        real = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, manual_ack=True)
        # Not connected: a correct call returns an MQTTErrorCode instead of raising TypeError.
        result = real.ack(*args, **kwargs)
        self.assertIsInstance(result, mqtt.MQTTErrorCode)

    def test_no_ack_when_ingest_fails(self):
        from historian.subscriber import HistorianSubscriber

        class _FailIngestor:
            def ingest_message(self, *a, **k):
                raise RuntimeError("db down")

        client = _SignatureCheckingClient()
        sub = HistorianSubscriber(_config(), ingestor=_FailIngestor(), conn_factory=lambda: object())
        msg = SimpleNamespace(mid=5, qos=1, topic="scms/v2/a/b/t", payload=b"{}", retain=False)
        sub._handle_message(client, msg)
        self.assertEqual(client.ack_calls, [])
