"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const live = require("./equipment_console_live.js");

/* ---------- a tiny DOM: just what the console script uses ---------- */

class El {
    constructor(tag, attrs = {}, children = []) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.children = [];
        this.parentNode = null;
        this.hidden = Object.prototype.hasOwnProperty.call(attrs, "hidden");
        this.className = attrs.class || "";
        this._text = "";
        this.value = attrs.value || "";
        this.checked = false;
        children.forEach((child) => this.appendChild(child));
    }

    appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    get textContent() { return this._text + this.children.map((child) => child.textContent).join(""); }
    set textContent(value) { this.children.forEach((child) => { child.parentNode = null; }); this.children = []; this._text = String(value); }
    querySelectorAll(selector) {
        const match = /^\[([a-z-]+)(?:="([^"]*)")?\]$/.exec(selector);
        assert.ok(match, `unsupported selector ${selector}`);
        const found = [];
        const walk = (node) => node.children.forEach((child) => {
            const value = child.getAttribute(match[1]);
            if (value !== null && (match[2] === undefined || value === match[2])) found.push(child);
            walk(child);
        });
        walk(this);
        return found;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

class Doc extends El {
    constructor(children) {
        super("body", {}, children);
        this.createdTags = [];
        this.listeners = {};
        this.hidden = false;
    }
    createElement(tag) { this.createdTags.push(tag); return new El(tag); }
    getElementById(id) { return this.querySelectorAll("[id]").find((el) => el.attrs.id === id) || null; }
    addEventListener(name, fn) { (this.listeners[name] = this.listeners[name] || []).push(fn); }
    dispatchEvent(event) { (this.listeners[event.type] || []).forEach((fn) => fn(event)); }
}

const el = (tag, attrs, children) => new El(tag, attrs, children);
const role = (name, extra = {}, children = []) => el("span", { "data-role": name, ...extra }, children);

function fact(label, value) {
    return el("div", { class: "fact" }, [el("span"), el("strong")]).__set(label, value);
}
El.prototype.__set = function (label, value) {
    this.children[0].textContent = label;
    this.children[1].textContent = value;
    return this;
};

const FACT_LABELS = ["Latitude", "Longitude", "Heading", "Speed", "Fuel", "Energy", "Source", "Device link", "Session", "Last seen"];

function page({ selected = 1, rows = [1, 2] } = {}) {
    const facts = el("div", { "data-role": "live-facts" }, FACT_LABELS.map((label) => fact(label, "old")));
    const form = el("form", { class: "override-form" }, [
        el("input", { name: "latitude", value: "48.5" }),
        el("input", { name: "powered_on", type: "checkbox" }),
    ]);
    form.querySelector = form.querySelector.bind(form);
    const details = el("details", { open: "" });
    const inspector = el("div", { "data-role": "inspector-live", "data-equipment-id": String(selected) }, [
        el("div", {}, [
            role("stale-flag", { hidden: "" }),
            el("section", { "data-role": "current-action" }, [
                role("action-tag-detail", { hidden: "" }),
                el("p", { "data-role": "action-summary" }),
                el("div", { "data-role": "no-result", hidden: "" }, [
                    role("no-result-tag-detail", { hidden: "" }),
                    el("p", { "data-role": "no-result-summary" }),
                    el("p", { "data-role": "no-result-detail" }),
                ]),
                el("dl", { "data-role": "action-details", hidden: "" }),
            ]),
            facts,
            details,
        ]),
        form,
    ]);
    const tbody = el("tbody", { "data-role": "equipment-rows" }, rows.map((id) => el("tr", { "data-equipment-id": String(id) }, [
        el("td", {}, [role("status-dot")]),
        el("td", {}, [role("equipment-name"), role("action-tag", { hidden: "" }), role("no-result-tag", { hidden: "" })]),
        el("td", { "data-role": "equipment-energy" }),
    ])));
    const nodes = {
        stamp: role("live-stamp"),
        lost: role("connection-lost", { hidden: "" }),
        count: role("equipment-count"),
        empty: role("equipment-empty", { hidden: "" }),
        facts, form, details, inspector, tbody,
    };
    const config = el("script", { id: "equipment-live-config" });
    config.textContent = JSON.stringify({ live_url: "/equipment/live.json", site_id: "", zones: { 1: "Europe/Madrid" }, stamp_zone: "Europe/Madrid" });
    const doc = new Doc([nodes.stamp, nodes.lost, nodes.count, nodes.empty, tbody, inspector, config]);
    return { doc, ...nodes, config };
}

function che(id, overrides = {}) {
    return {
        id, tos_che_id: 10 + id, code: `QC0${id}`, name: `QC0${id}`, type: "STS",
        site_id: 1, site_code: "site-a", enterprise_code: "enterprise-a",
        powered_on: true, working: false, available: true, dispatched: true, in_maintenance: false,
        override: false, manual_override_at: null, manual_override_by: null, state_source: "simulator",
        device_connected: true, data_valid: true, connected: true, stale: false,
        last_seen: "2026-12-01T08:14:58.000000Z",
        latitude: 17.94, longitude: -102.15, heading: 90, speed_mps: 1.25,
        fuel_level: 80, energy_level: 75.4, simulation_session_id: "abc",
        current_action: {
            status: "executing", summary: "Discharging QZXU1234568 from the vessel", tag: "Discharging",
            order_id: 41, container_number: "QZXU1234568", step_number: 1, total_steps: 3,
            handoff_partner: "TT01", handoff_role: "giver", started_at: "2026-12-01T08:14:50.000000Z",
            command_type: "qc_discharge", command_status: "acknowledged", idle_since: null,
        },
        ...overrides,
    };
}

const payload = (...items) => ({ generated_at: "2026-12-01T08:15:00.123456Z", equipment: items });

/* ---------- fetch, timers and visibility fakes ---------- */

function response(status, body, headers = {}, type = "basic") {
    return {
        status, type,
        headers: { get: (name) => headers[name] || headers[name.toLowerCase()] || null },
        json: async () => body,
    };
}

function harness(overrides = {}) {
    const calls = [];
    const timers = new Map();
    let nextTimer = 1;
    const events = [];
    const replies = [];
    const h = {
        calls, timers, events, replies, hidden: false,
        reply(value) { replies.push(value); },
        fire() {
            const [id, entry] = [...timers.entries()][0];
            timers.delete(id);
            entry.fn();
        },
    };
    const poller = live.createPoller({
        url: "/equipment/live.json",
        fetch: (url, request) => {
            calls.push({ url, request });
            const next = replies.shift();
            if (typeof next === "function") return next(request);
            if (next instanceof Error) return Promise.reject(next);
            return Promise.resolve(next);
        },
        setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
        clearTimeout: (id) => { timers.delete(id); },
        AbortController,
        isHidden: () => h.hidden,
        now: () => new Date("2026-12-01T08:15:02Z"),
        onPayload: (data, at) => events.push(["payload", data, at]),
        onNotModified: (at) => events.push(["304", at]),
        onFailure: (reason, detail) => events.push(["fail", reason, detail]),
        ...overrides,
    });
    h.poller = poller;
    return h;
}

const kinds = (h) => h.events.map((event) => event[0] + (event[1] && typeof event[1] === "string" ? `:${event[1]}` : ""));
const pollTimers = (h) => [...h.timers.values()].filter((timer) => timer.ms === 2000);

/* ---------- URL ---------- */

test("the poll URL keeps the selected site filter", () => {
    assert.equal(live.buildLiveUrl("/equipment/live.json", ""), "/equipment/live.json");
    assert.equal(live.buildLiveUrl("/equipment/live.json", null), "/equipment/live.json");
    assert.equal(live.buildLiveUrl("/equipment/live.json", "7"), "/equipment/live.json?site_id=7");
    assert.equal(live.buildLiveUrl("/equipment/live.json", 7), "/equipment/live.json?site_id=7");
    assert.equal(live.buildLiveUrl("/equipment/live.json", "a b"), "/equipment/live.json?site_id=a%20b");
});

/* ---------- polling ---------- */

test("polls with the agreed fetch options, then every 2 seconds", async () => {
    const h = harness();
    h.reply(response(200, payload(che(1)), { ETag: '"v1"' }));
    await h.poller.start();
    assert.equal(h.calls.length, 1);
    const { request } = h.calls[0];
    assert.equal(request.credentials, "same-origin");
    assert.equal(request.cache, "no-store");
    assert.equal(request.redirect, "manual");
    assert.equal(request.headers["If-None-Match"], undefined);
    assert.ok(request.signal);
    assert.equal(pollTimers(h).length, 1);
});

test("200 saves the ETag and the next poll sends If-None-Match", async () => {
    const h = harness();
    h.reply(response(200, payload(che(1)), { ETag: '"v1"' }));
    await h.poller.start();
    h.reply(response(200, payload(che(1)), { ETag: '"v2"' }));
    await h.poller.poll();
    assert.equal(h.calls[1].request.headers["If-None-Match"], '"v1"');
    h.reply(response(304, null, { ETag: '"v2"' }));
    await h.poller.poll();
    assert.equal(h.calls[2].request.headers["If-None-Match"], '"v2"');
});

test("304 reports not-modified and leaves the payload alone", async () => {
    const h = harness();
    h.reply(response(200, payload(che(1)), { ETag: '"v1"' }));
    await h.poller.start();
    h.reply(response(304, null));
    assert.equal(await h.poller.poll(), "not-modified");
    assert.deepEqual(kinds(h), ["payload", "304"]);
    h.reply(response(304, null));
    await h.poller.poll();
    assert.equal(h.calls[2].request.headers["If-None-Match"], '"v1"', "a 304 keeps the known ETag");
});

test("connection lost on network error, 500 and a redirect to login, cleared by 200 or 304", async () => {
    const h = harness();
    h.reply(new Error("offline"));
    assert.equal(await h.poller.start(), "network");
    h.reply(response(500, null));
    assert.equal(await h.poller.poll(), "http");
    h.reply(response(0, null, {}, "opaqueredirect"));
    assert.equal(await h.poller.poll(), "redirect");
    h.reply(response(302, null));
    assert.equal(await h.poller.poll(), "redirect");
    h.reply(response(404, null));
    assert.equal(await h.poller.poll(), "http");
    assert.deepEqual(h.events.map((event) => event[1]), ["network", "http", "redirect", "redirect", "http"]);
    h.reply(response(304, null));
    await h.poller.poll();
    assert.equal(h.events.at(-1)[0], "304");
    h.reply(response(200, payload(che(1)), { ETag: '"v"' }));
    await h.poller.poll();
    assert.equal(h.events.at(-1)[0], "payload");
    assert.equal(pollTimers(h).length, 1, "polling keeps going after a failure");
});

test("an invalid body or a render error is a failure and does not store the ETag", async () => {
    const h = harness();
    h.reply(response(200, { nope: true }, { ETag: '"bad"' }));
    assert.equal(await h.poller.start(), "invalid");
    const broken = harness({ onPayload: () => { throw new Error("boom"); } });
    broken.reply(response(200, payload(che(1)), { ETag: '"v1"' }));
    assert.equal(await broken.poller.start(), "render");
    broken.reply(response(304, null));
    await broken.poller.poll();
    assert.equal(broken.calls[1].request.headers["If-None-Match"], undefined);
});

test("polls never overlap", async () => {
    const h = harness();
    let release;
    h.reply(() => new Promise((resolve) => { release = resolve; }));
    const first = h.poller.start();
    assert.equal(await h.poller.poll(), "skipped");
    assert.equal(h.calls.length, 1);
    release(response(304, null));
    await first;
    assert.equal(h.poller.state.inFlight, false);
});

test("a poll that hangs is aborted after 10 seconds and reported as lost", async () => {
    const h = harness();
    h.reply((request) => new Promise((resolve, reject) => {
        request.signal.addEventListener("abort", () => reject(new Error("AbortError")));
    }));
    const pending = h.poller.start();
    const timeout = [...h.timers.values()].find((timer) => timer.ms === 10000);
    assert.ok(timeout, "a 10 s abort timer is armed");
    timeout.fn();
    assert.equal(await pending, "timeout");
    assert.deepEqual(h.events.at(-1), ["fail", "timeout", null]);
    assert.equal(h.poller.state.inFlight, false);
    assert.equal(pollTimers(h).length, 1);
});

test("hidden tab pauses polling and showing it polls at once", async () => {
    const h = harness();
    h.reply(response(304, null));
    await h.poller.start();
    assert.equal(pollTimers(h).length, 1);
    h.hidden = true;
    h.poller.onVisibilityChange();
    assert.equal(pollTimers(h).length, 0, "the pending poll is cancelled");
    assert.equal(await h.poller.poll(), "hidden");
    assert.equal(h.calls.length, 1);
    h.hidden = false;
    h.reply(response(304, null));
    h.poller.onVisibilityChange();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(h.calls.length, 2, "polled immediately, not after 2 s");
    assert.equal(pollTimers(h).length, 1);
});

test("hiding the tab during a poll aborts it quietly; showing it again polls right away", async () => {
    const h = harness();
    h.reply((request) => new Promise((resolve, reject) => {
        request.signal.addEventListener("abort", () => reject(new Error("AbortError")));
    }));
    const pending = h.poller.start();
    h.hidden = true;
    h.poller.onVisibilityChange();
    assert.equal(await pending, "aborted");
    assert.deepEqual(kinds(h), [], "no Connection lost for a pause");
    assert.equal(pollTimers(h).length, 0);
    h.hidden = false;
    h.reply(response(304, null));
    h.poller.onVisibilityChange();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(h.calls.length, 2);
});

test("showing the tab while a poll is still finishing queues exactly one more poll", async () => {
    const h = harness();
    let release;
    h.reply(() => new Promise((resolve) => { release = resolve; }));
    const first = h.poller.start();
    h.poller.onVisibilityChange();
    h.poller.onVisibilityChange();
    h.reply(response(304, null));
    release(response(304, null));
    await first;
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(h.calls.length, 2);
});

test("stop cancels the timer and the in-flight poll", async () => {
    const h = harness();
    h.reply(response(304, null));
    await h.poller.start();
    h.poller.stop();
    assert.equal(pollTimers(h).length, 0);
    assert.equal(await h.poller.poll(), "hidden");
});

/* ---------- time ---------- */

test("times use the terminal zone with a UTC offset label, never a bare '- UTC'", () => {
    assert.equal(live.formatTerminalTime("2026-12-01T08:14:58.000000Z", "Europe/Madrid"), "2026-12-01 09:14:58 Europe/Madrid (UTC+01:00)");
    assert.equal(live.formatTerminalTime("2026-07-01T08:14:58Z", "Europe/Madrid"), "2026-07-01 10:14:58 Europe/Madrid (UTC+02:00)");
    assert.equal(live.formatTerminalTime("2026-12-01T08:14:58Z", "UTC"), "2026-12-01 08:14:58 UTC+00:00");
    assert.equal(live.formatTerminalTime("2026-12-01T08:14:58Z", "Mars/Olympus"), "2026-12-01 08:14:58 UTC+00:00");
    assert.equal(live.formatTerminalTime("2026-12-01T08:14:58Z", undefined), "2026-12-01 08:14:58 UTC+00:00");
    assert.equal(live.formatTerminalTime("2026-12-01T00:30:00Z", "Asia/Kolkata"), "2026-12-01 06:00:00 Asia/Kolkata (UTC+05:30)");
    assert.equal(live.formatTerminalTime("2026-12-01T05:00:00Z", "America/New_York"), "2026-12-01 00:00:00 America/New_York (UTC-05:00)");
    for (const empty of [null, undefined, "", "not a date"]) assert.equal(live.formatTerminalTime(empty, "Europe/Madrid"), "\u2014");
});

test("the Updated stamp shows the clock and offset", () => {
    assert.equal(live.formatStamp(new Date("2026-12-01T08:15:02Z"), "Europe/Madrid"), "Updated 09:15:02 UTC+01:00");
    assert.equal(live.formatStamp(new Date("2026-12-01T08:15:02Z"), "UTC"), "Updated 08:15:02 UTC+00:00");
    assert.equal(live.formatStamp(new Date("2026-12-01T08:15:02Z"), undefined), "Updated 08:15:02 UTC+00:00");
});

/* ---------- current action ---------- */

const STATES = [
    ["Discharging", "Discharging QZXU1234568 from the vessel", "work"],
    ["Loading", "Loading QZXU1234568 onto the truck", "work"],
    ["Driving", "Driving to the quay with QZXU1234568", "work"],
    ["Moving", "Moving to bay 12", "work"],
    ["Stacking", "Stacking QZXU1234568 at 04-12-1", "work"],
    ["Assigned", "Assigned QZXU1234568", "work"],
    ["Waiting", "Waiting for TT01 at the quay", "wait"],
    ["Hand-off", "Handing over QZXU1234568 to TT01", "work"],
    ["Idle", "Idle since 19:12 UTC", "idle"],
    ["Failed", "Job failed: blocked slot", "alert"],
    ["Cancelled", "Job cancelled", "alert"],
    ["Maintenance", "Maintenance", "off"],
    ["Powered off", "Powered off", "off"],
    ["Unavailable", "Unavailable", "off"],
];

test("every state gets a pill category and shows the backend tag and summary", () => {
    for (const [tag, summary, category] of STATES) {
        const result = live.actionSummary({ tag, summary, status: "executing", command_type: "qc_discharge" });
        assert.deepEqual(result, { tag, summary, category }, tag);
    }
    assert.deepEqual(live.actionSummary({ tag: "Idle" }), { tag: "Idle", summary: "Idle", category: "idle" });
    assert.deepEqual(live.actionSummary({ tag: "Brand new", summary: "Doing it" }), { tag: "Brand new", summary: "Doing it", category: "idle" });
    for (const empty of [null, undefined, {}, "x"]) assert.deepEqual(live.actionSummary(empty), { tag: "", summary: "", category: "idle" });
});

test("action details: order, container, step, partner and start time; nulls are left out", () => {
    const details = live.actionDetails(che(1).current_action, "Europe/Madrid");
    assert.deepEqual(details, [
        { label: "Order", value: "#41" },
        { label: "Container", value: "QZXU1234568" },
        { label: "Step", value: "Step 1 of 3" },
        { label: "Hand-off partner", value: "TT01" },
        { label: "Started", value: "2026-12-01 09:14:50 Europe/Madrid (UTC+01:00)" },
    ]);
    assert.deepEqual(live.actionDetails({
        order_id: null, container_number: null, step_number: null, total_steps: null, handoff_partner: null, started_at: null,
    }, "UTC"), []);
    assert.deepEqual(live.actionDetails({ step_number: 2, total_steps: null }, "UTC"), [{ label: "Step", value: "Step 2" }]);
    assert.deepEqual(live.actionDetails(null, "UTC"), []);
    assert.ok(!live.actionDetails({ started_at: null }, "UTC").some((entry) => entry.value.includes("UTC")), "no '- UTC'");
});

test("raw status, command and hand-off role fields are never read by the script", () => {
    const source = fs.readFileSync(path.join(__dirname, "equipment_console_live.js"), "utf8");
    for (const word of ["command_type", "command_status", "handoff_role", "idle_since", "action.status", "raw_state"]) {
        assert.ok(!source.includes(word), `${word} must not appear in the console script`);
    }
    assert.ok(!/<\/script|<!--/i.test(source), "the file is inlined into a <script> element");
    assert.ok(!/https?:\/\//.test(source.replace(/\/\*[\s\S]*?\*\//, "")), "no external URLs");
});

/* ---------- OT-1 (b): the "No result" hint ---------- */

const NO_RESULT = {
    no_result: true,
    no_result_badge: "No result",
    no_result_summary: "No result since 08:12 UTC",
    no_result_detail: "QC01: no result for 3 min 20 s on QZXU1234568 (order #41), discharging. Last progress 08:12 UTC.",
    no_result_for_sim_s: 200,
    no_result_since_sim_ms: 0,
    no_result_since: "2026-12-01T08:12:00.000000Z",
};

test("noResultView: only an overdue leg (no_result === true) has a hint, with the backend's words", () => {
    assert.deepEqual(live.noResultView({ ...che(1).current_action, ...NO_RESULT }), {
        badge: "No result",
        summary: "No result since 08:12 UTC",
        detail: NO_RESULT.no_result_detail,
    });
    // Off, missing, or not exactly true: nothing to show.
    assert.equal(live.noResultView({ ...che(1).current_action, no_result: false, no_result_badge: null }), null);
    assert.equal(live.noResultView({ ...che(1).current_action, no_result: "true", no_result_badge: "No result" }), null);
    for (const empty of [null, undefined, {}, "x", 1]) assert.equal(live.noResultView(empty), null);
    // A payload that predates #118 (no no_result keys at all) is fine.
    assert.equal(live.noResultView(che(1).current_action), null);
    // Missing words fall back to the badge, never to an empty pill.
    assert.deepEqual(live.noResultView({ no_result: true }), { badge: "No result", summary: "No result", detail: "" });
});

test("noResultView is additive: the action tag and summary stay as they were", () => {
    const action = { ...che(1).current_action, ...NO_RESULT };
    assert.deepEqual(live.actionSummary(action), { tag: "Discharging", summary: "Discharging QZXU1234568 from the vessel", category: "work" });
    assert.deepEqual(live.actionDetails(action, "Europe/Madrid"), live.actionDetails(che(1).current_action, "Europe/Madrid"));
});

test("an overdue stalled leg shows the No result badge in the list and the summary and detail in the inspector", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1, { current_action: { ...che(1).current_action, ...NO_RESULT } }), che(2)));
    const [row1, row2] = p.tbody.children;
    const pill = row1.querySelector('[data-role="no-result-tag"]');
    assert.equal(pill.hidden, false);
    assert.equal(pill.textContent, "No result");
    assert.equal(pill.className, "action-tag action-alert");
    assert.equal(pill.getAttribute("title"), NO_RESULT.no_result_detail);
    // The normal action pill is still there beside it.
    assert.equal(row1.querySelector('[data-role="action-tag"]').textContent, "Discharging");
    assert.equal(row2.querySelector('[data-role="no-result-tag"]').hidden, true);

    const block = p.inspector.querySelector('[data-role="no-result"]');
    assert.equal(block.hidden, false);
    assert.equal(block.querySelector('[data-role="no-result-tag-detail"]').textContent, "No result");
    assert.equal(block.querySelector('[data-role="no-result-tag-detail"]').className, "action-tag action-alert");
    assert.equal(block.querySelector('[data-role="no-result-summary"]').textContent, "No result since 08:12 UTC");
    assert.equal(block.querySelector('[data-role="no-result-detail"]').textContent, NO_RESULT.no_result_detail);
    assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, "Discharging QZXU1234568 from the vessel");
});

