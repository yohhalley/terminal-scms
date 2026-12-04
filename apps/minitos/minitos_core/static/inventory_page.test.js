// POL-7 UI: node --test minitos_core/static/inventory_page.test.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const inv = require("./inventory_page.js");

// ------------------------------------------------------------------ fakes

function payload(overrides = {}) {
    return {
        location: { id: 1, name: "T", timezone: "UTC" },
        tab: "in_terminal", search: "", page: 1, page_size: 50, total_pages: 1, total: 1,
        has_previous: false, has_next: false,
        counts: { in_terminal: 1, inbound: 0, departed: 0 },
        departed_window_days: 10, departed_since: "2026-11-22T12:00:00+00:00",
        rows: [row()],
        ...overrides,
    };
}

function row(overrides = {}) {
    return {
        container_visit_id: 7, container_number: "QZXU1234568",
        iso_type: { code: "22G1", description: "20' regular height (9')", is_reefer: false, is_oog: false },
        category: { code: "I", label: "Import" }, status: "AtYard", status_label: "At Yard",
        yard_slot: "BLOCK01-3-2-1", carrying_che: null, inbound_visit: null, outbound_visit: null,
        last_updated: "2026-12-01T12:00:00+00:00", last_updated_local: "2026-12-01 12:00",
        departed_at: null, departed_at_local: null,
        ...overrides,
    };
}

function jsonResponse(data, status = 200) {
    return { ok: status >= 200 && status < 300, status, type: "basic", redirected: false, json: async () => data };
}

/* Manual timers: run(ms) fires everything due. */
function fakeTimers() {
    let now = 0;
    let id = 0;
    const pending = new Map();
    return {
        setTimeout(fn, ms) { id += 1; pending.set(id, { fn, at: now + ms }); return id; },
        clearTimeout(handle) { pending.delete(handle); },
        async run(ms) {
            const end = now + ms;
            for (;;) {
                const due = [...pending.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at);
                if (!due.length) break;
                const [handle, t] = due[0];
                pending.delete(handle);
                now = t.at;
                t.fn();
                await flush();
            }
            now = end;
            await flush();
        },
        count() { return pending.size; },
    };
}

async function flush() {
    for (let i = 0; i < 20; i += 1) await Promise.resolve();
}

/* A fetch whose responses the test resolves by hand, in any order. */
function manualFetch() {
    const calls = [];
    const fetch = (url, init) => new Promise((resolve, reject) => calls.push({ url, init, resolve, reject }));
    return { fetch, calls };
}

function fakeView(searchValue = "") {
    const log = { renders: [], statuses: [], urls: [], tabs: [] };
    return {
        log,
        search: searchValue,
        readSearch() { return this.search; },
        render(data, state) { log.renders.push({ data, state }); },
        setStatus(ok, text) { log.statuses.push({ ok, text }); },
        replaceUrl(query) { log.urls.push(query); },
        setActiveTab(tab) { log.tabs.push(tab); },
    };
}

function controller(opts = {}) {
    const timers = fakeTimers();
    const net = manualFetch();
    const view = fakeView(opts.search || "");
    let hidden = false;
    const c = inv.createController({
        view, fetch: opts.fetch || net.fetch, url: "/terminals/1/inventory.json", zone: opts.zone || "UTC",
        state: opts.state || { tab: "in_terminal", q: "", page: 1 },
        setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
        now: () => new Date("2026-12-02T09:41:07Z"),
        isHidden: () => hidden,
        AbortController: null,
    });
    return { c, timers, net, view, setHidden(v) { hidden = v; } };
}

// ------------------------------------------------------------------ URLs

test("page query: tab always, q when set, page only past 1", () => {
    assert.equal(inv.pageQuery({ tab: "inbound", q: "", page: 1 }), "?tab=inbound");
    assert.equal(inv.pageQuery({ tab: "departed", q: "QZXU 12", page: 3 }), "?tab=departed&q=QZXU+12&page=3");
    assert.equal(inv.pageQuery({ tab: "bogus", q: "", page: "abc" }), "?tab=in_terminal");
});

