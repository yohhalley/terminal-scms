"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const dc = require("./discharge_demo_controls.js");

/* ---------- a tiny DOM: just what the controls use ---------- */

class El {
    constructor(tag, attrs = {}, children = []) {
        this.tagName = tag.toUpperCase();
        this.attrs = { ...attrs };
        this.children = [];
        this.hidden = Object.prototype.hasOwnProperty.call(attrs, "hidden");
        this.disabled = Object.prototype.hasOwnProperty.call(attrs, "disabled");
        this.value = attrs.value || "";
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
        const actual = attr === "name" || attr === "value" ? this.attrs[attr] : this.getAttribute(attr);
        if (actual === null || actual === undefined) return false;
        return value === undefined || actual === value;
    }

    all() { return this.children.flatMap((child) => [child, ...child.all()]); }
    querySelectorAll(selector) { return this.all().filter((el) => el.matches(selector)); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

function bar({ token = "tok-123", status = "InOperation", label = "In Operation" } = {}) {
    const attrs = {
        "data-dc-root": "discharge",
        "data-dc-release-all-url": "/terminals/1/vessel-visits/2/release-all.json",
        "data-dc-release-next-url": "/terminals/1/vessel-visits/2/release-next.json",
    };
    if (status !== null) {
        attrs["data-dc-visit-status"] = status;
        attrs["data-dc-visit-status-label"] = label;
    }
    return new El("section", attrs, [
        new El("input", { type: "hidden", name: "csrfmiddlewaretoken", value: token }),
        new El("button", { "data-dc-action": "release-all", disabled: "", "data-dc-title": "Release all tip", title: "Release all tip" }),
        new El("button", { "data-dc-action": "release-next", disabled: "", "data-dc-title": "Release next tip", title: "Release next tip" }),
        new El("b", { "data-dc-role": "remaining" }),
        new El("p", { "data-dc-role": "banner", hidden: "" }, [
            new El("span", { "data-dc-role": "banner-text" }),
            new El("a", { "data-dc-role": "reload", hidden: "" }),
        ]),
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

function deps(fetchImpl, extra = {}) {
    return {
        fetch: fetchImpl,
        setTimeout: (fn, ms) => setTimeout(fn, ms),
        clearTimeout: (id) => clearTimeout(id),
        AbortController,
        document: { cookie: "" },
        currentUrl: () => "/terminals/1/vessel-visits/2/discharge-list/",
        ...extra,
    };
}

/* ---------- describeReleaseNext ---------- */

test("release next: released shows container, queue and remaining", () => {
    const outcome = dc.describeReleaseNext({ kind: "http", status: 200, body: {
        released: true, order_id: 1, container_number: "QZXU1234568", work_queue: "QC01-WQ",
        work_queue_id: 1, status: "released", remaining_planned: 2,
    } });
    assert.equal(outcome.tone, "ok");
    assert.equal(outcome.text, "Released QZXU1234568 to work queue QC01-WQ. 2 planned orders left.");
    assert.equal(outcome.remaining, 2);
    assert.equal(outcome.changed, true);
});

test("release next: last one says none left; missing queue is fine", () => {
    const outcome = dc.describeReleaseNext({ kind: "http", status: 200, body: {
        released: true, order_id: 7, container_number: null, work_queue: null, remaining_planned: 0,
    } });
    assert.equal(outcome.text, "Released order 7. No planned discharge orders left.");
});

test("release next: one left is singular", () => {
    const outcome = dc.describeReleaseNext({ kind: "http", status: 200, body: {
        released: true, order_id: 7, container_number: "QZXU1", work_queue: "WQ", remaining_planned: 1,
    } });
    assert.match(outcome.text, /1 planned order left\.$/);
});

test("release next: no planned orders is a calm neutral note", () => {
    const outcome = dc.describeReleaseNext({ kind: "http", status: 200, body: {
        released: false, reason: "no_planned_orders", remaining_planned: 0, detail: "No planned discharge orders.",
    } });
    assert.equal(outcome.tone, "neutral");
    assert.equal(outcome.text, "No planned discharge orders left to release.");
    assert.equal(outcome.changed, undefined);
});

test("release next: 409 release_refused is an error with the server detail", () => {
    const outcome = dc.describeReleaseNext({ kind: "http", status: 409, body: {
        released: false, reason: "release_refused", detail: "No active route", remaining_planned: 3,
    } });
    assert.equal(outcome.tone, "error");
    assert.equal(outcome.text, "Release refused. No active route.");
    assert.equal(outcome.remaining, 3);
});

test("release next: 403, 404, 400, 500 have readable messages", () => {
    assert.match(dc.describeReleaseNext({ kind: "http", status: 403, body: null }).text, /permission/);
    assert.match(dc.describeReleaseNext({ kind: "http", status: 404, body: { detail: "Not found" } }).text, /not found/);
    assert.match(dc.describeReleaseNext({ kind: "http", status: 400, body: { error: "invalid_request", detail: "order_id: Must be an integer." } }).text, /rejected the request\. order_id: Must be an integer\./);
    assert.match(dc.describeReleaseNext({ kind: "http", status: 500, body: null }).text, /server error \(HTTP 500\)/);
    for (const status of [403, 404, 400, 500]) {
        assert.equal(dc.describeReleaseNext({ kind: "http", status, body: null }).tone, "error");
    }
});

test("login redirect, network error and timeout are readable errors", () => {
    assert.match(dc.describeReleaseNext({ kind: "login", status: 0 }).text, /session has expired/);
    assert.match(dc.describeReleaseAll({ kind: "network" }).text, /network error/);
    assert.match(dc.describeReleaseAll({ kind: "timeout" }).text, /did not answer in time/);
});

test("200 that is not JSON is an error, not a success", () => {
    assert.equal(dc.describeReleaseNext({ kind: "http", status: 200, body: null }).tone, "error");
    assert.equal(dc.describeReleaseAll({ kind: "http", status: 200, body: null }).tone, "error");
});

/* ---------- describeReleaseAll ---------- */

test("release all: counts released orders", () => {
    const outcome = dc.describeReleaseAll({ kind: "http", status: 200, body: {
        released_count: 10, order_ids: [1, 2], remaining_planned: 0,
    } });
    assert.equal(outcome.tone, "ok");
    assert.equal(outcome.text, "Scenario running: released 10 planned discharge orders. No planned discharge orders left.");
    assert.equal(outcome.changed, true);
});

test("release all: one order is singular", () => {
    const outcome = dc.describeReleaseAll({ kind: "http", status: 200, body: { released_count: 1, order_ids: [1], remaining_planned: 0 } });
    assert.match(outcome.text, /released 1 planned discharge order\./);
});

test("release all: zero released says already released", () => {
    const outcome = dc.describeReleaseAll({ kind: "http", status: 200, body: { released_count: 0, order_ids: [], remaining_planned: 0 } });
    assert.equal(outcome.tone, "neutral");
    assert.equal(outcome.text, "All planned orders are already released.");
});

test("release all: 409 visit_not_in_operation for a closed visit is an amber warning naming the status", () => {
    const outcome = dc.describeReleaseAll({ kind: "http", status: 409, body: {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", visit_status: "Complete",
        detail: "Visit V1 is Work complete; discharge orders can only be released while the visit is In Operation.",
        remaining_planned: 10,
    } });
    assert.equal(outcome.tone, "warn");
    assert.match(outcome.text, /^Closed visits cannot release work instructions \(current status: Work complete\)\. Visit V1 is Work complete;/);
    assert.equal(outcome.remaining, 10);
});

test("D-131: 409 visit_not_in_operation for a Departed visit names Departed", () => {
    const outcome = dc.describeReleaseNext({ kind: "http", status: 409, body: {
        released: false, reason: "visit_not_in_operation", visit_status: "Departed",
        detail: "Visit V1 is Departed; discharge orders can only be released while the visit is In Operation.",
        remaining_planned: 10,
    } });
    assert.equal(outcome.tone, "warn");
    assert.match(outcome.text, /^Closed visits cannot release work instructions \(current status: Departed\)\./);
});

test("D-131: 409 visit_not_in_operation that still reports a pre-In-Operation status does not claim the visit must be In Operation", () => {
    const outcome = dc.describeReleaseAll({ kind: "http", status: 409, body: {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", visit_status: "Arrived",
        detail: "Visit V1 is Arrived; discharge orders can only be released while the visit is In Operation.",
        remaining_planned: 10,
    } });
    assert.equal(outcome.tone, "warn");
    assert.match(outcome.text, /^Release refused \(current visit status: Arrived\)\. Visit V1 is Arrived;/);
    assert.doesNotMatch(outcome.text, /must be In Operation/);
});

test("release all: 409 release_refused names the container once", () => {
    const withName = dc.describeReleaseAll({ kind: "http", status: 409, body: {
        released_count: 0, order_ids: [], reason: "release_refused", order_id: 4, container_number: "QZXU1234568",
        detail: "Container QZXU1234568 (order 4): no active route", remaining_planned: 10,
    } });
    assert.equal(withName.tone, "error");
    assert.equal(withName.text, "Release refused. Container QZXU1234568 (order 4): no active route. Nothing was released.");
    assert.equal(withName.container, "QZXU1234568");
    const bare = dc.describeReleaseAll({ kind: "http", status: 409, body: {
        reason: "release_refused", container_number: "QZXU1234568", detail: "no active route", remaining_planned: 10,
    } });
    assert.equal(bare.text, "Release refused for container QZXU1234568. no active route. Nothing was released.");
});

/* ---------- CSRF ---------- */

test("CSRF token comes from the embedded input, else the cookie", () => {
    assert.equal(dc.readCsrfToken(bar({ token: "from-input" }), { cookie: "csrftoken=from-cookie" }), "from-input");
    assert.equal(dc.readCsrfToken(bar({ token: "" }), { cookie: "a=1; csrftoken=from%20cookie" }), "from cookie");
    assert.equal(dc.readCsrfToken(bar({ token: "" }), { cookie: "" }), "");
});

/* ---------- postJson ---------- */

test("postJson sends JSON with the CSRF header and manual redirects", async () => {
    let seen;
    const result = await dc.postJson(deps(async (url, init) => { seen = { url, init }; return jsonResponse(200, { ok: 1 }); }), "/x.json", "tok", {});
    assert.equal(seen.url, "/x.json");
    assert.equal(seen.init.method, "POST");
    assert.equal(seen.init.redirect, "manual");
    assert.equal(seen.init.credentials, "same-origin");
    assert.equal(seen.init.headers["X-CSRFToken"], "tok");
    assert.equal(seen.init.headers["Content-Type"], "application/json");
    assert.equal(seen.init.body, "{}");
    assert.deepEqual(result, { kind: "http", status: 200, body: { ok: 1 } });
});

test("postJson maps redirects, network errors and non-JSON bodies", async () => {
    assert.equal((await dc.postJson(deps(async () => ({ type: "opaqueredirect", status: 0 })), "/x", "t")).kind, "login");
    assert.equal((await dc.postJson(deps(async () => ({ type: "basic", redirected: true, status: 200 })), "/x", "t")).kind, "login");
    assert.equal((await dc.postJson(deps(async () => { throw new TypeError("offline"); }), "/x", "t")).kind, "network");
    const html = await dc.postJson(deps(async () => ({ status: 500, type: "basic", headers: { get: () => "text/html" }, json: async () => { throw new Error("no"); } })), "/x", "t");
    assert.deepEqual(html, { kind: "http", status: 500, body: null });
});

test("postJson times out into a timeout result", async () => {
    const hang = (url, init) => new Promise((resolve, reject) => {
        init.signal.addEventListener("abort", () => { const e = new Error("aborted"); e.name = "AbortError"; reject(e); });
    });
    const result = await dc.postJson(deps(hang, { timeoutMs: 5 }), "/x", "t");
    assert.equal(result.kind, "timeout");
});

/* ---------- controller ---------- */

test("controller enables the buttons, posts, shows the banner and updates remaining", async () => {
    const root = bar();
    const calls = [];
    const events = [];
    const controls = dc.createControls(root, deps(async (url, init) => {
        calls.push({ url, token: init.headers["X-CSRFToken"] });
        return jsonResponse(200, { released: true, order_id: 1, container_number: "QZXU1234568", work_queue: "QC01-WQ", remaining_planned: 9 });
    }, { dispatch: (name, detail) => events.push({ name, detail }) }));
    const [all, next] = root.querySelectorAll("[data-dc-action]");
    assert.equal(all.disabled, false);
    assert.equal(next.disabled, false);
    const outcome = await controls.run("release-next");
    assert.equal(outcome.tone, "ok");
    assert.deepEqual(calls, [{ url: "/terminals/1/vessel-visits/2/release-next.json", token: "tok-123" }]);
    const banner = root.querySelector('[data-dc-role="banner"]');
    assert.equal(banner.hidden, false);
    assert.equal(banner.getAttribute("role"), "status");
    assert.equal(banner.getAttribute("data-dc-tone"), "ok");
    assert.match(banner.textContent, /Released QZXU1234568 to work queue QC01-WQ\. 9 planned orders left\./);
    assert.equal(root.querySelector('[data-dc-role="remaining"]').textContent, "9");
    const reload = root.querySelector('[data-dc-role="reload"]');
    assert.equal(reload.hidden, false);
    assert.equal(reload.getAttribute("href"), "/terminals/1/vessel-visits/2/discharge-list/");
    assert.deepEqual(events, [{ name: dc.RELEASED_EVENT, detail: { action: "release-next", remaining: 9 } }]);
});


function factsPage({ status = "Arrived", label = "Arrived", titleStale = false } = {}) {
    const root = bar({ status, label });
    const hint = new El("p", { "data-dc-role": "status-hint" });
    hint.hidden = status === "InOperation";
    hint.textContent = `Visit is ${label}. Work instructions can be released before the visit is In Operation; OES holds dispatch until the visit is In Operation.`;
    root.appendChild(hint);
    const field = new El("span", { "data-field": "visit-status" });
    field.textContent = label;
    const facts = new El("section", { "data-live-facts": "" }, [field]);
    if (titleStale) {
        root.querySelectorAll("[data-dc-action]").forEach((button) => {
            button.setAttribute("title", "Visit is Arrived. Stale tooltip.");
        });
    }
    const pageshow = [];
    const observed = { observer: null };
    class FakeMutationObserver {
        constructor(fn) { this.fn = fn; observed.observer = this; }
        observe(target, options) { this.target = target; this.options = options; }
        fire() { this.fn(); }
    }
    const document = {
        cookie: "",
        querySelector(selector) {
            if (selector === '[data-live-facts] [data-field="visit-status"]') return field;
            return root.querySelector(selector);
        },
    };
    const win = { addEventListener(type, fn) { if (type === "pageshow") pageshow.push(fn); } };
    return { root, field, hint, document, win, pageshow, observed, FakeMutationObserver };
}

function attach(page, fetchImpl) {
    return dc.createControls(page.root, deps(fetchImpl || (async () => jsonResponse(200, {})), {
        document: page.document,
        window: page.win,
        MutationObserver: page.FakeMutationObserver,
    }));
}

/* ---------- D-131 Q2 C: release buttons are off only for closed visits (Complete, Departed) ---------- */

const EARLY = "Work instructions can be released before the visit is In Operation; OES holds dispatch until the visit is In Operation.";
const CLOSED = "Closed visits cannot release work instructions.";

test("D-131: Created, Announced, Arrived and In Operation enable both release buttons", async () => {
    for (const [status, label] of [["Created", "Created"], ["Announced", "Announced"], ["Arrived", "Arrived"], ["InOperation", "In Operation"]]) {
        const root = bar({ status, label });
        const urls = [];
        const controls = dc.createControls(root, deps(async (url) => {
            urls.push(url);
            return jsonResponse(200, { released: false, reason: "no_planned_orders", remaining_planned: 0 });
        }));
        assert.equal(controls.isReleasable(), true, status);
        const buttons = root.querySelectorAll("[data-dc-action]");
        assert.equal(buttons.length, 2);
        buttons.forEach((button) => {
            assert.equal(button.disabled, false, status);
            assert.equal(button.getAttribute("aria-disabled"), "false", status);
            assert.equal(button.getAttribute("title"), button.getAttribute("data-dc-title"), status);
        });
        // both buttons send their request
        assert.notEqual(await controls.run("release-all"), null, status);
        assert.notEqual(await controls.run("release-next"), null, status);
        assert.deepEqual(urls, [
            "/terminals/1/vessel-visits/2/release-all.json",
            "/terminals/1/vessel-visits/2/release-next.json",
        ], status);
    }
});

test("D-131: before In Operation the hint says early release is allowed and OES holds dispatch; tooltips stay the normal ones", () => {
    for (const status of ["Created", "Announced", "Arrived"]) {
        const page = factsPage({ status, label: status });
        attach(page);
        assert.equal(page.hint.hidden, false, status);
        assert.equal(page.hint.textContent, `Visit is ${status}. ${EARLY}`, status);
        page.root.querySelectorAll("[data-dc-action]").forEach((button) => {
            assert.equal(button.getAttribute("title"), button.getAttribute("data-dc-title"), status);
        });
        assert.doesNotMatch(page.hint.textContent, /discharge orders/i);
    }
});

test("D-131: an In Operation visit hides the hint and keeps the normal tooltips", () => {
    const page = factsPage({ status: "InOperation", label: "In Operation" });
    const [all, next] = page.root.querySelectorAll("[data-dc-action]");
    // m-1: start from a stale title so a missing restore (title left untouched or cleared) is caught
    all.setAttribute("title", "Visit is Work complete. Stale tooltip.");
    next.setAttribute("title", "Visit is Work complete. Stale tooltip.");
    const controls = attach(page);
    assert.equal(controls.isReleasable(), true);
    assert.equal(all.disabled, false);
    assert.equal(all.getAttribute("title"), "Release all tip");
    assert.equal(next.getAttribute("title"), "Release next tip");
    assert.equal(all.getAttribute("aria-disabled"), "false");
    assert.equal(page.hint.hidden, true);
});

test("D-131: Complete and Departed keep both release buttons disabled with the closed-visit tooltip and hint, also after setBusy(false)", async () => {
    for (const [status, label] of [["Complete", "Work complete"], ["Departed", "Departed"]]) {
        const page = factsPage({ status, label });
        let calls = 0;
        const controls = dc.createControls(page.root, deps(async () => { calls += 1; return jsonResponse(200, {}); }, {
            document: page.document, window: page.win, MutationObserver: page.FakeMutationObserver,
        }));
        const buttons = page.root.querySelectorAll("[data-dc-action]");
        assert.equal(controls.isReleasable(), false, status);
        buttons.forEach((button) => {
            assert.equal(button.disabled, true, status);
            assert.equal(button.getAttribute("aria-disabled"), "true", status);
            assert.equal(button.getAttribute("title"), `Visit is ${label}. ${CLOSED}`, status);
        });
        assert.equal(page.hint.hidden, false, status);
        assert.equal(page.hint.textContent, `Visit is ${label}. ${CLOSED}`, status);
        // clicking and running do nothing: no request, so no 409 can be triggered from the UI
        buttons[0].click();
        buttons[1].click();
        assert.equal(await controls.run("release-all"), null, status);
        assert.equal(await controls.run("release-next"), null, status);
        await new Promise((r) => setTimeout(r, 5));
        assert.equal(calls, 0, status);
        assert.equal(controls.isBusy(), false, status);
        buttons.forEach((button) => assert.equal(button.disabled, true, status));
    }
});

test("D-131: a Complete visit recognised only by its facts-line label (Work complete) is closed too", () => {
    const page = factsPage({ status: "Complete", label: "Work complete" });
    page.root.setAttribute("data-dc-visit-status", "Work complete");
    const controls = attach(page);
    assert.equal(controls.isReleasable(), false);
    page.root.querySelectorAll("[data-dc-action]").forEach((button) => assert.equal(button.disabled, true));
});

test("G18: a page without a status attribute leaves the decision to the server", () => {
    const root = bar({ status: null });
    dc.createControls(root, deps(async () => jsonResponse(200, {})));
    root.querySelectorAll("[data-dc-action]").forEach((button) => assert.equal(button.disabled, false));
});

test("D-131: a stale page that gets 409 visit_not_in_operation for a closed visit turns the buttons off with the reported status", async () => {
    const root = bar();
    const controls = dc.createControls(root, deps(async () => jsonResponse(409, {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", visit_status: "Complete", detail: "Closed.", remaining_planned: 10,
    })));
    await controls.run("release-all");
    assert.equal(controls.isReleasable(), false);
    root.querySelectorAll("[data-dc-action]").forEach((button) => {
        assert.equal(button.disabled, true);
        assert.equal(button.getAttribute("title"), `Visit is Work complete. ${CLOSED}`);
    });
    assert.equal(root.getAttribute("data-dc-visit-status"), "Complete");
});

test("G18: statusLabel splits CamelCase backend statuses and shows Complete as Work complete", () => {
    assert.equal(dc.statusLabel("InOperation"), "In Operation");
    assert.equal(dc.statusLabel("Arrived"), "Arrived");
    assert.equal(dc.statusLabel("Complete"), "Work complete");
    assert.equal(dc.statusLabel(null), "");
});


test("D-131: a live status flip from Arrived to In Operation keeps the buttons on and hides the early-release hint, and the reverse", () => {
    const page = factsPage({ status: "Arrived", label: "Arrived" });
    const controls = attach(page);
    const [all, next] = page.root.querySelectorAll("[data-dc-action]");
    assert.equal(all.disabled, false);
    assert.equal(page.hint.hidden, false);
    assert.equal(page.hint.textContent, `Visit is Arrived. ${EARLY}`);
    page.field.textContent = "In Operation";
    assert.equal(controls.syncFromFacts(), true);
    assert.equal(controls.isReleasable(), true);
    assert.equal(all.disabled, false);
    assert.equal(next.disabled, false);
    assert.equal(all.getAttribute("title"), all.getAttribute("data-dc-title"));
    assert.equal(next.getAttribute("title"), next.getAttribute("data-dc-title"));
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "InOperation");
    assert.equal(page.root.getAttribute("data-dc-visit-status-label"), "In Operation");
    assert.equal(page.hint.hidden, true);

    page.field.textContent = "Arrived";
    assert.equal(controls.syncFromFacts(), true);
    assert.equal(controls.isReleasable(), true);
    assert.equal(all.disabled, false);
    assert.equal(next.disabled, false);
    assert.equal(page.hint.hidden, false);
    assert.equal(page.hint.textContent, `Visit is Arrived. ${EARLY}`);
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "Arrived");
});

test("D-131: a live status flip from In Operation to Work complete turns the buttons off, and Departed keeps them off", () => {
    const page = factsPage({ status: "InOperation", label: "In Operation" });
    const controls = attach(page);
    const [all, next] = page.root.querySelectorAll("[data-dc-action]");
    assert.equal(all.disabled, false);
    page.field.textContent = "Work complete";
    page.observed.observer.fire();
    assert.equal(controls.isReleasable(), false);
    assert.equal(all.disabled, true);
    assert.equal(next.disabled, true);
    assert.equal(all.getAttribute("title"), `Visit is Work complete. ${CLOSED}`);
    assert.equal(page.hint.hidden, false);
    assert.equal(page.hint.textContent, `Visit is Work complete. ${CLOSED}`);
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "Complete");

    page.field.textContent = "Departed";
    page.observed.observer.fire();
    assert.equal(controls.isReleasable(), false);
    assert.equal(all.disabled, true);
    assert.equal(next.getAttribute("title"), `Visit is Departed. ${CLOSED}`);
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "Departed");
});

test("S-1: MutationObserver on the facts-line status turns the buttons off when the visit closes", () => {
    const page = factsPage({ status: "InOperation", label: "In Operation" });
    const controls = attach(page);
    assert.ok(page.observed.observer);
    assert.equal(page.observed.observer.target, page.field);
    assert.equal(controls.isReleasable(), true);
    page.field.textContent = "Work complete";
    page.observed.observer.fire();
    assert.equal(controls.isReleasable(), false);
    page.root.querySelectorAll("[data-dc-action]").forEach((button) => assert.equal(button.disabled, true));
});

test("S-1: pageshow from bfcache re-reads the facts line", () => {
    const page = factsPage({ status: "Complete", label: "Work complete" });
    const controls = attach(page);
    assert.equal(page.pageshow.length, 1);
    assert.equal(controls.isReleasable(), false);
    page.field.textContent = "Arrived";
    page.pageshow[0]({ persisted: false });
    assert.equal(controls.isReleasable(), false);
    page.pageshow[0]({ persisted: true });
    assert.equal(controls.isReleasable(), true);
    page.root.querySelectorAll("[data-dc-action]").forEach((button) => {
        assert.equal(button.disabled, false);
        assert.equal(button.getAttribute("title"), button.getAttribute("data-dc-title"));
    });
});

test("D-131: after a 409 for a closed visit, a later facts-line flip to Arrived re-enables the buttons", async () => {
    const page = factsPage({ status: "InOperation", label: "In Operation" });
    const controls = attach(page, async () => jsonResponse(409, {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", visit_status: "Complete", detail: "Closed.", remaining_planned: 10,
    }));
    await controls.run("release-all");
    assert.equal(controls.isReleasable(), false);
    page.field.textContent = "Arrived";
    controls.syncFromFacts();
    assert.equal(controls.isReleasable(), true);
    page.root.querySelectorAll("[data-dc-action]").forEach((button) => assert.equal(button.disabled, false));
});

test("m-1: after a stale 409, the facts line shows the adopted status, then a live In Operation update re-enables the buttons", async () => {
    const page = factsPage({ status: "InOperation", label: "In Operation" });
    const controls = attach(page, async () => jsonResponse(409, {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", visit_status: "Complete",
        detail: "Visit V1 is Work complete; discharge orders can only be released while the visit is In Operation.",
        remaining_planned: 10,
    }));
    assert.equal(page.field.textContent, "In Operation");
    await controls.run("release-all");
    assert.equal(controls.isReleasable(), false);
    // The residual: facts must change to the adopted status so a later live In Operation is a real rewrite.
    assert.equal(page.field.textContent, "Work complete");
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "Complete");
    assert.equal(page.root.getAttribute("data-dc-visit-status-label"), "Work complete");
    page.root.querySelectorAll("[data-dc-action]").forEach((button) => {
        assert.equal(button.disabled, true);
        assert.equal(button.getAttribute("title"), `Visit is Work complete. ${CLOSED}`);
    });

    page.field.textContent = "In Operation";
    page.observed.observer.fire();
    assert.equal(controls.isReleasable(), true);
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "InOperation");
    page.root.querySelectorAll("[data-dc-action]").forEach((button) => {
        assert.equal(button.disabled, false);
        assert.equal(button.getAttribute("title"), button.getAttribute("data-dc-title"));
    });
});