test("the No result badge clears on the next poll when the leg reports again", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1, { current_action: { ...che(1).current_action, ...NO_RESULT } }), che(2)));
    view.applyPayload(payload(che(1), che(2)));
    const pill = p.tbody.children[0].querySelector('[data-role="no-result-tag"]');
    assert.equal(pill.hidden, true);
    assert.equal(pill.textContent, "");
    assert.equal(pill.getAttribute("title"), "");
    const block = p.inspector.querySelector('[data-role="no-result"]');
    assert.equal(block.hidden, true);
    assert.equal(block.querySelector('[data-role="no-result-summary"]').textContent, "");
    assert.equal(block.querySelector('[data-role="no-result-detail"]').textContent, "");
    assert.equal(block.querySelector('[data-role="no-result-tag-detail"]').hidden, true);
});

test("a Waiting line can carry the hint, and it stays Waiting, never Running", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const waiting = {
        tag: "Waiting", summary: "Waiting for RTG01 at BLOCK01-TL.01", status: "waiting", ...NO_RESULT,
        no_result_detail: "TT01: no result for 3 min on QZXU1234568 (order #41), waiting. Last progress 08:12 UTC.",
    };
    view.applyPayload(payload(che(1, { current_action: waiting }), che(2)));
    const row = p.tbody.children[0];
    assert.equal(row.querySelector('[data-role="action-tag"]').textContent, "Waiting");
    assert.equal(row.querySelector('[data-role="action-tag"]').className, "action-tag action-wait");
    assert.equal(row.querySelector('[data-role="no-result-tag"]').textContent, "No result");
    assert.ok(!/running/i.test(allText(row) + allText(p.inspector)));
});

