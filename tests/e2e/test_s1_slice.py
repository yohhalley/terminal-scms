"""Unit checks for the TCL-007 e2e runner's matching and timing logic.

No broker, Docker or services needed:
    python3 -m unittest discover -s tests/e2e -p 'test_*.py'
"""
import json
import time
import unittest
from datetime import datetime, timezone

import s1_slice as s1

LEGS = [{"id": 11, "sequence": 1}, {"id": 12, "sequence": 2}, {"id": 13, "sequence": 3}]


def released(order_id=1, legs=LEGS):
    return s1.UnsMessage(
        f"scms/v2/e/s/tos/orders/{order_id}/released",
        {"schema": "scms.order.released.v1", "data": {"order": {"id": order_id}, "legs": legs}},
        time.monotonic(),
    )


def execution(event, leg_id=None, che=None, order_id=1, **extra):
    data = {"event": event, "order_id": order_id, **extra}
    if leg_id is not None:
        data["leg_id"] = leg_id
    if che is not None:
        data["che_name"] = che
    return s1.UnsMessage(
        f"scms/v2/e/s/oes/orders/{order_id}/execution",
        {"schema": "scms.execution.event.v1", "data": data},
        time.monotonic(),
    )


def make_stream(*messages):
    stream = s1.EventStream()
    stream.learn_order(released())
    for m in messages:
        stream.push(m)
    return stream


def step(limit=0.3):
    return s1.StepResult(step="x", title="t", trigger="simulator", expected=[], limit_s=limit)


class MatchTests(unittest.TestCase):
    def test_in_order_passes(self):
        stream = make_stream(
            execution("leg_dispatched", 11, "QC01"),
            execution("leg_dispatched", 12, "TT02"),
        )
        r = s1.run_expectations(step(), stream, [
            s1.Expect("leg_dispatched", leg=1, che="QC01"),
            s1.Expect("leg_dispatched", leg=2, che="TT*"),
        ], time.monotonic())
        self.assertTrue(r.passed, r.error)
        self.assertEqual(r.observed, ["leg_dispatched(leg 1, QC01)", "leg_dispatched(leg 2, TT02)"])

    def test_wrong_order_fails_strictly(self):
        stream = make_stream(
            execution("leg_dispatched", 12, "TT02"),
            execution("leg_dispatched", 11, "QC01"),
        )
        r = s1.run_expectations(step(), stream, [
            s1.Expect("leg_dispatched", leg=1, che="QC01"),
            s1.Expect("leg_dispatched", leg=2, che="TT*"),
        ], time.monotonic())
        self.assertFalse(r.passed)
        self.assertIn("order/content mismatch", r.error)

    def test_missing_event_times_out_at_the_limit(self):
        stream = make_stream(execution("leg_started", 11, "QC01"))
        started = time.monotonic()
        r = s1.run_expectations(step(limit=0.2), stream, [
            s1.Expect("leg_started", leg=1, che="QC01"),
            s1.Expect("container_picked_up", leg=1, che="QC01"),
        ], started)
        self.assertFalse(r.passed)
        self.assertIn("timeout", r.error)
        self.assertGreaterEqual(time.monotonic() - started, 0.2)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_late_event_fails_even_if_it_arrives(self):
        late = execution("leg_started", 11, "QC01")  # arrives now
        stream = make_stream()
        start = time.monotonic() - 1.0  # the step started 1 s ago, limit 0.2 s
        stream.push(late)
        r = s1.run_expectations(step(limit=0.2), stream, [s1.Expect("leg_started", leg=1)], start)
        self.assertFalse(r.passed)
        self.assertIn("timeout", r.error)
        self.assertIn("arrived at", r.error)

    def test_on_time_event_read_late_still_passes(self):
        msg = execution("leg_started", 11, "QC01")
        msg.received_at = time.monotonic() - 0.9   # arrived 0.1 s into the step
        stream = make_stream(msg)
        start = time.monotonic() - 1.0              # the runner reads it 1 s later
        r = s1.run_expectations(step(limit=0.2), stream, [s1.Expect("leg_started", leg=1)], start)
        self.assertTrue(r.passed, r.error)
        self.assertAlmostEqual(r.elapsed_s, 0.1, delta=0.05)

    def test_failure_event_is_reported(self):
        stream = make_stream(execution(
            "handoff_exception", 11, "QC01", reason="SIMULATOR_FAILURE", detail="no TT within 300 s",
        ))
        r = s1.run_expectations(step(), stream, [s1.Expect("container_transferred")], time.monotonic())
        self.assertFalse(r.passed)
        self.assertIn("failure event", r.error)
        self.assertIn("SIMULATOR_FAILURE", r.error)

    def test_other_orders_and_schemas_are_ignored(self):
        stream = make_stream(
            execution("leg_dispatched", 99, "QC01", order_id=7),
            s1.UnsMessage("scms/v2/e/s/tos/site/created", {"schema": "scms.site.created.v1"}, time.monotonic()),
            execution("leg_dispatched", 11, "QC01"),
        )
        r = s1.run_expectations(step(), stream, [s1.Expect("leg_dispatched", leg=1, che="QC01")], time.monotonic())
        self.assertTrue(r.passed, r.error)
        self.assertEqual(len(stream.ignored), 2)

    def test_visit_status_changed_events_are_outside_the_strict_order(self):
        # PR #37 (TCL-003b): a reset publishes one creation event per seeded
        # visit (carrier visit -> Arrived, container visit -> Preadvised) and
        # visit-in-operation one Arrived -> InOperation event, all before the
        # release; execution can add container-visit changes between legs.
        # They are not S1-slice business events: ignored, never "extra".
        def status(kind, vid, frm, to, source="minitos.scenario"):
            return s1.UnsMessage(
                f"scms/v2/e/s/tos/{kind}/{vid}/status-changed",
                {"schema": "scms.visit.status_changed.v1",
                 "data": {"from_status": frm, "to_status": to, "source": source}},
                time.monotonic(),
            )
        stream = make_stream(
            status("carrier-visits", 1, None, "Arrived"),
            status("container-visits", 1, None, "Preadvised"),
            status("carrier-visits", 1, "Arrived", "InOperation"),
            execution("leg_dispatched", 11, "QC01"),
            status("container-visits", 1, "Preadvised", "OnEquipment", source="oes.execution"),
            execution("leg_dispatched", 12, "TT02"),
        )
        r = s1.run_expectations(step(), stream, [
            s1.Expect("leg_dispatched", leg=1, che="QC01"),
            s1.Expect("leg_dispatched", leg=2, che="TT*"),
        ], time.monotonic())
        self.assertTrue(r.passed, r.error)
        self.assertEqual(len(stream.ignored), 4)
        self.assertIsNone(stream.next_message(time.monotonic() + 0.05))

    def test_handoff_names(self):
        msg = execution("container_transferred", 12, "TT01", from_che_name="QC01", to_che_name="TT01")
        self.assertIsNone(s1.match_error(s1.Expect("container_transferred", from_che="QC01", to_che="TT*"), msg, {12: 2}))
        self.assertIsNotNone(s1.match_error(s1.Expect("container_transferred", from_che="TT*", to_che="RTG01"), msg, {12: 2}))

    def test_released_payload_needs_three_legs(self):
        self.assertIsNone(s1._released_has_three_legs(released()))
        self.assertIn("legs 1..3", s1._released_has_three_legs(released(legs=LEGS[:2])))


class PlanTests(unittest.TestCase):
    def test_plan_matches_spec_order(self):
        events = [e.label() for _, _, _, exps in s1.s1_plan(True) for e in exps]
        self.assertEqual(events, [
            "order.released()",
            "leg_dispatched(leg 1, QC01)", "leg_dispatched(leg 2, TT*)",           # AC3.4 1-2
            "leg_started(leg 1, QC01)", "leg_started(leg 2, TT*)",                  # D-135: TT starts on command
            "container_picked_up(leg 1, QC01)", "container_transferred(QC01->TT*)", # D-135: pickup on twistlock lock
            "leg_completed(leg 1, QC01)",                                           # AC3.4 7
            "leg_dispatched(leg 3, RTG01)", "leg_started(leg 3, RTG01)",            # AC4.3 1-2
            "container_transferred(TT*->RTG01)", "leg_completed(leg 2, TT*)",       # AC4.3 3-4
            "container_dropped(leg 3, RTG01)", "leg_completed(leg 3, RTG01)",       # AC4.3 5-6
        ])
        self.assertEqual(sum(1 for e in events if e.startswith("container_transferred")), 2)
        self.assertEqual(sum(1 for e in events if e.startswith("container_picked_up")), 1)

    def test_without_step4(self):
        self.assertEqual([s for s, *_ in s1.s1_plan(False)], ["3a", "3b", "3c", "3d"])

    def test_step_3d_title_uses_the_active_profile(self):
        titles = {step: title for step, title, *_ in s1.s1_plan(False, profile="realistic")}
        self.assertEqual(titles["3d"], "QC01 pick + TT drive -> hand-off (Godot, realistic timings)")
        default = {step: title for step, title, *_ in s1.s1_plan(False)}
        self.assertEqual(default["3d"], "QC01 pick + TT drive -> hand-off (Godot, fast timings)")

    def test_default_limit_is_d037(self):
        self.assertEqual(s1.parse_args([]).step_limit, 5.0)


