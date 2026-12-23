"""Plan 1 UNS Explorer backend (design v0.2): read-only subscriber, cache, endpoints."""
import base64
import json
import math
import uuid
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from execution import sparkplug as codec
from execution.models import EnterpriseProjection, EquipmentState, ScenarioResetEpoch, SiteProjection

SNAPSHOT_URL = "/uns/api/snapshot.json"
MESSAGES_URL = "/uns/api/topics/messages.json"
ORDER_EVENT = "scms/v2/ent/site/tos/orders/12/released"
ORDER_STATE = "scms/v2/ent/site/tos/orders/12/state"
HOST_STATE = "spBv1.0/STATE/TERMINAL-OES"
DDATA = "spBv1.0/MINI-TERMINAL/DDATA/GODOT-SANDBOX/TT01"
DBIRTH = "spBv1.0/MINI-TERMINAL/DBIRTH/GODOT-SANDBOX/TT01"
NBIRTH = "spBv1.0/MINI-TERMINAL/NBIRTH/GODOT-SANDBOX"
NDEATH = "spBv1.0/MINI-TERMINAL/NDEATH/GODOT-SANDBOX"


def services():
    from uns_explorer import services as module

    return module


def envelope(**extra):
    body = {"schema": "scms.order.released.v1", "order_id": 12}
    body.update(extra)
    return json.dumps(body).encode()


def spb(metrics, seq=1):
    return codec.encode_payload(metrics, sequence=seq, timestamp_ms=1_700_000_000_000)


class LiveState:
    """Start the subscriber and mark it healthy with one finished scan."""

    def start(self, at=None):
        svc = services()
        at = at or timezone.now()
        svc.mark_subscriber_started(at=at)
        svc.heartbeat(True, at=at)
        svc.apply_retained_scan({}, scanned_at=at)
        return at


class DecodingTests(TestCase):
    def test_json_safe_values_for_bytes_big_ints_and_non_finite_floats(self):
        from uns_explorer.decoding import decode_message

        blob = codec._string_field(1, "blob") + codec._varint_field(4, 17) + codec._bytes_field(16, b"\x00\xff")
        payload = (
            codec.encode_payload([
                {"name": "big", "type": "Int64", "value": 2**60},
                {"name": "small", "type": "Int64", "value": 42},
                {"name": "nan", "type": "Double", "value": float("nan")},
                {"name": "inf", "type": "Double", "value": float("inf")},
            ], sequence=3, timestamp_ms=1)
            + codec._bytes_field(2, blob)
        )
        decoded = decode_message(DDATA, payload)
        self.assertEqual(decoded.kind, "sparkplug")
        self.assertEqual(decoded.decode_status, "ok")
        metrics = {m["name"]: m for m in decoded.document["metrics"]}
        self.assertEqual(metrics["big"]["value"], str(2**60))
        self.assertEqual(metrics["big"]["value_text"], str(2**60))
        self.assertEqual(metrics["small"]["value"], 42)
        self.assertEqual(metrics["nan"]["value"], "NaN")
        self.assertEqual(metrics["inf"]["value"], "Infinity")
        self.assertEqual(metrics["blob"]["value"], {"encoding": "base64", "data": base64.b64encode(b"\x00\xff").decode()})
        self.assertEqual(decoded.document["seq"], 3)
        json.dumps(decoded.document, allow_nan=False)

    def test_decode_matches_the_oes_codec(self):
        from uns_explorer.decoding import decode_message

        payload = spb([{"name": "Speed", "type": "Double", "value": 1.5}], seq=7)
        decoded = decode_message(DDATA, payload)
        reference = codec.decode_payload(payload)
        self.assertEqual(decoded.document["metrics"][0]["value"], reference["metrics"][0]["value"])
        self.assertEqual(decoded.document["timestamp"], reference["timestamp"])

    def test_host_state_is_plain_text_and_kind_is_special(self):
        from uns_explorer.decoding import decode_message

        decoded = decode_message(HOST_STATE, b"ONLINE")
        self.assertEqual(decoded.kind, "sparkplug_host_state")
        self.assertEqual(decoded.decode_status, "ok")
        self.assertEqual(decoded.document, {"text": "ONLINE"})

    def test_kinds_and_statuses(self):
        from uns_explorer.decoding import decode_message

        self.assertEqual(decode_message(ORDER_EVENT, envelope()).kind, "scms")
        self.assertEqual(decode_message("scms/v1/ent/site/x", envelope()).kind, "scms_legacy")
        bad = decode_message(ORDER_EVENT, b"\xff\xfenot json")
        self.assertEqual(bad.decode_status, "undecodable")
        self.assertEqual(bad.document["encoding"], "base64")
        self.assertEqual(decode_message(ORDER_EVENT, b"").decode_status, "reset_clear")
        self.assertEqual(decode_message(ORDER_EVENT, b"[1, 2]").decode_status, "unknown_schema")
        self.assertEqual(decode_message(DDATA, b"\x0f\xff").decode_status, "undecodable")

    @override_settings(UNS_EXPLORER_MAX_PAYLOAD_BYTES=16)
    def test_large_payload_is_stored_truncated(self):
        from uns_explorer.decoding import decode_message

        raw = envelope(pad="x" * 100)
        decoded = decode_message(ORDER_EVENT, raw)
        self.assertTrue(decoded.payload_truncated)
        self.assertEqual(decoded.payload_size, len(raw))
        self.assertEqual(base64.b64decode(decoded.document["data"]), raw[:16])


