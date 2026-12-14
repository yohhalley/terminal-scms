"""POL-14 (e): pass/fail rules for the 10-box end-to-end run. Standard library only.

Every function takes the parsed probe output (minitos_probe.py), the POL-14 (b)
harness report and collect JSON where needed, and returns a list of Check rows.
No I/O here, so test_checks.py can feed synthetic data.
"""
from dataclasses import dataclass, asdict

try:  # run as a script from this folder, or imported as a module by the unit tests
    import expected as E
except ImportError:  # pragma: no cover
    from . import expected as E


@dataclass
class Check:
    phase: str
    id: str
    name: str
    ok: bool
    detail: str
    warn_only: bool = False

    def row(self):
        return asdict(self)


def slot_label(slot):
    return f"{slot['bay']}.{slot['row']}" if slot else None


def expand_slot_fill(metadata, limit):
    """The first ``limit`` slots named by a slot_fill_order (bay label, rows)."""
    out = []
    for entry in (metadata or {}).get("slot_fill_order") or []:
        for row in entry.get("rows") or []:
            out.append(f"{entry.get('bay_label')}.{row}")
    return out[:limit]


def _check(phase, cid, name, ok, detail, warn_only=False):
    return Check(phase, cid, name, bool(ok), detail, warn_only)


def is_warning(check):
    """A warn-only check that did not hold: reported, never failed."""
    return check.warn_only and not check.ok


def status(check):
    """Table result: PASS or FAIL for hard checks; OK (warn-only) or WARN for the warn-only check A2."""
    if check.ok:
        return "OK (warn-only)" if check.warn_only else "PASS"
    return "WARN" if check.warn_only else "FAIL"


def _probe_ok(phase, probe):
    if not probe or not probe.get("ok"):
        error = (probe or {}).get("error", "no probe output")
        return [_check(phase, f"{phase}0", "MiniTOS probe answered", False, str(error))]
    return []


# --- Phase S: the seeded state right after scenario-reset CONTAINERS=10 -------------
def seed_checks(probe):
    phase = "S"
    bad = _probe_ok(phase, probe)
    if bad:
        return bad
    out = []
    visit = probe["visit"]
    out.append(_check(phase, "S1", f"visit {E.VISIT} is {E.VISIT_ARRIVED}",
                      visit["status"] == E.VISIT_ARRIVED, f"status {visit['status']!r}"))
    cvs = probe["containers"]
    statuses = sorted({c["status"] for c in cvs})
    placed = [c["box"] for c in cvs if c["position"] or c["in_terminal"]]
    out.append(_check(
        phase, "S2", f"{E.CONTAINERS} pre-advised import boxes, none in the terminal",
        len(cvs) == E.CONTAINERS and statuses == [E.PREADVISED] and not placed
        and all(c["category"] == "I" for c in cvs),
        f"{len(cvs)} container visits, statuses {statuses}, placed/in terminal {placed}"))
    stows = [c["stow"] for c in cvs]
    out.append(_check(
        phase, "S3", f"vessel slots are the ten of the seed spec ({E.vessel_slots_text()})",
        sorted(stows) == sorted(E.M2_DISCHARGE_ORDER) and len(set(stows)) == len(stows),
        f"stows {sorted(s or '?' for s in stows)}"))
    out.append(_check(phase, "S4", "no discharge orders at reset (TCL-010b)",
                      len(probe["orders"]) == 0, f"{len(probe['orders'])} discharge orders"))
    block = probe.get("block") or {}
    out.append(_check(phase, "S5", f"{E.BLOCK} empty: no reserved or occupied slot",
                      block.get("reserved") == 0 and block.get("occupied") == 0,
                      f"reserved {block.get('reserved')}, occupied {block.get('occupied')}, "
                      f"positions {block.get('positions')}"))
    meta = block.get("metadata") or {}
    named = expand_slot_fill(meta, E.CONTAINERS)
    out.append(_check(
        phase, "S6", f"{E.BLOCK} slot fill is compact in the expected order",
        meta.get("slot_fill") == "compact" and tuple(named) == E.EXPECTED_YARD_SLOTS,
        f"slot_fill {meta.get('slot_fill')!r}, first {E.CONTAINERS} named slots {named}"))
    return out