class ReportTests(unittest.TestCase):
    def test_markdown_marks_fail_and_skip(self):
        ok = s1.StepResult("3a", "Release", "cli", ["order.released()"], passed=True, elapsed_s=0.4)
        bad = s1.StepResult("3b", "Dispatch", "http", ["x"], error="timeout: x")
        skip = s1.StepResult("3c", "Pick", "simulator", ["y"], error="skipped: an earlier step failed")
        md = s1.render_markdown([ok, bad, skip], ["note"])
        self.assertIn("| 3a Release | PASS |", md)
        self.assertIn("| 3b Dispatch | FAIL |", md)
        self.assertIn("| 3c Pick | SKIP |", md)
        self.assertIn("**Overall: FAIL**", md)


class ClockTests(unittest.TestCase):
    """D-037 / D-050: the clock starts when the trigger is published and stops
    when the step's last expected event is received. Reaction steps use the
    wall-clock limit; 3d/4 are asserted in sim time."""

    def make_run(self, sim_offsets, step_limit=5.0, sim_stamps=None):
        import argparse
        args = argparse.Namespace(
            oes_url="http://127.0.0.1:1", compose="true", include_step4=False,
            step_limit=step_limit, scenario="import_v1",
            time_scale=10.0, timing_profile="fast",
        )
        run = s1.SliceRun(args)
        run.validator = None
        run.nbirth_metrics = s1.nbirth_fixture(
            profile="fast", qc_hold=(2.0, 5.0), rtg_hold=(2.0, 5.0),
        )
        self.issued = {}

        def push(offset_base, offset, message):
            message.received_at = offset_base + offset
            run.stream.push(message)
            return message

        def trigger_release(step):
            self.issued["release"] = time.monotonic()
            time.sleep(0.05)  # the CLI call itself takes time; it is inside the clock
            self.released = push(self.issued["release"], 0.10, released())
            return True

        def trigger_dispatch(step):
            t = self.issued["dispatch"] = time.monotonic()
            push(t, 0.02, execution("leg_dispatched", 11, "QC01"))
            self.dispatched_last = push(t, 0.03, execution("leg_dispatched", 12, "TT02"))
            # Default envelope stamps: 3c at t=0, 3d ends at 28.5 s sim (TT02 drive).
            stamps = sim_stamps or [
                "2026-10-25T00:00:00+00:00",
                "2026-10-25T00:00:00+00:00",
                "2026-10-25T00:00:00+00:00",
                "2026-10-25T00:00:28.500000+00:00",
                "2026-10-25T00:00:28.500000+00:00",
            ]
            events = [
                execution("leg_started", 11, "QC01", occurred_at=stamps[0]),
                execution("container_picked_up", 11, "QC01", occurred_at=stamps[1]),
                execution("leg_started", 12, "TT02", occurred_at=stamps[2]),
                execution(
                    "container_transferred", 12,
                    from_che_name="QC01", to_che_name="TT02", occurred_at=stamps[3],
                ),
                execution("leg_completed", 11, "QC01", occurred_at=stamps[4]),
            ]
            for offset, message in zip(sim_offsets, events):
                push(t, offset, message)
            return True

        run.trigger_release = trigger_release
        run.trigger_dispatch = trigger_dispatch
        run.find_oes_order = lambda: 1
        run.check_redispatch_noop = lambda step: None
        run.final_checks = lambda: None
        return run

    def by_id(self, run):
        return {r.step: r for r in run.results}

    def test_clock_starts_at_trigger_and_stops_at_last_expected_event(self):
        run = self.make_run([0.53, 0.54, 1.04, 1.05, 1.06])
        run.run_steps()
        r = self.by_id(run)
        self.assertTrue(all(x.passed for x in run.results), [x.error for x in run.results])
        # 3a: the clock started no later than the release command was issued.
        self.assertGreaterEqual(r["3a"].elapsed_s, 0.10 - 0.001)
        self.assertLess(r["3a"].elapsed_s, 0.10 + 0.05)
        self.assertEqual(r["3a"].clock_from, "release command issued")
        # 3b: from the dispatch request to the second leg_dispatched.
        self.assertAlmostEqual(r["3b"].elapsed_s, 0.03, delta=0.02)
        self.assertEqual(r["3b"].clock_from, "dispatch-next request sent")
        # 3c/3d: chained on the exact receipt time of the previous step's last
        # event, not on when the runner happened to read it.
        self.assertAlmostEqual(r["3c"].elapsed_s, 0.53 - 0.03, delta=0.0011)
        self.assertAlmostEqual(r["3d"].elapsed_s, 1.06 - 0.53, delta=0.0011)
        self.assertAlmostEqual(r["3c"].last_received_at, self.dispatched_last.received_at + 0.50, delta=1e-9)
        self.assertIn("leg_dispatched(leg 2, TT02) received (end of step 3b)", r["3c"].clock_from)

    def test_reaction_step_over_the_wall_limit_fails(self):
        # 3c is reaction-only (D-050 / D-037): last event 0.32 s after 3c start, limit 0.3 s.
        # 3c starts at the second leg_dispatched (0.03 s after dispatch).
        run = self.make_run([0.35, 0.50, 1.00, 1.10, 1.20], step_limit=0.3)
        run.run_steps()
        r = self.by_id(run)
        self.assertTrue(r["3b"].passed, r["3b"].error)
        self.assertFalse(r["3c"].passed)
        self.assertIn("timeout: leg_started", r["3c"].error)
        self.assertIn("arrived at 0.320 s", r["3c"].error)
        self.assertTrue(r["3d"].error.startswith("skipped"))

    def test_physical_step_is_not_failed_by_the_5s_wall_limit(self):
        # 3d's last event arrives 0.31 s after 3c ended; a 0.3 s D-037 wall
        # limit must not fail it. The wait uses the D-050 safety timeout.
        run = self.make_run([0.05, 0.06, 0.20, 0.30, 0.37], step_limit=0.3)
        run.run_steps()
        r = self.by_id(run)
        self.assertTrue(r["3c"].passed, r["3c"].error)
        self.assertTrue(r["3d"].passed, r["3d"].error)
        self.assertFalse(r["3d"].wall_asserted)
        self.assertGreater(r["3d"].limit_s, 0.3)
        self.assertAlmostEqual(r["3d"].sim_elapsed_s, 28.5, places=3)
        self.assertLessEqual(r["3d"].sim_elapsed_s, r["3d"].sim_bound_s)

    def test_physical_steps_use_safety_timeout_and_sim_bound(self):
        run = self.make_run([0.53, 0.54, 1.04, 1.05, 1.06])
        run.run_steps()
        r = self.by_id(run)
        self.assertEqual(r["3a"].limit_s, 5.0)
        self.assertTrue(r["3a"].wall_asserted)
        self.assertEqual(r["3b"].limit_s, 5.0)
        self.assertEqual(r["3c"].limit_s, 5.0)
        self.assertTrue(r["3c"].wall_asserted)
        self.assertFalse(r["3d"].wall_asserted)
        self.assertGreater(r["3d"].limit_s, 5.0)
        self.assertAlmostEqual(r["3d"].sim_bound_s, 33.704, places=3)

    def test_simulator_step_without_a_passed_trigger_is_not_timed(self):
        run = self.make_run([0.53, 0.54, 1.04, 1.05, 1.06])
        plan = [p for p in s1.s1_plan(False) if p[2] not in ("minitos-release", "oes-dispatch")]
        s1_plan = s1.s1_plan
        s1.s1_plan = lambda include_step4, profile="fast": plan
        try:
            run.run_steps()
        finally:
            s1.s1_plan = s1_plan
        self.assertFalse(run.results[0].passed)
        self.assertIn("no triggering event", run.results[0].error)


class SchemaTests(unittest.TestCase):
    def test_golden_events_validate_if_jsonschema_is_installed(self):
        validator = s1.load_execution_validator()
        if validator is None:
            self.skipTest("jsonschema not installed")
        import json
        golden = s1.REPO_ROOT / "contracts/golden/scms.execution.event.v1"
        files = sorted(golden.glob("*.json")) + sorted((golden / "handoff").glob("*.json"))
        self.assertTrue(files)
        for path in files:
            wire = json.loads(path.read_text())
            msg = s1.UnsMessage(wire["topic"], wire["payload"], 0.0)
            self.assertIsNone(s1.schema_check(validator, msg), path.name)
        broken = s1.UnsMessage("t", {"schema": "scms.execution.event.v1", "data": {"event": "leg_started"}}, 0.0)
        self.assertIsNotNone(s1.schema_check(validator, broken))



def sim_execution(event, occurred_at, leg_id=11, che="QC01", **extra):
    return execution(event, leg_id, che, occurred_at=occurred_at, **extra)


