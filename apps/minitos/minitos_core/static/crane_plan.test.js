"use strict";

// POL-11 FE: crane_plan_live.js. Markup (against the golden HTML the Django template also
// has to produce), words, times, and the poll loop on a tiny fake DOM.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const live = require("./crane_plan_live.js");

const FIXTURES = path.join(__dirname, "..", "test_fixtures", "crane_plan");
const plan = JSON.parse(fs.readFileSync(path.join(FIXTURES, "plan.json"), "utf8"));
const config = JSON.parse(fs.readFileSync(path.join(FIXTURES, "config.json"), "utf8"));
const golden = fs.readFileSync(path.join(FIXTURES, "body.golden.html"), "utf8").trim();

const clone = (value) => JSON.parse(JSON.stringify(value));
const textOf = (html) => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");

test("the markup is exactly the golden HTML the Django template also produces", () => {
    assert.equal(live.renderBody(plan, config), golden);
});

test("the golden page has the SME words: Discharge / Load, Done, Remaining, Quay crane (QC)", () => {
    const html = live.renderBody(plan, config);
    assert.match(html, /Quay crane \(QC\)/);
    assert.match(html, /<td data-cp-field="move">Discharge<\/td>/);
    assert.match(html, /<td data-cp-field="move">Load<\/td>/);
    assert.doesNotMatch(html, /Move In|Move Out|Complete/);
    assert.match(html, /cp-pill-complete">Done</);
    assert.match(html, /data-count="remaining"/);
});

test("counts: remaining is planned + released + in progress; draft/failed/cancelled only when non-zero", () => {
    const items = live.countItems({ planned: 2, released: 1, in_progress: 3, done: 4, draft: 0, failed: 0, cancelled: 0, total: 10 }, config);
    assert.deepEqual(items.map((item) => [item.key, item.value]), [
        ["planned", 2], ["released", 1], ["in_progress", 3], ["done", 4], ["remaining", 6], ["total", 10],
    ]);
    const withExtras = live.countItems({ planned: 0, released: 0, in_progress: 0, done: 0, draft: 1, failed: 0, cancelled: 2, total: 3 }, config);
    assert.deepEqual(withExtras.map((item) => item.key).slice(6), ["draft", "cancelled"]);
    assert.equal(withExtras.find((item) => item.key === "remaining").value, 0);
    assert.deepEqual(live.countItems({}, config).map((item) => item.value), [0, 0, 0, 0, 0, 0]);
});

test("move types: IN Discharge, OT Load, others plain, unknown and empty gracefully", () => {
    assert.equal(live.orderTypeLabel("IN", config), "Discharge");
    assert.equal(live.orderTypeLabel("OT", config), "Load");
    assert.equal(live.orderTypeLabel("HK", config), "Housekeeping");
    assert.equal(live.orderTypeLabel("SF", config), "Shift");
    assert.equal(live.orderTypeLabel("XX", config), "Other move (XX)");
    assert.equal(live.orderTypeLabel(null, config), "-");
});

test("one word for finished: complete and done both read Done; unknown status uses its display text", () => {
    assert.equal(live.statusLabel({ status: "complete", status_display: "Complete" }, config), "Done");
    assert.equal(live.statusLabel({ status: "done" }, config), "Done");
    assert.equal(live.statusLabel({ status: "in_progress" }, config), "In progress");
    assert.equal(live.statusLabel({ status: "parked", status_display: "Parked" }, config), "Parked");
    assert.equal(live.statusLabel({}, config), "-");
});

test("times: terminal zone with the UTC offset (winter and summer), '-' with no zone when empty", () => {
    const madrid = { missing: "-", timezone: "Europe/Madrid" };
    assert.deepEqual(live.localTime("2026-12-02T09:15:00+00:00", madrid), { text: "2026-12-02 10:15", zone: "UTC+01:00" });
    assert.deepEqual(live.localTime("2026-07-02T09:15:00+00:00", madrid), { text: "2026-07-02 11:15", zone: "UTC+02:00" });
    assert.deepEqual(live.localTime("2026-12-02T00:05:00+00:00", { missing: "-", timezone: "UTC" }), { text: "2026-12-02 00:05", zone: "UTC+00:00" });
    assert.deepEqual(live.localTime("2026-12-02T09:15:00+00:00", { missing: "-", timezone: "America/Sao_Paulo" }), { text: "2026-12-02 06:15", zone: "UTC-03:00" });
    assert.deepEqual(live.localTime("2026-12-02T09:15:00+00:00", { missing: "-", timezone: "Asia/Kolkata" }), { text: "2026-12-02 14:45", zone: "UTC+05:30" });
    assert.deepEqual(live.localTime(null, madrid), { text: "-", zone: "" });
    assert.deepEqual(live.localTime("", madrid), { text: "-", zone: "" });
    assert.deepEqual(live.localTime("not a time", madrid), { text: "not a time", zone: "" });
    assert.equal(live.localTime("2026-12-02T09:15:00+00:00", { missing: "-", timezone: "Not/AZone" }).zone, "UTC+00:00");
});

test("midnight does not print as hour 24", () => {
    assert.equal(live.localTime("2026-12-02T23:05:00+00:00", { missing: "-", timezone: "Europe/Madrid" }).text, "2026-12-03 00:05");
});

test("the 'Updated' stamp is HH:MM:SS with the zone and offset", () => {
    const stamp = live.stampFrom(new Date("2026-12-02T08:41:07Z"), { timezone: "Europe/Madrid" });
    assert.equal(live.stampText(stamp), "Updated 09:41:07 Europe/Madrid (UTC+01:00)");
    assert.equal(live.stampText(live.stampFrom(new Date("2026-12-02T08:41:07Z"), { timezone: "UTC" })), "Updated 08:41:07 UTC+00:00");
});

test("empty states: no queues, a queue without jobs; unassigned crane title", () => {
    const empty = { visit: {}, cranes: [], job_counts: { planned: 0, released: 0, in_progress: 0, done: 0, draft: 0, failed: 0, cancelled: 0, total: 0 } };
    const html = live.renderBody(empty, config);
    assert.match(html, /data-cp="no-queues">No work queues are linked to this vessel visit yet\./);
    assert.doesNotMatch(html, /cp-chip-draft|cp-chip-failed|cp-chip-cancelled/);
    const rendered = live.renderBody(plan, config);
    assert.match(rendered, /data-cp="no-jobs">No jobs in this queue yet\./);
    assert.match(rendered, /<span class="cp-crane-name">Unassigned crane<\/span>/);
});

test("everything from the data is escaped", () => {
    const hostile = clone(plan);
    hostile.cranes[0].crane.name = '<img src=x onerror=alert(1)>';
    hostile.cranes[0].queues[0].name = '"><script>alert(1)</script>';
    hostile.cranes[0].queues[0].jobs[0].container_number_display = "<b>x</b>";
    const html = live.renderBody(hostile, config);
    assert.doesNotMatch(html, /<img|<script|<b>x/);
    assert.match(html, /&lt;img src=x/);
});

test("isPlan accepts a crane plan and refuses anything else", () => {
    assert.equal(live.isPlan(plan), true);
    for (const bad of [null, {}, "x", [], { cranes: {}, job_counts: {} }, { cranes: [] }, { job_counts: {} }]) {
        assert.equal(live.isPlan(bad), false);
    }
});

// ---- the poll loop on a fake DOM ------------------------------------------------------------

class Details {
    constructor(id, open = true) {
        this.id = id; this.open = open; this.scrollLeft = 0;
        this.scroller = { scrollLeft: 0 };
        this.summary = { tagName: "SUMMARY", focused: 0, focus() { this.focused += 1; } };
    }
    getAttribute(name) { return name === "data-queue-id" ? this.id : null; }
    querySelector(selector) { return selector === ".cp-scroll" ? this.scroller : selector === "summary" ? this.summary : null; }
}

function setup(options = {}) {
    const listeners = { doc: {}, win: {} };
    const timers = [];
    const detailsList = options.details || [];
    const body = {
        innerHTML: "initial",
        querySelectorAll: () => detailsList,
        contains: () => false,
    };
    const status = { textContent: "Updated 09:00:00 UTC+00:00" };
    const lost = { textContent: "" };
    const section = {
        getAttribute: (name) => (name === "data-cp-url" ? "/plan.json" : null),
        querySelector: (selector) => ({ "[data-cp-body]": body, "[data-cp-status]": status, "[data-cp-lost]": lost })[selector],
    };
    const doc = {
        hidden: false,
        activeElement: null,
        addEventListener: (name, handler) => { listeners.doc[name] = handler; },
    };
    let scrolls = [];
    const fetches = [];
    const win = {
        scrollX: 0, scrollY: 480,
        scrollTo: (x, y) => { scrolls.push([x, y]); win.scrollX = x; win.scrollY = y; },
        addEventListener: (name, handler) => { listeners.win[name] = handler; },
        setTimeout: (fn, ms) => {
            const timer = { ms, live: true, fn: () => { timer.live = false; return fn(); } };
            timers.push(timer);
            return timers.length - 1;
        },
        clearTimeout: (id) => { if (id !== null && timers[id]) timers[id].live = false; },
        AbortController: class { constructor() { this.signal = {}; this.aborted = false; } abort() { this.aborted = true; } },
        fetch: (url, init) => {
            const call = { url, init, resolve: null, reject: null };
            fetches.push(call);
            return new Promise((resolve, reject) => { call.resolve = resolve; call.reject = reject; });
        },
    };
    const controller = live.createController(section, doc, win, config, options.initial === undefined ? plan : options.initial, options.settings);
    return { controller, body, status, lost, doc, win, listeners, timers, fetches, scrolls: () => scrolls };
}

const ok = (data, dateHeader) => ({
    ok: true, type: "basic", redirected: false, status: 200,
    headers: { get: (name) => (name === "Date" && dateHeader ? dateHeader : null) },
    json: async () => data,
});
const flush = () => new Promise((resolve) => setImmediate(resolve));
const liveTimers = (env) => env.timers.filter((timer) => timer.live);

test("a poll is scheduled every 5 s, same-origin credentials, no-store, redirects not followed", async () => {
    const env = setup();
    assert.equal(liveTimers(env).length, 1);
    assert.equal(liveTimers(env)[0].ms, 5000);
    liveTimers(env)[0].fn();
    assert.equal(env.fetches.length, 1);
    assert.equal(env.fetches[0].url, "/plan.json");
    assert.equal(env.fetches[0].init.credentials, "same-origin");
    assert.equal(env.fetches[0].init.cache, "no-store");
    assert.equal(env.fetches[0].init.redirect, "manual");
    env.fetches[0].resolve(ok(plan, "Wed, 02 Dec 2026 08:41:07 GMT"));
    await flush();
    assert.equal(env.status.textContent, "Updated 09:41:07 Europe/Madrid (UTC+01:00)");
});

test("unchanged data does not redraw; changed data redraws once and keeps scroll, open state and table scroll", async () => {
    const queue21 = new Details("21", false);
    queue21.scroller.scrollLeft = 120;
    const env = setup({ details: [queue21] });
    liveTimers(env)[0].fn();
    env.fetches[0].resolve(ok(plan));
    await flush();
    assert.equal(env.body.innerHTML, "initial");
    assert.equal(env.controller.state.renders, 0);

    const changed = clone(plan);
    changed.cranes[0].queues[0].jobs[3].status = "released";
    changed.cranes[0].queues[0].jobs[3].released_at = "2026-12-02T10:00:00+00:00";
    liveTimers(env)[0].fn();
    env.fetches[1].resolve(ok(changed));
    await flush();
    assert.equal(env.controller.state.renders, 1);
    assert.equal(env.body.innerHTML, live.renderBody(changed, config));
    assert.equal(queue21.open, false, "a closed queue stays closed");
    assert.equal(queue21.scroller.scrollLeft, 120);
    assert.equal(env.win.scrollY, 480);
});

test("requests never overlap: a due timer while one is in flight starts nothing", async () => {
    const env = setup();
    liveTimers(env)[0].fn();
    assert.equal(env.fetches.length, 1);
    env.controller.poll();
    env.controller.poll();
    assert.equal(env.fetches.length, 1);
    env.fetches[0].resolve(ok(plan));
    await flush();
    assert.equal(liveTimers(env).length, 1, "the next poll is scheduled after the answer");
});

test("an answer older than the newest request (after a restart) is dropped", async () => {
    const env = setup();
    liveTimers(env)[0].fn();
    const stale = env.fetches[0];
    env.controller.restart();
    assert.equal(stale.init.signal === undefined, false);
    liveTimers(env).at(-1).fn();
    assert.equal(env.fetches.length, 2);
    const changed = clone(plan);
    changed.job_counts.done = 99;
    env.fetches[1].resolve(ok(changed));
    await flush();
    const old = clone(plan);
    old.job_counts.done = 1;
    stale.resolve(ok(old));
    await flush();
    assert.equal(env.body.innerHTML, live.renderBody(changed, config), "the old answer did not overwrite the newer one");
});

test("hidden tab: no polling; visible again: poll at once; pageshow from the bfcache restarts and drops the frozen request", async () => {
    const env = setup();
    env.doc.hidden = true;
    env.listeners.doc.visibilitychange();
    assert.equal(liveTimers(env).length, 0);
    liveTimers(env);
    env.doc.hidden = false;
    env.listeners.doc.visibilitychange();
    assert.equal(liveTimers(env).length, 1);
    assert.equal(liveTimers(env)[0].ms, 0);
    liveTimers(env)[0].fn();
    assert.equal(env.fetches.length, 1);
    const frozen = env.fetches[0];
    env.listeners.win.pageshow({ persisted: false });
    assert.equal(env.controller.state.inFlight, true, "a normal pageshow changes nothing");
    env.listeners.win.pageshow({ persisted: true });
    assert.equal(env.controller.state.inFlight, false);
    assert.equal(liveTimers(env).at(-1).ms, 0);
    liveTimers(env).at(-1).fn();
    assert.equal(env.fetches.length, 2);
    frozen.reject(new Error("frozen request aborted"));
    await flush();
    assert.equal(env.lost.textContent, "", "the dropped request does not show a lost connection");
});

test("a poll that finishes while the tab is hidden does not schedule the next one", async () => {
    const env = setup();
    liveTimers(env)[0].fn();
    env.doc.hidden = true;
    env.fetches[0].resolve(ok(plan));
    await flush();
    assert.equal(liveTimers(env).length, 0);
});

test("connection lost: network error, HTTP error, login redirect and bad data each fill the banner once; recovery clears it", async () => {
    const env = setup();
    const failures = [
        (call) => call.reject(new TypeError("Failed to fetch")),
        (call) => call.resolve({ ok: false, type: "basic", redirected: false, status: 500, json: async () => ({}) }),
        (call) => call.resolve({ ok: false, type: "opaqueredirect", redirected: false, status: 0, json: async () => ({}) }),
        (call) => call.resolve({ ok: true, type: "basic", redirected: true, status: 200, json: async () => plan }),
        (call) => call.resolve({ ok: true, type: "basic", redirected: false, status: 200, json: async () => { throw new SyntaxError("<html>"); } }),
        (call) => call.resolve(ok({ unexpected: true })),
    ];
    for (const [index, fail] of failures.entries()) {
        liveTimers(env).at(-1).fn();
        fail(env.fetches[index]);
        await flush();
        assert.equal(env.lost.textContent, live.LOST_TEXT, `failure ${index}`);
        assert.equal(env.status.textContent, "Updated 09:00:00 UTC+00:00", "the last good stamp stays");
        assert.equal(liveTimers(env).length >= 1, true, "it keeps retrying");
    }
    liveTimers(env).at(-1).fn();
    env.fetches[failures.length].resolve(ok(plan, "Wed, 02 Dec 2026 08:50:00 GMT"));
    await flush();
    assert.equal(env.lost.textContent, "");
    assert.equal(env.status.textContent, "Updated 09:50:00 Europe/Madrid (UTC+01:00)");
});

test("startAll reads config and the initial plan from the page and builds a controller per section", () => {
    const section = {
        getAttribute: () => "/plan.json",
        querySelector: () => ({ textContent: "", contains: () => false, querySelectorAll: () => [] }),
    };
    const elements = { "crane-plan-config": { textContent: JSON.stringify(config) }, "crane-plan-data": { textContent: JSON.stringify(plan) } };
    const doc = {
        hidden: true,
        getElementById: (id) => elements[id] || null,
        querySelectorAll: () => [section],
        addEventListener() {},
    };
    const win = { addEventListener() {}, setTimeout: () => 0, clearTimeout() {} };
    const controllers = live.startAll(doc, win);
    assert.equal(controllers.length, 1);
    assert.equal(controllers[0].state.lastKey, JSON.stringify(plan));
    assert.deepEqual(live.startAll({ getElementById: () => null }, win), []);
});

// ---- per-queue pagination (Plan 1 follow-up) ----------------------------------------------

test("formatQueuePages and buildPollUrl preserve unpaged URLs and encode paged multi-queue qp deterministically", () => {
    assert.equal(live.formatQueuePages({}), "");
    assert.equal(live.formatQueuePages({ 21: 1, 22: 3, 5: 2, bad: 4, 9: 0 }), "5:2,21:1,22:3");
    assert.equal(live.buildPollUrl("/plan.json", null, { 21: 2 }), "/plan.json");
    assert.equal(live.buildPollUrl("/plan.json", 20, {}), "/plan.json?page_size=20");
    assert.equal(live.buildPollUrl("/plan.json", 20, { 22: 3, 21: 2 }), "/plan.json?page_size=20&qp=21:2,22:3");
    assert.equal(live.buildPollUrl("/plan.json?foo=1", 20, { 21: 2 }), "/plan.json?foo=1&page_size=20&qp=21:2");
});

test("renderBody draws per-queue pager with Previous/Next states, select options and 3,000+ move scale", () => {
    const paged = clone(plan);
    paged.cranes[0].queues[0].pagination = {
        page: 1, page_size: 20, total_jobs: 3005, total_pages: 151, start: 1, end: 20,
    };
    const html1 = live.renderBody(paged, config);
    assert.match(html1, /data-cp-pager data-queue-id="21" data-cp-page="1" data-cp-pages="151"/);
    assert.match(html1, /Showing 1\u201320 of 3005 moves \u00b7 Page 1 of 151/);
    assert.match(html1, /data-cp-page-btn="prev" data-queue-id="21" data-target-page="1" disabled/);
    assert.match(html1, /data-cp-page-btn="next" data-queue-id="21" data-target-page="2">&?Next|data-cp-page-btn="next" data-queue-id="21" data-target-page="2">Next &rarr;<\/button>/);
    assert.match(html1, /<option value="1" selected>1<\/option>/);
    assert.match(html1, /<option value="151">151<\/option>/);
    assert.doesNotMatch(html1, /<form/);

    // Last page disables Next and enables Previous.
    paged.cranes[0].queues[0].pagination = {
        page: 151, page_size: 20, total_jobs: 3005, total_pages: 151, start: 3001, end: 3005,
    };
    const htmlLast = live.renderBody(paged, config);
    assert.match(htmlLast, /Showing 3001\u20133005 of 3005 moves \u00b7 Page 151 of 151/);
    assert.match(htmlLast, /data-cp-page-btn="prev" data-queue-id="21" data-target-page="150">&larr; Previous<\/button>/);
    assert.match(htmlLast, /data-cp-page-btn="next" data-queue-id="21" data-target-page="151" disabled/);
    assert.match(htmlLast, /<option value="151" selected>151<\/option>/);
});

test("setQueuePage, click/select events, live refresh preservation, and server clamping", async () => {
    const paged1 = clone(plan);
    paged1.cranes[0].queues[0].pagination = { page: 1, page_size: 20, total_jobs: 60, total_pages: 3, start: 1, end: 20 };
    paged1.cranes[2].queues[0].pagination = { page: 1, page_size: 20, total_jobs: 45, total_pages: 3, start: 1, end: 20 };

    const bodyListeners = {};
    const queue21 = new Details("21", false);
    const queue23 = new Details("23", true);
    const detailsList = [queue21, queue23];
    const body = {
        innerHTML: "initial",
        querySelectorAll: () => detailsList,
        contains: () => false,
        addEventListener: (name, fn) => { bodyListeners[name] = fn; },
    };
    const status = { textContent: "Updated 09:00:00 UTC+00:00" };
    const lost = { textContent: "" };
    const section = {
        getAttribute: (name) => (name === "data-cp-url" ? "/plan.json" : name === "data-cp-page-size" ? "20" : null),
        querySelector: (selector) => ({ "[data-cp-body]": body, "[data-cp-status]": status, "[data-cp-lost]": lost })[selector],
    };
    const doc = { hidden: false, activeElement: null, addEventListener() {} };
    const timers = [];
    const fetches = [];
    const win = {
        scrollX: 0, scrollY: 120, scrollTo() {}, addEventListener() {},
        setTimeout: (fn, ms) => {
            const timer = { ms, live: true, fn: () => { timer.live = false; return fn(); } };
            timers.push(timer);
            return timers.length - 1;
        },
        clearTimeout: (id) => { if (id !== null && timers[id]) timers[id].live = false; },
        AbortController: class { constructor() { this.signal = {}; this.aborted = false; } abort() { this.aborted = true; } },
        fetch: (url, init) => {
            const call = { url, init, resolve: null, reject: null };
            fetches.push(call);
            return new Promise((resolve, reject) => { call.resolve = resolve; call.reject = reject; });
        },
    };

    const controller = live.createController(section, doc, win, config, paged1);
    // Seeded from the rendered pages (both queues on page 1), pinned explicitly with qp.
    assert.equal(controller.currentUrl(), "/plan.json?page_size=20&qp=21:1,23:1");

    // Click Next on queue 21 -> immediately fetches page 2.
    const nextBtn = {
        disabled: false,
        getAttribute: (n) => (n === "data-queue-id" ? "21" : n === "data-target-page" ? "2" : null),
        closest: (sel) => (sel === "[data-cp-page-btn]" ? nextBtn : null),
    };
    bodyListeners.click({ target: nextBtn });
    assert.equal(fetches.length, 1);
    assert.equal(fetches[0].url, "/plan.json?page_size=20&qp=21:2,23:1");
    const paged2 = clone(paged1);
    paged2.cranes[0].queues[0].pagination = { page: 2, page_size: 20, total_jobs: 60, total_pages: 3, start: 21, end: 40 };
    fetches[0].resolve(ok(paged2));
    await flush();
    assert.equal(queue21.open, false, "closed queue stays closed after paging");
    assert.match(body.innerHTML, /Page 2 of 3/);

    // Select page 3 on queue 23 -> fetches both queues' pages together.
    const select23 = {
        value: "3",
        getAttribute: (n) => (n === "data-queue-id" ? "23" : null),
        closest: (sel) => (sel === "[data-cp-page-select]" ? select23 : null),
    };
    bodyListeners.change({ target: select23 });
    assert.equal(fetches.length, 2);
    assert.equal(fetches[1].url, "/plan.json?page_size=20&qp=21:2,23:3");
    const pagedBoth = clone(paged2);
    pagedBoth.cranes[2].queues[0].pagination = { page: 3, page_size: 20, total_jobs: 45, total_pages: 3, start: 41, end: 45 };
    fetches[1].resolve(ok(pagedBoth));
    await flush();

    // Subsequent 5 s live refresh preserves both queues' pages.
    const scheduled = timers.filter((t) => t.live);
    assert.equal(scheduled.length, 1);
    scheduled[0].fn();
    assert.equal(fetches.length, 3);
    assert.equal(fetches[2].url, "/plan.json?page_size=20&qp=21:2,23:3");

    // Server clamps queue 23 from page 3 -> page 1 when queue shrinks; next poll follows clamped state.
    const clamped = clone(pagedBoth);
    clamped.cranes[2].queues[0].pagination = { page: 1, page_size: 20, total_jobs: 10, total_pages: 1, start: 1, end: 10 };
    fetches[2].resolve(ok(clamped));
    await flush();
    assert.equal(controller.currentUrl(), "/plan.json?page_size=20&qp=21:2,23:1");
});

// ---- active-move default page and "Jump to active" (SME post-merge follow-up on PR #189) ----

test("renderBody draws Jump to active only on a multi-page queue whose active page is another page", () => {
    const paged = clone(plan);
    const q = paged.cranes[0].queues[0];
    q.pagination = { page: 1, page_size: 20, total_jobs: 60, total_pages: 3, start: 1, end: 20, active_page: 2 };
    let html = live.renderBody(paged, config);
    assert.match(html, /<button type="button" class="cp-page-btn cp-jump-active" data-cp-page-btn="jump" data-queue-id="21" data-target-page="2" data-cp-active-page="2">Jump to active \(p\. 2\)<\/button>/);
    assert.doesNotMatch(html, /<form/);

    q.pagination = { page: 2, page_size: 20, total_jobs: 60, total_pages: 3, start: 21, end: 40, active_page: 2 };
    assert.doesNotMatch(live.renderBody(paged, config), /Jump to active/);

    q.pagination = { page: 1, page_size: 20, total_jobs: 60, total_pages: 3, start: 1, end: 20, active_page: null };
    assert.doesNotMatch(live.renderBody(paged, config), /Jump to active/);

    q.pagination = { page: 1, page_size: 20, total_jobs: 20, total_pages: 1, start: 1, end: 20, active_page: 1 };
    assert.doesNotMatch(live.renderBody(paged, config), /Jump to active/);
});

function activeSetup(renderedPages, initialPlan) {
    const bodyListeners = {};
    const pagers = Object.entries(renderedPages).map(([id, page]) => ({
        getAttribute: (n) => (n === "data-queue-id" ? id : n === "data-cp-page" ? String(page) : null),
    }));
    const body = {
        innerHTML: "initial",
        querySelectorAll: (selector) => (selector === "[data-cp-pager]" ? pagers : []),
        contains: () => false,
        addEventListener: (name, fn) => { bodyListeners[name] = fn; },
    };
    const section = {
        getAttribute: (name) => (name === "data-cp-url" ? "/plan.json" : name === "data-cp-page-size" ? "20" : null),
        querySelector: (selector) => ({ "[data-cp-body]": body, "[data-cp-status]": null, "[data-cp-lost]": null })[selector] ?? null,
    };
    const doc = { hidden: false, activeElement: null, addEventListener() {} };
    const timers = [];
    const fetches = [];
    const win = {
        scrollX: 0, scrollY: 0, scrollTo() {}, addEventListener() {},
        setTimeout: (fn, ms) => { const t = { ms, live: true, fn: () => { t.live = false; return fn(); } }; timers.push(t); return timers.length - 1; },
        clearTimeout: (id) => { if (id !== null && timers[id]) timers[id].live = false; },
        AbortController: class { constructor() { this.signal = {}; } abort() {} },
        fetch: (url) => { const call = { url, resolve: null }; fetches.push(call); return new Promise((resolve) => { call.resolve = resolve; }); },
    };
    const controller = live.createController(section, doc, win, config, initialPlan);
    return { controller, body, bodyListeners, timers, fetches };
}

test("live polls pin the rendered active page and never yank a user who paged back to page 1", async () => {
    const initial = clone(plan);
    // Server opened queue 21 on its active page 2 and queue 23 on page 1.
    initial.cranes[0].queues[0].pagination = { page: 2, page_size: 20, total_jobs: 60, total_pages: 3, start: 21, end: 40, active_page: 2 };
    initial.cranes[2].queues[0].pagination = { page: 1, page_size: 20, total_jobs: 45, total_pages: 3, start: 1, end: 20, active_page: 1 };
    const env = activeSetup({ 21: 2, 23: 1 }, initial);
    assert.equal(env.controller.currentUrl(), "/plan.json?page_size=20&qp=21:2,23:1");

    // First scheduled poll keeps the rendered pages.
    env.timers.filter((t) => t.live)[0].fn();
    assert.equal(env.fetches[0].url, "/plan.json?page_size=20&qp=21:2,23:1");
    env.fetches[0].resolve(ok(initial));
    await flush();

    // User goes back to page 1 of queue 21 with Previous.
    const prevBtn = {
        disabled: false,
        getAttribute: (n) => (n === "data-queue-id" ? "21" : n === "data-target-page" ? "1" : null),
        closest: (sel) => (sel === "[data-cp-page-btn]" ? prevBtn : null),
    };
    env.bodyListeners.click({ target: prevBtn });
    assert.equal(env.fetches.length, 2);
    assert.equal(env.fetches[1].url, "/plan.json?page_size=20&qp=21:1,23:1");
    const onPage1 = clone(initial);
    onPage1.cranes[0].queues[0].pagination = { page: 1, page_size: 20, total_jobs: 60, total_pages: 3, start: 1, end: 20, active_page: 2 };
    env.fetches[1].resolve(ok(onPage1));
    await flush();
    assert.match(env.body.innerHTML, /Jump to active \(p\. 2\)/);

    // Later 5 s polls keep qp=21:1: the server is never asked without qp, so no jump back to active page 2.
    env.timers.filter((t) => t.live)[0].fn();
    assert.equal(env.fetches.length, 3);
    assert.equal(env.fetches[2].url, "/plan.json?page_size=20&qp=21:1,23:1");
    env.fetches[2].resolve(ok(onPage1));
    await flush();

    // "Jump to active" on queue 21 switches it to active page 2 at once.
    const jumpBtn = {
        disabled: false,
        getAttribute: (n) => (n === "data-queue-id" ? "21" : n === "data-target-page" ? "2" : null),
        closest: (sel) => (sel === "[data-cp-page-btn]" ? jumpBtn : null),
    };
    env.bodyListeners.click({ target: jumpBtn });
    assert.equal(env.fetches.length, 4);
    assert.equal(env.fetches[3].url, "/plan.json?page_size=20&qp=21:2,23:1");
});
