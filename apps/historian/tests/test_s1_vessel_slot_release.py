"""S1 consumer check: the Historian parses scms.order.released.v1 with vessel_slot."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
HISTORIAN_ROOT = REPO_ROOT / "apps" / "historian"
for _p in (str(REPO_ROOT), str(HISTORIAN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests.fixtures import make_order_released  # noqa: E402

VESSEL_SLOT = {"bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"}


class HistorianReleasedVesselSlotTests(unittest.TestCase):
    def test_released_event_with_vessel_slot_parses_and_keeps_the_slot(self):
        from historian.ingest import parse_message

        topic, raw = make_order_released()
        doc = json.loads(raw)
        doc["data"]["legs"][0]["vessel_slot"] = dict(VESSEL_SLOT)
        parsed = parse_message(topic, json.dumps(doc).encode("utf-8"), current_epoch="old-epoch")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.event_row["event_name"], "released")
        self.assertEqual(parsed.payload_json["data"]["legs"][0]["vessel_slot"], VESSEL_SLOT)
