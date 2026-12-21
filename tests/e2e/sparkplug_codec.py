"""Thin re-export of the shared Sparkplug B codec in contracts/sparkplug/codec.py.

Kept here so tests/e2e/s1_slice.py and tests/e2e/test_s1_slice.py imports
continue working unchanged.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from contracts.sparkplug.codec import (  # noqa: E402, F401
    DATA_TYPE_NAMES,
    DATA_TYPES,
    decode_metric,
    decode_payload,
    encode_metric,
    encode_payload,
    encode_rebirth_ncmd,
    metrics_by_name,
    parse_sparkplug_topic,
)

__all__ = [
    "DATA_TYPES",
    "DATA_TYPE_NAMES",
    "encode_metric",
    "encode_payload",
    "encode_rebirth_ncmd",
    "decode_metric",
    "decode_payload",
    "metrics_by_name",
    "parse_sparkplug_topic",
]
