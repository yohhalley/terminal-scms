"use strict";

// POL-6: manual ETD helpers and the editor flow of manual_etd.js, on a tiny fake DOM.
const test = require("node:test");
const assert = require("node:assert/strict");
const etd = require("./manual_etd.js");

const MADRID = "Europe/Madrid";

// ---- terminal wall time <-> ISO-8601 ----

test("wall time in UTC is the same instant", () => {
    assert.equal(etd.wallToIso("2026-10-25T12:00", "UTC"), "2026-10-25T12:00:00Z");
    assert.equal(etd.wallToIso("2026-10-25 12:00:30", "UTC"), "2026-10-25T12:00:30Z");
});

test("Europe/Madrid wall time converts with the winter and the summer offset", () => {
    assert.equal(etd.wallToIso("2026-12-02T09:30", MADRID), "2026-12-02T08:30:00Z"); // CET, +01:00
    assert.equal(etd.wallToIso("2026-07-01T09:30", MADRID), "2026-07-01T07:30:00Z"); // CEST, +02:00
    assert.equal(etd.wallToIso("2026-10-25T12:00", MADRID), "2026-10-25T11:00:00Z"); // after the fall-back
    assert.equal(etd.wallToIso("2026-10-24T12:00", MADRID), "2026-10-24T10:00:00Z"); // before it
});

test("a wall time that happens twice is the earlier instant; one that never happens moves forward", () => {
    // 25 Oct 2026: 03:00 CEST -> 02:00 CET, so 02:30 happens at 00:30Z and at 01:30Z.
    assert.equal(etd.wallToIso("2026-10-25T02:30", MADRID), "2026-10-25T00:30:00Z");
    // 29 Mar 2026: 02:00 CET -> 03:00 CEST, so 02:30 does not exist; it becomes 03:30 CEST.
    assert.equal(etd.wallToIso("2026-03-29T02:30", MADRID), "2026-03-29T01:30:00Z");
    assert.equal(etd.wallToIso("2026-03-29T01:59", MADRID), "2026-03-29T00:59:00Z");
    assert.equal(etd.wallToIso("2026-03-29T03:00", MADRID), "2026-03-29T01:00:00Z");
});

test("a zone without DST and a negative offset convert too", () => {
    assert.equal(etd.wallToIso("2026-11-03T05:00", "Etc/GMT+6"), "2026-11-03T11:00:00Z");
    assert.equal(etd.wallToIso("2026-11-03T05:00", "Asia/Kolkata"), "2026-11-02T23:30:00Z");
});

test("an unknown zone is treated as UTC; a bad wall time is null", () => {
    assert.equal(etd.wallToIso("2026-10-25T12:00", "Not/AZone"), "2026-10-25T12:00:00Z");
    for (const bad of ["", null, undefined, "2026-10-25", "2026-02-30T10:00", "2026-10-25T24:00", "2026-10-25T10:61", "tomorrow"]) {
        assert.equal(etd.wallToIso(bad, MADRID), null, String(bad));
    }
});

test("ISO-8601 shows as terminal wall time, with a Z or an offset in the input", () => {
    assert.equal(etd.isoToWall("2026-12-02T08:30:00Z", MADRID), "2026-12-02T09:30");
    assert.equal(etd.isoToWall("2026-07-01T09:30:00+02:00", MADRID), "2026-07-01T09:30");
    assert.equal(etd.isoToWall("2026-10-25T00:30:00Z", MADRID), "2026-10-25T02:30");
    assert.equal(etd.isoToWall("2026-10-25T01:30:00Z", MADRID), "2026-10-25T02:30"); // second 02:30
    assert.equal(etd.isoToWall("2026-10-25T23:30:00Z", "UTC"), "2026-10-25T23:30");
    assert.equal(etd.isoToWall("2026-10-25T00:00:00Z", MADRID), "2026-10-25T02:00");
    assert.equal(etd.isoToWall("", MADRID), "");
    assert.equal(etd.isoToWall("garbage", MADRID), "");
});

test("wall -> ISO -> wall round-trips away from the clock changes", () => {
    for (const wall of ["2026-01-15T00:00", "2026-06-30T23:59", "2026-12-31T23:59", "2027-03-28T12:00"]) {
        assert.equal(etd.isoToWall(etd.wallToIso(wall, MADRID), MADRID), wall);
    }
});