class StartSimulationTests(unittest.TestCase):
    def test_http_201_is_accepted(self):
        body = {"id": "sess-1", "time_scale": 10, "seed": 1}
        self.assertEqual(s1.accept_start_simulation(201, body, 10.0), body)

    def test_http_200_is_accepted_when_scale_matches(self):
        body = {"id": "sess-1", "time_scale": 10.0, "seed": 1}
        self.assertEqual(s1.accept_start_simulation(200, body, 10), body)

    def test_http_200_is_accepted_when_scale_matches_as_string(self):
        body = {"id": "sess-1", "time_scale": "10"}
        self.assertEqual(s1.accept_start_simulation(200, body, 10.0), body)

    def test_http_200_with_mismatched_scale_is_rejected(self):
        body = {"id": "sess-1", "time_scale": 1.0, "seed": 1}
        with self.assertRaises(RuntimeError) as cm:
            s1.accept_start_simulation(200, body, 10.0)
        self.assertIn("HTTP 200", str(cm.exception))
        self.assertIn("time_scale 1.0", str(cm.exception))
        self.assertIn("requested 10", str(cm.exception))

    def test_http_200_without_time_scale_is_rejected(self):
        with self.assertRaises(RuntimeError) as cm:
            s1.accept_start_simulation(200, {"id": "sess-1"}, 10.0)
        self.assertIn("time_scale None", str(cm.exception))

    def test_other_http_status_is_rejected(self):
        with self.assertRaises(RuntimeError) as cm:
            s1.accept_start_simulation(500, {"detail": "boom"}, 10.0)
        self.assertIn("HTTP 500", str(cm.exception))

    def test_session_note_logs_scale_and_seed(self):
        note = s1.session_setup_note(
            {"id": "abc", "time_scale": 10, "seed": 1}, created=True,
        )
        self.assertEqual(note, "Simulation session abc created (time_scale 10, seed 1)")
        reused = s1.session_setup_note(
            {"id": "abc", "time_scale": 10, "seed": None}, created=False,
        )
        self.assertEqual(reused, "Simulation session abc reused (time_scale 10, seed None)")


class WorstStepTests(unittest.TestCase):
    def test_sim_elapsed_chains_on_previous_step_end(self):
        pick = "2026-10-25T00:00:25.300000+00:00"
        transfer = "2026-10-25T00:00:54.500000+00:00"
        drop = "2026-10-25T00:01:16.300000+00:00"

        c = s1.StepResult("3c", "QC pick", "simulator", [], elapsed_s=0.51, limit_s=5)
        s1.record_sim_time(c, sim_execution("leg_started", pick))
        s1.record_sim_time(c, sim_execution("container_picked_up", pick))

        d = s1.StepResult("3d", "H1", "simulator", [], elapsed_s=2.522, limit_s=5)
        s1.record_sim_time(d, sim_execution("leg_started", "2026-10-25T00:00:26+00:00", 12, "TT02"))
        s1.record_sim_time(d, sim_execution(
            "container_transferred", transfer, 12, "TT02",
            from_che_name="QC01", to_che_name="TT02",
        ))

        four = s1.StepResult("4", "H2", "oes-dispatch", [], elapsed_s=2.547, limit_s=5)
        s1.record_sim_time(four, sim_execution("leg_started", "2026-10-25T00:01:01.800000+00:00", 13, "RTG01"))
        s1.record_sim_time(four, sim_execution("container_dropped", drop, 13, "RTG01"))

        # 3a/3b have wall-clock occurred_at only and must not break the chain.
        a = s1.StepResult("3a", "Release", "cli", [], elapsed_s=1.46, limit_s=5, passed=True)
        b = s1.StepResult("3b", "Dispatch", "http", [], elapsed_s=0.35, limit_s=5, passed=True)
        s1.annotate_sim_elapsed([a, b, c, d, four])
        self.assertIsNone(a.sim_elapsed_s)
        self.assertIsNone(b.sim_elapsed_s)
        self.assertEqual(c.sim_elapsed_s, 0.0)
        # 3d runs from TT leg_started (00:00:26) through the TT drive and QC hand-off to transfer
        # (00:00:54.500) = 28.5 s, not from the QC pick 0.7 s earlier.
        self.assertEqual(d.sim_elapsed_s, 28.5)
        self.assertEqual(four.sim_elapsed_s, 21.8)

        line = s1.worst_step_summary([a, b, c, d, four])
        self.assertEqual(
            line,
            "Worst step (wall-clock): 4 H2 2.547 s / limit 5 s; sim time 21.8 s.",
        )

    def test_dispatch_occurred_at_is_not_treated_as_sim_time(self):
        message = execution("leg_dispatched", 11, "QC01", occurred_at="2026-11-15T07:38:24.691469+00:00")
        self.assertIsNone(s1.message_sim_datetime(message))

    def test_worst_step_without_sim_time_omits_it(self):
        a = s1.StepResult("3a", "Release", "cli", [], elapsed_s=1.46, limit_s=5)
        b = s1.StepResult("3b", "Dispatch", "http", [], elapsed_s=0.35, limit_s=5)
        self.assertEqual(
            s1.worst_step_summary([a, b]),
            "Worst step (wall-clock): 3a Release 1.46 s / limit 5 s.",
        )

    def test_markdown_includes_the_worst_step_line(self):
        ok = s1.StepResult("3d", "H1", "simulator", ["x"], passed=True, elapsed_s=2.522, limit_s=5)
        s1.record_sim_time(ok, sim_execution("container_transferred", "2026-10-25T00:00:54.500000+00:00", 12, "TT02"))
        s1.record_sim_time(ok, sim_execution("leg_started", "2026-10-25T00:00:26+00:00", 12, "TT02"))
        # record_sim_time is called in arrival order in production; first then last.
        # Here last_sim_at would be the later call. Re-set in chronological order:
        ok.first_sim_at = datetime(2026, 10, 25, 0, 0, 26, tzinfo=timezone.utc)
        ok.last_sim_at = datetime(2026, 10, 25, 0, 0, 54, 500000, tzinfo=timezone.utc)
        md = s1.render_markdown([ok], [])
        self.assertIn("Worst step (wall-clock): 3d H1 2.522 s / limit 5 s; sim time 28.5 s.", md)
        self.assertIn("**Overall: PASS**", md)