class CacheTests(LiveState, TestCase):
    def test_retained_comes_only_from_the_scan_and_tombstones_flip_it(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_STATE, envelope(status="released"), qos=1, retain=True)
        topic = svc.UnsTopic.objects.get(topic=ORDER_STATE)
        self.assertFalse(topic.retained)
        svc.apply_retained_scan({ORDER_STATE: (envelope(status="released"), 1), HOST_STATE: (b"ONLINE", 1)})
        topic.refresh_from_db()
        self.assertTrue(topic.retained)
        self.assertEqual(topic.retained_payload["status"], "released")
        self.assertIsNotNone(topic.retained_checked_at)
        # A zero-byte retained message is a clear; a topic missing from the scan is not retained.
        svc.apply_retained_scan({ORDER_STATE: (b"", 1), HOST_STATE: (b"ONLINE", 1)})
        topic.refresh_from_db()
        self.assertFalse(topic.retained)
        self.assertIsNone(topic.retained_payload)
        self.assertEqual(topic.last_payload["status"], "released")
        self.assertTrue(svc.UnsTopic.objects.get(topic=HOST_STATE).retained)
        svc.apply_retained_scan({})
        self.assertFalse(svc.UnsTopic.objects.get(topic=HOST_STATE).retained)

    @override_settings(UNS_EXPLORER_MESSAGES_PER_TOPIC=3)
    def test_ring_buffer_keeps_newest(self):
        svc = services()
        self.start()
        for n in range(5):
            svc.record_live_message(ORDER_EVENT, envelope(n=n), qos=1)
        topic = svc.UnsTopic.objects.get(topic=ORDER_EVENT)
        self.assertEqual(topic.message_count, 5)
        self.assertEqual([m.payload["n"] for m in topic.messages.order_by("id")], [2, 3, 4])

    @override_settings(UNS_EXPLORER_MAX_TOPICS=3)
    def test_topic_cap_evicts_oldest_normal_non_retained_first(self):
        svc = services()
        self.start()
        t0 = timezone.now() - timedelta(minutes=10)
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1)})
        svc.record_live_message("scms/v2/ent/site/tos/orders/1/released", b"\xff", received_at=t0)  # undecodable: flagged
        svc.record_live_message("scms/v2/ent/site/tos/orders/2/released", envelope(), received_at=t0 + timedelta(minutes=1))
        svc.record_live_message("scms/v2/ent/site/tos/orders/3/released", envelope())
        topics = set(svc.UnsTopic.objects.values_list("topic", flat=True))
        self.assertIn(HOST_STATE, topics)
        self.assertIn("scms/v2/ent/site/tos/orders/1/released", topics)
        self.assertNotIn("scms/v2/ent/site/tos/orders/2/released", topics)
        self.assertEqual(svc.explorer_state().truncated_counts.get("topics_evicted"), 1)

    def test_live_retain_flag_on_event_topic_is_a_violation(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, envelope(), qos=1, retain=True)
        self.assertTrue(svc.UnsTopic.objects.get(topic=ORDER_EVENT).anomaly)

    def test_sparkplug_birth_and_data_kept_separately_with_online_state(self):
        svc = services()
        self.start()
        svc.record_live_message(NBIRTH, spb([{"name": "bdSeq", "type": "Int64", "value": 5}]))
        svc.record_live_message(DBIRTH, spb([{"name": "Speed", "type": "Double", "value": 0.0}]))
        svc.record_live_message(DDATA, spb([{"name": "Speed", "type": "Double", "value": 3.0}], seq=2))
        device = svc.UnsSparkplugEntity.objects.get(device_id="TT01")
        self.assertEqual(device.last_birth["message_type"], "DBIRTH")
        self.assertEqual(device.last_birth["metrics"][0]["value"], 0.0)
        self.assertEqual(device.last_data["metrics"][0]["value"], 3.0)
        self.assertTrue(device.online)
        node = svc.UnsSparkplugEntity.objects.get(device_id="")
        svc.record_live_message(NDEATH, spb([{"name": "bdSeq", "type": "Int64", "value": 4}]))
        node.refresh_from_db()
        self.assertTrue(node.online, "an NDEATH with another bdSeq must not take the node offline")
        svc.record_live_message(NDEATH, spb([{"name": "bdSeq", "type": "Int64", "value": 5}]))
        node.refresh_from_db()
        self.assertFalse(node.online)


