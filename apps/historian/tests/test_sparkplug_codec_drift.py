"""Verify Sparkplug codec move, e2e re-export, and zero drift vs OES sparkplug.py."""
from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_oes_sparkplug():
    """Load apps/terminal-oes/execution/sparkplug.py even when Django is absent."""
    try:
        from django.core.exceptions import ValidationError  # type: ignore
    except ImportError:
        class ValidationError(ValueError):
            pass

        django_mod = types.ModuleType("django")
        core_mod = types.ModuleType("django.core")
        exc_mod = types.ModuleType("django.core.exceptions")
        exc_mod.ValidationError = ValidationError  # type: ignore[attr-defined]
        sys.modules.setdefault("django", django_mod)
        sys.modules.setdefault("django.core", core_mod)
        sys.modules.setdefault("django.core.exceptions", exc_mod)
    oes_path = REPO_ROOT / "apps" / "terminal-oes" / "execution" / "sparkplug.py"
    return _load_module("_oes_sparkplug_drift_check", oes_path), ValidationError


class SparkplugCodecDriftTests(unittest.TestCase):
    def test_canonical_codec_exists_and_e2e_reexports_it(self):
        canonical_path = REPO_ROOT / "contracts" / "sparkplug" / "codec.py"
        self.assertTrue(canonical_path.is_file(), f"Missing {canonical_path}")

        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from contracts.sparkplug import codec as canonical

        e2e_dir = str(REPO_ROOT / "tests" / "e2e")
        if e2e_dir not in sys.path:
            sys.path.insert(0, e2e_dir)
        import sparkplug_codec as e2e_reexport

        for name in (
            "DATA_TYPES",
            "DATA_TYPE_NAMES",
            "encode_metric",
            "encode_payload",
            "encode_rebirth_ncmd",
            "decode_metric",
            "decode_payload",
            "metrics_by_name",
            "parse_sparkplug_topic",
        ):
            self.assertIs(
                getattr(e2e_reexport, name),
                getattr(canonical, name),
                f"tests/e2e/sparkplug_codec.{name} must re-export contracts.sparkplug.codec.{name}",
            )

    def test_shared_codec_matches_oes_sparkplug_encode_and_decode(self):
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from contracts.sparkplug import codec as shared

        oes, validation_error = _load_oes_sparkplug()

        self.assertEqual(shared.DATA_TYPES, oes.DATA_TYPES)
        self.assertEqual(shared.DATA_TYPE_NAMES, oes.DATA_TYPE_NAMES)

        metrics = [
            {"name": "Command/Result/Id", "type": "String", "value": "22222222-2222-4222-8222-222222222201"},
            {"name": "Session/Id", "type": "String", "value": "44444444-4444-4444-8444-444444444401"},
            {"name": "Sim/TimeMs", "type": "Int64", "value": 105000, "alias": 7},
            {"name": "Sim/EventSeq", "type": "Int32", "value": 42},
            {"name": "Position/HoistHeightM", "type": "Float", "value": 12.5},
            {"name": "Position/Longitude", "type": "Double", "value": -3.70379},
            {"name": "State/TwistlockClosed", "type": "Boolean", "value": True},
            {"name": "Event/TimeMs", "type": "DateTime", "value": 1792886400000},
            {"name": "Work/State", "type": "String", "value": "waiting_for_tt"},
        ]
        ts = 1792886400123

        shared_bytes = shared.encode_payload(metrics, sequence=9, timestamp_ms=ts)
        oes_bytes = oes.encode_payload(metrics, sequence=9, timestamp_ms=ts)
        self.assertEqual(shared_bytes, oes_bytes)

        shared_decoded = shared.decode_payload(oes_bytes)
        oes_decoded = oes.decode_payload(shared_bytes)
        self.assertEqual(shared_decoded, oes_decoded)
        self.assertEqual(shared.metrics_by_name(shared_decoded), oes.metrics_by_name(oes_decoded))
        self.assertEqual(shared_decoded["timestamp"], ts)
        self.assertEqual(shared_decoded["seq"], 9)

        # Malformed payloads raise ValueError in shared codec and ValidationError in OES.
        with self.assertRaises(ValueError):
            shared.decode_payload(b"\x80\x80\x80")
        with self.assertRaises(validation_error):
            oes.decode_payload(b"\x80\x80\x80")
