"""OT-1 (b): the read-only "No result" operator hint on a dispatched leg.

A dispatched leg is *overdue* when its machine still has an active assignment
(the dispatch flags set in ``dispatch._mark_dispatched`` and cleared only by a
terminal ``completed`` / ``failed`` / ``cancelled`` result in
``dispatch.apply_command_event``) and the live command has had no accepted
result for ``STALLED_LEG_HINT_SECONDS`` of **simulator** time (``Sim/TimeMs``).

Everything here is derived at read time from rows that already exist. It
writes nothing, queues nothing, emits nothing and changes no state: no new
field, no migration, no contract change. It is deliberately separate from

* **Stale** (POL-3): no valid telemetry for ``EQUIPMENT_STALE_SECONDS`` of wall
  time (``last_seen_at``);
* the **no-show** (D-013 / D-059): a hand-off wait, 300 s of sim time, reported
  by the simulator (``handoff_timed_out``);
* the **stall skip** (D-060 / D-056): the simulator's own 600 s stuck-job
  backstop, which skips the step and shows the "Skipped by simulator" copy.

Product answers are one-line changes (design note
``Design/OT-1b stalled-leg operator hint.md`` §8):

* the value: ``STALLED_LEG_HINT_SECONDS`` (0 or less switches the hint off);
* one value per CHE kind: ``STALLED_LEG_HINT_SECONDS_BY_KIND`` ("QC=120,TT=240");
* a hint on Waiting lines too: ``STALLED_LEG_HINT_ON_WAITING``;
* the clock label zone: ``clock_label`` below.

Wording is Rabbid Racoon's proposal
(``reviews/SME-OT-1b-operator-hint-wording-2026-12-06.md``).
"""

from __future__ import annotations

from datetime import timezone as datetime_timezone

from django.conf import settings

DEFAULT_SECONDS = 180

BADGE = "No result"

# Receipt statuses that count as progress. A rejected receipt does not.
PROGRESS_RECEIPT_STATUSES = frozenset({"applied", "informational"})

NO_RESULT_OFF = {
    "no_result": False,
    "no_result_badge": None,
    "no_result_summary": None,
    "no_result_detail": None,
    "no_result_for_sim_s": None,
    "no_result_since_sim_ms": None,
    "no_result_since": None,
}


def threshold_seconds(kind=None):
    """N for a CHE ``kind`` ("QC", "TT", "RTG"), or ``None`` when the hint is off.

    ``STALLED_LEG_HINT_SECONDS_BY_KIND`` wins over ``STALLED_LEG_HINT_SECONDS``
    for a kind it names. A value of 0 or less (either setting) switches that
    kind, or every kind, off.
    """
    by_kind = getattr(settings, "STALLED_LEG_HINT_SECONDS_BY_KIND", None) or {}
    value = by_kind.get(str(kind or "").upper())
    if value is None:
        value = getattr(settings, "STALLED_LEG_HINT_SECONDS", DEFAULT_SECONDS)
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def hint_on_waiting():
    return bool(getattr(settings, "STALLED_LEG_HINT_ON_WAITING", False))


def progress_receipts(command):
    """The accepted receipts of ``command`` (prefetched, never queried here)."""
    return [
        receipt for receipt in command.result_receipts.all()
        if receipt.status in PROGRESS_RECEIPT_STATUSES
    ]


def last_progress(command, session, receipts=None):
    """``(since_sim_ms, since_wall)`` for the live ``command``, or ``(None, None)``.

    ``since_sim_ms``, on the ``Sim/TimeMs`` clock: the greatest ``sim_time_ms``
    of an accepted receipt, else the issue time rebuilt from the command's
    sim-time expiry (``expires_at_sim_ms`` minus the TTL OES used), else
    ``None`` (no hint: the leg cannot be placed on the sim clock). ``session`` is
    the CHE's simulation session (already loaded; nothing is queried here).

    ``since_wall`` is only for the printed "Last progress" clock: the wall time
    that receipt arrived, else the command was created. It never feeds the
    elapsed time.
    """
    from execution.services.dispatch import command_ttl_seconds

    receipts = progress_receipts(command) if receipts is None else receipts
    timed = [r for r in receipts if r.sim_time_ms is not None]
    if timed:
        latest = max(timed, key=lambda r: (r.sim_time_ms, r.received_at))
        return int(latest.sim_time_ms), latest.received_at
    if command.expires_at_sim_ms is None:
        return None, None
    since = int(command.expires_at_sim_ms) - command_ttl_seconds(session) * 1000
    wall = max((r.received_at for r in receipts), default=None) or command.created_at
    return since, wall