class SnapshotEndpointTests(LiveState, TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="op", password="pw-not-secret")

    def login(self):
        self.client.force_login(self.user)

    def get(self, url=SNAPSHOT_URL, **params):
        return self.client.get(url, params)

    def test_anonymous_is_redirected_to_login_and_non_get_is_405(self):
        for url in (SNAPSHOT_URL, MESSAGES_URL):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith("/login/"))
        self.login()
        for url in (SNAPSHOT_URL, MESSAGES_URL):
            for method in ("post", "put", "patch", "delete"):
                self.assertEqual(getattr(self.client, method)(url).status_code, 405, (url, method))

    def test_503_without_cache_when_subscriber_never_ran(self):
        self.login()
        response = self.get()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"reason": "broker_unavailable"})

    def test_warming_before_first_scan(self):
        svc = services()
        svc.mark_subscriber_started()
        svc.heartbeat(True)
        self.login()
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["warming"])

    @override_settings(UNS_EXPLORER_HEARTBEAT_STALE_SECONDS=10)
    def test_stale_200_with_cache_and_503_without(self):
        svc = services()
        old = timezone.now() - timedelta(seconds=60)
        self.start(at=old)
        self.login()
        self.assertEqual(self.get().status_code, 503)
        svc.record_live_message(ORDER_EVENT, envelope(), received_at=old)
        response = self.get()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["broker"]["connected"], False)
        self.assertTrue(body["broker"]["stale"])
        svc.heartbeat(False)
        self.assertTrue(self.get().json()["broker"]["stale"])

    def test_snapshot_shape_and_no_mqtt_settings(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, envelope(), qos=1)
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1)})
        self.login()
        with override_settings(MQTT_HOST="broker-host-secret", MQTT_USERNAME="mqtt-user-secret", MQTT_PASSWORD="mqtt-pass-secret"):
            response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-cache")
        text = response.content.decode()
        for secret in ("broker-host-secret", "mqtt-user-secret", "mqtt-pass-secret"):
            self.assertNotIn(secret, text)
        body = response.json()
        for key in ("generated_at", "broker", "warming", "current_reset_epoch", "current_reset_epoch_since", "truncated", "truncated_counts", "topics"):
            self.assertIn(key, body)
        self.assertEqual(set(body["broker"]), {"connected", "stale", "heartbeat_at", "subscriber_started_at", "retained_scan_at"})
        self.assertIsNone(body["current_reset_epoch"])
        rows = {row["topic"]: row for row in body["topics"]}
        event = rows[ORDER_EVENT]
        for key in ("kind", "retained", "retained_checked_at", "retained_payload", "last_payload", "last_qos", "message_count", "first_seen_at", "last_seen_at", "observed_before_restart", "decode_status", "payload_truncated", "payload_size", "policy", "policy_rule", "reset_epoch", "epoch_status", "flags", "che", "sparkplug"):
            self.assertIn(key, event)
        self.assertEqual(event["policy"], "not_retained_expected")
        self.assertEqual(event["policy_rule"], "scms.tos.order.released")
        self.assertEqual(event["last_qos"], 1)
        self.assertIsNone(event["retained_payload"])
        self.assertIsNone(event["che"])
        self.assertIsNone(event["sparkplug"])
        host = rows[HOST_STATE]
        self.assertEqual(host["kind"], "sparkplug_host_state")
        self.assertTrue(host["retained"])
        self.assertEqual(host["policy"], "retained_expected")
        self.assertEqual(host["flags"], [])
        self.assertEqual(host["retained_payload"], {"text": "ONLINE"})

    def test_etag_304_includes_filters_and_excludes_generated_at(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, envelope())
        self.login()
        first = self.get()
        etag = first["ETag"]
        again = self.client.get(SNAPSHOT_URL, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(again.status_code, 304)
        filtered = self.client.get(SNAPSHOT_URL, {"prefix": "scms/"}, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(filtered.status_code, 200)
        self.assertNotEqual(filtered["ETag"], etag)
        svc.record_live_message(ORDER_EVENT, envelope(n=2), received_at=timezone.now() + timedelta(seconds=1))
        self.assertEqual(self.client.get(SNAPSHOT_URL, HTTP_IF_NONE_MATCH=etag).status_code, 200)

    def test_filters(self):
        svc = services()
        self.start()
        ScenarioResetEpoch.objects.create(epoch="run-2")
        svc.record_live_message(ORDER_EVENT, envelope(reset_epoch="run-1"))
        svc.record_live_message("scms/v2/ent/site/tos/orders/13/released", envelope(reset_epoch="run-2"))
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1), "scms/v2/ent/site/oes/orders/5/execution": (envelope(reset_epoch="run-2"), 1)})
        self.login()
        topics = lambda **p: sorted(r["topic"] for r in self.get(**p).json()["topics"])
        self.assertEqual(topics(prefix="spBv1.0/"), [HOST_STATE])
        self.assertEqual(topics(retained_only="1"), sorted([HOST_STATE, "scms/v2/ent/site/oes/orders/5/execution"]))
        self.assertEqual(topics(reset_epoch="run-1"), [ORDER_EVENT])
        self.assertEqual(topics(anomalies_only="true"), sorted([ORDER_EVENT, "scms/v2/ent/site/oes/orders/5/execution"]))
        self.assertEqual(self.get(retained_only="maybe").status_code, 400)
        rows = {r["topic"]: r for r in self.get().json()["topics"]}
        self.assertEqual(rows[ORDER_EVENT]["epoch_status"], "mismatch")
        self.assertIn("epoch_mismatch", rows[ORDER_EVENT]["flags"])
        self.assertIn("policy_violation", rows["scms/v2/ent/site/oes/orders/5/execution"]["flags"])
        self.assertEqual(rows["scms/v2/ent/site/tos/orders/13/released"]["epoch_status"], "match")
        self.assertEqual(rows["scms/v2/ent/site/tos/orders/13/released"]["reset_epoch"], "run-2")

    def test_epoch_flags_for_unmarked_messages(self):
        svc = services()
        self.start(at=timezone.now() - timedelta(hours=1))
        before = timezone.now() - timedelta(minutes=5)
        svc.record_live_message(ORDER_EVENT, envelope(), received_at=before)
        epoch = ScenarioResetEpoch.objects.create(epoch="run-9")
        svc.record_live_message("scms/v2/ent/site/tos/orders/13/released", envelope(), received_at=timezone.now() + timedelta(seconds=1))
        self.login()
        body = self.get().json()
        self.assertEqual(body["current_reset_epoch"], "run-9")
        self.assertEqual(body["current_reset_epoch_since"], epoch.created_at.isoformat().replace("+00:00", "Z"))
        rows = {r["topic"]: r for r in body["topics"]}
        self.assertEqual(rows[ORDER_EVENT]["epoch_status"], "pre_reset_unmarked")
        self.assertIn("pre_reset_unmarked", rows[ORDER_EVENT]["flags"])
        self.assertEqual(rows["scms/v2/ent/site/tos/orders/13/released"]["epoch_status"], "epoch_unknown")
        self.assertIsNone(rows[ORDER_EVENT]["reset_epoch"])

    def test_restart_marks_old_rows_and_sparkplug_not_observed(self):
        svc = services()
        self.start(at=timezone.now() - timedelta(hours=1))
        old = timezone.now() - timedelta(minutes=30)
        svc.record_live_message(DDATA, spb([{"name": "Speed", "type": "Double", "value": 2.0}]), received_at=old)
        svc.record_live_message(ORDER_EVENT, envelope(), received_at=old)
        self.start()  # subscriber restart
        self.login()
        rows = {r["topic"]: r for r in self.get().json()["topics"]}
        self.assertTrue(rows[ORDER_EVENT]["observed_before_restart"])
        self.assertFalse(rows[DDATA]["sparkplug"]["observed"])
        self.assertIn("not_observed", rows[DDATA]["flags"])
        svc.record_live_message(DDATA, spb([{"name": "Speed", "type": "Double", "value": 2.5}]))
        rows = {r["topic"]: r for r in self.get().json()["topics"]}
        self.assertTrue(rows[DDATA]["sparkplug"]["observed"])
        self.assertFalse(rows[DDATA]["observed_before_restart"])

    def test_sparkplug_device_row_carries_che_and_merged_birth_data(self):
        svc = services()
        self.start()
        enterprise = EnterpriseProjection.objects.create(source_id=uuid.uuid4(), code="ent", name="Ent")
        site = SiteProjection.objects.create(source_id=uuid.uuid4(), enterprise=enterprise, source_location_id=1, code="site", name="Site")
        EquipmentState.objects.create(site=site, tos_che_id=4, name="TT01", equipment_type_code="TT", sparkplug_device_id="", last_seen_at=timezone.now())
        svc.record_live_message(DBIRTH, spb([{"name": "Speed", "type": "Double", "value": 0.0}, {"name": "Fuel", "type": "Double", "value": 80.0}]))
        svc.record_live_message(DDATA, spb([{"name": "Speed", "type": "Double", "value": 4.0}], seq=9))
        self.login()
        rows = {r["topic"]: r for r in self.get().json()["topics"]}
        row = rows[DDATA]
        self.assertEqual(row["che"], {"tos_che_id": 4, "name": "TT01", "sparkplug_device_id": ""})
        sp = row["sparkplug"]
        self.assertEqual((sp["message_type"], sp["group_id"], sp["node_id"], sp["device_id"]), ("DDATA", "MINI-TERMINAL", "GODOT-SANDBOX", "TT01"))
        self.assertEqual(sp["seq"], 9)
        self.assertTrue(sp["observed"])
        self.assertTrue(sp["online"])
        self.assertEqual(sp["last_birth"]["message_type"], "DBIRTH")
        self.assertEqual(sp["last_data"]["metrics"][0]["value"], 4.0)
        merged = {m["name"]: m["value"] for m in sp["metrics"]}
        self.assertEqual(merged, {"Speed": 4.0, "Fuel": 80.0})

    @override_settings(UNS_EXPLORER_MAX_TOPICS=1)
    def test_truncated_counts_reported(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, envelope())
        svc.record_live_message("scms/v2/ent/site/tos/orders/13/released", envelope())
        self.login()
        body = self.get().json()
        self.assertTrue(body["truncated"])
        self.assertEqual(body["truncated_counts"]["topics_evicted"], 1)