test("data url always carries tab and page", () => {
    assert.equal(inv.dataUrl("/terminals/1/inventory.json", { tab: "inbound", q: "", page: 1 }),
        "/terminals/1/inventory.json?tab=inbound&page=1");
    assert.equal(inv.dataUrl("/x.json", { tab: "in_terminal", q: "zxu&1", page: 2 }), "/x.json?tab=in_terminal&q=zxu%261&page=2");
});

test("state from the address bar: bad tab and page fall back, search alias, superscript digits", () => {
    assert.deepEqual(inv.stateFromSearch("?tab=departed&q=%20ab%20&page=4"), { tab: "departed", q: "ab", page: 4 });
    assert.deepEqual(inv.stateFromSearch("?tab=nope&search=cd&page=%C2%B2"), { tab: "in_terminal", q: "cd", page: 1 });
    assert.deepEqual(inv.stateFromSearch(""), { tab: "in_terminal", q: "", page: 1 });
    for (const bad of ["abc", "0", "-1", "\u00b2", "\u0663", "1.5", ""]) assert.equal(inv.normalizePage(bad), 1, bad);
});

// ------------------------------------------------------------------ time

test("UTC terminal: plain UTC+00:00 label", () => {
    assert.deepEqual(inv.formatTerminalTime("2026-10-25T00:00:00+00:00", "UTC"), { text: "2026-10-25 00:00", zone: "UTC+00:00" });
});

test("Europe/Madrid fall-back night: the repeated 02:30 is told apart by the offset", () => {
    assert.deepEqual(inv.formatTerminalTime("2026-10-25T00:30:00Z", "Europe/Madrid"),
        { text: "2026-10-25 02:30", zone: "Europe/Madrid (UTC+02:00)" });
    assert.deepEqual(inv.formatTerminalTime("2026-10-25T01:30:00Z", "Europe/Madrid"),
        { text: "2026-10-25 02:30", zone: "Europe/Madrid (UTC+01:00)" });
    assert.deepEqual(inv.formatTerminalTime("2026-12-01T12:00:00+00:00", "Europe/Madrid"),
        { text: "2026-12-01 13:00", zone: "Europe/Madrid (UTC+01:00)" });
});

test("negative and half-hour offsets", () => {
    assert.equal(inv.formatTerminalTime("2026-07-01T12:00:00Z", "America/New_York").zone, "America/New_York (UTC-04:00)");
    assert.equal(inv.formatTerminalTime("2026-07-01T12:00:00Z", "Asia/Kolkata").zone, "Asia/Kolkata (UTC+05:30)");
});

test("missing time is '-' with no zone; unknown zone reads as UTC", () => {
    assert.deepEqual(inv.formatTerminalTime(null, "Europe/Madrid"), { text: "-", zone: "" });
    assert.deepEqual(inv.formatTerminalTime("", "UTC"), { text: "-", zone: "" });
    assert.deepEqual(inv.formatTerminalTime("not a date", "UTC"), { text: "-", zone: "" });
    assert.equal(inv.resolveZone("Not/AZone"), "UTC");
    assert.equal(inv.resolveZone(""), "UTC");
    assert.equal(inv.formatTerminalTime("2026-10-25T00:00:00Z", "Not/AZone").zone, "UTC+00:00");
});

test("updated stamp in the terminal zone", () => {
    const at = new Date("2026-12-02T09:41:07Z");
    assert.equal(inv.updatedStamp(at, "Europe/Madrid"), "Updated 10:41:07 Europe/Madrid (UTC+01:00)");
    assert.equal(inv.updatedStamp(at, "UTC"), "Updated 09:41:07 UTC+00:00");
});

// ------------------------------------------------------------------ text and rows