class D050BoundsTests(unittest.TestCase):
    """Layout-derived sim-time bounds for physical-work steps 3d and 4."""

    def setUp(self):
        self.fast_nbirth = s1.nbirth_fixture(
            profile="fast", qc_hold=(2.0, 5.0), rtg_hold=(2.0, 5.0),
        )
        self.bounds = s1.load_physical_bounds(
            s1.REPO_ROOT, nbirth=self.fast_nbirth, profile="fast", time_scale=10,
        )

    def test_import_v1_layout_points_and_fast_holds(self):
        b = self.bounds
        self.assertEqual((b.qc_lane.x, b.qc_lane.y), (150.0, 240.0))
        self.assertEqual((b.block_tl.x, b.block_tl.y), (122.5, 166.0))
        self.assertEqual((b.tt_starts["TT01"].x, b.tt_starts["TT01"].y), (60.0, 150.0))
        self.assertEqual((b.tt_starts["TT02"].x, b.tt_starts["TT02"].y), (80.0, 150.0))
        self.assertEqual(b.speed_mps, 4.0)
        self.assertEqual(b.qc_hold, (2.0, 5.0))
        self.assertEqual(b.rtg_hold, (2.0, 5.0))
        self.assertEqual(b.rtg_positioning_s, 0.0)
        self.assertEqual(b.step_ms, 100)
        self.assertAlmostEqual(b.slack_s, 0.2, places=9)

    def test_step_3d_bound_is_sum_of_drive_and_qc_cycle(self):
        b = self.bounds
        # D-152: the bound is drive + QC cycle maximum + slack.
        self.assertAlmostEqual(b.bound_3d_s("TT02"), 28.50438562747845 + 5.0 + 0.2, places=5)
        self.assertAlmostEqual(b.bound_3d_s("TT01"), 31.81980515339464 + 5.0 + 0.2, places=5)
        self.assertEqual(b.bound_3d_s(), b.bound_3d_s("TT01"))  # worst case
        self.assertIn("TT02 drive 114.0 m", b.formula_3d("TT02"))
        self.assertIn("QC cycle maximum 5 s", b.formula_3d("TT02"))
        self.assertIn("+ 2 ticks (0.2 s)", b.formula_3d("TT02"))
        self.assertNotIn("≤", b.formula_3d("TT02"))
        self.assertNotIn("→", b.formula_3d("TT02"))

    def test_step_4_bound_is_max_of_drive_and_positioning_plus_hold(self):
        b = self.bounds
        # fast, prompt dispatch, P=0: max(drive + 2 ticks, 2 ticks + 0) + hold
        # = drive + 0.2 + 5, same numeric value as the pre-M2 formula.
        self.assertAlmostEqual(b.bound_4_s(), 19.736150207170596 + 0.2 + 5.0, places=5)
        self.assertIn("RTG hold <= 5 s", b.formula_4())
        self.assertIn("RTG positioning 0 s", b.formula_4())
        self.assertIn("QC01-L1.01->BLOCK01-TL.01", b.formula_4())
        self.assertNotIn("gantry", b.formula_4())
        self.assertNotIn("≤", b.formula_4())
        self.assertNotIn("→", b.formula_4())

    def test_safety_timeout_is_scaled_bound_plus_slack_not_5s(self):
        b = self.bounds
        safety = b.safety_wall_s("3d", "TT02")
        self.assertGreater(safety, 5.0)
        self.assertAlmostEqual(safety, b.bound_3d_s("TT02") / 10 + 30.0, places=5)

    def test_bounds_follow_nbirth_holds_not_a_hard_coded_120(self):
        # Pre-TCL-034e hold shape (90-120 / 60-120), with RtgPositioningS 0
        # since that metric is now required (F1). The expected bound is
        # derived from the same metrics, so the D-051 cycle (60 s hold) does
        # not require a literal 120.0 here.
        metrics = s1.nbirth_fixture(
            profile="realistic", qc_hold=(90.0, 120.0), rtg_hold=(60.0, 120.0),
            positioning_s=0.0,
        )
        timings = s1.timings_from_nbirth(metrics)
        realistic = s1.load_physical_bounds(
            s1.REPO_ROOT, nbirth=metrics, profile="realistic", time_scale=10,
        )
        self.assertEqual(timings["rtg_positioning_s"], 0.0)
        self.assertAlmostEqual(
            realistic.bound_3d_s("TT01"),
            (realistic.tt_drive_to_qc_s("TT01")[0] + timings["qc_hold"][1]) + realistic.slack_s,
            places=5,
        )
        self.assertAlmostEqual(
            realistic.bound_4_s(),
            max(
                realistic.drive_s(realistic.qc_lane, realistic.block_tl) + realistic.slack_s,
                realistic.slack_s + timings["rtg_positioning_s"],
            ) + timings["rtg_hold"][1],
            places=5,
        )

    def test_bounds_follow_d051_nbirth_holds_and_positioning(self):
        # Fixture timing values: QC cycle maximum 60, RTG post-pick phase 30, RTG positioning 30.
        metrics = s1.nbirth_fixture(
            profile="realistic", qc_hold=(60.0, 60.0), rtg_hold=(30.0, 30.0),
            positioning_s=30.0,
        )
        timings = s1.timings_from_nbirth(metrics)
        realistic = s1.load_physical_bounds(
            s1.REPO_ROOT, nbirth=metrics, profile="realistic", time_scale=10,
        )
        # 3d: TT01 drive ~31.8 + QC cycle 60 + 2 ticks
        self.assertAlmostEqual(
            realistic.bound_3d_s("TT01"),
            (realistic.tt_drive_to_qc_s("TT01")[0] + timings["qc_hold"][1]) + realistic.slack_s,
            places=5,
        )
        self.assertAlmostEqual(realistic.bound_3d_s("TT01"), 31.81980515339464 + 60.0 + 0.2, places=5)
        # L=0: max(19.736+0.2, 0.2+30) + 30 = 60.2
        self.assertAlmostEqual(
            realistic.bound_4_s(),
            max(19.736150207170596 + 0.2, 0.2 + 30.0) + 30.0,
            places=5,
        )
        self.assertAlmostEqual(realistic.bound_4_s(), 60.2, places=5)

    def test_slack_is_two_configured_ticks(self):
        metrics = s1.nbirth_fixture(
            profile="fast", qc_hold=(2.0, 5.0), rtg_hold=(2.0, 5.0), step_ms=200,
        )
        bounds = s1.load_physical_bounds(
            s1.REPO_ROOT, nbirth=metrics, profile="fast", time_scale=10,
        )
        self.assertEqual(bounds.step_ms, 200)
        self.assertAlmostEqual(bounds.slack_s, 0.4, places=9)
        self.assertIn("+ 2 ticks (0.4 s)", bounds.formula_3d("TT02"))
        self.assertAlmostEqual(bounds.bound_3d_s("TT02"), 28.50438562747845 + 5.0 + 0.4, places=5)

    def test_env_speed_override_is_used(self):
        faster = s1.load_physical_bounds(
            s1.REPO_ROOT, nbirth=self.fast_nbirth, profile="fast", time_scale=10,
            env={"SIMULATOR_DEFAULT_SPEED_MPS": "8"},
        )
        self.assertEqual(faster.speed_mps, 8.0)
        self.assertAlmostEqual(faster.bound_3d_s("TT02"), 28.50438562747845 / 2 + 5.0 + 0.2, places=5)

    def test_timings_from_nbirth_require_hold_metrics(self):
        with self.assertRaisesRegex(ValueError, "QcHoldMaxS"):
            s1.timings_from_nbirth({"Sim/Timing/QcHoldMinS": 2})

    def test_qc_cycle_metrics_preferred_and_legacy_alias_fallback(self):
        metrics = s1.nbirth_fixture(profile="realistic", qc_hold=(1.0, 2.0), rtg_hold=(2.0, 5.0))
        metrics["Sim/Timing/QcCycleMinS"] = 48
        metrics["Sim/Timing/QcCycleMaxS"] = 132
        self.assertEqual(s1.timings_from_nbirth(metrics)["qc_hold"], (48.0, 132.0))
        for partial, missing in (
            ("Sim/Timing/QcCycleMinS", "Sim/Timing/QcCycleMaxS"),
            ("Sim/Timing/QcCycleMaxS", "Sim/Timing/QcCycleMinS"),
        ):
            broken = dict(metrics)
            del broken[missing]
            self.assertIn(partial, broken)
            with self.assertRaisesRegex(ValueError, missing):
                s1.timings_from_nbirth(broken)
        new_only = dict(metrics)
        del new_only["Sim/Timing/QcHoldMinS"]
        del new_only["Sim/Timing/QcHoldMaxS"]
        self.assertEqual(s1.timings_from_nbirth(new_only)["qc_hold"], (48.0, 132.0))
        legacy = dict(metrics)
        del legacy["Sim/Timing/QcCycleMinS"]
        del legacy["Sim/Timing/QcCycleMaxS"]
        self.assertEqual(s1.timings_from_nbirth(legacy)["qc_hold"], (1.0, 2.0))

    def test_timings_from_nbirth_require_rtg_positioning(self):
        """F1: RtgPositioningS is required (tcl-002.4), not defaulted to 0."""
        metrics = s1.nbirth_fixture(
            profile="fast", qc_hold=(2.0, 5.0), rtg_hold=(2.0, 5.0),
            include_positioning=False,
        )
        with self.assertRaisesRegex(
            ValueError, "missing required metric Sim/Timing/RtgPositioningS",
        ):
            s1.timings_from_nbirth(metrics)
        with self.assertRaisesRegex(ValueError, "missing required metric Sim/Timing/RtgPositioningS"):
            s1.load_physical_bounds(s1.REPO_ROOT, nbirth=metrics, profile="fast", time_scale=10)
        metrics[s1.NBIRTH_POSITIONING] = None
        with self.assertRaisesRegex(ValueError, "missing required metric Sim/Timing/RtgPositioningS"):
            s1.timings_from_nbirth(metrics)
        metrics[s1.NBIRTH_POSITIONING] = "thirty"
        with self.assertRaisesRegex(ValueError, "RtgPositioningS is not a number"):
            s1.timings_from_nbirth(metrics)
        metrics[s1.NBIRTH_POSITIONING] = -1
        with self.assertRaisesRegex(ValueError, "RtgPositioningS must be >= 0"):
            s1.timings_from_nbirth(metrics)
        metrics[s1.NBIRTH_POSITIONING] = 0
        self.assertEqual(s1.timings_from_nbirth(metrics)["rtg_positioning_s"], 0.0)

    def test_step_3d_excludes_the_command_start_gap(self):
        """CI run 43977160552: pick 26.900, TT start 27.500, transfer 56.000.

        Chaining from the QC pick would be 29.1 s, which failed the earlier
        28.704 s drive-only bound. The D-152 bound is the drive from TT
        leg_started plus the QC cycle maximum (33.704 s in this fixture).
        """
        c = s1.StepResult("3c", "QC pick", "simulator", [], passed=True)
        s1.record_sim_time(c, sim_execution(
            "container_picked_up", "2026-10-25T00:00:26.900000+00:00",
        ))
        d = s1.StepResult("3d", "H1", "simulator", [], passed=True, wall_asserted=False)
        s1.record_sim_time(d, sim_execution(
            "leg_started", "2026-10-25T00:00:27.500000+00:00", 12, "TT02",
        ))
        s1.record_sim_time(d, sim_execution(
            "leg_completed", "2026-10-25T00:00:56+00:00", 11, "QC01",
        ))
        s1.apply_sim_time_assertions([c, d], self.bounds, tt_name="TT02")
        self.assertTrue(d.passed, d.error)
        self.assertAlmostEqual(d.sim_elapsed_s, 28.5, places=3)
        self.assertLessEqual(d.sim_elapsed_s, d.sim_bound_s)

    def test_step_3d_starts_at_tt_leg_started_when_qc_pick_arrives_first(self):
        """CI run 52141638030 attempt 1: QC01 container_picked_up before TT leg_started.

        Step 3d must start at the TT leg_started stamp even when the QC pick is
        recorded first. Counting from the pick includes the command-start gap
        (29.3 s), which failed the earlier 28.704 s drive-only bound; the D-152
        bound also includes the QC cycle maximum (33.704 s). Starting at TT
        leg_started gives 28.5 s.
        """
        c = s1.StepResult("3c", "QC pick", "simulator", [], passed=True)
        s1.record_sim_time(c, sim_execution(
            "leg_started", "2026-10-25T00:00:20+00:00", 11, "QC01",
        ))
        d = s1.StepResult("3d", "H1", "simulator", [], passed=True, wall_asserted=False)
        # Arrival order: QC pick first, then TT leg_started. Pick stamp is earlier.
        s1.record_sim_time(d, sim_execution(
            "container_picked_up", "2026-10-25T00:00:26.700000+00:00", 11, "QC01",
        ))
        s1.record_sim_time(d, sim_execution(
            "leg_started", "2026-10-25T00:00:27.500000+00:00", 12, "TT02",
        ))
        s1.record_sim_time(d, sim_execution(
            "container_transferred", "2026-10-25T00:00:56+00:00", 11, "QC01",
        ))
        s1.record_sim_time(d, sim_execution(
            "leg_completed", "2026-10-25T00:00:56+00:00", 11, "QC01",
        ))
        s1.apply_sim_time_assertions([c, d], self.bounds, tt_name="TT02")
        self.assertAlmostEqual(d.sim_elapsed_s, 28.5, places=3)
        self.assertAlmostEqual(d.sim_bound_s, 33.704, places=3)
        self.assertTrue(d.passed, d.error)
        self.assertLessEqual(d.sim_elapsed_s, d.sim_bound_s)

    def test_sim_time_within_bound_passes(self):

        c = s1.StepResult("3c", "QC pick", "simulator", [], elapsed_s=0.51, limit_s=5, passed=True)
        s1.record_sim_time(c, sim_execution("container_picked_up", "2026-10-25T00:00:00+00:00"))
        d = s1.StepResult(
            "3d", "H1", "simulator", [], elapsed_s=2.52, limit_s=32.87,
            passed=True, wall_asserted=False,
        )
        s1.record_sim_time(d, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 12, "TT02"))
        s1.record_sim_time(d, sim_execution(
            "leg_completed", "2026-10-25T00:00:28.500000+00:00", 11, "QC01",
        ))
        s1.apply_sim_time_assertions([c, d], self.bounds, tt_name="TT02")
        self.assertTrue(d.passed, d.error)
        self.assertAlmostEqual(d.sim_elapsed_s, 28.5, places=3)
        self.assertTrue(any("D-050 sim time 28.5 s / bound 33.704 s" in x for x in d.checks))

    def test_sim_time_over_the_bound_fails(self):
        c = s1.StepResult("3c", "QC pick", "simulator", [], passed=True)
        s1.record_sim_time(c, sim_execution("container_picked_up", "2026-10-25T00:00:00+00:00"))
        d = s1.StepResult("3d", "H1", "simulator", [], passed=True, wall_asserted=False)
        s1.record_sim_time(d, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 12, "TT02"))
        s1.record_sim_time(d, sim_execution(
            "leg_completed", "2026-10-25T00:00:40+00:00", 11, "QC01",
        ))
        s1.apply_sim_time_assertions([c, d], self.bounds, tt_name="TT02")
        self.assertFalse(d.passed)
        self.assertIn("sim time exceeds layout bound", d.error)
        self.assertIn("40 s", d.error)
        self.assertIn("33.704 s", d.error)

    def test_step_4_assertion_uses_the_block_drive_plus_hold(self):
        d = s1.StepResult("3d", "H1", "simulator", [], passed=True)
        s1.record_sim_time(d, sim_execution(
            "leg_completed", "2026-10-25T00:00:28.500000+00:00", 11, "QC01",
        ))
        four = s1.StepResult("4", "H2", "oes-dispatch", [], passed=True, wall_asserted=False)
        s1.record_sim_time(four, sim_execution(
            "leg_started", "2026-10-25T00:00:28.500000+00:00", 13, "RTG01",
        ))
        s1.record_sim_time(four, sim_execution(
            "container_dropped", "2026-10-25T00:00:50.300000+00:00", 13, "RTG01",
        ))
        s1.apply_sim_time_assertions([d, four], self.bounds)
        self.assertTrue(four.passed, four.error)
        self.assertAlmostEqual(four.sim_elapsed_s, 21.8, places=3)
        self.assertAlmostEqual(four.sim_bound_s, 24.936, places=3)

    def test_step_4_bound_absorbs_dispatch_latency(self):
        """A 25 s sim (2.5 s wall at x10) dispatch delay is not a layout fail."""
        d = s1.StepResult("3d", "H1", "simulator", [], passed=True)
        s1.record_sim_time(d, sim_execution(
            "leg_completed", "2026-10-25T00:00:28.500000+00:00", 11, "QC01",
        ))
        four = s1.StepResult("4", "H2", "oes-dispatch", [], passed=True, wall_asserted=False)
        s1.record_sim_time(four, sim_execution(
            "leg_started", "2026-10-25T00:00:53.500000+00:00", 13, "RTG01",
        ))
        s1.record_sim_time(four, sim_execution(
            "container_dropped", "2026-10-25T00:00:58.600000+00:00", 13, "RTG01",
        ))
        s1.apply_sim_time_assertions([d, four], self.bounds)
        self.assertTrue(four.passed, four.error)
        self.assertAlmostEqual(four.sim_elapsed_s, 30.1, places=3)
        # max(19.936, 25 + 0.2 + 0) + 5 = 30.2: the RTG picks one tick after
        # leg_started, so the 2-tick arrival slack leaves one tick of margin
        # (F2; with one tick this case measured exactly at the bound).
        self.assertAlmostEqual(four.sim_bound_s, 30.2, places=3)
        self.assertIn("(RTG leg_started - H1) 25 s + 2 ticks (0.2 s)", four.sim_bound_formula)

    def test_step_4_dispatch_wall_over_the_limit_fails(self):
        four = s1.StepResult(
            "4", "H2", "oes-dispatch", ["leg_dispatched(leg 3, RTG01)"],
            passed=True, wall_asserted=False,
            dispatch_wall_s=5.2, dispatch_limit_s=5.0,
        )
        s1.apply_dispatch_wall_assertion(four)
        self.assertFalse(four.passed)
        self.assertIn("dispatch reaction exceeds 5 s wall-clock limit", four.error)

    def test_step_4_dispatch_wall_within_the_limit_is_logged(self):
        four = s1.StepResult(
            "4", "H2", "oes-dispatch", ["leg_dispatched(leg 3, RTG01)"],
            passed=True, wall_asserted=False,
            dispatch_wall_s=0.35, dispatch_limit_s=5.0,
        )
        s1.apply_dispatch_wall_assertion(four)
        self.assertTrue(four.passed, four.error)
        self.assertTrue(any("dispatch reaction 0.35 s / wall limit 5 s" in c for c in four.checks))

    def test_markdown_includes_sim_columns_and_physical_summary(self):
        ok = s1.StepResult(
            "3d", "H1", "simulator", ["x"], passed=True, elapsed_s=2.522,
            limit_s=32.87, wall_asserted=False, sim_bound_s=33.704,
        )
        s1.record_sim_time(ok, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 12, "TT02"))
        s1.record_sim_time(ok, sim_execution(
            "leg_completed", "2026-10-25T00:00:28.500000+00:00", 11, "QC01",
        ))
        # record_sim_time is last-wins for last_sim_at; first then last as in production.
        md = s1.render_markdown([ok], [])
        self.assertIn("| Wall (s) | Wall limit (s) | Sim (s) | Sim bound (s) |", md)
        self.assertIn("| 3d H1 | PASS | 2.522 | safety 32.87 | 28.5 | 33.704 |", md)
        self.assertIn(
            "Worst step (wall-clock): 3d H1 2.522 s / safety wait 32.87 s (not asserted); sim time 28.5 s.",
            md,
        )
        self.assertIn("Physical steps (D-050, sim time vs layout bound): 3d 28.5 / 33.704 s.", md)