class MessagesEndpointTests(LiveState, TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username="op", password="pw-not-secret"))

    @override_settings(UNS_EXPLORER_MESSAGES_PER_TOPIC=5)
    def test_messages_limit_and_404(self):
        svc = services()
        self.start()
        for n in range(7):
            svc.record_live_message(ORDER_EVENT, envelope(n=n), qos=1)
        body = self.client.get(MESSAGES_URL, {"topic": ORDER_EVENT}).json()
        self.assertEqual([m["payload"]["n"] for m in body["messages"]], [6, 5, 4, 3, 2])
        body = self.client.get(MESSAGES_URL, {"topic": ORDER_EVENT, "limit": "2"}).json()
        self.assertEqual(len(body["messages"]), 2)
        body = self.client.get(MESSAGES_URL, {"topic": ORDER_EVENT, "limit": "500"}).json()
        self.assertEqual(len(body["messages"]), 5)
        self.assertEqual(body["messages"][0]["qos"], 1)
        missing = self.client.get(MESSAGES_URL, {"topic": "scms/v2/ent/site/tos/orders"})
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing["Content-Type"], "application/json")
        self.assertEqual(self.client.get(MESSAGES_URL).status_code, 400)
        self.assertEqual(self.client.get(MESSAGES_URL, {"topic": ORDER_EVENT, "limit": "x"}).status_code, 400)


