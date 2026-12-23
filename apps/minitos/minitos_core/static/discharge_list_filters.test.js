"use strict";

// Plan 1: discharge_list_filters.js query-string rules (same as discharge_list_page.py).
const test = require("node:test");
const assert = require("node:assert/strict");
const filters = require("./discharge_list_filters.js");

test("parseQuery reads q, status and page; absent status means every status", () => {
    assert.deepEqual(filters.parseQuery(""), { q: "", statuses: null, page: 1 });
    assert.deepEqual(filters.parseQuery("?q=123&status=released,in_progress&page=3"),
        { q: "123", statuses: ["released", "in_progress"], page: 3 });
    assert.deepEqual(filters.parseQuery("?status=in_progress&status=released").statuses, ["released", "in_progress"]);
    assert.deepEqual(filters.parseQuery("?status=").statuses, []);
    assert.deepEqual(filters.parseQuery("?status=Done,bogus,-").statuses, ["none"]);
});

test("bad pages read as 1", () => {
    for (const bad of ["0", "-1", "abc", "\u00b2", "1.5"]) assert.equal(filters.parseQuery("?page=" + bad).page, 1);
    assert.equal(filters.parsePage("12"), 12);
});

test("buildQuery writes the canonical query and omits defaults", () => {
    assert.equal(filters.buildQuery({ q: "", statuses: null, page: 1 }), "");
    assert.equal(filters.buildQuery({ q: " 12 ", statuses: ["in_progress", "released"], page: 2 }), "?q=12&status=released,in_progress&page=2");
    assert.equal(filters.buildQuery({ q: "a b", statuses: [], page: 1 }), "?q=a+b&status=");
    assert.equal(filters.buildQuery({ q: "", statuses: ["none", "complete"], page: 1 }), "?status=complete,none");
});

test("parse and build round-trip", () => {
    for (const query of ["", "?page=4", "?q=QZXU&status=released,in_progress&page=2", "?status="]) {
        assert.equal(filters.buildQuery(filters.parseQuery(query)), query);
    }
});

test("sameStatuses ignores order and treats null as every status", () => {
    assert.equal(filters.sameStatuses(null, null), true);
    assert.equal(filters.sameStatuses(null, []), false);
    assert.equal(filters.sameStatuses(["released", "complete"], ["complete", "released"]), true);
});

// ---- a tiny fake DOM: enough selectors, events, attributes and children for the script ----
class El {
    constructor(tag, attrs = {}, children = []) {
        this.tagName = tag.toUpperCase();
        this.attributes = {};
        for (const [k, v] of Object.entries(attrs)) this.attributes[k] = String(v);
        this.childNodes = [];
        this.parentElement = null;
        this.listeners = {};
        this._html = "";
        this.value = attrs.value !== undefined ? String(attrs.value) : "";
        this.checked = "checked" in attrs;
        this.hidden = "hidden" in attrs;
        children.forEach((c) => this.appendChild(c));
    }
    get children() { return this.childNodes.slice(); }
    get innerHTML() { return this._html; }
    set innerHTML(v) { this._html = String(v); }
    appendChild(c) { c.parentElement = this; this.childNodes.push(c); return c; }
    replaceChildren(...nodes) { this.childNodes = []; nodes.forEach((n) => this.appendChild(n)); }
    getAttribute(n) { return n in this.attributes ? this.attributes[n] : null; }
    setAttribute(n, v) { this.attributes[n] = String(v); }
    hasAttribute(n) { return n in this.attributes; }
    matches(sel) { return sel.split(",").some((s) => matchOne(this, s.trim())); }
    closest(sel) { let n = this; while (n) { if (n.matches && n.matches(sel)) return n; n = n.parentElement; } return null; }
    querySelectorAll(sel) {
        const out = [];
        const walk = (n) => n.childNodes.forEach((c) => { if (matchesSelector(c, sel)) out.push(c); walk(c); });
        walk(this);
        return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
    dispatch(type, event = {}) {
        const e = Object.assign({ type, target: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } }, event);
        for (let n = this; n; n = n.parentElement) for (const fn of (n.listeners[type] || []).slice()) fn(e);
        return e;
    }
    focus() { this.ownerDoc.activeElement = this; }
    click() { this.dispatch("click", { button: 0 }); }
}

