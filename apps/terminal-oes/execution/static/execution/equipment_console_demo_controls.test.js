"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const dc = require("./equipment_console_demo_controls.js");

/* ---------- a tiny DOM: just what the controls use ---------- */

class Text {
    constructor(text) { this._text = String(text); this.children = []; }
    get textContent() { return this._text; }
    all() { return []; }
    matches() { return false; }
}

class El {
    constructor(tag, attrs = {}, children = []) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.children = [];
        this.hidden = Object.prototype.hasOwnProperty.call(attrs, "hidden");
        this.disabled = Object.prototype.hasOwnProperty.call(attrs, "disabled");
        this.value = attrs.value || "";
        this.className = "";
        this._text = "";
        this.listeners = {};
        children.forEach((child) => this.appendChild(child));
    }

    appendChild(child) { this.children.push(child); return child; }
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    get textContent() { return this._text + this.children.map((child) => child.textContent).join(""); }
    set textContent(value) { this.children = []; this._text = String(value); }
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
    click() { (this.listeners.click || []).forEach((fn) => fn({ preventDefault() {} })); }

    matches(selector) {
        const match = /^([a-z]*)(?:\[([\w-]+)(?:="([^"]*)")?\])?$/.exec(selector);
        if (!match) throw new Error(`unsupported selector ${selector}`);
        const [, tag, attr, value] = match;
        if (tag && this.tagName !== tag.toUpperCase()) return false;
        if (attr === undefined) return true;
        const actual = this.getAttribute(attr);
        if (actual === null) return false;
        return value === undefined || actual === value;
    }

    all() { return this.children.flatMap((child) => [child, ...child.all()]); }
    querySelectorAll(selector) { return this.all().filter((el) => el.matches(selector)); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

const fakeDocument = {
    cookie: "",
    createElement: (tag) => new El(tag),
    createTextNode: (text) => new Text(text),
};

function bar() {
    return new El("section", {
        "data-dc-root": "equipment",
        "data-dc-site-id": "4",
        "data-dc-auto-dispatch-url": "/equipment/auto-dispatch.json",
        "data-dc-dispatch-next-url": "/equipment/dispatch-next.json",
        "data-dc-interval-ms": "3000",
    }, [
        new El("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "tok-oes" }),
        new El("button", { "data-dc-action": "toggle", "data-dc-on": "false", disabled: "" }),
        new El("span", { "data-dc-role": "state", "data-dc-tone": "off" }),
        new El("span", { "data-dc-role": "state-detail", hidden: "" }),
        new El("ul", { "data-dc-role": "counters" }),
        new El("button", { "data-dc-action": "dispatch-next", disabled: "" }),
        new El("span", { "data-dc-role": "connection-lost", hidden: "" }),
        new El("p", { "data-dc-role": "banner", hidden: "" }),
        new El("ul", { "data-dc-role": "failures", hidden: "" }),
    ]);
}

function jsonResponse(status, body) {
    return {
        status,
        type: "basic",
        redirected: false,
        headers: { get: (name) => (name === "Content-Type" ? "application/json" : null) },
        json: async () => body,
    };
}

function status(overrides = {}) {
    return {
        site_id: 4, site_code: "demo", auto_dispatch_enabled: false, state: "off", waiting_reason: null,
        simulation_running: false, remaining_orders: 0, active_orders: 0, completed_orders: 0,
        failed_orders: 0, dispatch_rejected_orders: 0, cancelled_orders: 0, failures: [],
        ...overrides,
    };
}

/* Manual clock so the poller can be driven step by step. */
function clock() {
    let next = 1;
    const timers = new Map();
    return {
        setTimeout(fn, ms) { const id = next++; timers.set(id, { fn, ms }); return id; },
        clearTimeout(id) { timers.delete(id); },
        pending() { return Array.from(timers.values()); },
        fire() { const entries = Array.from(timers.entries()); timers.clear(); entries.forEach(([, t]) => t.fn()); },
    };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

function controller(fetchImpl, extra = {}) {
    const timers = extra.clock || clock();
    const root = bar();
    const controls = dc.createControls(root, {
        fetch: fetchImpl,
        setTimeout: timers.setTimeout,
        clearTimeout: timers.clearTimeout,
        AbortController: null,
        document: fakeDocument,
        isHidden: extra.isHidden || (() => false),
    });
    return { root, controls, timers };
}

const role = (root, name) => root.querySelector(`[data-dc-role="${name}"]`);

/* ---------- state pill ---------- */

test("stateView covers all four states and never calls waiting running", () => {
    assert.deepEqual(dc.stateView(status({ state: "off" })), { tone: "off", label: "Off", detail: "" });
    assert.equal(dc.stateView(status({ state: "running" })).label, "Running");
    assert.equal(dc.stateView(status({ state: "running" })).tone, "running");
    assert.deepEqual(dc.stateView(status({ state: "idle" })), { tone: "idle", label: "Idle", detail: "Idle \u2014 no pending orders." });
    for (const [reason, text] of [
        ["no_simulation", "Waiting for simulator to start"],
        ["no_ready_equipment", "Waiting for ready equipment"],
        ["equipment_busy", "Waiting for busy equipment"],
    ]) {
        const view = dc.stateView(status({ state: "waiting", waiting_reason: reason, auto_dispatch_enabled: true }));
        assert.equal(view.tone, "waiting");
        assert.equal(view.label, "Waiting");
        assert.equal(view.detail, text);
    }
    assert.equal(dc.stateView(status({ state: "waiting", waiting_reason: "something_new" })).label, "Waiting");
    assert.equal(dc.stateView({}).label, "Unknown");
});

/* ---------- OT-1 (b): why a run is not moving ---------- */

const STALLED = [
    { code: "QC01", no_result_summary: "No result since 08:12 UTC", no_result_detail: "QC01: no result for 3 min 20 s on QZXU1234568 (order #41), discharging. Last progress 08:12 UTC." },
    { code: "TT02", no_result_summary: "No result since 08:13 UTC", no_result_detail: "TT02: ..." },
];

test("noResultHint names each machine with its own 'No result since' words; Running stays Running", () => {
    const view = dc.stateView(status({ state: "running", auto_dispatch_enabled: true, no_result: true, no_result_equipment: STALLED }));
    assert.equal(view.tone, "running");
    assert.equal(view.label, "Running");
    assert.equal(view.detail, "Dispatching orders as equipment frees up.");
    assert.equal(view.hint, "QC01: No result since 08:12 UTC; TT02: No result since 08:13 UTC.");
    assert.equal(dc.noResultHint(status({ no_result: true, no_result_equipment: [STALLED[0]] })), "QC01: No result since 08:12 UTC.");
});

test("noResultHint: more than three machines are counted, nothing when off, empty or from an older backend", () => {
    const many = ["QC01", "TT01", "TT02", "TT03", "RTG01"].map((code) => ({ code, no_result_summary: "No result since 08:12 UTC" }));
    assert.equal(
        dc.noResultHint(status({ no_result: true, no_result_equipment: many })),
        "QC01: No result since 08:12 UTC; TT01: No result since 08:12 UTC; TT02: No result since 08:12 UTC; and 2 more.",
    );
    assert.equal(dc.noResultHint(status({ no_result: false, no_result_equipment: STALLED })), "");
    assert.equal(dc.noResultHint(status({ no_result: true, no_result_equipment: [] })), "");
    assert.equal(dc.noResultHint(status({ no_result: true })), "");
    assert.equal(dc.noResultHint(status()), "");
    for (const bad of [null, undefined, "x", {}]) assert.equal(dc.noResultHint(bad), "");
    // A row without words still says what it is.
    assert.equal(dc.noResultHint(status({ no_result: true, no_result_equipment: [{ code: "QC01" }] })), "QC01: No result.");
});

test("no hint when auto-dispatch is off, and the other views are unchanged without no_result", () => {
    assert.deepEqual(dc.stateView(status({ state: "off", no_result: true, no_result_equipment: STALLED })), { tone: "off", label: "Off", detail: "" });
    assert.deepEqual(dc.stateView(status({ state: "idle" })), { tone: "idle", label: "Idle", detail: "Idle \u2014 no pending orders." });
    assert.ok(!("hint" in dc.stateView(status({ state: "running", auto_dispatch_enabled: true }))));
});

test("a running scenario with a stalled leg shows the reason in the detail line, in the alert style", async () => {
    const { root, controls } = controller(async () => jsonResponse(200, status({
        state: "running", auto_dispatch_enabled: true, simulation_running: true, remaining_orders: 3,
        no_result: true, no_result_equipment: STALLED,
    })));
    controls.start();
    await flush();
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Running");
    const detail = role(root, "state-detail");
    assert.equal(detail.hidden, false);
    assert.equal(detail.textContent, "Dispatching orders as equipment frees up. QC01: No result since 08:12 UTC; TT02: No result since 08:13 UTC.");
    assert.equal(detail.getAttribute("data-dc-hint"), "no-result");
    controls.stop();
});

test("the reason disappears on the next poll when the leg reports again", async () => {
    let stalled = true;
    const { root, controls, timers } = controller(async () => jsonResponse(200, status({
        state: "running", auto_dispatch_enabled: true, simulation_running: true, remaining_orders: 3,
        no_result: stalled, no_result_equipment: stalled ? STALLED : [],
    })));
    controls.start();
    await flush();
    assert.equal(role(root, "state-detail").getAttribute("data-dc-hint"), "no-result");
    stalled = false;
    timers.fire();
    await flush();
    const detail = role(root, "state-detail");
    assert.equal(detail.textContent, "Dispatching orders as equipment frees up.");
    assert.equal(detail.getAttribute("data-dc-hint"), "");
    controls.stop();
});

test("a waiting run keeps its amber 'Waiting' label and its reason, with the hint after it", async () => {
    const { root, controls } = controller(async () => jsonResponse(200, status({
        state: "waiting", auto_dispatch_enabled: true, waiting_reason: "no_simulation", simulation_running: false, remaining_orders: 2,
        no_result: true, no_result_equipment: [STALLED[0]],
    })));
    controls.start();
    await flush();
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Waiting");
    assert.equal(role(root, "state").getAttribute("data-dc-tone"), "waiting");
    assert.match(role(root, "state-detail").textContent, /QC01: No result since 08:12 UTC\.$/);
    controls.stop();
});

test("counters: Done label, failures, rejected and cancelled only when non-zero", () => {
    assert.deepEqual(dc.counterItems(status({ remaining_orders: 3, active_orders: 1, completed_orders: 6 })).map((i) => `${i.label}:${i.value}`),
        ["Remaining:3", "Active:1", "Done:6", "Failed:0"]);
    const items = dc.counterItems(status({ failed_orders: 1, dispatch_rejected_orders: 2, cancelled_orders: 1 }));
    assert.deepEqual(items.map((i) => `${i.label}:${i.value}:${i.tone}`),
        ["Remaining:0:", "Active:0:", "Done:0:", "Failed:1:failed", "Dispatch rejected:2:retry", "Cancelled:1:failed"]);
});

test("failures: will_retry is amber 'will retry', the rest is red", () => {
    const items = dc.failureItems([
        { order_id: 1, tos_order_id: 41, container_number: "QZXU1234568", status: "released", failure_reason: "equipment not ready", failure_category: "dispatch_rejected", failure_label: "dispatch rejected: equipment not ready", will_retry: true },
        { order_id: 2, tos_order_id: 42, container_number: "QZXU7654321", status: "failed", failure_reason: "STS fault", failure_category: "equipment", failure_label: "equipment failure", will_retry: false },
        { order_id: 3, tos_order_id: 43, container_number: null, status: "cancelled", failure_reason: "", failure_label: "", will_retry: false },
    ]);
    assert.deepEqual(items.map((i) => [i.tone, i.badge]), [["retry", "will retry"], ["failed", "failed"], ["failed", "cancelled"]]);
    assert.equal(items[0].text, "QZXU1234568 \u2014 dispatch rejected: equipment not ready (equipment not ready)");
    assert.equal(items[1].text, "QZXU7654321 \u2014 equipment failure (STS fault)");
    assert.equal(items[2].text, "Order 43 \u2014 failed");
    assert.deepEqual(dc.failureItems(null), []);
});

/* ---------- action outcomes ---------- */

test("toggle outcomes: on, on+waiting, on+idle, off, errors", () => {
    assert.deepEqual(dc.describeToggle({ kind: "http", status: 200, body: status({ auto_dispatch_enabled: true, state: "running", dispatched_count: 2 }) }, true).text,
        "Auto-dispatch is on: dispatched 2 orders straight away.");
    const waiting = dc.describeToggle({ kind: "http", status: 200, body: status({ auto_dispatch_enabled: true, state: "waiting", waiting_reason: "no_simulation", dispatched_count: 0, sweep_reason: "no_simulation" }) }, true);
    assert.equal(waiting.tone, "warn");
    assert.match(waiting.text, /Waiting for simulator to start; it starts by itself/);
    assert.match(dc.describeToggle({ kind: "http", status: 200, body: status({ auto_dispatch_enabled: true, state: "idle", dispatched_count: 0 }) }, true).text, /No pending orders yet/);
    const off = dc.describeToggle({ kind: "http", status: 200, body: status({ dispatched_count: 0, sweep_reason: "auto_dispatch_disabled" }) }, false);
    assert.equal(off.tone, "neutral");
    assert.match(off.text, /Auto-dispatch is off/);
    assert.match(dc.describeToggle({ kind: "http", status: 404, body: { code: "site_not_found", detail: "No such Site." } }, true).text, /^Could not start auto-dispatch\. That Site or order was not found/);
    assert.match(dc.describeToggle({ kind: "http", status: 400, body: { code: "invalid_request", detail: "site_id is required." } }, false).text, /^Could not stop auto-dispatch\. OES rejected the request\. site_id is required\./);
    assert.match(dc.describeToggle({ kind: "login", status: 0 }, true).text, /session has expired/);
    assert.match(dc.describeToggle({ kind: "network" }, true).text, /network error/);
});

test("dispatch outcomes: dispatched names step, container and CHEs", () => {
    const outcome = dc.describeDispatch({ kind: "http", status: 200, body: {
        dispatched: true, order_id: 1, tos_order_id: 41, container_number: "QZXU1234568", status: "in_progress",
        operation_id: 12, operation_sequence: 1, handoff_id: "u", command_ids: ["a", "b"],
        ches: [{ id: 1, name: "QC01", type: "STS" }, { id: 2, name: "TT03", type: "TT" }],
    } });
    assert.equal(outcome.tone, "ok");
    assert.equal(outcome.text, "Dispatched step 1 of QZXU1234568 to QC01, TT03.");
});

test("dispatch outcomes: every not-dispatched reason is neutral", () => {
    for (const reason of Object.keys(dc.NOT_DISPATCHED)) {
        const outcome = dc.describeDispatch({ kind: "http", status: 200, body: { dispatched: false, reason, detail: "x" } });
        assert.equal(outcome.tone, "neutral", reason);
        assert.ok(outcome.text.startsWith(dc.NOT_DISPATCHED[reason]), reason);
    }
});

test("dispatch outcomes: every 409 reason has its own message with the detail", () => {
    for (const reason of ["no_equipment", "no_simulation", "order_not_released", "simulation_not_running", "dispatch_refused"]) {
        const outcome = dc.describeDispatch({ kind: "http", status: 409, body: { dispatched: false, reason, detail: "Server says why" } });
        assert.ok(["warn", "error"].includes(outcome.tone), reason);
        assert.ok(outcome.text.startsWith(dc.REFUSED[reason].text), reason);
        assert.match(outcome.text, /Server says why\.$/);
    }
    assert.equal(dc.describeDispatch({ kind: "http", status: 409, body: { reason: "no_simulation" } }).tone, "warn");
    assert.equal(dc.describeDispatch({ kind: "http", status: 409, body: { reason: "dispatch_refused" } }).tone, "error");
    assert.equal(dc.describeDispatch({ kind: "http", status: 500, body: null }).tone, "error");
    assert.match(dc.describeDispatch({ kind: "http", status: 400, body: { error: "invalid_request", detail: "site_id: Must be an integer." } }).text, /site_id: Must be an integer\./);
});

test("statusUrl and CSRF helpers", () => {
    assert.equal(dc.statusUrl("/equipment/auto-dispatch.json", 4), "/equipment/auto-dispatch.json?site_id=4");
    assert.equal(dc.statusUrl("/x?a=1", 4), "/x?a=1&site_id=4");
    assert.equal(dc.readCsrfToken(bar(), { cookie: "csrftoken=c" }), "tok-oes");
    assert.equal(dc.readCsrfToken(null, { cookie: "csrftoken=c" }), "c");
});

/* ---------- controller ---------- */

test("first poll renders the pill, counters, failures and enables the toggle", async () => {
    const urls = [];
    const { root, controls, timers } = controller(async (url, init) => {
        urls.push([url, init.method, init.redirect]);
        return jsonResponse(200, status({
            auto_dispatch_enabled: true, state: "waiting", waiting_reason: "equipment_busy",
            remaining_orders: 4, completed_orders: 2, dispatch_rejected_orders: 1,
            failures: [
                { order_id: 9, tos_order_id: 49, container_number: "QZXU1", status: "released", failure_label: "dispatch rejected: equipment not ready", failure_reason: "equipment not ready", will_retry: true },
                { order_id: 8, tos_order_id: 48, container_number: "QZXU2", status: "failed", failure_label: "equipment failure", failure_reason: "fault", will_retry: false },
            ],
        }));
    });
    controls.start();
    await flush();
    assert.deepEqual(urls, [["/equipment/auto-dispatch.json?site_id=4", "GET", "manual"]]);
    const pill = role(root, "state");
    assert.equal(pill.textContent, "Auto-dispatch: Waiting");
    assert.equal(pill.getAttribute("data-dc-tone"), "waiting");
    assert.equal(role(root, "state-detail").textContent, "Waiting for busy equipment");
    assert.equal(role(root, "state-detail").hidden, false);
    assert.equal(role(root, "counters").textContent, "Remaining 4Active 0Done 2Failed 0Dispatch rejected 1");
    const failures = role(root, "failures");
    assert.equal(failures.hidden, false);
    assert.deepEqual(failures.children.map((li) => li.getAttribute("data-dc-tone")), ["retry", "failed"]);
    assert.equal(failures.children[0].textContent, "will retryQZXU1 \u2014 dispatch rejected: equipment not ready (equipment not ready)");
    const toggle = root.querySelector('[data-dc-action="toggle"]');
    assert.equal(toggle.disabled, false);
    assert.equal(toggle.getAttribute("data-dc-on"), "true");
    assert.equal(toggle.getAttribute("aria-pressed"), null);
    assert.equal(toggle.textContent, "Stop auto-dispatch");
    assert.deepEqual(timers.pending().map((t) => t.ms), [3000]);
    controls.stop();
});

test("toggle posts site_id + enabled with CSRF and renders the returned status", async () => {
    const calls = [];
    const { root, controls } = controller(async (url, init) => {
        calls.push({ url, method: init.method, body: init.body, token: init.headers && init.headers["X-CSRFToken"] });
        if (init.method === "GET") return jsonResponse(200, status());
        return jsonResponse(200, status({ auto_dispatch_enabled: true, state: "running", remaining_orders: 9, active_orders: 1, dispatched_count: 1 }));
    });
    controls.start();
    await flush();
    const toggle = root.querySelector('[data-dc-action="toggle"]');
    assert.equal(toggle.textContent, "Run scenario (auto-dispatch)");
    assert.equal(toggle.getAttribute("data-dc-on"), "false");
    const outcome = await controls.toggleAutoDispatch();
    assert.equal(outcome.tone, "ok");
    assert.deepEqual(calls[1], { url: "/equipment/auto-dispatch.json", method: "POST", body: '{"site_id":4,"enabled":true}', token: "tok-oes" });
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Running");
    assert.equal(toggle.getAttribute("data-dc-on"), "true");
    assert.equal(toggle.getAttribute("aria-pressed"), null);
    assert.equal(role(root, "banner").textContent, "Auto-dispatch is on: dispatched 1 order straight away.");
    controls.stop();
});

test("a poll answer that arrives during an action is dropped (out-of-order guard)", async () => {
    let releasePoll;
    let pollCount = 0;
    const { root, controls } = controller((url, init) => {
        if (init.method === "GET") {
            pollCount += 1;
            if (pollCount === 1) return Promise.resolve(jsonResponse(200, status()));
            return new Promise((resolve) => { releasePoll = resolve; });
        }
        return Promise.resolve(jsonResponse(200, status({ auto_dispatch_enabled: true, state: "idle", dispatched_count: 0 })));
    });
    controls.start();
    await flush();
    controls.refreshNow(); // second poll goes in flight
    await flush();
    assert.equal(controls.isPolling(), true);
    await controls.toggleAutoDispatch();
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Idle");
    releasePoll(jsonResponse(200, status({ state: "off", auto_dispatch_enabled: false })));
    await flush();
    await flush();
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Idle", "stale 'off' must not overwrite the toggle result");
    controls.stop();
});

test("polls never overlap and pause while the tab is hidden", async () => {
    let hidden = false;
    let inFlight = 0;
    let maxInFlight = 0;
    let calls = 0;
    let resolveFirst;
    const { controls, timers } = controller((url, init) => {
        calls += 1;
        inFlight += 1;
        maxInFlight = Math.max(maxInFlight, inFlight);
        return new Promise((resolve) => {
            const done = () => { inFlight -= 1; resolve(jsonResponse(200, status())); };
            if (calls === 1) resolveFirst = done; else done();
        });
    }, { isHidden: () => hidden });
    controls.start();
    controls.poll();
    controls.poll();
    assert.equal(calls, 1);
    resolveFirst();
    await flush();
    assert.equal(maxInFlight, 1);
    hidden = true;
    controls.onVisibilityChange();
    assert.equal(timers.pending().length, 0, "hidden tab clears the timer");
    controls.poll();
    assert.equal(calls, 1, "no polling while hidden");
    hidden = false;
    controls.onVisibilityChange();
    await flush();
    assert.equal(calls, 2, "visible again polls straight away");
    controls.stop();
});

test("connection lost shows, then clears on the next good poll; 302 says session expired", async () => {
    let mode = "fail";
    const { root, controls, timers } = controller(async () => {
        if (mode === "fail") throw new TypeError("offline");
        if (mode === "login") return { type: "opaqueredirect", status: 0 };
        return jsonResponse(200, status({ state: "idle", auto_dispatch_enabled: true }));
    });
    controls.start();
    await flush();
    const lost = role(root, "connection-lost");
    assert.equal(lost.hidden, false);
    assert.equal(lost.textContent, "Connection lost \u2014 retrying");
    mode = "login";
    timers.fire();
    await flush();
    assert.equal(lost.textContent, "Session expired \u2014 sign in again");
    mode = "ok";
    timers.fire();
    await flush();
    assert.equal(lost.hidden, true);
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Idle");
    controls.stop();
});

test("stop then start (pagehide / pageshow) restarts polling once", async () => {
    let calls = 0;
    const { controls, timers } = controller(async () => { calls += 1; return jsonResponse(200, status()); });
    controls.start();
    await flush();
    controls.start(); // pageshow on first load: no second poll
    await flush();
    assert.equal(calls, 1);
    controls.stop();
    assert.equal(timers.pending().length, 0);
    controls.start();
    await flush();
    assert.equal(calls, 2);
    controls.stop();
});

test("dispatch next posts {site_id}, shows the result and refreshes the status at once", async () => {
    const calls = [];
    const { root, controls } = controller(async (url, init) => {
        calls.push([init.method, url, init.body]);
        if (init.method === "GET") return jsonResponse(200, status({ simulation_running: true, active_orders: calls.length > 1 ? 1 : 0 }));
        return jsonResponse(200, { dispatched: true, order_id: 1, tos_order_id: 41, container_number: "QZXU1234568", operation_sequence: 2, ches: [{ id: 1, name: "QC01", type: "STS" }] });
    });
    controls.start();
    await flush();
    const outcome = await controls.dispatchNext();
    await flush();
    assert.equal(outcome.text, "Dispatched step 2 of QZXU1234568 to QC01.");
    assert.deepEqual(calls.map((c) => c[0]), ["GET", "POST", "GET"]);
    assert.equal(calls[1][1], "/equipment/dispatch-next.json");
    assert.equal(calls[1][2], '{"site_id":4}');
    assert.equal(role(root, "banner").getAttribute("role"), "status");
    assert.equal(role(root, "counters").textContent, "Remaining 0Active 1Done 0Failed 0");
    controls.stop();
});

test("dispatch next 409 is an alert and the buttons come back", async () => {
    // the simulator stopped between the last status poll and the click: the server still answers 409
    const { root, controls } = controller(async (url, init) => {
        if (init.method === "GET") return jsonResponse(200, status({ simulation_running: true }));
        return jsonResponse(409, { dispatched: false, reason: "no_simulation", detail: "No running simulation session." });
    });
    controls.start();
    await flush();
    const outcome = await controls.dispatchNext();
    assert.equal(outcome.tone, "warn");
    assert.equal(role(root, "banner").getAttribute("role"), "alert");
    assert.equal(role(root, "banner").textContent, "No simulation is running. Start the simulator first. No running simulation session.");
    assert.equal(root.querySelector('[data-dc-action="dispatch-next"]').disabled, false);
    controls.stop();
});

/* ---------- G19: "Dispatch next step" is off without a simulator ---------- */

function nextButtonOf(root) { return root.querySelector('[data-dc-action="dispatch-next"]'); }

function barWithTip() {
    const root = bar();
    const next = nextButtonOf(root);
    next.setAttribute("data-dc-title", "Internal testing: dispatch the next step");
    next.setAttribute("title", "Internal testing: dispatch the next step");
    return root;
}

function controllerWith(root, fetchImpl) {
    const timers = clock();
    const controls = dc.createControls(root, {
        fetch: fetchImpl, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
        AbortController: null, document: fakeDocument, isHidden: () => false,
    });
    return { controls, timers };
}

test("G19: no simulator disables Dispatch next step with a tooltip and sends nothing", async () => {
    const root = barWithTip();
    const calls = [];
    const { controls } = controllerWith(root, async (url, init) => {
        calls.push(init.method);
        return jsonResponse(200, status({ simulation_running: false }));
    });
    controls.start();
    await flush();
    const next = nextButtonOf(root);
    assert.equal(next.disabled, true);
    assert.equal(next.getAttribute("aria-disabled"), "true");
    assert.equal(next.getAttribute("title"), "No simulation is running. Start the simulator first.");
    assert.equal(await controls.dispatchNext(), null);
    next.click();
    await flush();
    assert.deepEqual(calls, ["GET"]); // never a POST, so never a 409 no_simulation
    controls.stop();
});

test("G19: the button comes back with its normal tooltip once a simulator is running", async () => {
    const root = barWithTip();
    let running = false;
    const { controls } = controllerWith(root, async () => jsonResponse(200, status({ simulation_running: running })));
    controls.start();
    await flush();
    assert.equal(nextButtonOf(root).disabled, true);
    running = true;
    await controls.poll();
    await flush();
    const next = nextButtonOf(root);
    assert.equal(next.disabled, false);
    assert.equal(next.getAttribute("title"), "Internal testing: dispatch the next step");
    assert.equal(next.getAttribute("aria-disabled"), "false");
    controls.stop();
});

test("G19: before the first status answer the button stays off, old payloads without simulation_running are fine", () => {
    const root = barWithTip();
    const { controls } = controllerWith(root, async () => jsonResponse(200, status()));
    assert.match(controls.stepBlockedReason(), /^Checking the simulator/);
    assert.equal(nextButtonOf(root).disabled, true);
    assert.match(dc.stepBlockedReason(null), /^Checking the simulator/);
    assert.equal(dc.stepBlockedReason({ state: "off" }), "");
});

test("auto-dispatch on greys out Dispatch next step but never the Stop button", async () => {
    const root = barWithTip();
    const { controls } = controllerWith(root, async () => jsonResponse(200, status({
        state: "running", auto_dispatch_enabled: true, simulation_running: true, remaining_orders: 3,
    })));
    controls.start();
    await flush();
    const next = nextButtonOf(root);
    const toggle = root.querySelector('[data-dc-action="toggle"]');
    assert.equal(next.disabled, true);
    assert.match(next.getAttribute("title"), /^Auto-dispatch is on and dispatches the next step by itself\. Stop auto-dispatch/);
    assert.equal(toggle.disabled, false);
    assert.equal(toggle.textContent, "Stop auto-dispatch");
    assert.equal(await controls.dispatchNext(), null);
    controls.stop();
});

test("when auto-dispatch is on and there is no simulator, the tooltip names the no-simulator cause", async () => {
    const root = barWithTip();
    const { controls } = controllerWith(root, async () => jsonResponse(200, status({
        state: "waiting", auto_dispatch_enabled: true, waiting_reason: "no_simulation", simulation_running: false, remaining_orders: 2,
    })));
    controls.start();
    await flush();
    const next = nextButtonOf(root);
    assert.equal(next.disabled, true);
    assert.equal(next.getAttribute("title"), "No simulation is running. Start the simulator first.");
    assert.equal(dc.stepBlockedReason({ auto_dispatch_enabled: true, simulation_running: false, state: "waiting" }), dc.STEP_BLOCKED.noSimulation);
    controls.stop();
});

test("auto-dispatch waiting for the simulator is still amber 'Waiting', never 'Running', and the step button stays off", async () => {
    const root = barWithTip();
    const { controls } = controllerWith(root, async () => jsonResponse(200, status({
        state: "waiting", auto_dispatch_enabled: true, waiting_reason: "no_simulation", simulation_running: false, remaining_orders: 2,
    })));
    controls.start();
    await flush();
    assert.equal(role(root, "state").textContent, "Auto-dispatch: Waiting");
    assert.equal(role(root, "state").getAttribute("data-dc-tone"), "waiting");
    assert.equal(nextButtonOf(root).disabled, true);
    controls.stop();
});

test("turning auto-dispatch off re-enables Dispatch next step when a simulator runs", async () => {
    const root = barWithTip();
    const { controls } = controllerWith(root, async (url, init) => {
        if (init.method === "POST") return jsonResponse(200, status({ simulation_running: true }));
        return jsonResponse(200, status({ state: "running", auto_dispatch_enabled: true, simulation_running: true, remaining_orders: 1 }));
    });
    controls.start();
    await flush();
    assert.equal(nextButtonOf(root).disabled, true);
    await controls.toggleAutoDispatch();
    assert.equal(nextButtonOf(root).disabled, false);
    controls.stop();
});

test("double clicks during an action are ignored", async () => {
    let posts = 0;
    let resolvePost;
    const { controls } = controller((url, init) => {
        if (init.method === "GET") return Promise.resolve(jsonResponse(200, status({ simulation_running: true })));
        posts += 1;
        return new Promise((resolve) => { resolvePost = resolve; });
    });
    controls.start();
    await flush();
    const first = controls.dispatchNext();
    assert.equal(controls.isBusy(), true);
    assert.equal(await controls.toggleAutoDispatch(), null);
    assert.equal(await controls.dispatchNext(), null);
    await flush();
    assert.equal(posts, 1);
    resolvePost(jsonResponse(200, { dispatched: false, reason: "no_dispatchable_order", detail: "" }));
    assert.equal((await first).tone, "neutral");
    controls.stop();
});

test("the inlined script has no external URLs, no innerHTML and nothing that breaks a <script>", () => {
    const source = fs.readFileSync(path.join(__dirname, "equipment_console_demo_controls.js"), "utf-8");
    assert.doesNotMatch(source, /https?:\/\//);
    assert.doesNotMatch(source, /innerHTML/);
    assert.doesNotMatch(source.toLowerCase(), /<\/script|<!--/);
});