class FakeMessage:
    def __init__(self, topic, payload, retain, qos=1):
        self.topic, self.payload, self.retain, self.qos = topic, payload, retain, qos


class FakeClient:
    def __init__(self, suffix, kwargs, deliveries=(), suback=True):
        self.suffix, self.kwargs, self.deliveries = suffix, kwargs, list(deliveries)
        self.suback = suback
        self.on_subscribe = None
        self.publish = mock.Mock(side_effect=AssertionError("the UNS Explorer must never publish"))
        self.will_set = mock.Mock(side_effect=AssertionError("the UNS Explorer must set no will"))
        self.subscriptions = []
        self.on_connect = self.on_message = self.on_disconnect = None

    def subscribe(self, topics, *args, **kwargs):
        self.subscriptions.append(topics)
        if self.suback and self.on_subscribe:
            self.on_subscribe(self, None, 1, [mock.Mock(is_failure=False)], None)
        for message in self.deliveries:
            self.on_message(self, None, message)

    def connect(self, *args, **kwargs):
        if self.on_connect:
            self.on_connect(self, None, {}, mock.Mock(is_failure=False), None)

    def reconnect_delay_set(self, *args, **kwargs):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass


class SubscriberTests(TestCase):
    def make(self, deliveries=(), *, suback=True, connect_fn=None, sleep=None):
        from uns_explorer.subscriber import UnsExplorerSubscriber

        self.clients = []

        def factory(suffix, **kwargs):
            client = FakeClient(suffix, kwargs, deliveries if "scan" in suffix else (), suback=suback)
            self.clients.append(client)
            return client

        return UnsExplorerSubscriber(
            client_factory=factory,
            connect_fn=connect_fn or (lambda client, **kw: client.connect()),
            sleep=sleep or (lambda s: None),
            suback_timeout_seconds=0.01,
        )

    def seed_retained(self):
        svc = services()
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1), ORDER_STATE: (envelope(status="released"), 1)})
        return svc.explorer_state().last_retained_scan_at

    def assert_retained_kept(self, scan_at):
        from uns_explorer.subscriber import ScanFailed  # noqa: F401

        svc = services()
        for topic in (HOST_STATE, ORDER_STATE):
            self.assertTrue(svc.UnsTopic.objects.get(topic=topic).retained, topic)
        self.assertEqual(svc.explorer_state().last_retained_scan_at, scan_at)

    def test_failed_scan_connect_refused_keeps_retained_set(self):
        from uns_explorer.subscriber import ScanFailed

        scan_at = self.seed_retained()

        def refuse(client, **kwargs):
            raise ConnectionRefusedError("refused")

        sub = self.make(connect_fn=refuse)
        with self.assertRaises(ScanFailed):
            sub.scan_once()
        self.assert_retained_kept(scan_at)

    def test_failed_scan_connack_refused_keeps_retained_set(self):
        from uns_explorer.subscriber import ScanFailed

        scan_at = self.seed_retained()

        def refused_connack(client, **kwargs):
            client.on_connect(client, None, {}, mock.Mock(is_failure=True), None)

        with self.assertRaises(ScanFailed):
            self.make(connect_fn=refused_connack).scan_once()
        self.assert_retained_kept(scan_at)

    def test_failed_scan_without_suback_keeps_retained_set(self):
        from uns_explorer.subscriber import ScanFailed

        scan_at = self.seed_retained()
        sub = self.make(deliveries=[FakeMessage(HOST_STATE, b"ONLINE", retain=True)], suback=False)
        with self.assertRaises(ScanFailed):
            sub.scan_once()
        self.assert_retained_kept(scan_at)

    def test_failed_scan_disconnect_mid_settle_keeps_retained_set(self):
        from uns_explorer.subscriber import ScanFailed

        scan_at = self.seed_retained()

        def drop(seconds):
            scan = self.clients[-1]
            scan.on_disconnect(scan, None, {}, mock.Mock(is_failure=True), None)

        sub = self.make(deliveries=[FakeMessage(HOST_STATE, b"ONLINE", retain=True)], sleep=drop)
        with self.assertRaises(ScanFailed):
            sub.scan_once()
        self.assert_retained_kept(scan_at)

    def test_run_loop_survives_a_failed_scan(self):
        scan_at = self.seed_retained()

        def refuse(client, **kwargs):
            if "scan" in client.suffix:
                raise ConnectionRefusedError("refused")
            client.connect()

        sub = self.make(connect_fn=refuse)
        calls = []

        def sleep(seconds):
            calls.append(seconds)
            sub.stop_event.set()

        sub.sleep = sleep
        sub.run_forever()
        self.assert_retained_kept(scan_at)

    def test_live_client_is_read_only_clean_session_non_host(self):
        sub = self.make()
        sub.start()
        live = self.clients[0]
        self.assertEqual(live.suffix, "uns-explorer")
        self.assertEqual(live.kwargs, {"persistent_session": False, "host_application": False})
        self.assertEqual(live.subscriptions, [[("scms/#", 1), ("spBv1.0/#", 1)]])
        live.publish.assert_not_called()
        live.will_set.assert_not_called()
        state = services().explorer_state()
        self.assertTrue(state.connected)
        self.assertIsNotNone(state.subscriber_started_at)
        self.assertTrue(sub.scan_requested.is_set(), "a (re)connect must trigger a cold scan")

    def test_cold_scan_keeps_only_retained_including_host_state_and_never_publishes(self):
        sub = self.make(deliveries=[
            FakeMessage(HOST_STATE, b"ONLINE", retain=True),
            FakeMessage(ORDER_STATE, envelope(status="released"), retain=True),
            FakeMessage(ORDER_EVENT, envelope(), retain=False),
        ])
        with mock.patch("uns_explorer.subscriber.time.time", return_value=1234.567):
            collected = sub.collect_retained()
        scan = self.clients[0]
        self.assertEqual(scan.suffix, "uns-explorer-scan-1234567")
        self.assertEqual(scan.kwargs, {"persistent_session": False, "host_application": False})
        self.assertEqual(set(collected), {HOST_STATE, ORDER_STATE})
        scan.publish.assert_not_called()
        scan.will_set.assert_not_called()

    def test_scan_once_updates_retained_set(self):
        sub = self.make(deliveries=[FakeMessage(HOST_STATE, b"ONLINE", retain=True)])
        sub.scan_once()
        self.assertTrue(services().UnsTopic.objects.get(topic=HOST_STATE).retained)
        self.assertIsNotNone(services().explorer_state().last_retained_scan_at)

    def test_live_message_is_recorded_and_disconnect_marks_heartbeat(self):
        sub = self.make()
        sub.start()
        live = self.clients[0]
        live.on_message(live, None, FakeMessage(ORDER_EVENT, envelope(), retain=False))
        self.assertTrue(services().UnsTopic.objects.filter(topic=ORDER_EVENT).exists())
        live.on_disconnect(live, None, {}, mock.Mock(is_failure=True), None)
        self.assertFalse(services().explorer_state().connected)

    def test_scan_interval_is_within_contract(self):
        from django.conf import settings

        self.assertGreaterEqual(settings.UNS_EXPLORER_SCAN_INTERVAL_SECONDS, 5)
        self.assertLessEqual(settings.UNS_EXPLORER_SCAN_INTERVAL_SECONDS, 10)
        self.assertEqual(settings.UNS_EXPLORER_SCAN_SETTLE_SECONDS, 1.5)