function matchOne(el, s) {
    // descendant combinator: only the last compound must match el; ancestors must match earlier parts in order
    const parts = s.split(/\s+/);
    if (!matchCompound(el, parts[parts.length - 1])) return false;
    let n = el.parentElement;
    for (let i = parts.length - 2; i >= 0; i--) {
        while (n && !matchCompound(n, parts[i])) n = n.parentElement;
        if (!n) return false;
        n = n.parentElement;
    }
    return true;
}
function matchCompound(el, c) {
    const tag = c.match(/^[a-z]+/i);
    if (tag && el.tagName !== tag[0].toUpperCase()) return false;
    for (const m of c.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)) {
        if (!(m[1] in el.attributes)) return false;
        if (m[2] !== undefined && el.attributes[m[1]] !== m[2]) return false;
    }
    for (const m of c.matchAll(/\.([\w-]+)/g)) {
        if (!(el.attributes.class || "").split(/\s+/).includes(m[1])) return false;
    }
    return true;
}
function matchesSelector(el, sel) { return sel.split(",").some((s) => matchOne(el, s.trim())); }

const STATUSES = ["draft", "planned", "released", "in_progress", "complete", "failed", "cancelled"];

function pageDom(query = "") {
    const doc = new El("#document");
    doc.activeElement = null;
    doc.listeners = {};
    const status = new El("p", { "data-live-status": "", "data-live-url": "/terminals/1/vessel-visits/1/discharge-list/live/" });
    const search = new El("input", { "data-dl-search": "", value: "" });
    const boxes = STATUSES.map((s) => new El("input", { "data-dl-status": "", value: s, checked: "" }));
    const all = new El("button", { "data-dl-all": "" });
    const open = new El("button", { "data-dl-open": "" });
    const clear = new El("button", { "data-dl-clear": "", hidden: "" });
    const bar = new El("div", { "data-dl-filters": "" }, [search, ...boxes, all, open, clear]);
    const facts = new El("section", { "data-live-facts": "" }, [new El("span", { "data-field": "container-count" })]);
    const rows = new El("tbody", { "data-live-region": "rows" }, [new El("tr", { "data-live-key": "cv-1" })]);
    const pager = pagerFor(query);
    doc.appendChild(status); doc.appendChild(bar); doc.appendChild(facts); doc.appendChild(rows); doc.appendChild(pager);
    for (const el of doc.querySelectorAll("*")) el.ownerDoc = doc;
    doc.createElement = () => {
        const template = { content: new El("#fragment") };
        Object.defineProperty(template, "innerHTML", { set(html) { template.content = revive(JSON.parse(html)); linkDoc(template.content, doc); } });
        return template;
    };
    return { doc, status, search, boxes, all, open, clear, bar, rows, pager };
}
function revive(plain) {
    const el = new El(plain.tagName === "#FRAGMENT" ? "#fragment" : plain.tagName, {});
    el.attributes = plain.attributes;
    el._html = plain._html;
    (plain.childNodes || []).forEach((c) => el.appendChild(revive(c)));
    return el;
}
function linkDoc(node, doc) { node.ownerDoc = doc; node.childNodes.forEach((c) => linkDoc(c, doc)); }

function pagerFor(query, page = null, pages = 3) {
    const state = filters.parseQuery(query);
    const shown = page === null ? state.page : page;
    const inner = new El("div", {
        "data-live-key": "pager", "data-dl-page": String(shown), "data-dl-pages": String(pages),
        "data-dl-query": filters.buildQuery(Object.assign({}, state, { page: shown })),
    }, [
        new El("a", { "data-dl-page-link": "next", href: "/terminals/1/vessel-visits/1/discharge-list/" + filters.buildQuery(Object.assign({}, state, { page: shown + 1 })) }),
        new El("select", { "data-dl-page-select": "" }),
    ]);
    return new El("nav", { "data-live-region": "pager", "data-dl-pager": "" }, [inner]);
}

// A live response for `query`, optionally clamped to `page`.
function liveResponse(query, { page = null, rows = ["cv-9"], clampQuery = null } = {}) {
    const frag = new El("#fragment");
    const fields = new El("div", { "data-live-fields": "" }, [new El("span", { "data-field": "container-count" })]);
    frag.appendChild(fields);
    frag.appendChild(new El("tbody", { "data-live-region": "rows" }, rows.map((k) => new El("tr", { "data-live-key": k }))));
    const pager = pagerFor(clampQuery === null ? query : clampQuery, page);
    frag.appendChild(pager);
    return JSON.stringify(frag, (key, value) => (key === "parentElement" || key === "ownerDoc" || key === "listeners" ? undefined : value));
}

