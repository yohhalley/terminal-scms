"use strict";

// POL-5: berth plan opening week, "Go to visit" options and the minimum
// block size for very short visits (berth_plan_helpers.js).
const test = require("node:test");
const assert = require("node:assert/strict");

const helpers = require("./berth_plan_helpers.js");

const seedVisit = {
    id: 1, name: "V001", status: "Arrived", planned_berth: 7, planned_berth_name: "BERTH-01",
    berth_start_bollard: 103, berth_end_bollard: 108,
    eta: "2026-10-25T00:00:00Z", etd: "2026-10-25T00:03:00Z",
    vessel_name: "Demo Vessel", status_display: "Arrived",
};

function wallDay(date) { return helpers.isoDate(date); }

test("opens on the week (Monday) of the earliest visit not yet Departed", () => {
    const today = new Date(2026, 11, 1);
    const later = { ...seedVisit, id: 2, name: "V002", eta: "2026-11-20T08:00:00Z", etd: "2026-11-20T20:00:00Z" };
    const start = helpers.openingPlanStart([later, seedVisit], today, "UTC");
    // Sun 25 Oct 2026 belongs to the week starting Mon 19 Oct.
    assert.equal(wallDay(start), "2026-10-19");
    assert.equal(helpers.earliestActiveVisit([later, seedVisit]).name, "V001");
});

test("Departed visits are ignored; Complete visits still count", () => {
    const today = new Date(2026, 11, 1);
    const departed = { ...seedVisit, id: 3, name: "V000", status: "Departed", eta: "2026-09-01T00:00:00Z" };
    const complete = { ...seedVisit, id: 4, name: "V009", status: "Complete", eta: "2026-11-11T06:00:00Z" };
    assert.equal(wallDay(helpers.openingPlanStart([departed, complete], today, "UTC")), "2026-11-09");
    assert.equal(helpers.earliestActiveVisit([departed, seedVisit]).name, "V001");
});

test("falls back to today with no visits, only Departed visits, or no dates", () => {
    const today = new Date(2026, 11, 1, 15, 30);
    assert.equal(wallDay(helpers.openingPlanStart([], today, "UTC")), "2026-12-01");
    assert.equal(wallDay(helpers.openingPlanStart([{ ...seedVisit, status: "Departed" }], today, "UTC")), "2026-12-01");
    assert.equal(wallDay(helpers.openingPlanStart([{ ...seedVisit, eta: null, ata: null }], today, "UTC")), "2026-12-01");
    assert.equal(helpers.openingPlanStart(undefined, today, "UTC").getHours(), 0);
});

test("uses ATA without an ETA and prefers visits that have a planned berth", () => {
    const today = new Date(2026, 11, 1);
    const noBerthEarlier = { ...seedVisit, id: 5, name: "V005", planned_berth: null, eta: "2026-10-01T00:00:00Z" };
    assert.equal(helpers.earliestActiveVisit([noBerthEarlier, seedVisit]).name, "V001");
    const ataOnly = { ...seedVisit, id: 6, name: "V006", planned_berth: null, eta: null, ata: "2026-11-04T10:00:00Z" };
    assert.equal(wallDay(helpers.openingPlanStart([ataOnly], today, "UTC")), "2026-11-02");
});

test("the week is taken in the terminal zone, not the browser zone", () => {
    const today = new Date(2026, 11, 1);
    // Sun 25 Oct 23:30 UTC is already Mon 26 Oct 00:30 in Europe/Madrid (after the fall-back).
    const late = { ...seedVisit, eta: "2026-10-25T23:30:00Z" };
    assert.equal(wallDay(helpers.openingPlanStart([late], today, "UTC")), "2026-10-19");
    assert.equal(wallDay(helpers.openingPlanStart([late], today, "Europe/Madrid")), "2026-10-26");
    // An unknown zone falls back to UTC instead of throwing.
    assert.equal(wallDay(helpers.openingPlanStart([late], today, "Mars/Olympus")), "2026-10-19");
});