class PoisonMessageTests(LiveState, TestCase):
    """QA M-2 on #185: inputs PostgreSQL would refuse (also run on PG 17 in CI)."""

    def test_nul_in_json_and_text_is_stored(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, json.dumps({"schema": "x", "note": "a\u0000b", "k\u0000": 1}).encode())
        svc.record_live_message(HOST_STATE, b"ON\x00LINE")
        row = svc.UnsTopic.objects.get(topic=ORDER_EVENT)
        self.assertEqual(row.last_payload["note"], "a\ufffdb")
        self.assertIn("k\ufffd", row.last_payload)
        self.assertEqual(svc.UnsTopic.objects.get(topic=HOST_STATE).last_payload, {"text": "ON\ufffdLINE"})
        svc.record_live_message(ORDER_EVENT, envelope(n=2))
        self.assertEqual(svc.UnsTopic.objects.get(topic=ORDER_EVENT).message_count, 2)

    def test_nul_in_topic_and_overlong_topic_are_stored_flagged(self):
        svc = services()
        self.start()
        long_topic = "scms/v2/ent/site/" + "x" * 2000
        svc.record_live_message(long_topic, envelope())
        svc.record_live_message(long_topic + "y", envelope())
        svc.record_live_message("scms/v2/ent/\x00/x", envelope())
        rows = list(svc.UnsTopic.objects.filter(topic_truncated=True))
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(len(r.topic) <= 1024 and "\x00" not in r.topic for r in rows))
        self.client.force_login(get_user_model().objects.create_user(username="op", password="pw-not-secret"))
        body = self.client.get(SNAPSHOT_URL).json()
        flagged = [r for r in body["topics"] if "topic_truncated" in r["flags"]]
        self.assertEqual(len(flagged), 3)
        messages = self.client.get(MESSAGES_URL, {"topic": long_topic})
        self.assertEqual(messages.status_code, 200)

    def test_overlong_reset_epoch_and_sparkplug_ids(self):
        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, envelope(reset_epoch="e" * 200))
        row = svc.UnsTopic.objects.get(topic=ORDER_EVENT)
        self.assertEqual(len(row.last_reset_epoch), 64)
        long_id = "D" * 300
        topic = f"spBv1.0/{long_id}/DDATA/{long_id}/{long_id}"
        svc.record_live_message(topic, spb([{"name": "Speed", "type": "Double", "value": 1.0}]))
        self.assertTrue(svc.UnsTopic.objects.filter(topic=topic).exists())
        self.assertFalse(svc.UnsSparkplugEntity.objects.exists())
        svc.record_live_message(DDATA, spb([{"name": "Speed", "type": "Double", "value": 2.0}]))
        self.assertTrue(svc.UnsSparkplugEntity.objects.filter(device_id="TT01").exists())

    def test_poison_retained_topics_do_not_freeze_the_scan(self):
        svc = services()
        self.start()
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1), ORDER_STATE: (envelope(), 1)})
        svc.apply_retained_scan({
            HOST_STATE: (b"ONLINE", 1),
            "scms/v2/ent/site/" + "z" * 1500: (envelope(), 1),
            "scms/v2/ent/site/tos/orders/7/state": (json.dumps({"s": "\u0000", "reset_epoch": "r" * 99}).encode(), 1),
        })
        self.assertFalse(svc.UnsTopic.objects.get(topic=ORDER_STATE).retained)
        self.assertTrue(svc.UnsTopic.objects.get(topic="scms/v2/ent/site/tos/orders/7/state").retained)
        self.assertEqual(svc.UnsTopic.objects.filter(retained=True).count(), 3)

    def test_db_error_on_live_message_stores_raw_undecodable(self):
        from django.db import DataError
        from uns_explorer import services as module

        svc = services()
        self.start()
        real = module._store_live
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise DataError("simulated")
            return real(*args, **kwargs)

        with mock.patch.object(module, "_store_live", side_effect=flaky):
            svc.record_live_message(ORDER_EVENT, envelope())
        row = svc.UnsTopic.objects.get(topic=ORDER_EVENT)
        self.assertEqual(row.last_decode_status, "undecodable")
        self.assertEqual(row.last_payload["encoding"], "base64")

    def test_db_error_on_one_retained_topic_keeps_its_previous_state(self):
        from django.db import DataError
        from uns_explorer import services as module

        svc = services()
        self.start()
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1), ORDER_STATE: (envelope(), 1)})
        real = module._store_retained

        def flaky(key, *args, **kwargs):
            if key == ORDER_STATE:
                raise DataError("simulated")
            return real(key, *args, **kwargs)

        with mock.patch.object(module, "_store_retained", side_effect=flaky):
            svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1), ORDER_STATE: (envelope(), 1)})
        self.assertTrue(svc.UnsTopic.objects.get(topic=ORDER_STATE).retained)
        self.assertTrue(svc.UnsTopic.objects.get(topic=HOST_STATE).retained)