# --- Phase P: the plan right after visit-in-operation ------------------------------
def plan_checks(probe):
    phase = "P"
    bad = _probe_ok(phase, probe)
    if bad:
        return bad
    out = []
    out.append(_check(phase, "P1", f"visit {E.VISIT} is {E.VISIT_IN_OPERATION}",
                      probe["visit"]["status"] == E.VISIT_IN_OPERATION,
                      f"status {probe['visit']['status']!r}"))
    orders = probe["orders"]
    statuses = sorted({o["status"] for o in orders})
    out.append(_check(phase, "P2", f"{E.CONTAINERS} planned discharge orders",
                      len(orders) == E.CONTAINERS and statuses == ["planned"],
                      f"{len(orders)} orders, statuses {statuses}"))
    priorities = [o["priority"] for o in orders]
    plan_stows = [o["from_stow"] for o in orders]
    out.append(_check(
        phase, "P3", "(a) planned discharge order (priority) = M2",
        tuple(plan_stows) == E.M2_DISCHARGE_ORDER and len(set(priorities)) == len(priorities),
        f"by priority {plan_stows}; priorities {priorities}"))
    slots = [slot_label(o["to"]) for o in orders]
    tiers = sorted({(o["to"] or {}).get("tier") for o in orders}, key=str)
    reserved = all((o["to"] or {}).get("reserved") for o in orders)
    grids = sorted({(o["to"] or {}).get("grid") for o in orders}, key=str)
    out.append(_check(
        phase, "P4", f"(b) planned yard slots in discharge order = {E.yard_slots_text()} (tier {E.EXPECTED_TIER}, reserved)",
        tuple(slots) == E.EXPECTED_YARD_SLOTS and tiers == [E.EXPECTED_TIER]
        and reserved and grids == [E.BLOCK],
        f"slots {slots}; tiers {tiers}; grids {grids}; all reserved {reserved}"))
    return out


# --- Phase L: the POL-14 (b) harness run itself ------------------------------------
def live_checks(harness_rc, report):
    verdict = (report or {}).get("verdict")
    failed = [c.get("name") for c in (report or {}).get("checks", [])
              if not c.get("ok") and not c.get("info_only")]
    return [_check("L", "L1", "POL-14 (b) harness run (make pol14-live) PASS",
                   harness_rc == 0 and verdict == "PASS",
                   f"exit {harness_rc}, verdict {verdict!r}, failed rows {failed}")]


def same_start_checks(plan_probe, post_probe):
    """D-016: the run's own reset gave the same seeded world and plan as phase S/P."""
    def key(probe):
        return [(o["from_stow"], o["box"], slot_label(o["to"])) for o in (probe or {}).get("orders", [])]
    a, b = key(plan_probe), key(post_probe)
    return [_check("L", "L2", "run started from the same seeded state and plan as phase S/P (D-016)",
                   bool(a) and a == b,
                   "same boxes, vessel slots and planned yard slots" if a == b and a
                   else f"phase P {a} vs run {b}")]


# --- Phase R: the result in the MiniTOS DB (and OES as a cross-check) --------------
def _completion_sequence(orders):
    done = [o for o in orders if o.get("completed_at")]
    return sorted(done, key=lambda o: (o["completed_at"], o["priority"], o["id"]))


A1_FAILURE_NOTE = (
    ". A1 is hard only because the 10-box seed makes the yard completion order deterministic "
    "(completed_at is the yard drop, not the crane lift); it should drop to warn-only if the "
    "seed or the dispatch timing changes. A3 (crane lift order) is the real ops invariant"
)


def _discharge_sequence(orders, cv_by_id):
    """Discharge orders sorted by their container visit's Discharged milestone
    (ContainerVisit.discharged_at: the quay crane -> truck landing, crane lift)."""
    def stamp(order):
        return (cv_by_id.get(order.get("container_visit_id")) or {}).get("discharged_at")
    done = [o for o in orders if stamp(o)]
    return sorted(done, key=lambda o: (stamp(o), o["priority"], o["id"]))