class NbirthAndTickTests(unittest.TestCase):
    def test_sparkplug_roundtrip_holds(self):
        from sparkplug_codec import decode_payload, encode_payload, metrics_by_name

        payload = encode_payload([
            {"name": "Sim/Timing/QcHoldMinS", "type": "Int64", "value": 2},
            {"name": "Sim/Timing/QcHoldMaxS", "type": "Int64", "value": 5},
            {"name": "Sim/Timing/RtgHoldMinS", "type": "Int64", "value": 2},
            {"name": "Sim/Timing/RtgHoldMaxS", "type": "Int64", "value": 5},
            {"name": "Sim/Timing/RtgPositioningS", "type": "Int64", "value": 30},
            {"name": "Sim/FixedStepMs", "type": "Int64", "value": 100},
            {"name": "Sim/Timing/Profile", "type": "String", "value": "fast"},
            {"name": "Sim/TimeScale", "type": "Double", "value": 10.0},
        ], timestamp_ms=1)
        metrics = metrics_by_name(decode_payload(payload))
        timings = s1.timings_from_nbirth(metrics)
        self.assertEqual(timings["qc_hold"], (2.0, 5.0))
        self.assertEqual(timings["rtg_hold"], (2.0, 5.0))
        self.assertEqual(timings["rtg_positioning_s"], 30.0)
        self.assertEqual(timings["step_ms"], 100)
        self.assertEqual(timings["profile"], "fast")
        self.assertEqual(timings["time_scale"], 10.0)

    def test_parse_fixed_step_ms_prefers_env_then_simclock(self):
        self.assertEqual(
            s1.parse_fixed_step_ms("", "const DEFAULT_STEP_MS := 100", env={}),
            100,
        )
        self.assertEqual(
            s1.parse_fixed_step_ms("", "const DEFAULT_STEP_MS := 100", env={"SIMULATOR_FIXED_STEP_MS": "200"}),
            200,
        )