test("a truck that has arrived and waits for its next job has no hint (the backend sends no_result false)", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const parked = {
        tag: "Driving", summary: "Driving to BLOCK01-TL.01 with QZXU1234568", status: "executing",
        order_id: 41, no_result: false, no_result_badge: null, no_result_summary: null, no_result_detail: null,
        no_result_for_sim_s: null, no_result_since_sim_ms: null, no_result_since: null,
    };
    view.applyPayload(payload(che(1, { current_action: parked }), che(2)));
    assert.equal(p.tbody.children[0].querySelector('[data-role="no-result-tag"]').hidden, true);
    assert.equal(p.inspector.querySelector('[data-role="no-result"]').hidden, true);
    assert.ok(!allText(p.tbody).includes("No result"));
    assert.ok(!allText(p.inspector).includes("No result"));
});

test("a parked truck's 'Waiting for next job since HH:MM' line is Waiting, never Running", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const parked = {
        tag: "Waiting", summary: "Waiting for next job since 09:51", status: "executing",
        order_id: 41, container_number: "QZXU1234568", step_number: 2, total_steps: 3,
        no_result: false, no_result_badge: null, no_result_summary: null, no_result_detail: null,
    };
    view.applyPayload(payload(che(1, { current_action: parked }), che(2)));
    const row = p.tbody.children[0];
    const pill = row.querySelector('[data-role="action-tag"]');
    assert.equal(pill.textContent, "Waiting");
    assert.equal(pill.className, "action-tag action-wait");
    assert.equal(pill.getAttribute("title"), "Waiting for next job since 09:51");
    assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, "Waiting for next job since 09:51");
    assert.equal(p.inspector.querySelector('[data-role="action-tag-detail"]').textContent, "Waiting");
    assert.equal(p.inspector.querySelector('[data-role="action-tag-detail"]').className, "action-tag action-wait");
    const text = allText(row) + allText(p.inspector);
    assert.ok(!/running/i.test(text));
    assert.ok(!/Driving/.test(text));
    assert.ok(!/Complete/.test(text));
});