test("times are formatted like demo_display.TIME_FORMAT, with a missing value for none", () => {
    assert.equal(etd.formatTime("2026-10-25T00:03:00Z", "UTC"), "2026-10-25 00:03");
    assert.equal(etd.formatTime("2026-10-25T00:03:00Z", MADRID), "2026-10-25 02:03");
    assert.equal(etd.formatTime(null, MADRID), "-");
    assert.equal(etd.formatTime(null, MADRID, "n/a"), "n/a");
});

test("zone label: name only, or with the UTC offset at that instant (POL-8)", () => {
    assert.equal(etd.zoneLabel("2026-07-01T00:00:00Z", MADRID, false), MADRID);
    assert.equal(etd.zoneLabel("2026-07-01T00:00:00Z", MADRID, true), "Europe/Madrid (UTC+02:00)");
    assert.equal(etd.zoneLabel("2026-12-01T00:00:00Z", MADRID, true), "Europe/Madrid (UTC+01:00)");
    assert.equal(etd.zoneLabel("2026-12-01T00:00:00Z", "UTC", true), "UTC+00:00");
    assert.equal(etd.zoneLabel("2026-11-03T12:00:00Z", "Etc/GMT+6", true), "Etc/GMT+6 (UTC-06:00)");
});

// ---- label, hint, view model ----

test("the label is ETD (planned) for a manual ETD and ETD (calculated) otherwise", () => {
    assert.equal(etd.etdLabel(true), "ETD (planned)");
    assert.equal(etd.etdLabel(false), "ETD (calculated)");
    assert.equal(etd.viewModel({ etd: "2026-10-25T12:00:00Z", etd_is_manual: true }).label, "ETD (planned)");
    assert.equal(etd.viewModel({ etd: "2026-10-25T12:00:00Z", etd_is_manual: false }).label, "ETD (calculated)");
    assert.equal(etd.viewModel({ etd: "2026-10-25T12:00:00Z" }).label, "ETD (calculated)"); // no field (main before #84)
});

test("a planned ETD shows the calculated ETD as a hint, in the terminal zone", () => {
    const vm = etd.viewModel(
        { etd: "2026-10-25T12:00:00Z", etd_is_manual: true, calculated_etd: "2026-10-25T00:03:00Z" },
        { zone: MADRID },
    );
    assert.equal(vm.etdText, "2026-10-25 13:00");
    assert.equal(vm.showHint, true);
    assert.equal(vm.hintTime, "2026-10-25 02:03");
    assert.equal(etd.hintHtml(vm),
        'Calculated: <span data-field="etd-calculated">2026-10-25 02:03</span> <span class="zone" data-field="etd-calculated-zone">Europe/Madrid</span>');
    assert.equal(vm.canClear, true);
    assert.equal(vm.inputValue, "2026-10-25T13:00");
    assert.equal(vm.iso, "2026-10-25T12:00:00Z");
});

test("no hint for a calculated ETD, or when nothing can be calculated", () => {
    const calculated = etd.viewModel({ etd: "2026-10-25T00:03:00Z", etd_is_manual: false, calculated_etd: "2026-10-25T00:03:00Z" }, { zone: "UTC" });
    assert.equal(calculated.showHint, false);
    assert.equal(etd.hintHtml(calculated), "");
    assert.equal(calculated.canClear, false);
    const noCalc = etd.viewModel({ etd: "2026-10-25T12:00:00Z", etd_is_manual: true, calculated_etd: null }, { zone: "UTC" });
    assert.equal(noCalc.showHint, false);
    assert.equal(noCalc.canClear, false);
    assert.equal(noCalc.label, "ETD (planned)");
});

test("an empty ETD is '-' with no zone, and an empty input", () => {
    const vm = etd.viewModel({ etd: null, etd_is_manual: false, calculated_etd: null }, { zone: MADRID, withOffset: true });
    assert.equal(vm.hasEtd, false);
    assert.equal(vm.etdText, "-");
    assert.equal(vm.inputValue, "");
    assert.equal(etd.lineHtml(vm), "<b>ETD</b> -");
    assert.equal(etd.lineHtml(etd.viewModel({ etd: null }, { missing: "n/a" })), "<b>ETD</b> n/a");
});