test("m-1: a 409 without visit_status leaves the facts line unchanged", async () => {
    const page = factsPage({ status: "InOperation", label: "In Operation" });
    const controls = attach(page, async () => jsonResponse(409, {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", remaining_planned: 10,
    }));
    await controls.run("release-all");
    assert.equal(page.field.textContent, "In Operation");
    assert.equal(page.root.getAttribute("data-dc-visit-status"), "InOperation");
    assert.equal(controls.isReleasable(), true);
});

test("S-1: statusFromLabel maps the facts-line display back to the stored status", () => {
    assert.equal(dc.statusFromLabel("In Operation"), "InOperation");
    assert.equal(dc.statusFromLabel("  Arrived  "), "Arrived");
    assert.equal(dc.statusFromLabel("Created"), "Created");
    assert.equal(dc.statusFromLabel("Work complete"), "Complete");
    assert.equal(dc.statusFromLabel("Departed"), "Departed");
    assert.equal(dc.statusFromLabel(""), "");
});

test("controller blocks double clicks while a request is in flight", async () => {
    const root = bar();
    let resolve;
    let count = 0;
    const controls = dc.createControls(root, deps(() => { count += 1; return new Promise((r) => { resolve = r; }); }));
    const first = controls.run("release-all");
    assert.equal(controls.isBusy(), true);
    root.querySelectorAll("[data-dc-action]").forEach((button) => assert.equal(button.disabled, true));
    assert.equal(root.getAttribute("aria-busy"), "true");
    root.querySelector('[data-dc-action="release-all"]').click();
    assert.equal(await controls.run("release-next"), null);
    await new Promise((r) => setImmediate(r));
    assert.equal(count, 1);
    assert.equal(root.querySelector('[data-dc-role="banner"]').getAttribute("data-dc-tone"), "busy");
    resolve(jsonResponse(200, { released_count: 3, order_ids: [1, 2, 3], remaining_planned: 0 }));
    const outcome = await first;
    assert.equal(outcome.tone, "ok");
    assert.equal(controls.isBusy(), false);
    root.querySelectorAll("[data-dc-action]").forEach((button) => assert.equal(button.disabled, false));
});

