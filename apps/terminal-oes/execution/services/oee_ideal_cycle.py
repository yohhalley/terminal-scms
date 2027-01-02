"""D-139 / D-140 factor-based OEE ideal-cycle formula (v0.2 locked constants).

Pure, deterministic calculation with no database or network dependencies.
All v1 constants live in OEE_IDEAL_CYCLE_CONFIG so KPI standards stay
decoupled from simulation pacing settings.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

FORMULA_VERSION = "d139-v0.4-d152-tqc"
SPEED_BASIS = "telemetry_reference"
ACTUAL_BASIS = "includes_truck_waits"
FALLBACK_IDEAL_S = 60.0
FALLBACK_POLICY = "flat_60s_with_warning"
ABOVE_STANDARD_THRESHOLD = 1.10
ABOVE_STANDARD_WARNING = "faster than standard — check geometry/inputs"
IDEAL_SHORT_LABEL = "Ideal (per move)"

K8_DEFINITION_TEXT = (
    "Performance = ideal cycle time for each move (by height, obstacles, deck/hold, "
    "distance; telemetry reference speeds) ÷ actual cycle time, including waits for "
    "trucks. Wait time and the machine causing it are shown beside it. Moves without "
    "geometry use a 60 s fallback, marked with a warning."
)

WAIT_CAUSE_KINDS: tuple[str, ...] = (
    "tt_not_arrived",
    "tt_not_ready",
    "landing_blocked",
    "unknown",
)
WAIT_PHASES: tuple[str, ...] = (
    "before_pick",
    "mid_carry",
    "before_set_down",
)

# Locked D-140 (4A) TT fuel consumption rates for the realistic timing profile.
TT_FUEL_RATES_REALISTIC: dict[str, Any] = {
    "driving_lph": 3.5,
    "stationary_lph": 1.8,
    "speed_basis": SPEED_BASIS,
    "fast_profile_label": "fast profile, not representative",
}


@dataclass(frozen=True)
class OeeIdealCycleConfig:
    """Single configuration table for D-139 / D-140 v1 ideal-cycle constants."""

    # Locked telemetry cruise speeds (D-140, 2A) in m/s.
    qc_hoist_empty_up_mps: float = 2.27
    qc_hoist_empty_down_mps: float = 1.44
    qc_hoist_laden_up_mps: float = 2.06
    qc_hoist_laden_down_mps: float = 1.63
    qc_trolley_mps: float = 123.0 / 60.0
    # RTG hoist is ~1.1 m/s empty and laden (replaces 0.43 m/s laden default).
    rtg_hoist_mps: float = 1.1
    rtg_trolley_mps: float = 76.0 / 60.0
    # SME placeholder (no telemetry takeaway; v1 default).
    rtg_gantry_mps: float = 130.0 / 60.0

    # Fixed dwells and allowances (s).
    lock_dwell_s: float = 3.0
    unlock_dwell_s: float = 2.0
    landing_s: float = 2.0
    qc_cell_guide_s: float = 10.0
    rtg_gantry_start_stop_s: float = 5.0

    # Geometry placeholders (m, SME-D-139 v0.2 section 4.3b).
    container_height_m: float = 2.59
    qc_clearance_m: float = 1.5
    qc_arc_rise_m: float = 2.0
    rtg_clearance_m: float = 1.0
    rtg_arc_rise_m: float = 1.5
    tt_set_down_height_m: float = 4.1
    qc_default_trolley_m: float = 45.0
    rtg_row_pitch_m: float = 2.8
    rtg_lane_to_row1_m: float = 4.0
    rtg_bay_pitch_m: float = 6.4
    qc_deck_tier1_top_m: float = 18.1
    qc_hatch_coaming_top_m: float = 16.0

    # Step rounding matching Godot simulation ticks (100 ms).
    sim_step_s: float = 0.1


OEE_IDEAL_CYCLE_CONFIG = OeeIdealCycleConfig()


@dataclass(frozen=True)
class MoveGeometryContext:
    """Geometry inputs for one crane move (SME-D-139 section 8.1)."""

    crane_type: str  # "QC" | "STS" | "RTG"
    move_type: str = "unknown"  # "discharge" | "load" | "reshuffle" | "unknown"
    pick_height_m: float | None = None
    set_down_height_m: float | None = None
    trolley_distance_m: float | None = None
    obstacle_height_m: float | None = None
    approach_distance_m: float | None = None
    below_deck: bool | None = None
    bay_change_count: float = 0.0
    pick_tier: int | None = None
    set_down_tier: int | None = None
    pick_row: int | None = None
    set_down_row: int | None = None
    max_block_tier: int | None = None
    spreader_start_known: bool | None = None
    lift_empty_m_per_min: float | None = None
    lift_laden_m_per_min: float | None = None
    obstacle_from_profile: bool = False

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None, *, default_crane_type: str = "QC") -> "MoveGeometryContext | None":
        """Build a context from an event/order JSON mapping, or None if absent."""
        if not isinstance(raw, Mapping):
            return None

        def _opt_float(key: str) -> float | None:
            val = raw.get(key)
            if isinstance(val, bool) or val is None:
                return None
            try:
                f = float(val)
            except (TypeError, ValueError):
                return None
            return f if math.isfinite(f) else None

        def _opt_int(key: str) -> int | None:
            val = raw.get(key)
            if isinstance(val, bool) or val is None:
                return None
            try:
                return int(val)
            except (TypeError, ValueError):
                return None

        below_deck_val = raw.get("below_deck")
        below_deck = bool(below_deck_val) if isinstance(below_deck_val, bool) else None
        spreader_start_val = raw.get("spreader_start_known")
        spreader_start_known = bool(spreader_start_val) if isinstance(spreader_start_val, bool) else None

        crane_type = str(raw.get("crane_type") or default_crane_type).strip().upper() or default_crane_type
        move_type = str(raw.get("move_type") or "unknown").strip().lower() or "unknown"
        bay_changes = _opt_float("bay_change_count")
        return cls(
            crane_type=crane_type,
            move_type=move_type,
            pick_height_m=_opt_float("pick_height_m"),
            set_down_height_m=_opt_float("set_down_height_m"),
            trolley_distance_m=_opt_float("trolley_distance_m"),
            obstacle_height_m=_opt_float("obstacle_height_m"),
            approach_distance_m=_opt_float("approach_distance_m"),
            below_deck=below_deck,
            bay_change_count=max(0.0, float(bay_changes or 0.0)),
            pick_tier=_opt_int("pick_tier"),
            set_down_tier=_opt_int("set_down_tier"),
            pick_row=_opt_int("pick_row"),
            set_down_row=_opt_int("set_down_row"),
            max_block_tier=_opt_int("max_block_tier"),
            spreader_start_known=spreader_start_known,
        )


@dataclass(frozen=True)
class IdealCycleResult:
    """Result of computing T_ideal for one crane move."""

    t_ideal_s: float
    ideal_source: str  # "computed" | "fallback"
    fallback_warning: bool
    fallback_warning_text: str | None
    assumption_flags: tuple[str, ...]
    segments: tuple[dict[str, Any], ...]
    deltas: dict[str, Any] | None
    h_clear_m: float | None
    h_top_m: float | None


def format_fallback_warning_text(fallback_count: int) -> str | None:
    """Return the locked D-140 3A warning wording for fallback_count moves."""
    if fallback_count <= 0:
        return None
    return (
        f"Computed ideal not available for {fallback_count} move(s): "
        "move geometry is missing, so a 60 s fallback ideal is used."
    )


QC_PICK_HEIGHT_MIN_M = -50.0
QC_PICK_HEIGHT_MAX_M = 100.0
QC_TROLLEY_OFFSET_MIN_M = 0.0
QC_TROLLEY_OFFSET_MAX_M = 150.0
QC_OBSTACLE_HEIGHT_MIN_M = 0.0
QC_OBSTACLE_HEIGHT_MAX_M = 100.0
QC_MIN_SPEED_MPS = 0.01
QC_LIFT_SPEED_PLAUSIBLE_MIN_M_PER_MIN = 10.0
QC_LIFT_SPEED_PLAUSIBLE_MAX_M_PER_MIN = 300.0


def _ceil_step(seconds: float, step: float) -> float:
    """Round a non-negative duration up to the nearest step (100 ms)."""
    if seconds <= 0.0:
        return 0.0
    steps = math.ceil((seconds / step) - 1e-9)
    return round(steps * step, 1)


def _qc_ceil_step(seconds: float, step: float) -> float:
    """Round a QC phase duration up to the nearest step, floored at one step (matches Godot)."""
    steps = math.ceil((max(seconds, 0.0) / step) - 1e-9)
    return round(max(steps * step, step), 1)


def _fallback_result(assumption_flags: Sequence[str] = ()) -> IdealCycleResult:
    return IdealCycleResult(
        t_ideal_s=FALLBACK_IDEAL_S,
        ideal_source="fallback",
        fallback_warning=True,
        fallback_warning_text=format_fallback_warning_text(1),
        assumption_flags=tuple(assumption_flags),
        segments=(),
        deltas=None,
        h_clear_m=None,
        h_top_m=None,
    )


def _finite_number(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        f = float(val)
    except (OverflowError, ValueError, TypeError):
        return None
    return f if math.isfinite(f) else None


def _positive_lift_mps(val: Any) -> float | None:
    f = _finite_number(val)
    if f is None or f <= 0.0:
        return None
    return f / 60.0


def _clean_flags(raw_flags: Any) -> tuple[str, ...]:
    if not isinstance(raw_flags, Sequence) or isinstance(raw_flags, (str, bytes)):
        return ()
    seen: list[str] = []
    for item in raw_flags:
        if isinstance(item, str) and item and item not in seen:
            seen.append(item)
    return tuple(seen)


def _effective_qc_speeds(ctx: MoveGeometryContext, cfg: OeeIdealCycleConfig) -> tuple[float, float, float, float]:
    """Return (empty_up, empty_down, laden_up, laden_down) in m/s, floored at 0.01 m/s like Godot."""
    empty_override = _positive_lift_mps(ctx.lift_empty_m_per_min)
    laden_override = _positive_lift_mps(ctx.lift_laden_m_per_min)
    v_empty_up = max(empty_override if empty_override is not None else cfg.qc_hoist_empty_up_mps, QC_MIN_SPEED_MPS)
    v_empty_down = max(empty_override if empty_override is not None else cfg.qc_hoist_empty_down_mps, QC_MIN_SPEED_MPS)
    v_laden_up = max(laden_override if laden_override is not None else cfg.qc_hoist_laden_up_mps, QC_MIN_SPEED_MPS)
    v_laden_down = max(laden_override if laden_override is not None else cfg.qc_hoist_laden_down_mps, QC_MIN_SPEED_MPS)
    return v_empty_up, v_empty_down, v_laden_up, v_laden_down


def _compute_qc_reference_q1(cfg: OeeIdealCycleConfig) -> float:
    """Reference QC move Q1 (above deck tier 1, 45 m, no taller obstacle; S7 aligned)."""
    h_pick = cfg.qc_deck_tier1_top_m
    h_set = cfg.tt_set_down_height_m
    h_clear = h_pick + cfg.qc_clearance_m
    h_top = h_clear + cfg.qc_arc_rise_m
    approach_p1 = _ceil_step(
        max(
            cfg.qc_default_trolley_m / cfg.qc_trolley_mps,
            max(0.0, h_top - h_clear) / cfg.qc_hoist_empty_down_mps,
        ),
        cfg.sim_step_s,
    )
    approach_p2 = _ceil_step(max(0.0, h_clear - h_pick) / cfg.qc_hoist_empty_down_mps, cfg.sim_step_s)
    arc_hoist_s = (
        max(0.0, h_top - h_clear) / cfg.qc_hoist_laden_up_mps
        + max(0.0, h_top - h_clear) / cfg.qc_hoist_laden_down_mps
    )
    segs = (
        round(approach_p1 + approach_p2, 1),
        _ceil_step(cfg.landing_s, cfg.sim_step_s),
        _ceil_step(cfg.lock_dwell_s, cfg.sim_step_s),
        _ceil_step(max(0.0, h_clear - h_pick) / cfg.qc_hoist_laden_up_mps, cfg.sim_step_s),
        _ceil_step(max(cfg.qc_default_trolley_m / cfg.qc_trolley_mps, arc_hoist_s), cfg.sim_step_s),
        _ceil_step(max(0.0, h_clear - h_set) / cfg.qc_hoist_laden_down_mps, cfg.sim_step_s),
        _ceil_step(cfg.unlock_dwell_s, cfg.sim_step_s),
        _ceil_step(max(0.0, h_top - h_set) / cfg.qc_hoist_empty_up_mps, cfg.sim_step_s),
    )
    return round(sum(segs), 1)


def _compute_qc_ideal(ctx: MoveGeometryContext, cfg: OeeIdealCycleConfig) -> IdealCycleResult:
    assumptions: list[str] = []

    pick_height = ctx.pick_height_m
    below_deck = ctx.below_deck
    if pick_height is None:
        if ctx.pick_tier is not None and below_deck is False:
            pick_height = cfg.qc_deck_tier1_top_m + (max(1, ctx.pick_tier) - 1) * cfg.container_height_m
        elif ctx.pick_tier is not None and below_deck is True:
            return _fallback_result()
        else:
            return _fallback_result()
    if below_deck is None:
        below_deck = pick_height < cfg.qc_hatch_coaming_top_m
        assumptions.append("deck_inferred_from_height")

    set_down_height = ctx.set_down_height_m
    if set_down_height is None:
        set_down_height = cfg.tt_set_down_height_m

    trolley_distance = ctx.trolley_distance_m
    if trolley_distance is None:
        trolley_distance = cfg.qc_default_trolley_m
        assumptions.append("trolley_distance_assumed")

    obstacle_height = ctx.obstacle_height_m
    if ctx.obstacle_from_profile and obstacle_height is not None:
        # S7 (GD design note §6.5 step 5): profile-resolved geometry uses the
        # vessel profile coaming and does not impose the 16.0 m placeholder.
        obstacle_height = max(obstacle_height, pick_height, set_down_height)
    else:
        min_obstacle_height = (
            max(cfg.qc_hatch_coaming_top_m, pick_height, set_down_height)
            if below_deck
            else max(pick_height, set_down_height)
        )
        if obstacle_height is None:
            obstacle_height = min_obstacle_height
            assumptions.append("obstacle_estimated")
        else:
            obstacle_height = max(obstacle_height, min_obstacle_height)

    approach_distance = ctx.approach_distance_m
    if approach_distance is None:
        approach_distance = trolley_distance
        assumptions.append("spreader_start_assumed")
    elif ctx.spreader_start_known is False:
        assumptions.append("spreader_start_assumed")

    h_clear = obstacle_height + cfg.qc_clearance_m
    h_top = h_clear + cfg.qc_arc_rise_m

    v_empty_up, v_empty_down, v_laden_up, v_laden_down = _effective_qc_speeds(ctx, cfg)

    # S7 (GD design note §5.2): two-phase approach, clear_up/lower to/from
    # h_clear, and traverse = max(trolley, arc rise + arc descent).
    v_trolley = max(cfg.qc_trolley_mps, QC_MIN_SPEED_MPS)
    approach_p1 = _qc_ceil_step(
        max(
            max(0.0, approach_distance) / v_trolley,
            max(0.0, h_top - h_clear) / v_empty_down,
        ),
        cfg.sim_step_s,
    )
    approach_p2 = _qc_ceil_step(max(0.0, h_clear - pick_height) / v_empty_down, cfg.sim_step_s)
    t_approach = round(approach_p1 + approach_p2, 1)
    t_land = _qc_ceil_step(cfg.landing_s, cfg.sim_step_s)
    t_lock = _qc_ceil_step(cfg.lock_dwell_s, cfg.sim_step_s)
    t_clear_up = _qc_ceil_step(max(0.0, h_clear - pick_height) / v_laden_up, cfg.sim_step_s)
    arc_hoist_s = (
        max(0.0, h_top - h_clear) / v_laden_up
        + max(0.0, h_top - h_clear) / v_laden_down
    )
    t_traverse = _qc_ceil_step(
        max(max(0.0, trolley_distance) / v_trolley, arc_hoist_s),
        cfg.sim_step_s,
    )
    t_lower = _qc_ceil_step(max(0.0, h_clear - set_down_height) / v_laden_down, cfg.sim_step_s)
    t_unlock = _qc_ceil_step(cfg.unlock_dwell_s, cfg.sim_step_s)
    t_hoist_clear = _qc_ceil_step(max(0.0, h_top - set_down_height) / v_empty_up, cfg.sim_step_s)
    t_cell_guide = _qc_ceil_step(cfg.qc_cell_guide_s, cfg.sim_step_s) if below_deck else 0.0

    segments = (
        {"name": "approach", "seconds": t_approach},
        {"name": "land", "seconds": t_land},
        {"name": "lock", "seconds": t_lock},
        {"name": "clear_up", "seconds": t_clear_up},
        {"name": "traverse", "seconds": t_traverse},
        {"name": "lower", "seconds": t_lower},
        {"name": "unlock", "seconds": t_unlock},
        {"name": "hoist_clear", "seconds": t_hoist_clear},
        {"name": "cell_guide", "seconds": t_cell_guide},
    )
    total = round(sum(seg["seconds"] for seg in segments), 1)

    ref_q1 = _compute_qc_reference_q1(cfg)
    delta_items: list[dict[str, Any]] = []
    if below_deck:
        delta_items.append({"label": "below_deck", "seconds": round(t_cell_guide, 1)})
    obs_delta_m = obstacle_height - cfg.qc_deck_tier1_top_m
    if obs_delta_m > 0.05:
        extra_hoist = obs_delta_m * (
            1.0 / v_empty_down
            + 1.0 / v_laden_up
            + 1.0 / v_laden_down
            + 1.0 / v_empty_up
        )
        delta_items.append({"label": "obstacle", "seconds": round(extra_hoist, 1)})
    trol_delta_m = trolley_distance - cfg.qc_default_trolley_m
    if abs(trol_delta_m) > 0.05:
        extra_trol = (2.0 * trol_delta_m) / cfg.qc_trolley_mps
        delta_items.append({"label": "trolley_distance", "seconds": round(extra_trol, 1)})

    deltas = {
        "reference_move": "Q1",
        "reference_ideal_s": ref_q1,
        "total_delta_s": round(total - ref_q1, 1),
        "items": delta_items,
    }

    return IdealCycleResult(
        t_ideal_s=total,
        ideal_source="computed",
        fallback_warning=False,
        fallback_warning_text=None,
        assumption_flags=tuple(assumptions),
        segments=segments,
        deltas=deltas,
        h_clear_m=round(h_clear, 2),
        h_top_m=round(h_top, 2),
    )


def _rtg_lane_to_row_distance(row: int, cfg: OeeIdealCycleConfig) -> float:
    return cfg.rtg_lane_to_row1_m + (max(1, row) - 1) * cfg.rtg_row_pitch_m


def _compute_rtg_ideal(ctx: MoveGeometryContext, cfg: OeeIdealCycleConfig) -> IdealCycleResult:
    assumptions: list[str] = []

    pick_height = ctx.pick_height_m
    if pick_height is None:
        if ctx.pick_tier is not None:
            pick_height = max(1, ctx.pick_tier) * cfg.container_height_m
        elif ctx.move_type == "discharge":
            pick_height = cfg.tt_set_down_height_m
        else:
            return _fallback_result()

    set_down_height = ctx.set_down_height_m
    if set_down_height is None:
        if ctx.set_down_tier is not None:
            set_down_height = max(1, ctx.set_down_tier) * cfg.container_height_m
        elif ctx.move_type == "load":
            set_down_height = cfg.tt_set_down_height_m
        else:
            return _fallback_result()

    trolley_distance = ctx.trolley_distance_m
    if trolley_distance is None:
        if ctx.move_type == "reshuffle" and ctx.pick_row is not None and ctx.set_down_row is not None:
            trolley_distance = abs(ctx.pick_row - ctx.set_down_row) * cfg.rtg_row_pitch_m
        elif ctx.set_down_row is not None and ctx.move_type == "discharge":
            trolley_distance = _rtg_lane_to_row_distance(ctx.set_down_row, cfg)
        elif ctx.pick_row is not None and ctx.move_type == "load":
            trolley_distance = _rtg_lane_to_row_distance(ctx.pick_row, cfg)
        else:
            return _fallback_result()

    obstacle_height = ctx.obstacle_height_m
    min_obstacle_height = max(pick_height, set_down_height)
    if obstacle_height is None:
        if ctx.max_block_tier is not None:
            obstacle_height = max(
                max(1, ctx.max_block_tier) * cfg.container_height_m,
                min_obstacle_height,
            )
        else:
            obstacle_height = min_obstacle_height
        assumptions.append("obstacle_estimated")
    else:
        obstacle_height = max(obstacle_height, min_obstacle_height)

    approach_distance = ctx.approach_distance_m
    if approach_distance is None:
        approach_distance = 0.0 if ctx.move_type == "discharge" else trolley_distance
        assumptions.append("spreader_start_assumed")
    elif ctx.spreader_start_known is False:
        assumptions.append("spreader_start_assumed")

    h_clear = obstacle_height + cfg.rtg_clearance_m
    h_top = h_clear + cfg.rtg_arc_rise_m

    bay_changes = max(0.0, float(ctx.bay_change_count))
    t_gantry = (
        _ceil_step(
            cfg.rtg_gantry_start_stop_s + (bay_changes * cfg.rtg_bay_pitch_m) / cfg.rtg_gantry_mps,
            cfg.sim_step_s,
        )
        if bay_changes > 0.0
        else 0.0
    )

    v_empty = (
        ctx.lift_empty_m_per_min / 60.0
        if (ctx.lift_empty_m_per_min is not None and ctx.lift_empty_m_per_min > 0.0)
        else cfg.rtg_hoist_mps
    )
    v_laden = (
        ctx.lift_laden_m_per_min / 60.0
        if (ctx.lift_laden_m_per_min is not None and ctx.lift_laden_m_per_min > 0.0)
        else cfg.rtg_hoist_mps
    )

    # D-152 / T-RTG: measure clear_up and lower to/from h_clear, and fold the
    # parabolic arc rise + descent into traverse as max(trolley, arc).
    approach_traverse = _ceil_step(max(0.0, approach_distance) / cfg.rtg_trolley_mps, cfg.sim_step_s)
    approach_lower = _ceil_step(max(0.0, h_top - pick_height) / v_empty, cfg.sim_step_s)
    t_approach = round(approach_traverse + approach_lower, 1)
    t_land = _ceil_step(cfg.landing_s, cfg.sim_step_s)
    t_lock = _ceil_step(cfg.lock_dwell_s, cfg.sim_step_s)
    t_clear_up = _ceil_step(max(0.0, h_clear - pick_height) / v_laden, cfg.sim_step_s)
    arc_hoist_s = max(0.0, h_top - h_clear) / v_laden + max(0.0, h_top - h_clear) / v_laden
    t_traverse = _ceil_step(
        max(max(0.0, trolley_distance) / cfg.rtg_trolley_mps, arc_hoist_s),
        cfg.sim_step_s,
    )
    t_lower = _ceil_step(max(0.0, h_clear - set_down_height) / v_laden, cfg.sim_step_s)
    t_unlock = _ceil_step(cfg.unlock_dwell_s, cfg.sim_step_s)
    t_hoist_clear = _ceil_step(max(0.0, h_top - set_down_height) / v_empty, cfg.sim_step_s)

    segments = (
        {"name": "gantry", "seconds": t_gantry},
        {"name": "approach", "seconds": t_approach},
        {"name": "land", "seconds": t_land},
        {"name": "lock", "seconds": t_lock},
        {"name": "clear_up", "seconds": t_clear_up},
        {"name": "traverse", "seconds": t_traverse},
        {"name": "lower", "seconds": t_lower},
        {"name": "unlock", "seconds": t_unlock},
        {"name": "hoist_clear", "seconds": t_hoist_clear},
    )
    total = round(sum(seg["seconds"] for seg in segments), 1)

    return IdealCycleResult(
        t_ideal_s=total,
        ideal_source="computed",
        fallback_warning=False,
        fallback_warning_text=None,
        assumption_flags=tuple(assumptions),
        segments=segments,
        deltas=None,
        h_clear_m=round(h_clear, 2),
        h_top_m=round(h_top, 2),
    )


def compute_ideal_cycle(
    context: MoveGeometryContext | Mapping[str, Any] | None,
    *,
    config: OeeIdealCycleConfig = OEE_IDEAL_CYCLE_CONFIG,
) -> IdealCycleResult:
    """Compute per-move T_ideal or return the D-140 3A 60 s fallback with warning."""
    if context is None:
        return _fallback_result()
    ctx = (
        context
        if isinstance(context, MoveGeometryContext)
        else MoveGeometryContext.from_mapping(context)
    )
    if ctx is None:
        return _fallback_result()

    crane = ctx.crane_type.upper()
    if crane.startswith("QC") or crane.startswith("STS"):
        return _compute_qc_ideal(ctx, config)
    if crane.startswith("RTG"):
        return _compute_rtg_ideal(ctx, config)
    return _fallback_result()


def compute_move_performance(
    t_ideal_s: float | None,
    t_actual_s: float | None,
) -> tuple[float | None, bool]:
    """Return (P, above_standard) without ever capping P above 1.0."""
    if t_ideal_s is None or t_actual_s is None or t_actual_s <= 0.0:
        return None, False
    p = round(float(t_ideal_s) / float(t_actual_s), 4)
    return p, (p > ABOVE_STANDARD_THRESHOLD)


def compute_rollup_performance(
    pairs: Sequence[tuple[float, float]],
) -> tuple[float | None, float | None, float | None]:
    """Return (sum_ideal / sum_actual, sum_ideal, sum_actual) over scored moves."""
    valid = [(float(i), float(a)) for i, a in pairs if i is not None and a is not None and a > 0.0]
    if not valid:
        return None, None, None
    sum_ideal = round(sum(i for i, _ in valid), 2)
    sum_actual = round(sum(a for _, a in valid), 2)
    if sum_actual <= 0.0:
        return None, None, None
    return round(sum_ideal / sum_actual, 4), sum_ideal, sum_actual


def normalize_wait_attribution(
    wait_cause_che: Any,
    wait_cause_kind: Any,
    wait_phase: Any,
) -> tuple[str | None, str, str | None]:
    """Normalize wait attribution fields to the locked SME-D-139 v0.2 contract."""
    che = str(wait_cause_che).strip() if wait_cause_che is not None else ""
    che_norm = che or None

    kind = str(wait_cause_kind).strip().lower() if wait_cause_kind is not None else "unknown"
    if kind not in WAIT_CAUSE_KINDS:
        kind = "unknown"

    phase = str(wait_phase).strip().lower() if wait_phase is not None else ""
    phase_norm = phase if phase in WAIT_PHASES else None

    return che_norm, kind, phase_norm


def estimate_tt_fuel_liters(*, driving_s: float, stationary_s: float) -> float:
    """Estimate realistic TT fuel use (L) using locked D-140 (4A) rates."""
    drv_h = max(0.0, float(driving_s)) / 3600.0
    stat_h = max(0.0, float(stationary_s)) / 3600.0
    return round(
        drv_h * TT_FUEL_RATES_REALISTIC["driving_lph"]
        + stat_h * TT_FUEL_RATES_REALISTIC["stationary_lph"],
        4,
    )


def compute_qc_ideal_from_geometry(
    qc_geometry: Mapping[str, Any] | None,
    *,
    config: OeeIdealCycleConfig = OEE_IDEAL_CYCLE_CONFIG,
) -> IdealCycleResult:
    """S7: compute QC ideal cycle from stored leg_started.data.qc_geometry.

    - source == "vessel_slot" builds MoveGeometryContext with explicit
      below_deck, obstacle_height_m (profile-resolved, no 16.0 m floor)
      and lift-speed overrides, and copies informational flags into
      assumption_flags.
    - source == "fallback", missing, or malformed geometry returns the
      existing 60 s fallback with the D-140 warning and any stored flags.
    """
    if not isinstance(qc_geometry, Mapping):
        return _fallback_result()

    flags = _clean_flags(qc_geometry.get("flags"))
    if qc_geometry.get("source") != "vessel_slot":
        return _fallback_result(flags)

    pick = _finite_number(qc_geometry.get("pick_height_m"))
    trolley = _finite_number(qc_geometry.get("trolley_offset_m"))
    obstacle = _finite_number(qc_geometry.get("obstacle_height_m"))
    below_deck = qc_geometry.get("below_deck")
    if (
        pick is None
        or trolley is None
        or obstacle is None
        or not isinstance(below_deck, bool)
        or not (QC_PICK_HEIGHT_MIN_M <= pick <= QC_PICK_HEIGHT_MAX_M)
        or not (QC_TROLLEY_OFFSET_MIN_M <= trolley <= QC_TROLLEY_OFFSET_MAX_M)
        or not (QC_OBSTACLE_HEIGHT_MIN_M <= obstacle <= QC_OBSTACLE_HEIGHT_MAX_M)
    ):
        malformed_flags = flags if "qc_geometry_malformed" in flags else flags + ("qc_geometry_malformed",)
        return _fallback_result(malformed_flags)

    extra_flags: list[str] = list(flags)
    parsed_speeds: list[float | None] = []
    for key in ("lift_empty_m_per_min", "lift_laden_m_per_min"):
        raw_speed = qc_geometry.get(key)
        if raw_speed is None:
            parsed_speeds.append(None)
            continue
        f_speed = _finite_number(raw_speed)
        if f_speed is None or f_speed < 0.0:
            if "lift_speed_invalid" not in extra_flags:
                extra_flags.append("lift_speed_invalid")
            parsed_speeds.append(None)
        elif f_speed == 0.0:
            parsed_speeds.append(0.0)
        else:
            if (
                f_speed < QC_LIFT_SPEED_PLAUSIBLE_MIN_M_PER_MIN
                or f_speed > QC_LIFT_SPEED_PLAUSIBLE_MAX_M_PER_MIN
            ):
                if "lift_speed_implausible" not in extra_flags:
                    extra_flags.append("lift_speed_implausible")
            parsed_speeds.append(f_speed)
    lift_empty, lift_laden = parsed_speeds
    flags = tuple(extra_flags)
    ctx = MoveGeometryContext(
        crane_type="QC",
        move_type="discharge",
        pick_height_m=pick,
        set_down_height_m=config.tt_set_down_height_m,
        trolley_distance_m=trolley,
        obstacle_height_m=obstacle,
        approach_distance_m=trolley,
        below_deck=below_deck,
        spreader_start_known=True,
        lift_empty_m_per_min=lift_empty,
        lift_laden_m_per_min=lift_laden,
        obstacle_from_profile=True,
    )
    res = _compute_qc_ideal(ctx, config)
    if not flags:
        return res
    merged_flags = list(res.assumption_flags)
    for flag in flags:
        if flag not in merged_flags:
            merged_flags.append(flag)
    return IdealCycleResult(
        t_ideal_s=res.t_ideal_s,
        ideal_source=res.ideal_source,
        fallback_warning=res.fallback_warning,
        fallback_warning_text=res.fallback_warning_text,
        assumption_flags=tuple(merged_flags),
        segments=res.segments,
        deltas=res.deltas,
        h_clear_m=res.h_clear_m,
        h_top_m=res.h_top_m,
    )