class OneBoxLandingSlotTests(unittest.TestCase):
    """#150 m-2: the runner's end check that the 1-box world landed at BLOCK01.5.1.01 (D-121)."""

    def test_expected_slot_is_the_d121_slot(self):
        self.assertEqual(s1.ONE_BOX_LANDING_SLOT, "BLOCK01.5.1.01")

    def test_landed_in_the_d121_slot_passes(self):
        rows = [{"box": "QZXU0000001", "status": "AtYard", "slot": "BLOCK01.5.1.01", "occupied": True}]
        self.assertEqual(s1.landing_slot_error(rows), "")

    def test_landed_in_the_old_slot_fails(self):
        rows = [{"box": "QZXU0000001", "status": "AtYard", "slot": "BLOCK01.7.1.01", "occupied": True}]
        error = s1.landing_slot_error(rows)
        self.assertIn("BLOCK01.7.1.01", error)
        self.assertIn("BLOCK01.5.1.01", error)

    def test_not_landed_or_not_occupied_or_not_one_box_fails(self):
        self.assertTrue(s1.landing_slot_error([{"slot": None, "occupied": False}]))
        self.assertTrue(s1.landing_slot_error([{"slot": "BLOCK01.5.1.01", "occupied": False}]))
        self.assertTrue(s1.landing_slot_error([]))
        self.assertTrue(s1.landing_slot_error([{"slot": "BLOCK01.5.1.01", "occupied": True}] * 2))
        self.assertTrue(s1.landing_slot_error(None))

    def test_parse_landing_output(self):
        out = 'some django banner\nS1_LANDING [{"slot": "BLOCK01.5.1.01", "occupied": true}]\n'
        self.assertEqual(s1.parse_landing_output(out), [{"slot": "BLOCK01.5.1.01", "occupied": True}])
        self.assertIsNone(s1.parse_landing_output("no line"))
        self.assertIsNone(s1.parse_landing_output("S1_LANDING not json"))

    def test_probe_is_read_only(self):
        for word in (".save(", ".delete(", ".update(", ".create("):
            self.assertNotIn(word, s1.LANDING_PROBE)

    PASSED_BLOCK_CHECK = [{"che": "RTG01", "status": "applied", "block_check": "BLOCK01=BLOCK01"}]

    def _end_step(self, rows, include_step4=True, block_rows=PASSED_BLOCK_CHECK):
        from types import SimpleNamespace
        from unittest import mock
        run = s1.SliceRun.__new__(s1.SliceRun)
        run.args = SimpleNamespace(include_step4=include_step4, step_limit=0.01, quiet_period=0.0)
        run.compose = ["docker", "compose"]
        run.results = []
        run.stream = SimpleNamespace(next_message=lambda deadline: None, leg_seq={})
        run.oes_order_id = 1
        run.oes = SimpleNamespace(request=lambda *a, **k: (200, {"status": "complete" if include_step4 else "in_progress"}))
        out = "" if rows is None else "S1_LANDING " + json.dumps(rows) + "\n"
        block_out = "" if block_rows is None else "S1_BLOCK_CHECK " + json.dumps(block_rows) + "\n"

        def fake_run(command, input=None, **kwargs):
            text = block_out if input == s1.BLOCK_CHECK_PROBE else out
            return SimpleNamespace(returncode=0, stdout=text, stderr="")

        with mock.patch.object(s1.subprocess, "run", side_effect=fake_run) as patched:
            run.final_checks()
        return run.results[-1], patched

    def test_end_check_passes_when_the_box_landed_at_5_1(self):
        step, patched = self._end_step([{"box": "B", "status": "AtYard", "slot": "BLOCK01.5.1.01", "occupied": True}])
        self.assertTrue(step.passed, step.error)
        landing, block = patched.call_args_list
        self.assertEqual(landing.kwargs.get("input"), s1.LANDING_PROBE)
        self.assertIn("exec", landing.args[0])
        self.assertIn("minitos", landing.args[0])
        self.assertEqual(block.kwargs.get("input"), s1.BLOCK_CHECK_PROBE)
        self.assertIn("terminal-oes", block.args[0])

    def test_end_check_fails_without_the_recorded_block_check(self):
        """D-128 B: a landed box whose RTG started result has no BlockCheck fails the run."""
        landed = [{"box": "B", "status": "AtYard", "slot": "BLOCK01.5.1.01", "occupied": True}]
        step, _ = self._end_step(landed, block_rows=[{"che": "RTG01", "status": "applied", "block_check": None}])
        self.assertFalse(step.passed)
        self.assertIn("Command/Result/BlockCheck", step.error)
        step, _ = self._end_step(landed, block_rows=None)
        self.assertFalse(step.passed)
        self.assertIn("block check not read", step.error)

    def test_end_check_fails_when_the_box_landed_elsewhere(self):
        step, _ = self._end_step([{"box": "B", "status": "AtYard", "slot": "BLOCK01.7.1.01", "occupied": True}])
        self.assertFalse(step.passed)
        self.assertIn("BLOCK01.7.1.01", step.error)

    def test_end_check_fails_when_the_probe_printed_nothing(self):
        step, _ = self._end_step(None)
        self.assertFalse(step.passed)
        self.assertIn("not read", step.error)

    def test_without_step4_the_box_is_not_in_the_yard_yet(self):
        step, patched = self._end_step([{"slot": "BLOCK01.7.1.01"}], include_step4=False)
        self.assertTrue(step.passed, step.error)
        patched.assert_not_called()


class BlockCheckProbeTests(unittest.TestCase):
    """D-128 B: the runner's end check that the RTG started result recorded the passed block check."""

    def test_expected_value_and_metric(self):
        self.assertEqual(s1.ONE_BOX_BLOCK_CHECK, "BLOCK01=BLOCK01")
        self.assertEqual(s1.BLOCK_CHECK_METRIC, "Command/Result/BlockCheck")

    def test_recorded_pass_is_ok(self):
        rows = [{"che": "RTG01", "status": "applied", "block_check": "BLOCK01=BLOCK01"}]
        self.assertEqual(s1.block_check_error(rows), "")

    def test_missing_or_wrong_value_fails(self):
        error = s1.block_check_error([{"che": "RTG01", "status": "applied", "block_check": None}])
        self.assertIn("Command/Result/BlockCheck", error)
        self.assertIn("BLOCK01=BLOCK01", error)
        self.assertTrue(s1.block_check_error([{"che": "RTG01", "status": "applied", "block_check": "BLOCK01=BLOCK02"}]))
        self.assertTrue(s1.block_check_error([{"che": "RTG01", "status": "rejected", "block_check": "BLOCK01=BLOCK01"}]))
        self.assertTrue(s1.block_check_error([]))
        self.assertTrue(s1.block_check_error([{"che": "RTG01", "status": "applied", "block_check": "BLOCK01=BLOCK01"}] * 2))
        self.assertTrue(s1.block_check_error(None))

    def test_parse_block_check_output(self):
        out = 'banner\nS1_BLOCK_CHECK [{"che": "RTG01", "block_check": "BLOCK01=BLOCK01"}]\n'
        self.assertEqual(s1.parse_block_check_output(out), [{"che": "RTG01", "block_check": "BLOCK01=BLOCK01"}])
        self.assertIsNone(s1.parse_block_check_output("no line"))
        self.assertIsNone(s1.parse_block_check_output("S1_BLOCK_CHECK not json"))

    def test_probe_is_read_only(self):
        for word in (".save(", ".delete(", ".update(", ".create("):
            self.assertNotIn(word, s1.BLOCK_CHECK_PROBE)


if __name__ == "__main__":
    unittest.main()


class Slice0EquipmentStateMessagesTest(unittest.TestCase):
    """Slice 0 (K12): the new per-CHE state events are not s1-slice step events."""

    def test_equipment_state_changed_is_outside_relevant(self):
        stream = s1.EventStream()
        message = s1.UnsMessage(
            "scms/v2/e/s/oes/equipment/1/state-changed",
            {"schema": "scms.equipment.state_changed.v1", "data": {"che_id": 1, "state": "waiting_for_tt"}},
            time.monotonic(),
        )
        self.assertFalse(stream.relevant(message))
        stream.order_id = 1
        self.assertFalse(stream.relevant(message))