// D-120 (Yael, option A): the backend builds the line; the live refresh shows
// it as sent. A laden truck waiting for the yard crane names the RTG, the
// transfer-lane slot and the box; "Waiting for next job since HH:MM" stays
// for every other parked truck. An empty truck with no planned leg left
// reads "Idle since HH:MM" (Yael, 10 Dec 13:01; D-120 update).
function waitingRow(summary) {
    return {
        tag: "Waiting", summary, status: "executing",
        order_id: 41, container_number: "QZXU1234568",
        no_result: false, no_result_badge: null, no_result_summary: null, no_result_detail: null,
    };
}

test("D-120: a laden truck waiting for the RTG shows 'Waiting for RTG01 at BLOCK01-TL.01 with {box} since HH:MM'", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const line = "Waiting for RTG01 at BLOCK01-TL.01 with QZXU1234568 since 09:51";
    view.applyPayload(payload(che(1, { current_action: waitingRow(line) }), che(2)));
    const pill = p.tbody.children[0].querySelector('[data-role="action-tag"]');
    assert.equal(pill.textContent, "Waiting");
    assert.equal(pill.className, "action-tag action-wait");
    assert.equal(pill.getAttribute("title"), line);
    assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, line);
    assert.equal(p.inspector.querySelector('[data-role="action-tag-detail"]').textContent, "Waiting");
    assert.ok(!allText(p.tbody).includes("Waiting for next job"));
    assert.ok(!allText(p.inspector).includes("Waiting for next job"));
});

