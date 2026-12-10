"""POL-14 (e): what the 10-box end-to-end run must show, and where each value is written down.

Nothing here is invented by the test. Each constant names its source; if a source
changes, change the constant in the same PR and say so.
"""

CONTAINERS = 10
VISIT = "V001"
BLOCK = "BLOCK01"

# (a) M2 discharge order, as vessel slots (ISO 9711 BBBRRTT, bay 033, rows 06 and 04,
# deck tiers 82-90). Source: vault "Design/POL-14 10-box seed.md" section 3 and the M2
# test in section 5a (the ops SME review M2, SME-POL-14d-seed-stowage-yard-2026-12-07);
# it is what discharge_planning.vessel_slot_discharge_key gives for the seeded stowage
# (deck before hold, top tier first, then the row nearest the quay, bay as tie-break).
M2_DISCHARGE_ORDER = (
    "0330690", "0330490", "0330688", "0330488", "0330686",
    "0330486", "0330684", "0330484", "0330682", "0330482",
)

# (b) Yard slots in fill order, "<bay label>.<row>", all tier 1. Source: the seeded
# BLOCK01 LayoutAsset.metadata (import_v1.SLOT_FILL_METADATA, D-115 PR2, #139), with
# the order set by D-121 (Yael, 10 Dec): bay 5 rows 1-4, then bay 7 rows 1-4, then
# bay 9. The seed lists all four rows of bay 9; the ten boxes use rows 1-2 of it.
EXPECTED_YARD_SLOTS = (
    "5.1", "5.2", "5.3", "5.4",
    "7.1", "7.2", "7.3", "7.4",
    "9.1", "9.2",
)
EXPECTED_TIER = 1

# (c) Every box ends At Yard (ContainerVisit.AT_YARD).
AT_YARD = "AtYard"
PREADVISED = "Preadvised"
VISIT_ARRIVED = "Arrived"
VISIT_IN_OPERATION = "InOperation"


def yard_slots_text(slots=None):
    """The expected yard slots as one comma-separated list, e.g. '5.1, 5.2, ..., 9.2'."""
    return ", ".join(EXPECTED_YARD_SLOTS if slots is None else slots)


VESSEL_SLOT_BAY_WIDTH = 3  # the project's vessel-slot layout, BBBRRTT (7 digits)


def split_vessel_slot(slot):
    """(bay, row, tier) of a numeric vessel slot, read from the right: the last two
    digits are the tier, the two before them the row, and what is left is the bay.
    So BBBRRTT (7 digits) and BBRRTT (6 digits, both accepted by
    discharge_planning._slot_bay_row_tier) work. None for anything else (empty,
    placeholder codes, other lengths)."""
    text = "" if slot is None else str(slot).strip()
    if not text.isdigit() or len(text) not in (VESSEL_SLOT_BAY_WIDTH + 3, VESSEL_SLOT_BAY_WIDTH + 4):
        return None
    return text[:-4], text[-4:-2], text[-2:]


def vessel_slots_text(slots=None):
    """The M2 vessel slots as 'bay 033, rows 06/04, tiers 82-90'.

    Slots are read from the right (tier and row are the last four digits), so a
    6-digit BBRRTT slot is labelled correctly too. Slots that are not a numeric
    vessel slot are listed as they are ('other: ...'), and an empty order gives
    'no vessel slots' instead of raising."""
    slots = M2_DISCHARGE_ORDER if slots is None else tuple(slots)
    if not slots:
        return "no vessel slots"
    bays, rows, tiers, others = [], [], [], []
    for slot in slots:
        parts = split_vessel_slot(slot)
        if parts is None:
            text = "?" if slot is None or str(slot).strip() == "" else str(slot).strip()
            if text not in others:
                others.append(text)
            continue
        for value, bucket in zip(parts, (bays, rows, tiers)):
            if value not in bucket:
                bucket.append(value)
    bits = []
    if tiers:
        bits += [f"bay {'/'.join(bays)}", f"rows {'/'.join(rows)}", f"tiers {min(tiers)}-{max(tiers)}"]
    if others:
        bits.append(f"other: {'/'.join(others)}")
    return ", ".join(bits)