class QaMutationSurvivorTests(LiveState, TestCase):
    """QA m-2 on #185: S5, S9, V3."""

    @override_settings(UNS_EXPLORER_MAX_TOPICS=2)
    def test_s5_retained_topics_are_never_evicted(self):
        svc = services()
        self.start()
        svc.apply_retained_scan({HOST_STATE: (b"ONLINE", 1), ORDER_STATE: (envelope(), 1)}, scanned_at=timezone.now() - timedelta(hours=1))
        svc.record_live_message(ORDER_EVENT, envelope())
        self.assertTrue(svc.UnsTopic.objects.filter(topic=HOST_STATE, retained=True).exists())
        self.assertTrue(svc.UnsTopic.objects.filter(topic=ORDER_STATE, retained=True).exists())
        self.assertFalse(svc.UnsTopic.objects.filter(topic=ORDER_EVENT).exists())
        self.assertEqual(svc.explorer_state().truncated_counts.get("topics_rejected"), 1)

    def test_s9_ddeath_takes_the_device_offline(self):
        svc = services()
        self.start()
        svc.record_live_message(DBIRTH, spb([{"name": "Speed", "type": "Double", "value": 0.0}]))
        device = svc.UnsSparkplugEntity.objects.get(device_id="TT01")
        self.assertTrue(device.online)
        svc.record_live_message("spBv1.0/MINI-TERMINAL/DDEATH/GODOT-SANDBOX/TT01", spb([]))
        device.refresh_from_db()
        self.assertFalse(device.online)
        self.assertIsNotNone(device.last_death_at)

    def test_v3_messages_limit_is_capped_at_ring_size(self):
        svc = services()
        self.start()
        with override_settings(UNS_EXPLORER_MESSAGES_PER_TOPIC=10):
            for n in range(8):
                svc.record_live_message(ORDER_EVENT, envelope(n=n))
        self.client.force_login(get_user_model().objects.create_user(username="op", password="pw-not-secret"))
        with override_settings(UNS_EXPLORER_MESSAGES_PER_TOPIC=3):
            body = self.client.get(MESSAGES_URL, {"topic": ORDER_EVENT, "limit": "500"}).json()
        self.assertEqual(body["limit"], 3)
        self.assertEqual(len(body["messages"]), 3)
        self.assertEqual(body["ring_size"], 3)