test("the ETD line carries the zone label, with the offset when asked", () => {
    const data = { etd: "2026-07-01T07:30:00Z", etd_is_manual: true };
    assert.equal(etd.lineHtml(etd.viewModel(data, { zone: MADRID })),
        '<b>ETD</b> 2026-07-01 09:30 <span class="zone" data-field="timezone">Europe/Madrid</span>');
    assert.equal(etd.lineHtml(etd.viewModel(data, { zone: MADRID, withOffset: true })),
        '<b>ETD</b> 2026-07-01 09:30 <span class="zone" data-field="timezone">Europe/Madrid (UTC+02:00)</span>');
});

test("server text is escaped in the cell", () => {
    const vm = Object.assign(etd.viewModel({ etd: "2026-07-01T07:30:00Z" }, { zone: "UTC" }), { zoneLabel: '<img src=x onerror=1>' });
    assert.ok(!etd.lineHtml(vm).includes("<img"));
});

// ---- PATCH payloads ----

test("Save sends the ETD as a UTC instant and marks it manual", () => {
    assert.deepEqual(etd.setPayload("2026-12-02T09:30", MADRID).payload, { etd: "2026-12-02T08:30:00Z", etd_is_manual: true });
    assert.deepEqual(etd.setPayload("2026-10-25T12:00", "UTC").payload, { etd: "2026-10-25T12:00:00Z", etd_is_manual: true });
});

test("an unchanged input resends the stored instant (keeps seconds)", () => {
    const original = { wall: "2026-12-02T09:30", iso: "2026-12-02T08:30:42Z" };
    assert.deepEqual(etd.setPayload("2026-12-02T09:30", MADRID, original).payload, { etd: "2026-12-02T08:30:42Z", etd_is_manual: true });
    assert.deepEqual(etd.setPayload("2026-12-02T09:45", MADRID, original).payload, { etd: "2026-12-02T08:45:00Z", etd_is_manual: true });
});

test("Save with an empty or invalid input sends nothing", () => {
    assert.match(etd.setPayload("", MADRID).error, /Enter an ETD/);
    assert.match(etd.setPayload("2026-02-30T10:00", MADRID).error, /valid/);
    assert.equal(etd.setPayload("", MADRID).payload, undefined);
});

test("Use calculated sends only the flag", () => {
    assert.deepEqual(etd.clearPayload().payload, { etd_is_manual: false });
    assert.ok(!("etd" in etd.clearPayload().payload));
});

// ---- error messages ----

test("DRF 400 bodies become one readable message", () => {
    assert.equal(etd.errorMessage(400, { etd: ["ETD cannot be earlier than ETA."] }), "ETD cannot be earlier than ETA.");
    assert.equal(etd.errorMessage(400, { detail: "Authentication credentials were not provided." }), "Authentication credentials were not provided.");
    assert.equal(etd.errorMessage(403, { detail: "CSRF Failed: CSRF token missing." }), "CSRF Failed: CSRF token missing.");
    assert.equal(etd.errorMessage(400, { non_field_errors: ["Nope."] }), "Nope.");
    assert.equal(etd.errorMessage(400, { etd: ["Bad."], status: ["Worse."] }), "Bad. status: Worse.");
    assert.equal(etd.errorMessage(400, ["Plain list."]), "Plain list.");
    assert.equal(etd.errorMessage(400, { etd: { nested: ["Deep."] } }), "Deep.");
});

test("an unreadable error falls back to the HTTP status", () => {
    assert.equal(etd.errorMessage(500, "<html>Server Error</html>"), "Could not save the ETD (HTTP 500).");
    assert.equal(etd.errorMessage(502, ""), "Could not save the ETD (HTTP 502).");
    assert.equal(etd.errorMessage(500, null), "Could not save the ETD (HTTP 500).");
    assert.equal(etd.errorMessage(400, {}), "Could not save the ETD (HTTP 400).");
    assert.equal(etd.errorMessage(undefined, null), "Could not save the ETD.");
});

test("the csrftoken cookie is read as a fallback", () => {
    assert.equal(etd.cookieValue("a=1; csrftoken=abc%20d; b=2", "csrftoken"), "abc d");
    assert.equal(etd.cookieValue("a=1", "csrftoken"), "");
    assert.equal(etd.cookieValue(undefined, "csrftoken"), "");
});

// ---- the editor flow on a fake cell ----