test("departed window, summary and empty texts", () => {
    assert.equal(inv.departedWindowText(10), "last 10 days");
    assert.equal(inv.departedWindowText(1), "last 1 day");
    assert.equal(inv.summaryText(payload({ total: 123, page: 1, total_pages: 3 })), "Showing 1\u201350 of 123 \u00b7 Page 1 of 3");
    assert.equal(inv.summaryText(payload({ total: 123, page: 3, total_pages: 3 })), "Showing 101\u2013123 of 123 \u00b7 Page 3 of 3");
    assert.equal(inv.summaryText(payload({ total: 0, rows: [] })), "Showing 0\u20130 of 0 \u00b7 Page 1 of 1");
    assert.equal(inv.emptyText(payload({ rows: [] })), "No containers in this tab.");
    assert.equal(inv.emptyText(payload({ rows: [], search: "QZXU9" })), "No containers matching \u201cQZXU9\u201d on this tab.");
    assert.equal(inv.emptyText(payload({ rows: [], tab: "departed", departed_window_days: 3 })), "No containers departed in the last 3 days.");
});

test("yard row: every column, D-032 status pill, yard slot, dashes for missing visits", () => {
    const html = inv.rowHtml(row(), "in_terminal", "UTC");
    assert.match(html, /^<tr data-row-key="7">/);
    assert.match(html, /<td class="mono" data-field="container-number">QZXU1234568<\/td>/);
    assert.match(html, /<span class="iso" title="20&#x27; regular height \(9&#x27;\)">22G1<\/span><\/td>/);
    assert.match(html, /<td data-field="category">Import<\/td>/);
    assert.match(html, /<span class="status status-atyard" data-status="AtYard">At Yard<\/span>/);
    assert.match(html, /<span class="mono" data-kind="yard">BLOCK01-3-2-1<\/span>/);
    assert.match(html, /<td data-field="inbound-visit">-<\/td><td data-field="outbound-visit">-<\/td>/);
    assert.match(html, /data-field="last-updated"><span class="time-text">2026-12-01 12:00<\/span> <span class="zone">UTC\+00:00<\/span>/);
    assert.doesNotMatch(html, /data-field="departed"/);
    assert.doesNotMatch(html, /Reefer|OOG/);
});

test("carried row: CHE, reefer/OOG pills, visits, no ISO type", () => {
    const html = inv.rowHtml(row({
        yard_slot: null, carrying_che: { id: 3, name: "RTG01" }, status: "OnEquipment", status_label: "On Equipment",
        iso_type: { code: "45R1", description: "40' high cube (9'6\"), reefer, out of gauge", is_reefer: true, is_oog: true },
        inbound_visit: { id: 1, name: "V001", voyage: "007I", vessel: "TV DEMO" },
        outbound_visit: { id: 2, name: "V002", voyage: "", vessel: "TV OUT" },
    }), "in_terminal", "UTC");
    assert.match(html, /<span data-kind="che">CHE: RTG01<\/span>/);
    assert.match(html, /data-flag="reefer">Reefer<\/span>/);
    assert.match(html, /data-flag="oog">OOG<\/span>/);
    assert.match(html, /<span class="visit-name">V001<\/span><span class="sub">TV DEMO \u00b7 007I<\/span>/);
    assert.match(html, /<span class="visit-name">V002<\/span><span class="sub">TV OUT<\/span>/);
    assert.match(html, /status-onequipment/);
    const bare = inv.rowHtml(row({ iso_type: null, yard_slot: null, category: null }), "in_terminal", "UTC");
    assert.match(bare, /<td data-field="iso-type">-<\/td>/);
    assert.match(bare, /<td data-field="category">-<\/td>/);
    assert.match(bare, /<td data-field="location">-<\/td>/);
});

test("inbound row shows the D-032 label", () => {
    const html = inv.rowHtml(row({ status: "Preadvised", status_label: "advised, on inbound vessel", yard_slot: null }), "inbound", "UTC");
    assert.match(html, /data-status="Preadvised">advised, on inbound vessel<\/span>/);
});