def resolve_current_sim_ms(last_sim_time_ms, receipts_max):
    """The current sim clock: the session clock, or the latest receipt if it is ahead.

    Production raises ``SimulationSession.last_sim_time_ms`` in the MQTT wrapper
    (``_advance_sim_clock``). Direct applies (the test ``result()`` helper) store
    ``Sim/TimeMs`` on the receipt and leave the session clock behind. The hint
    must still see the gap, so "now" is the greater of the two. A paused sim
    freezes both, so it does not trip later by wall time.
    """
    clock = 0 if last_sim_time_ms is None else int(last_sim_time_ms)
    if receipts_max is None:
        return clock
    return max(clock, int(receipts_max))


def current_sim_ms(session):
    """Current ``Sim/TimeMs`` for ``session``, cached on the instance for this read."""
    cached = getattr(session, "_stalled_leg_now_ms", None)
    if cached is not None:
        return cached
    from django.db.models import Max
    from execution.models import CommandResultReceipt

    latest = CommandResultReceipt.objects.filter(
        simulation_session_id=session.pk,
        sim_time_ms__isnull=False,
    ).aggregate(v=Max("sim_time_ms"))["v"]
    now = resolve_current_sim_ms(session.last_sim_time_ms, latest)
    session._stalled_leg_now_ms = now
    return now


def stamp_current_sim_ms(items):
    """Cache ``current_sim_ms`` on every session represented in ``items``.

    Walks already-prefetched receipts so the live snapshot and the console
    do not each issue a query per CHE. Different ``select_related`` session
    instances of the same row all get the same value.
    """
    latest = {}
    sessions = []
    for item in items:
        session = item.simulation_session
        if session is None:
            continue
        sessions.append(session)
        latest[session.pk] = resolve_current_sim_ms(
            session.last_sim_time_ms, latest.get(session.pk),
        )
        for assignment in item.assignments.all():
            for command in assignment.commands.all():
                for receipt in command.result_receipts.all():
                    if receipt.sim_time_ms is not None:
                        latest[session.pk] = resolve_current_sim_ms(
                            latest[session.pk], receipt.sim_time_ms,
                        )
    for session in sessions:
        session._stalled_leg_now_ms = latest[session.pk]


def elapsed_ms(now_sim_ms, since_sim_ms):
    """Sim milliseconds since last progress; never negative; ``None`` if unknown."""
    if now_sim_ms is None or since_sim_ms is None:
        return None
    return max(0, int(now_sim_ms) - int(since_sim_ms))


def is_overdue(kind, elapsed, *, waiting):
    """True when ``elapsed`` sim ms reaches N (the boundary counts) for ``kind``."""
    if elapsed is None:
        return False
    seconds = threshold_seconds(kind)
    if seconds is None:
        return False
    if waiting and not hint_on_waiting():
        return False
    return elapsed >= seconds * 1000


def clock_label(value):
    """``HH:MM UTC``, the zone of "Idle since HH:MM UTC" (F1 is not confirmed).

    One place to change when Yael confirms the display zone.
    """
    if value is None:
        return None
    return f"{value.astimezone(datetime_timezone.utc).strftime('%H:%M')} UTC"


def elapsed_text(seconds):
    """``3 min 20 s``, ``3 min``, ``45 s``."""
    minutes, rest = divmod(int(seconds), 60)
    if minutes and rest:
        return f"{minutes} min {rest} s"
    if minutes:
        return f"{minutes} min"
    return f"{rest} s"


def action_verb(tag, role):
    """The POL-2 verb in lower case ("discharging", "receiving", ...)."""
    if tag == "Hand-off":
        if role == "giver":
            return "handing over"
        if role == "receiver":
            return "receiving"
        return "in a hand-off"
    return (tag or "working").lower()


def no_result_fields(
    *, machine, tag, role, order_id, container, elapsed, since_sim_ms, since_wall,
):
    """The additive ``current_action`` fields for an overdue leg (Rabbid's wording)."""
    seconds = int(elapsed // 1000)
    clock = clock_label(since_wall)
    on_box = f" on {container}" if container else ""
    where = f" Last progress {clock}." if clock else ""
    detail = (
        f"{machine}: no result for {elapsed_text(seconds)}{on_box} "
        f"(order #{order_id}), {action_verb(tag, role)}.{where}"
    )
    return {
        "no_result": True,
        "no_result_badge": BADGE,
        "no_result_summary": f"No result since {clock}" if clock else BADGE,
        "no_result_detail": detail,
        "no_result_for_sim_s": seconds,
        "no_result_since_sim_ms": int(since_sim_ms),
        "no_result_since": since_wall.astimezone(datetime_timezone.utc)
        .isoformat(timespec="microseconds").replace("+00:00", "Z") if since_wall else None,
    }