class El {
    constructor(attrs = {}) {
        this.attrs = Object.assign({}, attrs);
        this.hidden = false;
        this.value = "";
        this.textContent = "";
        this.innerHTML = "";
        this.focused = false;
        const classes = new Set();
        this.classList = {
            toggle: (name, force) => { force ? classes.add(name) : classes.delete(name); return force; },
            contains: (name) => classes.has(name),
        };
    }
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    removeAttribute(name) { delete this.attrs[name]; }
    focus() { this.focused = true; }
}

function makeCell({ manual = false, input = "2026-12-02T09:30", iso = "2026-12-02T08:30:00Z", token = "tok-1", offset = "false" } = {}) {
    const parts = {
        "[data-etd-line]": new El(),
        "[data-etd-label]": new El(),
        "[data-etd-hint]": new El(),
        '[data-etd-action="edit"]': new El(),
        "[data-etd-editor]": new El(),
        "[data-etd-input]": new El(),
        '[data-etd-action="clear"]': new El(),
        "[data-etd-error]": new El(),
        'input[name="csrfmiddlewaretoken"]': Object.assign(new El(), { value: token }),
    };
    parts["[data-etd-editor]"].hidden = true;
    parts["[data-etd-error]"].hidden = true;
    parts["[data-etd-input]"].value = input;
    parts['[data-etd-action="clear"]'].hidden = !manual;
    const cell = new El({
        "data-etd-url": "/minitos_core/locations/7/carrier-visits/42/",
        "data-etd-zone": MADRID, "data-etd-offset": offset, "data-etd-missing": "-",
        "data-etd-manual": String(manual), "data-etd-input": input, "data-etd-iso": iso,
    });
    cell.querySelector = (selector) => parts[selector];
    cell.parts = parts;
    return cell;
}

function fakeResponse(status, body) {
    return { ok: status >= 200 && status < 300, status, text: async () => (typeof body === "string" ? body : JSON.stringify(body)) };
}

function fakeWin(handler) {
    const calls = [];
    return { calls, fetch: async (url, options) => { calls.push({ url, options }); return handler(url, options); } };
}

test("Edit opens the editor prefilled in the terminal zone and focuses the input; Cancel closes it", () => {
    const cell = makeCell();
    cell.parts["[data-etd-input]"].value = "typed over";
    etd.openEditor(cell);
    assert.equal(cell.parts["[data-etd-editor]"].hidden, false);
    assert.equal(cell.parts["[data-etd-input]"].value, "2026-12-02T09:30");
    assert.equal(cell.parts["[data-etd-input]"].focused, true);
    assert.equal(cell.parts['[data-etd-action="edit"]'].hidden, true);
    etd.closeEditor(cell);
    assert.equal(cell.parts["[data-etd-editor]"].hidden, true);
    assert.equal(cell.parts['[data-etd-action="edit"]'].hidden, false);
    assert.equal(cell.parts['[data-etd-action="edit"]'].focused, true);
});

test("Save PATCHes the UTC instant with the session cookie and CSRF token, then updates the cell in place", async () => {
    const cell = makeCell({ offset: "true" });
    etd.openEditor(cell);
    cell.parts["[data-etd-input]"].value = "2026-10-25T12:00";
    const win = fakeWin(() => fakeResponse(200, {
        id: 42, etd: "2026-10-25T11:00:00Z", etd_is_manual: true, calculated_etd: "2026-10-24T22:03:00Z",
    }));
    const result = await etd.save(cell, { cookie: "" }, win);
    assert.equal(result.ok, true);
    assert.equal(win.calls.length, 1);
    const { url, options } = win.calls[0];
    assert.equal(url, "/minitos_core/locations/7/carrier-visits/42/");
    assert.equal(options.method, "PATCH");
    assert.equal(options.credentials, "same-origin");
    assert.equal(options.headers["Content-Type"], "application/json");
    assert.equal(options.headers["X-CSRFToken"], "tok-1");
    assert.deepEqual(JSON.parse(options.body), { etd: "2026-10-25T11:00:00Z", etd_is_manual: true });
    assert.equal(cell.parts["[data-etd-line]"].innerHTML,
        '<b>ETD</b> 2026-10-25 12:00 <span class="zone" data-field="timezone">Europe/Madrid (UTC+01:00)</span>');
    assert.equal(cell.parts["[data-etd-label]"].textContent, "ETD (planned)");
    assert.equal(cell.parts["[data-etd-label]"].classList.contains("is-planned"), true);
    assert.equal(cell.parts["[data-etd-hint]"].hidden, false);
    assert.match(cell.parts["[data-etd-hint]"].innerHTML, /Calculated: <span data-field="etd-calculated">2026-10-25 00:03<\/span>/);
    assert.equal(cell.parts['[data-etd-action="clear"]'].hidden, false);
    assert.equal(cell.parts["[data-etd-editor]"].hidden, true);
    assert.equal(cell.getAttribute("data-etd-manual"), "true");
    assert.equal(cell.getAttribute("data-etd-input"), "2026-10-25T12:00");
    assert.equal(cell.getAttribute("data-etd-iso"), "2026-10-25T11:00:00Z");
    assert.equal(cell.getAttribute("aria-busy"), "false");
});