test("departed tab: Departed column with zone; a missing departed time has no zone", () => {
    const head = inv.headHtml("departed");
    assert.match(head, /<th scope="col">Departed<\/th><th scope="col">Last change<\/th>/);
    assert.doesNotMatch(inv.headHtml("in_terminal"), /Departed/);
    const html = inv.rowHtml(row({ status: "Departed", status_label: "Departed", departed_at: "2026-10-25T01:30:00Z" }), "departed", "Europe/Madrid");
    assert.match(html, /data-field="departed"><span class="time-text">2026-10-25 02:30<\/span> <span class="zone">Europe\/Madrid \(UTC\+01:00\)<\/span>/);
    const none = inv.rowHtml(row({ departed_at: null }), "departed", "Europe/Madrid");
    assert.match(none, /data-field="departed"><span class="time-text">-<\/span><\/td>/);
});

test("row text is escaped", () => {
    const html = inv.rowHtml(row({ container_number: "<img src=x>", carrying_che: { name: "<b>" }, yard_slot: null }), "in_terminal", "UTC");
    assert.doesNotMatch(html, /<img|<b>/);
    assert.match(html, /&lt;img src=x&gt;/);
});

test("empty body says which empty state it is and spans the columns", () => {
    assert.match(inv.bodyHtml(payload({ rows: [] }), "UTC"), /colspan="8" class="empty" data-field="empty">No containers in this tab\./);
    assert.match(inv.bodyHtml(payload({ rows: [], tab: "departed" }), "UTC"), /colspan="9"/);
    assert.match(inv.bodyHtml(payload({ rows: [], search: "<x>" }), "UTC"), /matching \u201c&lt;x&gt;\u201d/);
});

// ------------------------------------------------------------------ controller

test("tab switch: page resets to 1, URL replaced, JSON fetched with same-origin, no-store, manual redirect", async () => {
    const t = controller({ state: { tab: "in_terminal", q: "", page: 3 } });
    const done = t.c.setTab("departed");
    assert.deepEqual(t.view.log.urls, ["?tab=departed"]);
    assert.deepEqual(t.view.log.tabs, ["departed"]);
    await flush();
    assert.equal(t.net.calls.length, 1);
    assert.equal(t.net.calls[0].url, "/terminals/1/inventory.json?tab=departed&page=1");
    assert.equal(t.net.calls[0].init.credentials, "same-origin");
    assert.equal(t.net.calls[0].init.cache, "no-store");
    assert.equal(t.net.calls[0].init.redirect, "manual");
    t.net.calls[0].resolve(jsonResponse(payload({ tab: "departed" })));
    assert.equal(await done, "ok");
    assert.equal(t.view.log.renders.length, 1);
    assert.deepEqual(t.view.log.statuses.at(-1), { ok: true, text: "Updated 09:41:07 UTC+00:00" });
    assert.equal(await t.c.setTab("bogus"), "ignored");
});

test("tab switch carries a typed but not yet applied search", async () => {
    const t = controller({ search: "  zxu12 " });
    t.c.setTab("inbound");
    await flush();
    assert.equal(t.net.calls[0].url, "/terminals/1/inventory.json?tab=inbound&q=zxu12&page=1");
    assert.equal(t.view.search, "  zxu12 ", "the input itself is never written");
});

test("search is debounced 250 ms, resets to page 1, and never writes the input", async () => {
    const t = controller({ state: { tab: "inbound", q: "", page: 2 } });
    t.view.search = "Q";
    t.c.searchInput("Q");
    await t.timers.run(100);
    t.view.search = "QZ";
    t.c.searchInput("QZ");
    await t.timers.run(100);
    t.view.search = "QZXU1";
    t.c.searchInput("QZXU1");
    await t.timers.run(249);
    assert.equal(t.net.calls.length, 0);
    await t.timers.run(1);
    assert.equal(t.net.calls.length, 1);
    assert.equal(t.net.calls[0].url, "/terminals/1/inventory.json?tab=inbound&q=QZXU1&page=1");
    assert.deepEqual(t.view.log.urls, ["?tab=inbound&q=QZXU1"]);
    assert.equal(t.view.search, "QZXU1");
    assert.equal(t.c.state().page, 1);
});