function fakeWindow(query = "") {
    const win = {
        location: { pathname: "/terminals/1/vessel-visits/1/discharge-list/", search: query, hash: "" },
        history: {
            pushed: [], replaced: [],
            pushState(a, b, url) { this.pushed.push(url); win.location.search = url.slice(win.location.pathname.length); },
            replaceState(a, b, url) { this.replaced.push(url); win.location.search = url.slice(win.location.pathname.length); },
        },
        listeners: {},
        timers: [],
        addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
        setTimeout(fn, ms) { const t = { fn, ms, cleared: false }; this.timers.push(t); return t; },
        clearTimeout(t) { if (t) t.cleared = true; },
        runTimers(ms) { const due = this.timers.filter((t) => !t.cleared && !t.ran && t.ms === ms); due.forEach((t) => { t.ran = true; t.fn(); }); return due.length; },
        calls: [],
        responses: {},
        fetch(url) {
            this.calls.push(url);
            const q = url.slice(url.indexOf("?") === -1 ? url.length : url.indexOf("?"));
            const body = this.responses[q] || liveResponse(q);
            return Promise.resolve({ ok: true, status: 200, text: async () => body });
        },
    };
    return win;
}
const flush = () => new Promise((resolve) => setImmediate(resolve));
async function settle() { for (let i = 0; i < 5; i++) await flush(); }

function setup(query = "") {
    const page = pageDom(query);
    const win = fakeWindow(query);
    const api = filters.createFilters(page.doc, win);
    return Object.assign(page, { win, api });
}
const liveUrl = (s) => s.status.getAttribute("data-live-url");

test("starts from the query string of the address bar", () => {
    const s = setup("?q=12&status=released&page=2");
    assert.deepEqual(s.api.state.current, { q: "12", statuses: ["released"], page: 2 });
});

test("Next fetches the live URL for page 2 with the filters, swaps rows and pager, updates address bar and poll URL", async () => {
    const s = setup("?status=released,in_progress");
    s.doc.querySelector('[data-dl-page-link="next"]').click();
    await settle();
    assert.deepEqual(s.win.calls, ["/terminals/1/vessel-visits/1/discharge-list/live/?status=released,in_progress&page=2"]);
    assert.equal(s.win.location.search, "?status=released,in_progress&page=2");
    assert.equal(liveUrl(s), "/terminals/1/vessel-visits/1/discharge-list/live/?status=released,in_progress&page=2");
    assert.equal(s.doc.querySelector("[data-dl-pager] [data-dl-query]").getAttribute("data-dl-query"), "?status=released,in_progress&page=2");
    assert.equal(s.doc.querySelector('[data-live-region="rows"]').children[0].getAttribute("data-live-key"), "cv-9");
});

test("the page selector goes straight to a page", async () => {
    const s = setup();
    const select = s.doc.querySelector("[data-dl-page-select]");
    select.value = "3";
    select.dispatch("change");
    await settle();
    assert.equal(s.win.calls[0], "/terminals/1/vessel-visits/1/discharge-list/live/?page=3");
    assert.equal(s.api.state.current.page, 3);
});

test("typing in the search box is debounced, resets to page 1 and keeps focus and the typed text", async () => {
    const s = setup("?page=3");
    s.search.focus();
    s.search.value = "12";
    s.search.dispatch("input");
    s.search.value = "123";
    s.search.dispatch("input");
    assert.equal(s.win.calls.length, 0);
    assert.equal(s.win.runTimers(filters.SEARCH_DEBOUNCE_MS), 1);
    await settle();
    assert.deepEqual(s.win.calls, ["/terminals/1/vessel-visits/1/discharge-list/live/?q=123"]);
    assert.equal(s.win.location.search, "?q=123");
    assert.equal(s.doc.activeElement, s.search);
    assert.equal(s.search.value, "123");
});