test("Use calculated PATCHes only the flag and returns the row to ETD (calculated) without a hint", async () => {
    const cell = makeCell({ manual: true });
    const win = fakeWin(() => fakeResponse(200, { etd: "2026-10-24T22:03:00Z", etd_is_manual: false, calculated_etd: "2026-10-24T22:03:00Z" }));
    const result = await etd.clearManual(cell, { cookie: "" }, win);
    assert.equal(result.ok, true);
    assert.deepEqual(JSON.parse(win.calls[0].options.body), { etd_is_manual: false });
    assert.equal(cell.parts["[data-etd-label]"].textContent, "ETD (calculated)");
    assert.equal(cell.parts["[data-etd-label]"].classList.contains("is-planned"), false);
    assert.equal(cell.parts["[data-etd-hint]"].hidden, true);
    assert.equal(cell.parts["[data-etd-hint]"].innerHTML, "");
    assert.equal(cell.parts['[data-etd-action="clear"]'].hidden, true);
    assert.equal(cell.parts["[data-etd-line]"].innerHTML,
        '<b>ETD</b> 2026-10-25 00:03 <span class="zone" data-field="timezone">Europe/Madrid</span>');
});

test("a 400 shows the server message and keeps the editor and the typed input", async () => {
    const cell = makeCell();
    etd.openEditor(cell);
    cell.parts["[data-etd-input]"].value = "2020-01-01T00:00";
    const win = fakeWin(() => fakeResponse(400, { etd: ["ETD cannot be earlier than ETA."] }));
    const result = await etd.save(cell, { cookie: "" }, win);
    assert.equal(result.ok, false);
    assert.equal(result.status, 400);
    assert.equal(cell.parts["[data-etd-error]"].textContent, "ETD cannot be earlier than ETA.");
    assert.equal(cell.parts["[data-etd-error]"].hidden, false);
    assert.equal(cell.parts["[data-etd-editor]"].hidden, false);
    assert.equal(cell.parts["[data-etd-input]"].value, "2020-01-01T00:00");
    assert.equal(cell.getAttribute("data-etd-manual"), "false");
    assert.equal(cell.parts["[data-etd-line]"].innerHTML, "");
    assert.equal(cell.getAttribute("aria-busy"), "false");
});

test("a network failure and a non-JSON server error keep the input and say what happened", async () => {
    const cell = makeCell();
    etd.openEditor(cell);
    const offline = fakeWin(() => { throw new TypeError("Failed to fetch"); });
    assert.equal((await etd.save(cell, { cookie: "" }, offline)).ok, false);
    assert.match(cell.parts["[data-etd-error]"].textContent, /Could not reach the server/);
    const broken = fakeWin(() => fakeResponse(500, "<html>Server Error</html>"));
    assert.equal((await etd.save(cell, { cookie: "" }, broken)).ok, false);
    assert.equal(cell.parts["[data-etd-error]"].textContent, "Could not save the ETD (HTTP 500).");
    assert.equal(cell.parts["[data-etd-editor]"].hidden, false);
    assert.equal(cell.parts["[data-etd-input]"].value, "2026-12-02T09:30");
});

test("a server without the manual ETD field is reported, not shown as saved", async () => {
    const cell = makeCell();
    etd.openEditor(cell);
    const win = fakeWin(() => fakeResponse(200, { id: 42, etd: "2026-12-02T08:30:00Z" }));
    const result = await etd.save(cell, { cookie: "" }, win);
    assert.equal(result.ok, false);
    assert.match(cell.parts["[data-etd-error]"].textContent, /did not confirm a manual ETD/);
    assert.equal(cell.parts["[data-etd-editor]"].hidden, false);
});