test("D-120: a parked non-laden truck's 'Waiting for next job since HH:MM' line is shown as sent", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const line = "Waiting for next job since 09:51";
    view.applyPayload(payload(che(1, { current_action: waitingRow(line) }), che(2)));
    const pill = p.tbody.children[0].querySelector('[data-role="action-tag"]');
    assert.equal(pill.textContent, "Waiting");
    assert.equal(pill.getAttribute("title"), line);
    assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, line);
    assert.ok(!allText(p.inspector).includes("Waiting for RTG"));
});

test("D-120: the live refresh swaps the old parked line for the laden-truck line", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1, { current_action: waitingRow("Waiting for next job since 09:51") }), che(2)));
    const summary = p.inspector.querySelector('[data-role="action-summary"]');
    assert.equal(summary.textContent, "Waiting for next job since 09:51");
    const laden = "Waiting for RTG01 at BLOCK01-TL.01 with QZXU1234568 since 09:51";
    view.applyPayload(payload(che(1, { current_action: waitingRow(laden) }), che(2)));
    assert.equal(summary.textContent, laden);
});

test("the hint is plain text: markup in the words is never turned into elements", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const hostile = { ...NO_RESULT, no_result_summary: "<b>No result</b>", no_result_detail: "<img src=x onerror=1>" };
    view.applyPayload(payload(che(1, { current_action: { ...che(1).current_action, ...hostile } }), che(2)));
    assert.equal(p.inspector.querySelector('[data-role="no-result-summary"]').textContent, "<b>No result</b>");
    assert.ok(!p.doc.createdTags.includes("img") && !p.doc.createdTags.includes("b"));
});