class D016RerunComparisonTests(unittest.TestCase):
    TT_START = "leg_started(leg 2, TT02)"
    PICK = "container_picked_up(leg 1, QC01)"
    TRANSFER = "container_transferred(QC01->TT02)"
    COMPLETE = "leg_completed(leg 1, QC01)"
    STEP4 = [
        "leg_dispatched(leg 3, RTG01)",
        "leg_started(leg 3, RTG01)",
        "container_transferred(TT02->RTG01)",
        "leg_completed(leg 2, TT02)",
        "container_dropped(leg 3, RTG01)",
        "leg_completed(leg 3, RTG01)",
    ]

    def setUp(self):
        self.first = {
            "3c": ["leg_started(leg 1, QC01)"],
            "3d": [self.TT_START, self.PICK, self.TRANSFER, self.COMPLETE],
            "4": list(self.STEP4),
        }

    def compare(self, current):
        import argparse
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s1_slice.json"
            path.write_text(json.dumps({
                "steps": [{"step": k, "observed": v} for k, v in self.first.items()],
            }))
            run = s1.SliceRun.__new__(s1.SliceRun)
            run.args = argparse.Namespace(compare_with=str(path), step_limit=5)
            run.results = [
                s1.StepResult(k, k, "simulator", [], observed=list(v), passed=True)
                for k, v in current.items()
            ]
            run.compare_with_previous()
            return run.results[-1]

    def test_swapped_tt_start_and_qc_pick_in_step_3d_match(self):
        """The first run saw the TT start first; the rerun saw the QC pick first."""
        current = dict(self.first)
        current["3d"] = [self.PICK, self.TT_START, self.TRANSFER, self.COMPLETE]
        result = self.compare(current)
        self.assertTrue(result.passed, result.error)

    def test_ci_order_qc_pick_first_then_tt_start_matches(self):
        """CI failure order: the first run saw the QC pick first; the rerun saw the TT start first."""
        self.first["3d"] = [self.PICK, self.TT_START, self.TRANSFER, self.COMPLETE]
        current = dict(self.first)
        current["3d"] = [self.TT_START, self.PICK, self.TRANSFER, self.COMPLETE]
        result = self.compare(current)
        self.assertTrue(result.passed, result.error)

    def test_rerun_comparison_keeps_recorded_arrival_order(self):
        self.first["3d"] = [self.PICK, self.TT_START, self.TRANSFER, self.COMPLETE]
        current = dict(self.first)
        current["3d"] = [self.TT_START, self.PICK, self.TRANSFER, self.COMPLETE]
        before_first = list(self.first["3d"])
        import argparse
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s1_slice.json"
            path.write_text(json.dumps({
                "steps": [{"step": k, "observed": v} for k, v in self.first.items()],
            }))
            run = s1.SliceRun.__new__(s1.SliceRun)
            run.args = argparse.Namespace(compare_with=str(path), step_limit=5)
            run.results = [
                s1.StepResult(k, k, "simulator", [], observed=list(v), passed=True)
                for k, v in current.items()
            ]
            recorded = [list(r.observed) for r in run.results]
            run.compare_with_previous()
            self.assertTrue(run.results[-1].passed, run.results[-1].error)
            self.assertEqual([list(r.observed) for r in run.results[:-1]], recorded)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["steps"][1]["observed"], before_first)

    def test_comparator_does_not_reorder_an_incomplete_group(self):
        incomplete = [self.PICK, self.TRANSFER, self.COMPLETE]
        self.assertEqual(s1.rerun_comparison_sequence("3d", incomplete), incomplete)
        extra = [self.PICK, self.TT_START, self.TRANSFER, self.COMPLETE, self.COMPLETE]
        self.assertEqual(s1.rerun_comparison_sequence("3d", extra), extra)
        not_strings = [self.PICK, None, self.TRANSFER, self.COMPLETE]
        self.assertEqual(s1.rerun_comparison_sequence("3d", not_strings), not_strings)
        wrong_pair = [self.TRANSFER, self.PICK, self.TT_START, self.COMPLETE]
        self.assertEqual(s1.rerun_comparison_sequence("3d", wrong_pair), wrong_pair)

    def test_matcher_accepts_descriptions_produced_by_describe(self):
        expectations = None
        for plan_step, _title, _trigger, items in s1.s1_plan(include_step4=True):
            if plan_step == "3d":
                expectations = items
                break
        self.assertIsNotNone(expectations)
        group = [item for item in expectations if item.unordered_group == "d135_pick_and_tt_start"]
        self.assertEqual(len(group), 2)
        messages = [
            s1.UnsMessage(
                "scms/v2/e/s/execution",
                {"schema": "scms.execution.event.v1", "data": {"event": "leg_started", "leg_id": 20, "che_name": "TT02"}},
                0.0,
            ),
            s1.UnsMessage(
                "scms/v2/e/s/execution",
                {"schema": "scms.execution.event.v1", "data": {"event": "container_picked_up", "leg_id": 10, "che_name": "QC01"}},
                0.0,
            ),
        ]
        leg_seq = {20: 2, 10: 1}
        described = [message.describe(leg_seq) for message in messages]
        self.assertEqual(described, [self.TT_START, self.PICK])
        for expect, text in zip(group, described):
            self.assertTrue(s1._observed_matches_expect(expect, text), (expect.label(), text))
        swapped = [described[1], described[0], self.TRANSFER, self.COMPLETE]
        self.assertEqual(
            s1.rerun_comparison_sequence("3d", swapped),
            sorted(swapped[:2]) + swapped[2:],
        )


    def test_identical_rerun_matches(self):
        result = self.compare(self.first)
        self.assertTrue(result.passed, result.error)

    def test_transfer_before_pickup_in_step_3d_still_fails(self):
        current = dict(self.first)
        current["3d"] = [self.TRANSFER, self.PICK, self.TT_START, self.COMPLETE]
        result = self.compare(current)
        self.assertFalse(result.passed)
        self.assertIn("step 3d:", result.error)

    def test_swapped_step_4_events_still_fail(self):
        current = dict(self.first)
        step4 = list(self.STEP4)
        step4[2], step4[3] = step4[3], step4[2]
        current["4"] = step4
        result = self.compare(current)
        self.assertFalse(result.passed)
        self.assertIn("step 4:", result.error)

    def test_different_or_missing_step_3d_event_still_fails(self):
        for changed in (
            [self.PICK, "leg_started(leg 2, TT01)", self.TRANSFER, self.COMPLETE],
            [self.PICK, self.TRANSFER, self.COMPLETE],
            [self.PICK, self.PICK, self.TRANSFER, self.COMPLETE],
            [self.TT_START, self.PICK, self.COMPLETE, self.TRANSFER],
        ):
            with self.subTest(changed=changed):
                current = dict(self.first)
                current["3d"] = changed
                result = self.compare(current)
                self.assertFalse(result.passed)
                self.assertIn("step 3d:", result.error)

    def test_missing_step_still_fails(self):
        current = {k: v for k, v in self.first.items() if k != "3d"}
        result = self.compare(current)
        self.assertFalse(result.passed)
        self.assertIn("step 3d:", result.error)

    def test_step_4_does_not_allow_the_step_3d_swap(self):
        self.first["4"] = [self.TT_START, self.PICK]
        current = dict(self.first)
        current["4"] = [self.PICK, self.TT_START]
        result = self.compare(current)
        self.assertFalse(result.passed)
        self.assertIn("step 4:", result.error)