test("submit and clear search are immediate", async () => {
    const t = controller();
    t.c.submitSearch(" abc ");
    await flush();
    assert.equal(t.net.calls[0].url, "/terminals/1/inventory.json?tab=in_terminal&q=abc&page=1");
    t.c.clearSearch();
    await flush();
    assert.equal(t.net.calls[1].url, "/terminals/1/inventory.json?tab=in_terminal&page=1");
    assert.deepEqual(t.view.log.urls, ["?tab=in_terminal&q=abc", "?tab=in_terminal"]);
});

test("pagination: next page, server clamp updates the URL", async () => {
    const t = controller({ state: { tab: "in_terminal", q: "x", page: 1 } });
    const next = t.c.goToPage(2);
    await flush();
    assert.equal(t.net.calls[0].url, "/terminals/1/inventory.json?tab=in_terminal&q=x&page=2");
    t.net.calls[0].resolve(jsonResponse(payload({ page: 2, total_pages: 3, has_previous: true, has_next: true })));
    await next;
    assert.deepEqual(t.view.log.urls, ["?tab=in_terminal&q=x&page=2"]);
    const far = t.c.goToPage(9);
    await flush();
    t.net.calls[1].resolve(jsonResponse(payload({ page: 3, total_pages: 3 })));
    await far;
    assert.equal(t.c.state().page, 3);
    assert.equal(t.view.log.urls.at(-1), "?tab=in_terminal&q=x&page=3");
});

test("stale out-of-order responses are dropped", async () => {
    const t = controller();
    const first = t.c.setTab("inbound");
    const second = t.c.setTab("departed");
    await flush();
    assert.equal(t.net.calls.length, 2);
    // the newer answer lands first, then the older one
    t.net.calls[1].resolve(jsonResponse(payload({ tab: "departed" })));
    assert.equal(await second, "ok");
    t.net.calls[0].resolve(jsonResponse(payload({ tab: "inbound" })));
    assert.equal(await first, "stale");
    assert.equal(t.view.log.renders.length, 1);
    assert.equal(t.view.log.renders[0].data.tab, "departed");
    // a late failure of a superseded request does not raise the banner either
    const a = t.c.setTab("inbound");
    const b = t.c.setTab("in_terminal");
    await flush();
    t.net.calls[3].resolve(jsonResponse(payload()));
    await b;
    t.net.calls[2].reject(new Error("aborted"));
    assert.equal(await a, "stale");
    assert.ok(t.view.log.statuses.every((s) => s.ok));
});

test("a poll in flight is superseded by a tab switch", async () => {
    const t = controller();
    t.c.start(false);
    await t.timers.run(5000);
    assert.equal(t.net.calls.length, 1);
    t.c.setTab("inbound");
    await flush();
    t.net.calls[1].resolve(jsonResponse(payload({ tab: "inbound" })));
    await flush();
    t.net.calls[0].resolve(jsonResponse(payload({ tab: "in_terminal" })));
    await flush();
    assert.deepEqual(t.view.log.renders.map((r) => r.data.tab), ["inbound"]);
});

test("polling every 5 s with the active tab, q and page; never overlapping", async () => {
    const t = controller({ state: { tab: "departed", q: "zx", page: 2 } });
    t.c.start(false);
    await t.timers.run(4999);
    assert.equal(t.net.calls.length, 0);
    await t.timers.run(1);
    assert.equal(t.net.calls.length, 1);
    assert.equal(t.net.calls[0].url, "/terminals/1/inventory.json?tab=departed&q=zx&page=2");
    // still pending: no second poll is started
    assert.equal(await t.c.tick(), "busy");
    assert.equal(t.net.calls.length, 1);
    t.net.calls[0].resolve(jsonResponse(payload({ tab: "departed", page: 2, total_pages: 2 })));
    await flush();
    await t.timers.run(5000);
    assert.equal(t.net.calls.length, 2);
    t.c.stop();
    t.net.calls[1].resolve(jsonResponse(payload({ tab: "departed", page: 2, total_pages: 2 })));
    await flush();
    await t.timers.run(20000);
    assert.equal(t.net.calls.length, 2);
});