test("rebuilt list rows get a hidden No result slot and fill it", () => {
    const p = page({ rows: [1] });
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1), che(3, { current_action: { ...che(3).current_action, ...NO_RESULT } })));
    const rows = p.tbody.children;
    assert.equal(rows.length, 2);
    assert.equal(rows[0].querySelector('[data-role="no-result-tag"]').hidden, true);
    assert.equal(rows[1].querySelector('[data-role="no-result-tag"]').textContent, "No result");
});

test("the No result hint does not touch the map items", () => {
    const items = live.mapItems([che(1, { current_action: { ...che(1).current_action, ...NO_RESULT } })]);
    assert.deepEqual(items, live.mapItems([che(1)]));
});

/* ---------- the view ---------- */

const CONFIG = { live_url: "/equipment/live.json", site_id: "", zones: { 1: "Europe/Madrid" }, stamp_zone: "Europe/Madrid" };

function allText(node) { return node.textContent; }

test("a 200 updates the list, the inspector and returns map items", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const items = view.applyPayload(payload(che(1), che(2, { working: true, current_action: { tag: "Waiting", summary: "Waiting for TT01", status: "waiting" } })));
    const [row1, row2] = p.tbody.children;
    assert.equal(row1.querySelector('[data-role="status-dot"]').className, "status-dot live");
    assert.equal(row2.querySelector('[data-role="status-dot"]').className, "status-dot busy");
    const pill1 = row1.querySelector('[data-role="action-tag"]');
    assert.equal(pill1.hidden, false);
    assert.equal(pill1.textContent, "Discharging");
    assert.equal(pill1.className, "action-tag action-work");
    assert.equal(row2.querySelector('[data-role="action-tag"]').className, "action-tag action-wait");
    assert.equal(row1.querySelector('[data-role="equipment-energy"]').textContent, "75%");
    assert.equal(row1.className, "selected");
    assert.equal(row2.className, "");
    assert.equal(p.count.textContent, "2");

    const section = p.inspector.querySelector('[data-role="current-action"]');
    assert.equal(section.querySelector('[data-role="action-summary"]').textContent, "Discharging QZXU1234568 from the vessel");
    assert.equal(section.querySelector('[data-role="action-tag-detail"]').textContent, "Discharging");
    const dl = section.querySelector('[data-role="action-details"]');
    assert.equal(dl.hidden, false);
    assert.deepEqual(dl.children.map((wrap) => [wrap.children[0].textContent, wrap.children[1].textContent]), [
        ["Order", "#41"],
        ["Container", "QZXU1234568"],
        ["Step", "Step 1 of 3"],
        ["Hand-off partner", "TT01"],
        ["Started", "2026-12-01 09:14:50 Europe/Madrid (UTC+01:00)"],
    ]);
    const facts = Object.fromEntries(p.facts.children.map((f) => [f.children[0].textContent, f.children[1].textContent]));
    assert.deepEqual(facts, {
        "Latitude": "17.9400000", "Longitude": "-102.1500000", "Heading": "90.0\u00b0", "Speed": "1.25 m/s",
        "Fuel": "80.0%", "Energy": "75.4%", "Source": "Simulator", "Device link": "Connected", "Session": "abc",
        "Last seen": "2026-12-01 09:14:58 Europe/Madrid (UTC+01:00)",
    });
    assert.equal(items.length, 2);
    assert.deepEqual(items[0], {
        id: 1, name: "QC01", type: "STS", latitude: 17.94, longitude: -102.15, rotation: 90,
        powered_on: true, working: false, available: true, stale: false,
        action_tag: "Discharging", action_category: "work",
    });
});

test("POL-9: map items carry the current-action group for the icon colour, nothing raw", () => {
    const view = live.createView(page().doc, { site_id: "" });
    const items = view.applyPayload(payload(
        che(1, { current_action: { tag: "Waiting", summary: "Waiting for TT01", command_status: "acknowledged" } }),
        che(2, { current_action: null }),
        che(3, { current_action: { tag: "Failed", summary: "Command failed" } }),
    ));
    assert.deepEqual(items.map((item) => [item.action_tag, item.action_category]), [["Waiting", "wait"], ["", ""], ["Failed", "alert"]]);
    for (const item of items) {
        assert.equal(Object.keys(item).some((key) => /status|command/.test(key)), false);
    }
});

test("raw command fields never reach the operator text", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    for (const [tag, summary] of STATES) {
        view.applyPayload(payload(che(1, {
            current_action: {
                status: "RAW_STATUS", tag, summary, order_id: 41, container_number: "QZXU1234568", step_number: 1, total_steps: 3,
                handoff_partner: "TT01", handoff_role: "RAW_ROLE", started_at: null,
                command_type: "RAW_COMMAND", command_status: "RAW_CMD_STATUS", idle_since: "2026-12-01T08:00:00Z",
            },
        }), che(2)));
        const text = allText(p.inspector) + allText(p.tbody);
        for (const raw of ["RAW_STATUS", "RAW_COMMAND", "RAW_ROLE", "RAW_CMD_STATUS", "qc_discharge", "giver", "executing", "acknowledged"]) {
            assert.ok(!text.includes(raw), `${raw} leaked for ${tag}`);
        }
        assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, summary);
        assert.ok(!allText(p.inspector).includes("\u2014 UTC"));
    }
});

test("no current action: a plain message, no pill, no details", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1, { current_action: null }), che(2, { current_action: undefined })));
    assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, "No current action reported.");
    assert.equal(p.inspector.querySelector('[data-role="action-tag-detail"]').hidden, true);
    assert.equal(p.inspector.querySelector('[data-role="action-details"]').hidden, true);
    assert.equal(p.tbody.children[0].querySelector('[data-role="action-tag"]').hidden, true);
});