class ScenarioResetKeepsCacheTests(LiveState, TestCase):
    def test_reset_does_not_delete_explorer_rows(self):
        from execution.scenarios import reset_execution_tables

        svc = services()
        self.start()
        svc.record_live_message(ORDER_EVENT, envelope())
        reset_execution_tables(reset_epoch="run-3")
        self.assertTrue(svc.UnsTopic.objects.filter(topic=ORDER_EVENT).exists())


class UnsExplorerPageTests(TestCase):
    """Plan 1 UNS Explorer browser shell page at GET /uns/ (design v0.2 §2, §5)."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="uns-ui", password="pw-not-secret")

    def test_anonymous_get_redirects_to_login(self):
        response = self.client.get("/uns/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/login/?next=/uns/")

    def test_non_get_methods_are_rejected_as_read_only(self):
        self.client.force_login(self.user)
        for method in ("post", "put", "patch", "delete"):
            response = getattr(self.client, method)("/uns/")
            self.assertEqual(response.status_code, 405, msg=method)

    def test_authenticated_page_renders_shell_config_bundle_and_active_nav_without_mqtt_secrets(self):
        self.client.force_login(self.user)
        with override_settings(MQTT_HOST="secret-broker.internal", MQTT_PASSWORD="top-secret-mqtt-pass"):
            response = self.client.get("/uns/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('id="uns-explorer-root"', html)
        self.assertIn('id="uns-explorer-config"', html)
        self.assertIn("/uns/api/snapshot.json", html)
        self.assertIn("/uns/api/topics/messages.json", html)
        self.assertIn("Topic truncated", html)
        self.assertIn('href="/uns/" aria-current="page">UNS Explorer</a>', html)
        self.assertNotIn("secret-broker.internal", html)
        self.assertNotIn("top-secret-mqtt-pass", html)

    def test_equipment_page_header_includes_uns_explorer_nav_link(self):
        self.client.force_login(self.user)
        response = self.client.get("/equipment/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('href="/uns/">UNS Explorer</a>', html)

    def test_bundle_inline_guard_rejects_unsafe_script_markers(self):
        import tempfile
        from pathlib import Path
        from uns_explorer.templatetags.uns_explorer_tags import _bundle_source

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_script = Path(tmpdir) / "bad1.js"
            bad_script.write_text('console.log("</script>")', encoding="utf-8")
            with self.assertRaises(ValueError):
                _bundle_source(bad_script)
            bad_comment = Path(tmpdir) / "bad2.js"
            bad_comment.write_text("<!-- comment -->", encoding="utf-8")
            with self.assertRaises(ValueError):
                _bundle_source(bad_comment)