test("unticking Done filters to the other statuses; ticking one status shows only it", async () => {
    const s = setup("?page=2");
    const done = s.boxes.find((b) => b.value === "complete");
    done.checked = false;
    done.dispatch("change");
    await settle();
    assert.equal(s.win.location.search, "?status=draft,planned,released,in_progress,failed,cancelled");
    for (const box of s.boxes) box.checked = box.value === "in_progress";
    s.boxes.find((b) => b.value === "in_progress").dispatch("change");
    await settle();
    assert.equal(s.win.location.search, "?status=in_progress");
    s.boxes.find((b) => b.value === "released").checked = true;
    s.boxes.find((b) => b.value === "released").dispatch("change");
    await settle();
    assert.equal(s.win.location.search, "?status=released,in_progress");
});

test("Hide Done, All and Clear filters", async () => {
    const s = setup();
    s.open.click();
    await settle();
    assert.equal(s.win.location.search, "?status=draft,planned,released,in_progress,failed,cancelled");
    assert.equal(s.boxes.find((b) => b.value === "complete").checked, false);
    assert.equal(s.clear.hidden, false);
    s.all.click();
    await settle();
    assert.equal(s.win.location.search, "");
    assert.ok(s.boxes.every((b) => b.checked));
    s.search.value = "77";
    s.clear.click();
    await settle();
    assert.equal(s.search.value, "");
    assert.equal(s.win.calls.at(-1), "/terminals/1/vessel-visits/1/discharge-list/live/");
});

test("unticking every status asks for status= (no moves), not every status", async () => {
    const s = setup();
    for (const box of s.boxes) box.checked = false;
    s.boxes[0].dispatch("change");
    await settle();
    assert.equal(s.win.location.search, "?status=");
});

test("a live poll that clamped the page moves the address bar and the poll URL to the shown page", async () => {
    const s = setup("?status=released&page=3");
    // live_refresh.js replaced the pager row with the server's clamped page 1.
    const nav = s.doc.querySelector("[data-dl-pager]");
    const fresh = pagerFor("?status=released&page=3", 1);
    nav.replaceChildren(...fresh.children);
    s.api.syncFromPager();
    assert.equal(s.api.state.current.page, 1);
    assert.equal(s.win.location.search, "?status=released");
    assert.equal(liveUrl(s), "/terminals/1/vessel-visits/1/discharge-list/live/?status=released");
});

test("a filter response whose page the server clamped follows the clamp", async () => {
    const s = setup("?page=3");
    s.win.responses["?q=5"] = liveResponse("?q=5", { page: 1 });
    s.search.value = "5";
    await s.api.applyFilters();
    assert.equal(s.api.state.current.page, 1);
    assert.equal(s.win.location.search, "?q=5");
});

test("an older response that arrives after a newer change is dropped", async () => {
    const s = setup();
    const pending = [];
    s.win.fetch = function (url) {
        this.calls.push(url);
        return new Promise((resolve) => pending.push({ url, resolve }));
    };
    const first = s.api.goToPage(2);
    const second = s.api.goToPage(3);
    pending[1].resolve({ ok: true, status: 200, text: async () => liveResponse("?page=3", { rows: ["page-3"] }) });
    await settle();
    pending[0].resolve({ ok: true, status: 200, text: async () => liveResponse("?page=2", { rows: ["page-2"] }) });
    await Promise.all([first, second]);
    assert.equal(s.doc.querySelector('[data-live-region="rows"]').children[0].getAttribute("data-live-key"), "page-3");
    assert.equal(s.win.location.search, "?page=3");
});

test("Back / Forward restores the filters from the address bar", async () => {
    const s = setup("?page=2");
    s.win.location.search = "?status=in_progress";
    for (const fn of s.win.listeners.popstate) fn({});
    await settle();
    assert.equal(s.win.calls[0], "/terminals/1/vessel-visits/1/discharge-list/live/?status=in_progress");
    assert.equal(s.boxes.find((b) => b.value === "in_progress").checked, true);
    assert.equal(s.boxes.find((b) => b.value === "complete").checked, false);
    assert.deepEqual(s.win.history.pushed, []);
});

test("a failed filter request leaves the poll URL on the new filters so the next poll retries", async () => {
    const s = setup();
    s.win.fetch = async () => { throw new Error("offline"); };
    s.open.click();
    await settle();
    assert.equal(liveUrl(s), "/terminals/1/vessel-visits/1/discharge-list/live/?status=draft,planned,released,in_progress,failed,cancelled");
});
