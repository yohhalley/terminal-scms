"""Server-side payload decoding for the UNS Explorer (design v0.2 §3.3).

JSON for `scms/`, `execution/sparkplug.py` for Sparkplug B, plain text for
`spBv1.0/STATE/{host}`. Every decoded document is JSON-safe: bytes become
`{"encoding": "base64", "data": ...}`, integers above 2^53 become strings
(metrics also get `value_text`) and NaN/Inf become "NaN"/"Infinity"/"-Infinity".
Undecodable payloads are kept as base64, never dropped.
"""
from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from execution import sparkplug

KIND_SCMS = "scms"
KIND_SCMS_LEGACY = "scms_legacy"
KIND_SPARKPLUG = "sparkplug"
KIND_HOST_STATE = "sparkplug_host_state"

STATUS_OK = "ok"
STATUS_UNKNOWN_SCHEMA = "unknown_schema"
STATUS_UNDECODABLE = "undecodable"
STATUS_RESET_CLEAR = "reset_clear"

MAX_SAFE_INT = 2**53


def topic_kind(topic: str) -> str:
    if topic.startswith("spBv1.0/STATE/"):
        return KIND_HOST_STATE
    if topic.startswith("spBv1.0/"):
        return KIND_SPARKPLUG
    if topic.startswith("scms/v2/"):
        return KIND_SCMS
    return KIND_SCMS_LEGACY


def raw_document(payload: bytes) -> dict[str, Any]:
    return {"encoding": "base64", "data": base64.b64encode(bytes(payload)).decode("ascii")}


def json_safe(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return raw_document(bytes(value))
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value) if abs(value) > MAX_SAFE_INT else value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return str(value)


def _safe_metric(metric: dict[str, Any]) -> dict[str, Any]:
    result = json_safe(metric)
    value = metric.get("value")
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > MAX_SAFE_INT:
        result["value_text"] = str(value)
    if result.get("name") is None:
        result["name"] = ""
    return result


def sparkplug_document(payload: bytes) -> dict[str, Any]:
    decoded = sparkplug.decode_payload(bytes(payload))
    document = {
        "timestamp": json_safe(decoded.get("timestamp")),
        "seq": json_safe(decoded.get("seq")),
        "metrics": [_safe_metric(metric) for metric in decoded.get("metrics", [])],
    }
    if "uuid" in decoded:
        document["uuid"] = decoded["uuid"]
    if "body" in decoded:
        document["body"] = raw_document(decoded["body"])
    return document


@dataclass
class Decoded:
    kind: str
    decode_status: str
    document: Any
    payload_size: int
    payload_truncated: bool
    reset_epoch: str | None


def _decode(topic: str, kind: str, payload: bytes) -> tuple[str, Any]:
    if not payload:
        return STATUS_RESET_CLEAR, None
    if kind == KIND_HOST_STATE:
        try:
            return STATUS_OK, {"text": payload.decode("utf-8")}
        except UnicodeDecodeError:
            return STATUS_UNDECODABLE, raw_document(payload)
    if kind == KIND_SPARKPLUG:
        try:
            sparkplug.parse_topic(topic)
            return STATUS_OK, sparkplug_document(payload)
        except Exception:  # noqa: BLE001 - any codec failure is "undecodable"
            return STATUS_UNDECODABLE, raw_document(payload)
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return STATUS_UNDECODABLE, raw_document(payload)
    if not isinstance(parsed, dict):
        return STATUS_UNKNOWN_SCHEMA, json_safe(parsed)
    return STATUS_OK, json_safe(parsed)


def extract_reset_epoch(document: Any) -> str | None:
    if isinstance(document, dict):
        value = document.get("reset_epoch")
        if isinstance(value, str) and value:
            return value
    return None


def decode_message(topic: str, payload: bytes) -> Decoded:
    payload = bytes(payload or b"")
    kind = topic_kind(topic)
    status, document = _decode(topic, kind, payload)
    cap = int(settings.UNS_EXPLORER_MAX_PAYLOAD_BYTES)
    truncated = len(payload) > cap
    epoch = extract_reset_epoch(document)
    if truncated:
        document = raw_document(payload[:cap])
        document["truncated"] = True
    return Decoded(kind, status, document, len(payload), truncated, epoch)