test("hidden tab pauses polling; shown again polls at once", async () => {
    const t = controller();
    t.c.start(false);
    t.setHidden(true);
    await t.c.visibilityChanged();
    await t.timers.run(30000);
    assert.equal(t.net.calls.length, 0);
    t.setHidden(false);
    const shown = t.c.visibilityChanged();
    await flush();
    assert.equal(t.net.calls.length, 1);
    t.net.calls[0].resolve(jsonResponse(payload()));
    assert.equal(await shown, "ok");
    await t.timers.run(5000);
    assert.equal(t.net.calls.length, 2);
});

test("bfcache pageshow (persisted) restarts polling at once; a normal pageshow does nothing", async () => {
    const t = controller();
    t.c.start(false);
    t.c.stop();  // pagehide
    await t.timers.run(20000);
    assert.equal(t.net.calls.length, 0);
    assert.equal(await t.c.pageShow(false), "ignored");
    const restarted = t.c.pageShow(true);
    await flush();
    assert.equal(t.net.calls.length, 1);
    t.net.calls[0].resolve(jsonResponse(payload()));
    assert.equal(await restarted, "ok");
    await t.timers.run(5000);
    assert.equal(t.net.calls.length, 2);
});

test("Connection lost on network error, non-2xx, login redirect, timeout and junk; clears on recovery", async () => {
    const cases = [
        ["network", (call) => call.reject(new TypeError("Failed to fetch"))],
        ["500", (call) => call.resolve(jsonResponse({}, 500))],
        ["302 to login", (call) => call.resolve({ ok: false, status: 0, type: "opaqueredirect", json: async () => ({}) })],
        ["html body", (call) => call.resolve({ ok: true, status: 200, type: "basic", json: async () => { throw new SyntaxError("x"); } })],
        ["not inventory", (call) => call.resolve(jsonResponse({ error: "x" }))],
    ];
    for (const [name, answer] of cases) {
        const t = controller();
        t.c.start(false);
        await t.timers.run(5000);
        answer(t.net.calls[0]);
        await flush();
        assert.deepEqual(t.view.log.statuses.at(-1), { ok: false, text: "Connection lost" }, name);
        assert.equal(t.c.ok, false, name);
        assert.equal(t.view.log.renders.length, 0, name);
        await t.timers.run(5000);
        t.net.calls[1].resolve(jsonResponse(payload()));
        await flush();
        assert.deepEqual(t.view.log.statuses.at(-1), { ok: true, text: "Updated 09:41:07 UTC+00:00" }, name);
        assert.equal(t.c.ok, true, name);
        t.c.stop();
    }
});

test("a request that hangs times out after 10 s and polling carries on", async () => {
    const t = controller();
    t.c.start(false);
    await t.timers.run(5000);
    assert.equal(t.net.calls.length, 1);
    await t.timers.run(9999);
    assert.equal(t.view.log.statuses.length, 0);
    await t.timers.run(1);
    assert.deepEqual(t.view.log.statuses.at(-1), { ok: false, text: "Connection lost" });
    assert.equal(t.c.busy, false);
    await t.timers.run(5000);
    assert.equal(t.net.calls.length, 2);
});

test("payload check", () => {
    assert.equal(inv.isInventoryPayload(payload()), true);
    assert.equal(inv.isInventoryPayload({ rows: [] }), false);
    assert.equal(inv.isInventoryPayload(null), false);
    assert.equal(inv.isInventoryPayload(payload({ tab: "x" })), false);
});
