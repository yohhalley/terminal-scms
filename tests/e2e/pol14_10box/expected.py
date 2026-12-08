"""POL-14 (e): what the 10-box end-to-end run must show, and where each value is written down.

Nothing here is invented by the test. Each constant names its source; if a source
changes, change the constant in the same PR and say so.
"""

CONTAINERS = 10
VISIT = "V001"
BLOCK = "BLOCK01"

# (a) M2 discharge order, as vessel slots (ISO 9711 BBBRRTT, bay 033, rows 06 and 04,
# deck tiers 82-90). Source: vault "Design/POL-14 10-box seed.md" section 3 and the M2
# test in section 5a (Rabbid's review M2, SME-POL-14d-seed-stowage-yard-2026-12-07);
# it is what discharge_planning.vessel_slot_discharge_key gives for the seeded stowage
# (deck before hold, top tier first, then the row nearest the quay, bay as tie-break).
M2_DISCHARGE_ORDER = (
    "0330690", "0330490", "0330688", "0330488", "0330686",
    "0330486", "0330684", "0330484", "0330682", "0330482",
)

# (b) Yard slots in fill order, "<bay label>.<row>", all tier 1. Source: the seeded
# BLOCK01 LayoutAsset.metadata (import_v1.SLOT_FILL_METADATA, D-115 PR2, #139):
# bay 7 rows 1-4, then bay 5 rows 1-4, then bay 9 rows 1-2. The seed marks that order
# PROVISIONAL (pending the yard world-model document).
EXPECTED_YARD_SLOTS = (
    "7.1", "7.2", "7.3", "7.4",
    "5.1", "5.2", "5.3", "5.4",
    "9.1", "9.2",
)
EXPECTED_TIER = 1

# (c) Every box ends At Yard (ContainerVisit.AT_YARD).
AT_YARD = "AtYard"
PREADVISED = "Preadvised"
VISIT_ARRIVED = "Arrived"
VISIT_IN_OPERATION = "InOperation"