test("stale and disconnected machines get the grey dot and the Stale flag", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1, { stale: true }), che(2, { device_connected: false, connected: false, stale: true })));
    const [row1, row2] = p.tbody.children;
    assert.equal(row1.querySelector('[data-role="status-dot"]').className, "status-dot stale");
    assert.equal(row1.querySelector('[data-role="status-dot"]').attrs.title, "Stale");
    assert.equal(row2.querySelector('[data-role="status-dot"]').attrs.title, "Device disconnected");
    assert.equal(p.inspector.querySelector('[data-role="stale-flag"]').hidden, false);
    view.applyPayload(payload(che(1), che(2)));
    assert.equal(p.inspector.querySelector('[data-role="stale-flag"]').hidden, true);
    view.applyPayload(payload(che(1, { powered_on: false }), che(2)));
    assert.equal(p.tbody.children[0].querySelector('[data-role="status-dot"]').className, "status-dot off");
});

test("missing telemetry shows a dash and an empty zone is never printed", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.applyPayload(payload(che(1, {
        latitude: null, longitude: null, heading: null, speed_mps: null, fuel_level: null, energy_level: null,
        simulation_session_id: null, last_seen: null, connected: false,
    }), che(2)));
    const facts = Object.fromEntries(p.facts.children.map((f) => [f.children[0].textContent, f.children[1].textContent]));
    for (const key of ["Latitude", "Longitude", "Heading", "Speed", "Fuel", "Energy", "Session", "Last seen"]) assert.equal(facts[key], "\u2014", key);
    assert.equal(facts["Device link"], "Disconnected");
    assert.equal(p.tbody.children[0].querySelector('[data-role="equipment-energy"]').textContent, "\u2014");
});

test("a CHE without a position is left off the map but stays in the list", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const items = view.applyPayload(payload(che(1, { latitude: null }), che(2)));
    assert.deepEqual(items.map((item) => item.id), [2]);
    assert.equal(p.tbody.children.length, 2);
});

test("the selected CHE stays selected and the inspector follows only that CHE", () => {
    const p = page({ selected: 2 });
    const view = live.createView(p.doc, CONFIG);
    assert.equal(view.selectedId, 2);
    view.applyPayload(payload(che(1), che(2, { latitude: 1.5, current_action: { tag: "Idle", summary: "Idle since 19:12 UTC" } })));
    assert.equal(p.tbody.children[1].className, "selected");
    assert.equal(p.tbody.children[0].className, "");
    assert.equal(p.facts.children[0].children[1].textContent, "1.5000000");
    assert.equal(p.inspector.querySelector('[data-role="action-summary"]').textContent, "Idle since 19:12 UTC");
    assert.equal(p.inspector.getAttribute("data-equipment-id"), "2");
});

test("the override form and the Raw telemetry details are never touched", () => {
    const p = page();
    const lookups = [];
    const formQuery = p.form.querySelector;
    p.form.querySelector = (...args) => { lookups.push(args); return formQuery(...args); };
    p.form.querySelectorAll = (...args) => { lookups.push(args); return []; };
    const [latitude, powered] = p.form.children;
    latitude.value = "99.9"; // the operator is typing
    powered.checked = true;
    const formChildren = [...p.form.children];
    const view = live.createView(p.doc, CONFIG);
    for (let i = 0; i < 3; i += 1) view.applyPayload(payload(che(1, { latitude: 40 + i, powered_on: false }), che(2)));
    assert.equal(latitude.value, "99.9");
    assert.equal(powered.checked, true);
    assert.deepEqual(p.form.children, formChildren);
    assert.equal(p.form.parentNode, p.inspector);
    assert.deepEqual(lookups, []);
    assert.equal(p.details.getAttribute("open"), "", "an opened Raw telemetry stays open");
    assert.equal(p.details.children.length, 0);
    const closed = page();
    const closedView = live.createView(closed.doc, CONFIG);
    closedView.applyPayload(payload(che(1), che(2)));
    assert.equal(closed.details.getAttribute("open"), "");
    closed.details.attrs = {};
    closedView.applyPayload(payload(che(1), che(2)));
    assert.equal(closed.details.getAttribute("open"), null, "a collapsed Raw telemetry stays collapsed");
});

test("equipment that appears or goes away rebuilds only the list rows", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    const inspectorChildren = [...p.inspector.children];
    view.applyPayload(payload(che(1), che(2), che(3, { name: "RTG<b>" })));
    assert.equal(p.tbody.children.length, 3);
    const added = p.tbody.children[2];
    assert.equal(added.getAttribute("data-equipment-id"), "3");
    assert.equal(added.querySelector('[data-role="equipment-name"]').textContent, "RTG<b>", "text, not markup");
    assert.equal(added.querySelector("[href]").getAttribute("href"), "?equipment=3");
    assert.equal(p.tbody.children[0].className, "selected");
    assert.equal(p.count.textContent, "3");
    assert.deepEqual(p.inspector.children, inspectorChildren);
    view.applyPayload(payload(che(2)));
    assert.equal(p.tbody.children.length, 1);
    assert.equal(p.empty.hidden, true);
    view.applyPayload(payload());
    assert.equal(p.tbody.children.length, 0);
    assert.equal(p.empty.hidden, false);
    assert.equal(p.count.textContent, "0");
    assert.deepEqual(p.inspector.children, inspectorChildren);
});

test("rebuilt rows keep the site filter in their links", () => {
    const p = page();
    const view = live.createView(p.doc, { ...CONFIG, site_id: "4" });
    view.applyPayload(payload(che(1), che(2), che(3)));
    assert.equal(p.tbody.children[2].querySelector("[href]").getAttribute("href"), "?site_id=4&equipment=3");
});