test("Go to visit lists every dated visit in time order with berth, time and a Departed mark", () => {
    const departed = { ...seedVisit, id: 3, name: "V000", status: "Departed", eta: "2026-09-01T06:00:00Z" };
    const undated = { ...seedVisit, id: 8, name: "V008", eta: null, ata: null };
    const options = helpers.gotoVisitOptions([seedVisit, undated, departed], "UTC", { 7: "BERTH-01" });
    assert.deepEqual(options.map((option) => option.label), [
        "V000 · BERTH-01 · Tue 01 Sep 06:00 (Departed)",
        "V001 · BERTH-01 · Sun 25 Oct 00:00",
    ]);
    assert.equal(options[1].weekStart, "2026-10-19");
    assert.equal(options[0].departed, true);
});

test("a 3-minute visit is drawn at least MIN_BLOCK_PX tall; the real span is reported", () => {
    const horizon = new Date(2026, 9, 19);
    const start = new Date(2026, 9, 25, 0, 0), end = new Date(2026, 9, 25, 0, 3);
    const span = helpers.blockSpan(start, end, horizon, 7);
    assert.equal(span.minimumApplied, true);
    assert.ok(Math.abs(span.heightPx - helpers.MIN_BLOCK_PX) < 1e-9);
    assert.ok(span.heightPx >= 30, "tall enough for the name and detail line");
    // The real 3 minutes is 0.25 px on a 7-day plan (120 px a day).
    assert.ok(Math.abs(span.realHeight * 7 * 120 / 100 - 0.25) < 1e-9);
    // Its top is still at its real start (6 days into the plan).
    assert.ok(Math.abs(span.top - 100 * 6 / 7) < 1e-9);
    // A wider plan keeps the same readable pixel height.
    assert.ok(Math.abs(helpers.blockSpan(start, end, horizon, 28).heightPx - helpers.MIN_BLOCK_PX) < 1e-9);
});

test("multi-hour visits stay proportional to the time scale", () => {
    const horizon = new Date(2026, 9, 19);
    const start = new Date(2026, 9, 20, 6, 0), end = new Date(2026, 9, 20, 18, 0);
    const span = helpers.blockSpan(start, end, horizon, 7);
    assert.equal(span.minimumApplied, false);
    assert.ok(Math.abs(span.height - 100 * 0.5 / 7) < 1e-9);
    assert.ok(Math.abs(span.heightPx - 60) < 1e-9);
    assert.ok(Math.abs(span.top - 100 * 1.25 / 7) < 1e-9);
    // Twice as long is twice as tall.
    const double = helpers.blockSpan(start, new Date(2026, 9, 21, 6, 0), horizon, 7);
    assert.ok(Math.abs(double.height - 2 * span.height) < 1e-9);
});

test("a grown short block at the end of the plan is pulled up to stay inside it", () => {
    const horizon = new Date(2026, 9, 19);
    const start = new Date(2026, 9, 25, 23, 58), end = new Date(2026, 9, 26, 0, 0);
    const span = helpers.blockSpan(start, end, horizon, 7);
    assert.equal(span.minimumApplied, true);
    assert.ok(span.top + span.height <= 100 + 1e-9);
});

test("the tooltip keeps the exact ETA/ETD and duration in the terminal zone", () => {
    const text = helpers.visitTooltip(seedVisit, "UTC");
    assert.match(text, /^V001 · Demo Vessel$/m);
    assert.match(text, /^ETA 2026-10-25 00:00 UTC$/m);
    assert.match(text, /^ETD 2026-10-25 00:03 UTC$/m);
    assert.match(text, /^Duration 3 min$/m);
    const madrid = helpers.visitTooltip(seedVisit, "Europe/Madrid");
    assert.match(madrid, /^ETA 2026-10-25 02:00 Europe\/Madrid$/m);
    assert.equal(helpers.durationLabel(new Date(0), new Date(12.5 * 3600000)), "12 h 30 min");
    assert.equal(helpers.durationLabel(new Date(0), new Date(2 * 3600000)), "2 h");
});