class Step3dQcGeometryBoundTests(unittest.TestCase):
    """S7 / Rabbid follow-up: derive step 3d bound from dispatched qc_geometry."""

    def setUp(self):
        self.realistic_bounds = s1.load_physical_bounds(
            s1.REPO_ROOT,
            nbirth=s1.nbirth_fixture(
                profile="realistic", qc_hold=(48.0, 132.0), rtg_hold=(24.0, 70.0),
                positioning_s=30.0,
            ),
            profile="realistic",
            time_scale=10,
        )
        self.fast_bounds = s1.load_physical_bounds(
            s1.REPO_ROOT,
            nbirth=s1.nbirth_fixture(
                profile="fast", qc_hold=(3.0, 4.0), rtg_hold=(2.0, 3.0),
                positioning_s=1.0,
            ),
            profile="fast",
            time_scale=10,
        )
        self.row06_tier82 = {
            "source": "vessel_slot",
            "pick_height_m": 16.59,
            "trolley_offset_m": 40.85,
            "below_deck": False,
            "obstacle_height_m": 32.13,
            "lift_empty_m_per_min": 0.0,
            "lift_laden_m_per_min": 0.0,
        }

    def test_qc_cycle_bound_realistic_matches_s7_ideal(self):
        self.assertAlmostEqual(
            s1.qc_cycle_bound_s(self.row06_tier82, profile="realistic"),
            99.3,
            places=1,
        )
        # With lift-speed overrides at 60 m/min -> 142.4 s.
        slow = dict(self.row06_tier82, lift_empty_m_per_min=60.0, lift_laden_m_per_min=60.0)
        self.assertAlmostEqual(s1.qc_cycle_bound_s(slow, profile="realistic"), 142.4, places=1)
        # Deep slot exceeding fixed 132 s QcCycleMaxS reference -> bound adapts above 132 s.
        deep = {
            "source": "vessel_slot",
            "pick_height_m": -18.0,
            "trolley_offset_m": 75.0,
            "below_deck": True,
            "obstacle_height_m": 14.0,
            "lift_empty_m_per_min": 0.0,
            "lift_laden_m_per_min": 0.0,
        }
        deep_cycle = s1.qc_cycle_bound_s(deep, profile="realistic")
        self.assertGreater(deep_cycle, 132.0)
        drive_s, _, _ = self.realistic_bounds.tt_drive_to_qc_s("TT02")
        self.assertAlmostEqual(
            self.realistic_bounds.bound_3d_s("TT02", qc_geometry=deep),
            drive_s + deep_cycle + self.realistic_bounds.slack_s,
            places=5,
        )

    def test_qc_cycle_bound_fast_ignores_lift_overrides(self):
        fast_default = s1.qc_cycle_bound_s(self.row06_tier82, profile="fast")
        slow = dict(self.row06_tier82, lift_empty_m_per_min=30.0, lift_laden_m_per_min=30.0)
        self.assertEqual(s1.qc_cycle_bound_s(slow, profile="fast"), fast_default)
        # Fast deck cycle: 8 phases (including landing) at >= 0.2 s, trolley 40.85/100=0.5 s each -> ~2.6 s.
        self.assertGreaterEqual(fast_default, 2.0)
        self.assertLessEqual(fast_default, 4.0)

    def test_fallback_geometry_uses_placeholder_cycle_and_malformed_uses_nbirth(self):
        fb = {
            "source": "fallback",
            "pick_height_m": 18.1,
            "trolley_offset_m": 45.0,
            "below_deck": None,
            "obstacle_height_m": 18.1,
            "lift_empty_m_per_min": 0.0,
            "lift_laden_m_per_min": 0.0,
        }
        self.assertAlmostEqual(s1.qc_cycle_bound_s(fb, profile="realistic"), 70.3, places=1)
        # Malformed geometry falls back to NBIRTH QcCycleMaxS.
        self.assertIsNone(s1.qc_cycle_bound_s({"source": "vessel_slot", "pick_height_m": None}, profile="realistic"))
        self.assertEqual(
            self.realistic_bounds.bound_3d_s("TT02", qc_geometry={"source": "vessel_slot", "pick_height_m": None}),
            self.realistic_bounds.bound_3d_s("TT02"),
        )

    def test_formula_3d_and_apply_sim_time_assertions_use_qc_geometry(self):
        formula = self.realistic_bounds.formula_3d("TT02", qc_geometry=self.row06_tier82)
        self.assertIn("99.3 s", formula)
        self.assertIn("qc_geometry", formula)

        c = s1.StepResult("3c", "QC pick", "simulator", [], passed=True)
        s1.record_sim_time(c, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 11, "QC01"))
        d = s1.StepResult("3d", "H1", "simulator", [], passed=True, wall_asserted=False)
        s1.record_sim_time(d, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 12, "TT02"))
        # Elapsed 120 s: within 28.504 + 99.3 + 0.2 = 128.004 s.
        s1.record_sim_time(d, sim_execution("leg_completed", "2026-10-25T00:02:00+00:00", 11, "QC01"))
        s1.apply_sim_time_assertions([c, d], self.realistic_bounds, tt_name="TT02", qc_geometry=self.row06_tier82)
        self.assertTrue(d.passed, d.error)
        self.assertAlmostEqual(d.sim_bound_s, round(28.50438562747845 + 99.3 + 0.2, 3), places=3)

    def test_slice_run_captures_qc_geometry_from_leg1_leg_started(self):
        args = s1.parse_args([])
        run = s1.SliceRun(args)
        run.validator = None
        run.stream.leg_seq[11] = 1
        msg = s1.UnsMessage(
            topic="enterprise/site/execution/event",
            payload={
                "schema": "scms.execution.event.v1",
                "data": {
                    "event": "leg_started",
                    "leg_id": 11,
                    "che_name": "QC01",
                    "qc_geometry": self.row06_tier82,
                },
            },
            received_at=0.0,
        )
        run.on_message(msg)
        self.assertEqual(run.qc_geometry, self.row06_tier82)

    def test_write_reports_preserves_qc_geometry_bound_and_records_d050_reference(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            args = s1.parse_args(["--report-dir", tmp])
            c = s1.StepResult("3c", "QC pick", "simulator", [], passed=True)
            s1.record_sim_time(c, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 11, "QC01"))
            d = s1.StepResult("3d", "H1", "simulator", [], passed=True, wall_asserted=False)
            s1.record_sim_time(d, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 12, "TT02"))
            s1.record_sim_time(d, sim_execution("leg_completed", "2026-10-25T00:02:00+00:00", 11, "QC01"))

            # First pass (end of run), then write_reports pass (report path).
            s1.apply_sim_time_assertions(
                [c, d], self.realistic_bounds, tt_name="TT02", qc_geometry=self.row06_tier82,
            )
            passed = s1.write_reports(
                args, [c, d], [], None,
                bounds=self.realistic_bounds, tt_name="TT02", qc_geometry=self.row06_tier82,
            )
            self.assertTrue(passed, d.error)
            geom_bound = round(28.50438562747845 + 99.3 + 0.2, 3)
            self.assertAlmostEqual(d.sim_bound_s, geom_bound, places=3)
            payload = json.loads((Path(tmp) / "s1_slice.json").read_text())
            step_3d = [st for st in payload["steps"] if st["step"] == "3d"][0]
            self.assertAlmostEqual(step_3d["sim_bound_s"], geom_bound, places=3)
            geom_checks = [ch for ch in d.checks if "from dispatched qc_geometry" in ch]
            ref_checks = [ch for ch in d.checks if ch.startswith("D-050 reference")]
            self.assertEqual(len(geom_checks), 1, d.checks)
            self.assertEqual(len(ref_checks), 1, d.checks)

    def test_write_reports_deep_slot_exceeding_d050_reference_passes_and_notes_reference(self):
        import json
        import tempfile
        from pathlib import Path

        # Slow deep-hold move whose geometry-derived bound exceeds QcCycleMaxS (132 s).
        deep_slow = {
            "source": "vessel_slot",
            "pick_height_m": -13.91,
            "trolley_offset_m": 68.35,
            "below_deck": True,
            "coaming_top_m": 14.0,
            "neighbour_top_m": 14.0,
            "obstacle_height_m": 14.0,
            "lift_empty_m_per_min": 60.0,
            "lift_laden_m_per_min": 60.0,
        }
        deep_cycle = s1.qc_cycle_bound_s(deep_slow, profile="realistic")
        self.assertGreater(deep_cycle, 132.0)
        geom_bound = round(28.50438562747845 + deep_cycle + 0.2, 3)
        ref_bound = round(28.50438562747845 + 132.0 + 0.2, 3)
        self.assertGreater(geom_bound, ref_bound)

        with tempfile.TemporaryDirectory() as tmp:
            args = s1.parse_args(["--report-dir", tmp])
            c = s1.StepResult("3c", "QC pick", "simulator", [], passed=True)
            s1.record_sim_time(c, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 11, "QC01"))
            d = s1.StepResult("3d", "H1", "simulator", [], passed=True, wall_asserted=False)
            s1.record_sim_time(d, sim_execution("leg_started", "2026-10-25T00:00:00+00:00", 12, "TT02"))
            # 165 s elapsed: above ref_bound (160.704 s), within geom_bound.
            s1.record_sim_time(d, sim_execution("leg_completed", "2026-10-25T00:02:45+00:00", 11, "QC01"))

            passed = s1.write_reports(
                args, [c, d], [], None,
                bounds=self.realistic_bounds, tt_name="TT02", qc_geometry=deep_slow,
            )
            self.assertTrue(passed, d.error)
            self.assertAlmostEqual(d.sim_bound_s, geom_bound, places=3)
            payload = json.loads((Path(tmp) / "s1_slice.json").read_text())
            step_3d = [st for st in payload["steps"] if st["step"] == "3d"][0]
            self.assertAlmostEqual(step_3d["sim_bound_s"], geom_bound, places=3)
            self.assertTrue(
                any("D-050 reference exceeded" in ch for ch in d.checks),
                d.checks,
            )

    def test_qc_cycle_bound_s_guards_overflow_range_negative_trolley_and_extreme_speeds(self):
        # Oversized, overflowing, negative trolley, negative obstacle -> None (fall back to QcCycleMaxS).
        for bad_patch in (
            {"pick_height_m": 1e9},
            {"trolley_offset_m": 1e9},
            {"obstacle_height_m": 1e9},
            {"obstacle_height_m": -3.0},
            {"pick_height_m": 10 ** 400},
            {"trolley_offset_m": -40.85},
        ):
            with self.subTest(bad_patch=bad_patch):
                geom = dict(self.row06_tier82, **bad_patch)
                self.assertIsNone(s1.qc_cycle_bound_s(geom, profile="realistic"))

        # Extreme lift speeds match Godot SpreaderModel.gd (0.01 m/s speed floor, 0.1 s phase floor).
        very_slow = dict(self.row06_tier82, lift_empty_m_per_min=0.3, lift_laden_m_per_min=0.3)
        self.assertAlmostEqual(s1.qc_cycle_bound_s(very_slow, profile="realistic"), 10121.0, places=1)
        subnormal = dict(self.row06_tier82, lift_empty_m_per_min=5e-324, lift_laden_m_per_min=5e-324)
        self.assertAlmostEqual(s1.qc_cycle_bound_s(subnormal, profile="realistic"), 10121.0, places=1)
        very_fast = dict(self.row06_tier82, lift_empty_m_per_min=1e20, lift_laden_m_per_min=1e20)
        self.assertAlmostEqual(s1.qc_cycle_bound_s(very_fast, profile="realistic"), 47.4, places=1)

    def test_slice_run_ignores_qc_geometry_on_non_leg1_leg_started(self):
        args = s1.parse_args([])
        run = s1.SliceRun(args)
        run.validator = None
        run.stream.leg_seq[11] = 1
        run.stream.leg_seq[12] = 2
        other_geom = dict(self.row06_tier82, pick_height_m=24.36)
        leg2_msg = s1.UnsMessage(
            topic="enterprise/site/execution/event",
            payload={
                "schema": "scms.execution.event.v1",
                "data": {
                    "event": "leg_started",
                    "leg_id": 12,
                    "che_name": "TT02",
                    "qc_geometry": other_geom,
                },
            },
            received_at=0.0,
        )
        run.on_message(leg2_msg)
        self.assertIsNone(run.qc_geometry)

        leg1_msg = s1.UnsMessage(
            topic="enterprise/site/execution/event",
            payload={
                "schema": "scms.execution.event.v1",
                "data": {
                    "event": "leg_started",
                    "leg_id": 11,
                    "che_name": "QC01",
                    "qc_geometry": self.row06_tier82,
                },
            },
            received_at=1.0,
        )
        run.on_message(leg1_msg)
        self.assertEqual(run.qc_geometry, self.row06_tier82)
        run.on_message(leg2_msg)
        self.assertEqual(run.qc_geometry, self.row06_tier82)