def result_checks(probe, collect=None):
    phase = "R"
    bad = _probe_ok(phase, probe)
    if bad:
        return bad
    out = []
    orders = probe["orders"]
    cv_by_id = {c["id"]: c for c in probe["containers"]}
    discharged = _discharge_sequence(orders, cv_by_id)
    lifted_stows = [o["from_stow"] for o in discharged]
    out.append(_check(
        phase, "A3", "(a) discharge order in the MiniTOS DB (boxes by ContainerVisit.discharged_at, crane lift) = M2",
        len(discharged) == E.CONTAINERS and tuple(lifted_stows) == E.M2_DISCHARGE_ORDER,
        f"{len(discharged)} discharged; by discharged_at {lifted_stows}"))
    # A1 stays a HARD check only because the 10-box seed (SEED=1, one quay crane, one
    # yard crane, two trucks) makes the yard completion order deterministic. completed_at
    # is the yard drop, not the crane lift, so with other trucks, bays or dispatch timing
    # a box can reach the yard before one lifted ahead of it without anything being wrong.
    # If the seed or the dispatch timing changes, drop A1 to warn_only=True, like A2.
    # A3 (above) is the real ops invariant.
    sequence = _completion_sequence(orders)
    done_stows = [o["from_stow"] for o in sequence]
    a1_ok = len(sequence) == E.CONTAINERS and tuple(done_stows) == E.M2_DISCHARGE_ORDER
    out.append(_check(
        phase, "A1", "(a) yard completion order in the MiniTOS DB (orders by completed_at, yard drop) = M2",
        a1_ok,
        f"{len(sequence)} completed; by completed_at {done_stows}"
        + ("" if a1_ok else A1_FAILURE_NOTE)))
    if collect is None:
        out.append(_check(
            phase, "A2", "(a) cross-check only, WARN if not met: OES dispatch order (started_at) = M2",
            False, "A2 not evaluated: no OES collect data (live/collect.json missing or unreadable)",
            warn_only=True))
    else:
        by_tos = {o["id"]: o for o in orders}
        oes = [o for o in collect.get("orders", []) if o.get("started_at")]
        oes.sort(key=lambda o: (o["started_at"], o.get("tos_order_id") or 0))
        oes_stows = [(by_tos.get(o.get("tos_order_id")) or {}).get("from_stow") for o in oes]
        out.append(_check(
            phase, "A2", "(a) cross-check only, WARN if not met: OES dispatch order (started_at) = M2",
            len(oes) == E.CONTAINERS and tuple(oes_stows) == E.M2_DISCHARGE_ORDER,
            f"{len(oes)} started in OES; by started_at {oes_stows}", warn_only=True))
    # B1 lists the yard slots in crane lift order (ContainerVisit.discharged_at, the same
    # order as A3), not in yard completion order (Order.completed_at, A1). completed_at is
    # the yard drop, so a box can reach the yard before one lifted ahead of it without
    # anything being wrong; that used to fail B1 (SME post-merge reviews of #142 #7 and of
    # #144 #9). Whether each box sits in its planned slot is B2's check.
    landed = [slot_label((cv_by_id.get(o["container_visit_id"]) or {}).get("position")) for o in discharged]
    tiers = sorted({((cv_by_id.get(o["container_visit_id"]) or {}).get("position") or {}).get("tier")
                    for o in discharged}, key=str)
    out.append(_check(
        phase, "B1", f"(b) yard slots filled in crane lift order (ContainerVisit.discharged_at) = {E.yard_slots_text()} (tier {E.EXPECTED_TIER}), from the DB",
        len(discharged) == E.CONTAINERS and tuple(landed) == E.EXPECTED_YARD_SLOTS and tiers == [E.EXPECTED_TIER],
        f"landed in crane lift order {landed}; tiers {tiers}"))
    mismatched = [o["box"] for o in orders
                  if slot_label((cv_by_id.get(o["container_visit_id"]) or {}).get("position")) != slot_label(o["to"])]
    out.append(_check(phase, "B2", "every box landed in its planned slot", not mismatched and len(orders) == E.CONTAINERS,
                      f"not in planned slot: {mismatched}"))
    cvs = probe["containers"]
    statuses = {c["box"]: c["status"] for c in cvs}
    not_yard = {b: s for b, s in statuses.items() if s != E.AT_YARD}
    out.append(_check(phase, "C1", f"(c) every box is At Yard (ContainerVisit.status = {E.AT_YARD})",
                      len(cvs) == E.CONTAINERS and not not_yard,
                      f"{len(cvs) - len(not_yard)}/{len(cvs)} AtYard; others {not_yard}"))
    odd = [c["box"] for c in cvs if c["current_che"] is not None or not c["in_terminal"]
           or not c["position"] or c["position"]["grid"] != E.BLOCK or not c["position"]["occupied"]]
    out.append(_check(phase, "C2", f"(c) every box sits in an occupied {E.BLOCK} slot, off the CHE, in the terminal",
                      not odd and len(cvs) == E.CONTAINERS, f"not settled: {odd}"))
    order_status = sorted({o["status"] for o in orders})
    out.append(_check(phase, "C3", "all ten MiniTOS discharge orders complete",
                      len(orders) == E.CONTAINERS and order_status == ["complete"],
                      f"{len(orders)} orders, statuses {order_status}"))
    return out


def verdict(checks):
    """PASS when every hard check holds. Warn-only checks (A2) never change it."""
    return "PASS" if checks and all(c.ok or c.warn_only for c in checks) else "FAIL"


def warnings(checks):
    return [c for c in checks if is_warning(c)]