test("controller shows 409 errors as alerts and keeps the reload link hidden", async () => {
    const root = bar();
    const controls = dc.createControls(root, deps(async () => jsonResponse(409, {
        released_count: 0, order_ids: [], reason: "visit_not_in_operation", visit_status: "Arrived", detail: "Not yet.", remaining_planned: 10,
    })));
    const outcome = await controls.run("release-all");
    assert.equal(outcome.tone, "warn");
    const banner = root.querySelector('[data-dc-role="banner"]');
    assert.equal(banner.getAttribute("role"), "alert");
    assert.equal(root.querySelector('[data-dc-role="reload"]').hidden, true);
    assert.equal(root.querySelector('[data-dc-role="remaining"]').textContent, "10");
});

test("controller survives a network failure and stays usable", async () => {
    const root = bar();
    let fail = true;
    const controls = dc.createControls(root, deps(async () => {
        if (fail) throw new TypeError("offline");
        return jsonResponse(200, { released: false, reason: "no_planned_orders", remaining_planned: 0 });
    }));
    assert.equal((await controls.run("release-next")).tone, "error");
    fail = false;
    assert.equal((await controls.run("release-next")).tone, "neutral");
});

test("buttons trigger the matching endpoint on click", async () => {
    const root = bar();
    const urls = [];
    dc.createControls(root, deps(async (url) => { urls.push(url); return jsonResponse(200, { released_count: 0, order_ids: [], remaining_planned: 0 }); }));
    root.querySelector('[data-dc-action="release-all"]').click();
    await new Promise((r) => setTimeout(r, 5));
    assert.deepEqual(urls, ["/terminals/1/vessel-visits/2/release-all.json"]);
});

test("the script never builds absolute or external URLs", () => {
    const source = require("node:fs").readFileSync(require("node:path").join(__dirname, "discharge_demo_controls.js"), "utf-8");
    assert.doesNotMatch(source, /https?:\/\//);
    assert.doesNotMatch(source, /innerHTML/);
});