test("an empty or invalid input is refused before any request", async () => {
    const cell = makeCell();
    etd.openEditor(cell);
    cell.parts["[data-etd-input]"].value = "";
    const win = fakeWin(() => fakeResponse(200, {}));
    const result = await etd.save(cell, { cookie: "" }, win);
    assert.equal(result.ok, false);
    assert.equal(win.calls.length, 0);
    assert.match(cell.parts["[data-etd-error]"].textContent, /Enter an ETD/);
});

test("the CSRF token falls back to the cookie when the row has no token input", async () => {
    const cell = makeCell();
    cell.parts['input[name="csrfmiddlewaretoken"]'] = null;
    const win = fakeWin(() => fakeResponse(200, { etd: "2026-12-02T08:30:00Z", etd_is_manual: true, calculated_etd: null }));
    await etd.save(cell, { cookie: "csrftoken=cookie-tok" }, win);
    assert.equal(win.calls[0].options.headers["X-CSRFToken"], "cookie-tok");
});

test("a second Save while one is in flight is ignored", async () => {
    const cell = makeCell();
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const win = fakeWin(async () => { await gate; return fakeResponse(200, { etd: "2026-12-02T08:30:00Z", etd_is_manual: true }); });
    const first = etd.save(cell, { cookie: "" }, win);
    const second = await etd.save(cell, { cookie: "" }, win);
    assert.equal(second.ok, false);
    release();
    assert.equal((await first).ok, true);
    assert.equal(win.calls.length, 1);
});

test("the document handlers route clicks and keys to the cell (delegated, so replaced rows keep working)", async () => {
    const listeners = {};
    const doc = { cookie: "", addEventListener: (name, fn) => { listeners[name] = fn; } };
    const cell = makeCell({ manual: true });
    const win = fakeWin(() => fakeResponse(200, { etd: "2026-10-24T22:03:00Z", etd_is_manual: false, calculated_etd: "2026-10-24T22:03:00Z" }));
    etd.attach(doc, win);
    const target = (action) => ({ closest: (selector) => (selector === "[data-etd-action]" ? { getAttribute: () => action, closest: () => cell } : null) });
    listeners.click({ target: target("edit") });
    assert.equal(cell.parts["[data-etd-editor]"].hidden, false);
    listeners.click({ target: target("cancel") });
    assert.equal(cell.parts["[data-etd-editor]"].hidden, true);
    listeners.click({ target: target("clear") });
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(JSON.parse(win.calls[0].options.body), { etd_is_manual: false });
    // Enter saves, Escape cancels; other keys and other elements are ignored.
    const input = (key) => ({ key, preventDefault() { this.prevented = true; }, target: { matches: (s) => s === "[data-etd-input]", closest: () => cell } });
    etd.openEditor(cell);
    const escape = input("Escape");
    listeners.keydown(escape);
    assert.equal(escape.prevented, true);
    assert.equal(cell.parts["[data-etd-editor]"].hidden, true);
    const other = { key: "Enter", preventDefault() { this.prevented = true; }, target: { matches: () => false, closest: () => cell } };
    listeners.keydown(other);
    assert.equal(other.prevented, undefined);
    listeners.click({ target: { closest: () => null } });
});

test("Use calculated stays hidden when nothing can be calculated, even if the ETD is planned", () => {
    const vm = etd.viewModel({ etd: "2026-10-25T12:00:00Z", etd_is_manual: true, calculated_etd: null }, { zone: "UTC" });
    assert.equal(vm.canClear, false);
    const cell = makeCell({ manual: true });
    etd.applyRecord(cell, { etd: "2026-10-25T12:00:00Z", etd_is_manual: true, calculated_etd: null });
    assert.equal(cell.parts['[data-etd-action="clear"]'].hidden, true);
    etd.applyRecord(cell, { etd: "2026-10-25T12:00:00Z", etd_is_manual: true, calculated_etd: "2026-10-24T22:03:00Z" });
    assert.equal(cell.parts['[data-etd-action="clear"]'].hidden, false);
});

test("an open editor sets data-live-hold on the visit row, and Cancel clears it", () => {
    const row = new El();
    const cell = makeCell();
    cell.closest = (selector) => selector === ".visit-row" ? row : null;
    assert.equal(row.getAttribute("data-live-hold"), null);
    etd.openEditor(cell);
    assert.equal(row.getAttribute("data-live-hold"), "true");
    etd.closeEditor(cell);
    assert.equal(row.getAttribute("data-live-hold"), null);
});