test("Updated stamp and Connection lost", () => {
    const p = page();
    const view = live.createView(p.doc, CONFIG);
    view.markLost("network");
    assert.equal(p.lost.hidden, false);
    assert.equal(p.lost.textContent, "Connection lost");
    assert.equal(p.lost.getAttribute("data-reason"), "network");
    view.markLost("redirect");
    assert.match(p.lost.getAttribute("title"), /sign in/);
    view.markFresh(new Date("2026-12-01T08:15:02Z"));
    assert.equal(p.stamp.textContent, "Updated 09:15:02 UTC+01:00");
    assert.equal(p.lost.hidden, true);
    const noZone = page();
    live.createView(noZone.doc, { ...CONFIG, stamp_zone: undefined }).markFresh(new Date("2026-12-01T08:15:02Z"));
    assert.equal(noZone.stamp.textContent, "Updated 08:15:02 UTC+00:00");
});

test("a page without the console pieces does not throw", () => {
    const doc = new Doc([]);
    const view = live.createView(doc, CONFIG);
    assert.deepEqual(view.applyPayload(payload(che(1))).length, 1);
    view.markFresh(new Date());
    view.markLost("http");
});

/* ---------- init: wiring ---------- */

test("init wires the poll, the map event, the stamp and the visibility handler", async () => {
    const p = page();
    p.config.textContent = JSON.stringify({ live_url: "/equipment/live.json", site_id: "3", zones: { 1: "Europe/Madrid" }, stamp_zone: "Europe/Madrid", interval_ms: 2000 });
    const requests = [];
    const timers = [];
    const replies = [response(200, payload(che(1, { latitude: 18 })), { ETag: '"e1"' }), response(304, null)];
    const win = {
        fetch: (url, request) => { requests.push([url, request]); return Promise.resolve(replies.shift()); },
        setTimeout: (fn, ms) => { timers.push([fn, ms]); return timers.length; },
        clearTimeout: () => {},
        AbortController,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
        addEventListener: () => {},
    };
    const mapEvents = [];
    p.doc.addEventListener("oes:equipment-live", (event) => mapEvents.push(event.detail));
    const poller = live.init(win, p.doc);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(requests[0][0], "/equipment/live.json?site_id=3");
    assert.equal(mapEvents.length, 1);
    assert.equal(mapEvents[0].items[0].latitude, 18);
    assert.equal(mapEvents[0].generated_at, "2026-12-01T08:15:00.123456Z");
    assert.match(p.stamp.textContent, /^Updated \d\d:\d\d:\d\d UTC\+01:00$/);
    assert.equal(p.lost.hidden, true);
    assert.equal(p.facts.children[0].children[1].textContent, "18.0000000");

    // a 304 leaves the DOM and the map alone
    const before = p.tbody.children.map((row) => row.textContent);
    const heartbeats = [];
    p.doc.addEventListener("oes:equipment-live-unchanged", () => heartbeats.push(1));
    await poller.poll();
    assert.equal(requests[1][1].headers["If-None-Match"], '"e1"');
    assert.equal(mapEvents.length, 1);
    assert.equal(heartbeats.length, 1, "D-124: a 304 is reported to the map as a heartbeat");
    assert.deepEqual(p.tbody.children.map((row) => row.textContent), before);

    // a failed poll is not a heartbeat
    replies.push(response(500, null));
    await poller.poll();
    assert.equal(heartbeats.length, 1, "a failed poll sends no heartbeat");

    // hidden tab: pause
    p.doc.hidden = true;
    p.doc.dispatchEvent({ type: "visibilitychange" });
    assert.equal(await poller.poll(), "hidden");
});

test("#87 QA: after pagehide stops polling, a bfcache pageshow (persisted) restarts it with a fresh poll", async () => {
    const p = page();
    const requests = [];
    const timers = new Map();
    let nextTimer = 1;
    const listeners = {};
    const win = {
        fetch: (url, request) => { requests.push(url); return Promise.resolve(response(200, payload(che(1)))); },
        setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, { fn, ms }); return id; },
        clearTimeout: (id) => { timers.delete(id); },
        AbortController,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
        addEventListener: (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); },
    };
    const fireWin = (name, event) => (listeners[name] || []).forEach((fn) => fn(event));
    const poller = live.init(win, p.doc);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(requests.length, 1);
    assert.equal(poller.state.running, true);
    assert.ok(listeners.pageshow && listeners.pageshow.length === 1, "pageshow listener registered");

    // Leaving the page (into the bfcache) stops the poller and its timer.
    fireWin("pagehide", { persisted: true });
    assert.equal(poller.state.running, false);
    assert.equal([...timers.values()].filter((timer) => timer.ms === 2000).length, 0);

    // A normal (non-persisted) pageshow does nothing: that is a fresh page load.
    fireWin("pageshow", { persisted: false });
    assert.equal(poller.state.running, false);
    assert.equal(requests.length, 1);

    // Back/Forward restores the page from the bfcache: polling restarts at once.
    fireWin("pageshow", { persisted: true });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(poller.state.running, true);
    assert.equal(requests.length, 2, "a fresh poll right away");
    assert.equal([...timers.values()].filter((timer) => timer.ms === 2000).length, 1, "and the 2 s cadence again");

    // A second persisted pageshow while already running does not double the polling.
    fireWin("pageshow", { persisted: true });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(requests.length, 2);
});

test("init does nothing without a config or without fetch", () => {
    const p = page();
    assert.equal(live.init({ fetch: () => {} }, new Doc([])), null);
    p.config.textContent = "{not json";
    assert.equal(live.init({ fetch: () => {} }, p.doc), null);
    p.config.textContent = JSON.stringify({ live_url: "/x" });
    assert.equal(live.init({}, p.doc), null);
});

test("tag vocabulary stays in step with the backend wording", () => {
    for (const tag of ["Idle", "Assigned", "Discharging", "Loading", "Waiting", "Driving", "Moving", "Stacking", "Hand-off", "Failed", "Cancelled", "Maintenance", "Powered off", "Unavailable"]) {
        assert.ok(live.TAG_CATEGORY[tag], tag);
    }
    assert.equal(live.INTERVAL_MS, 2000);
    assert.equal(live.TIMEOUT_MS, 10000);
});
