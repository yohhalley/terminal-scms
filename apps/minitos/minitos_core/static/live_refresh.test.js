"use strict";

// POL-4: row reconciling and the poll loop of live_refresh.js, on a tiny fake DOM.
const test = require("node:test");
const assert = require("node:assert/strict");
const live = require("./live_refresh.js");

class FakeElement {
    constructor(key, html, attributes = {}) {
        this.attributes = Object.assign(key === null ? {} : { "data-live-key": key }, attributes);
        this.html = html;
        this.parent = null;
        this.childList = [];
        this.textContent = "";
        this.classes = new Set();
        this.classList = {
            add: (name) => this.classes.add(name),
            remove: (name) => this.classes.delete(name),
            contains: (name) => this.classes.has(name),
        };
    }
    get children() { return this.childList.slice(); }
    get firstElementChild() { return this.childList[0] || null; }
    get nextElementSibling() {
        if (!this.parent) return null;
        const siblings = this.parent.childList;
        return siblings[siblings.indexOf(this) + 1] || null;
    }
    get outerHTML() { return this.html; }
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    removeAttribute(name) { delete this.attributes[name]; }
    hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name); }
    querySelectorAll(selector) {
        const found = [];
        const walk = (node) => {
            if (selector === 'input[name="csrfmiddlewaretoken"]' && node.inputName === "csrfmiddlewaretoken") {
                found.push(node);
            }
            node.childList.forEach(walk);
        };
        this.childList.forEach(walk);
        return found;
    }
    append(...nodes) { nodes.forEach((node) => this.insertBefore(node, null)); return this; }
    insertBefore(node, reference) {
        if (node.parent) node.remove();
        node.parent = this;
        const index = reference ? this.childList.indexOf(reference) : -1;
        if (index === -1) this.childList.push(node);
        else this.childList.splice(index, 0, node);
        node.moves = (node.moves || 0) + 1;
        return node;
    }
    remove() {
        if (!this.parent) return;
        this.parent.childList.splice(this.parent.childList.indexOf(this), 1);
        this.parent = null;
    }
    contains(node) {
        for (let current = node; current; current = current.parent) if (current === this) return true;
        return false;
    }
}

function csrfInput(token) {
    const input = new FakeElement(null, `<input type="hidden" name="csrfmiddlewaretoken" value="${token}">`);
    input.inputName = "csrfmiddlewaretoken";
    input.value = token;
    return input;
}

function row(key, text, token = "tok-a") {
    const tokens = Array.isArray(token) ? token : [token];
    const inputs = tokens.map((value) => `<input type="hidden" name="csrfmiddlewaretoken" value="${value}">`).join("");
    const element = new FakeElement(key, `<div data-live-key="${key}">${text}${inputs}</div>`);
    tokens.forEach((value) => element.append(csrfInput(value)));
    return element;
}

function csrfValues(element) {
    return element.querySelectorAll('input[name="csrfmiddlewaretoken"]').map((input) => input.value);
}

function region(...rows) {
    return new FakeElement(null, "<region>").append(...rows);
}

function keys(parent) {
    return parent.children.map((child) => child.getAttribute("data-live-key"));
}

const notBusy = () => false;

test("csrf token values are ignored when rows are compared", () => {
    const a = '<form><input type="hidden" name="csrfmiddlewaretoken" value="abc123"><input name="status" value="InOperation"></form>';
    const b = '<form><input type="hidden" name="csrfmiddlewaretoken" value="zzz999"><input name="status" value="InOperation"></form>';
    assert.equal(live.comparableHtml(a), live.comparableHtml(b));
    assert.notEqual(live.comparableHtml(a), live.comparableHtml(b.replace("InOperation", "Departed")));
});

test("unchanged rows keep their node even with a new csrf token; changed rows are replaced", () => {
    const keep = row("visit-1", "Arrived", "tok-a");
    const change = row("visit-2", "Planned");
    const current = region(keep, change);
    keep.moves = 0;
    change.moves = 0;
    const freshChange = row("visit-2", "Arrived");
    const result = live.reconcile(current, region(row("visit-1", "Arrived", "tok-b"), freshChange), notBusy);
    assert.deepEqual(keys(current), ["visit-1", "visit-2"]);
    assert.equal(current.children[0], keep);
    assert.equal(keep.moves, 0);
    assert.deepEqual(csrfValues(keep), ["tok-b"]);
    assert.equal(current.children[1], freshChange);
    assert.equal(result.changed, 1);
});

test("nothing changed means no DOM work at all", () => {
    const a = row("cv-1", "AtQC");
    const b = row("cv-2", "Preadvised");
    const current = region(a, b);
    a.moves = 0;
    b.moves = 0;
    const result = live.reconcile(current, region(row("cv-1", "AtQC", "x"), row("cv-2", "Preadvised", "y")), notBusy);
    assert.deepEqual(result, { changed: 0, skipped: false });
    assert.equal(a.moves + b.moves, 0);
    assert.deepEqual(csrfValues(a), ["x"]);
    assert.deepEqual(csrfValues(b), ["y"]);
});

test("unchanged rows receive the fresh csrf token values, including several in order", () => {
    const keep = row("visit-1", "Arrived", "tok-old");
    const second = row("visit-2", "Planned", ["a", "b"]);
    const current = region(keep, second);
    keep.moves = 0;
    second.moves = 0;
    const result = live.reconcile(
        current,
        region(row("visit-1", "Arrived", "tok-new"), row("visit-2", "Planned", ["c", "d"])),
        notBusy,
    );
    assert.deepEqual(result, { changed: 0, skipped: false });
    assert.equal(current.children[0], keep);
    assert.equal(current.children[1], second);
    assert.equal(keep.moves + second.moves, 0);
    assert.deepEqual(csrfValues(keep), ["tok-new"]);
    assert.deepEqual(csrfValues(second), ["c", "d"]);
});

test("new rows are inserted in order, vanished rows removed, order follows the server", () => {
    const current = region(row("cv-1", "a"), row("cv-2", "b"), row("cv-3", "c"));
    live.reconcile(current, region(row("cv-3", "c"), row("cv-4", "d"), row("cv-1", "a")), notBusy);
    assert.deepEqual(keys(current), ["cv-3", "cv-4", "cv-1"]);
    live.reconcile(current, region(row("empty", "No rows")), notBusy);
    assert.deepEqual(keys(current), ["empty"]);
});

test("a busy row (focus or pointer inside) is never replaced, moved or removed", () => {
    const busy = row("visit-1", "Arrived");
    const other = row("visit-2", "Planned");
    const current = region(busy, other);
    busy.moves = 0;
    const isBusy = (node) => node === busy;
    const freshOther = row("visit-2", "Arrived");
    live.reconcile(current, region(row("visit-1", "InOperation"), freshOther), isBusy);
    assert.equal(current.children[0], busy, "busy row kept as is");
    assert.equal(busy.moves, 0);
    assert.equal(current.children[1], freshOther, "the other row still updates");
    // The busy row vanished from the server: it stays until the interaction ends.
    live.reconcile(current, region(row("visit-2", "Arrived")), isBusy);
    assert.ok(current.children.includes(busy));
    live.reconcile(current, region(row("visit-2", "Arrived")), notBusy);
    assert.deepEqual(keys(current), ["visit-2"]);
});

test("a reorder while a row is busy waits for the next poll", () => {
    const busy = row("visit-1", "a");
    const current = region(busy, row("visit-2", "b"));
    const result = live.reconcile(current, region(row("visit-2", "b"), row("visit-1", "a")), (node) => node === busy);
    assert.equal(result.skipped, true);
    assert.deepEqual(keys(current), ["visit-1", "visit-2"]);
});

test("stamp text names the zone", () => {
    assert.equal(live.stampText("09:41:07", "Europe/Madrid (UTC+01:00)"), "Updated 09:41:07 Europe/Madrid (UTC+01:00)");
    assert.equal(live.stampText("09:41:07", ""), "Updated 09:41:07");
});

function controllerFixture(fetchImpl) {
    const listeners = {};
    const status = new FakeElement(null, "<p>", { "data-live-url": "/terminals/1/vessel-visits/live/" });
    const pageRegion = new FakeElement(null, "<div>", { "data-live-region": "visit-rows", "data-live-updated": "09:00:00", "data-live-zone": "UTC+00:00" });
    pageRegion.append(row("visit-1", "Arrived"));
    const doc = {
        hidden: false,
        body: {},
        activeElement: null,
        addEventListener(name, callback) { listeners[name] = callback; },
        querySelector(selector) {
            if (selector === "[data-live-updated]" || selector === '[data-live-region="visit-rows"]') return pageRegion;
            return null;
        },
        createElement() {
            return {
                set innerHTML(html) {
                    const fresh = html.fresh;
                    this.content = {
                        querySelectorAll: (selector) => (selector === "[data-live-region]" && fresh ? [fresh] : []),
                        querySelector: () => null,
                    };
                },
            };
        },
    };
    const timers = [];
    const win = {
        scrollX: 0,
        scrollY: 640,
        scrolledTo: null,
        setTimeout(callback, delay) { timers.push({ callback, delay }); return timers.length; },
        clearTimeout() {},
        scrollTo(x, y) { this.scrolledTo = [x, y]; },
        addEventListener() {},
        fetch: fetchImpl,
    };
    const controller = live.createController(status, doc, win);
    return { controller, status, pageRegion, doc, win, listeners, timers };
}

function okResponse(fresh) {
    return { ok: true, status: 200, type: "basic", redirected: false, text: async () => ({ fresh }) };
}

test("a good poll updates the rows and the stamp; a failure shows Connection lost, then clears", async () => {
    const calls = [];
    let next;
    const fixture = controllerFixture(async (url, options) => { calls.push([url, options]); return next(); });
    const fresh = new FakeElement(null, "<div>", { "data-live-region": "visit-rows", "data-live-updated": "09:00:03", "data-live-zone": "UTC+00:00" });
    fresh.append(row("visit-1", "InOperation"));
    next = () => okResponse(fresh);
    await fixture.controller.poll();
    assert.equal(calls[0][0], "/terminals/1/vessel-visits/live/");
    assert.equal(calls[0][1].credentials, "same-origin");
    assert.equal(calls[0][1].headers["X-Requested-With"], "XMLHttpRequest");
    assert.ok(fixture.pageRegion.children[0].html.includes("InOperation"));
    assert.equal(fixture.status.textContent, "Updated 09:00:03 UTC+00:00");

    for (const failure of [
        () => { throw new TypeError("network down"); },
        () => ({ ok: false, status: 500, type: "basic", redirected: false, text: async () => "" }),
        () => ({ ok: false, status: 0, type: "opaqueredirect", redirected: false, text: async () => "" }),
        () => okResponse(null), // e.g. a login page: no live regions
    ]) {
        next = failure;
        await fixture.controller.poll();
        assert.ok(fixture.status.classList.contains("is-lost"));
        assert.match(fixture.status.textContent, /^Connection lost/);
        assert.match(fixture.status.textContent, /09:00:03/);
    }
    next = () => okResponse(fresh);
    await fixture.controller.poll();
    assert.equal(fixture.status.classList.contains("is-lost"), false);
    assert.equal(fixture.status.textContent, "Updated 09:00:03 UTC+00:00");
});

test("polling pauses while hidden, polls at once when visible, and stops on a form submit", async () => {
    let count = 0;
    const fixture = controllerFixture(async () => { count += 1; return okResponse(null); });
    fixture.doc.hidden = true;
    await fixture.controller.poll();
    assert.equal(count, 0);
    fixture.doc.hidden = false;
    fixture.timers.length = 0;
    fixture.listeners.visibilitychange();
    assert.equal(fixture.timers[0].delay, 0);
    fixture.listeners.submit();
    await fixture.controller.poll();
    assert.equal(count, 0);
});

test("the focused row is busy, and so is the one under a pressed pointer", () => {
    const fixture = controllerFixture(async () => okResponse(null));
    const target = fixture.pageRegion.children[0];
    const button = new FakeElement(null, "<button>");
    target.append(button);
    assert.equal(fixture.controller.isBusy(target), false);
    fixture.doc.activeElement = button;
    assert.equal(fixture.controller.isBusy(target), true);
    fixture.doc.activeElement = fixture.doc.body;
    fixture.listeners.pointerdown({ target: button });
    assert.equal(fixture.controller.isBusy(target), true);
    fixture.listeners.pointerup();
    assert.equal(fixture.controller.isBusy(target), false);
});

test("a row with data-live-hold is busy even without focus, so it is not replaced", () => {
    const fixture = controllerFixture(async () => okResponse(null));
    const target = fixture.pageRegion.children[0];
    fixture.doc.activeElement = fixture.doc.body;
    assert.equal(fixture.controller.isBusy(target), false);
    target.setAttribute("data-live-hold", "true");
    assert.equal(fixture.controller.isBusy(target), true);
    const current = fixture.pageRegion;
    const fresh = region(row("visit-1", "InOperation"), row("visit-2", "Arrived"));
    // Use the controller's isBusy: the held row stays even though the server HTML differs.
    live.reconcile(current, fresh, (node) => fixture.controller.isBusy(node));
    assert.equal(current.children[0], target, "held row kept as is");
    target.removeAttribute("data-live-hold");
    assert.equal(fixture.controller.isBusy(target), false);
});


// A tiny HTML tree for apply()/applyFields. The row-reconcile FakeElement above
// does not parse nested [data-field] nodes, innerHTML, or Element.closest, which
// is why the skip and the innerHTML copy were invisible to the tests above.
const VOID_TAGS = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]);

function escapeAttr(value) {
    return String(value).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

function matchesSelector(element, selector) {
    if (element.nodeType !== 1) return false;
    const re = /\[([^=\]]+)(?:=\"([^\"]*)\")?\]/g;
    let leftover = selector;
    let match;
    const checks = [];
    while ((match = re.exec(selector)) !== null) {
        checks.push({ name: match[1], value: match[2], equal: match[0].includes("=") });
        leftover = leftover.replace(match[0], "");
    }
    leftover = leftover.trim();
    if (leftover) return false;
    return checks.every((check) => {
        if (!element.hasAttribute(check.name)) return false;
        if (!check.equal) return true;
        return element.getAttribute(check.name) === check.value;
    });
}

class MiniNode {
    constructor(nodeType, document, tagName) {
        this.nodeType = nodeType;
        this.ownerDocument = document;
        this.tagName = tagName || null;
        this.attributes = [];
        this.childNodes = [];
        this.parentNode = null;
        this.data = "";
    }
    get parentElement() {
        const parent = this.parentNode;
        return parent && parent.nodeType === 1 ? parent : null;
    }
    get children() { return this.childNodes.filter((node) => node.nodeType === 1); }
    get firstElementChild() { return this.children[0] || null; }
    get nextElementSibling() {
        if (!this.parentNode) return null;
        const siblings = this.parentNode.children;
        return siblings[siblings.indexOf(this) + 1] || null;
    }
    getAttribute(name) {
        const attr = this.attributes.find((item) => item.name === name);
        return attr ? attr.value : null;
    }
    hasAttribute(name) { return this.attributes.some((item) => item.name === name); }
    setAttribute(name, value) {
        const attr = this.attributes.find((item) => item.name === name);
        if (attr) attr.value = String(value);
        else this.attributes.push({ name, value: String(value) });
    }
    closest(selector) {
        for (let node = this; node; node = node.parentElement) {
            if (matchesSelector(node, selector)) return node;
        }
        return null;
    }
    contains(node) {
        for (let current = node; current; current = current.parentNode) {
            if (current === this) return true;
        }
        return false;
    }
    appendChild(node) {
        if (node.parentNode) node.parentNode.removeChild(node);
        node.parentNode = this;
        this.childNodes.push(node);
        return node;
    }
    insertBefore(node, reference) {
        if (node.parentNode) node.parentNode.removeChild(node);
        node.parentNode = this;
        const index = reference ? this.childNodes.indexOf(reference) : -1;
        if (index === -1) this.childNodes.push(node);
        else this.childNodes.splice(index, 0, node);
        return node;
    }
    removeChild(node) {
        const index = this.childNodes.indexOf(node);
        if (index !== -1) {
            this.childNodes.splice(index, 1);
            node.parentNode = null;
        }
        return node;
    }
    remove() {
        if (this.parentNode) this.parentNode.removeChild(this);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    querySelectorAll(selector) {
        const found = [];
        const walk = (node) => {
            node.childNodes.forEach((child) => {
                if (matchesSelector(child, selector)) found.push(child);
                walk(child);
            });
        };
        walk(this);
        return found;
    }
    get textContent() {
        if (this.nodeType === 3) return this.data;
        return this.childNodes.map((child) => child.textContent).join("");
    }
    set textContent(value) {
        this.childNodes.slice().forEach((child) => this.removeChild(child));
        if (value !== "") this.appendChild(this.ownerDocument.createTextNode(String(value)));
    }
    get innerHTML() { return this.childNodes.map((child) => serializeMini(child)).join(""); }
    set innerHTML(html) {
        this.childNodes.slice().forEach((child) => this.removeChild(child));
        parseHtml(this, String(html));
    }
    get outerHTML() {
        if (this.nodeType !== 1) return this.textContent;
        const attrs = this.attributes.map((attr) => ` ${attr.name}="${escapeAttr(attr.value)}"`).join("");
        if (VOID_TAGS.has(this.tagName)) return `<${this.tagName}${attrs}>`;
        return `<${this.tagName}${attrs}>${this.innerHTML}</${this.tagName}>`;
    }
}

function serializeMini(node) {
    if (node.nodeType === 3) return node.data;
    return node.outerHTML;
}

function createMiniDocument() {
    const doc = {
        hidden: false,
        body: null,
        activeElement: null,
        addEventListener() {},
        createTextNode(data) {
            const node = new MiniNode(3, doc, null);
            node.data = String(data);
            return node;
        },
        createElement(tagName) {
            const tag = String(tagName).toLowerCase();
            if (tag === "template") {
                const template = new MiniNode(1, doc, "template");
                const content = new MiniNode(11, doc, null);
                Object.defineProperty(template, "content", { value: content });
                Object.defineProperty(template, "innerHTML", {
                    get() { return content.innerHTML; },
                    set(html) { content.innerHTML = html; },
                });
                return template;
            }
            return new MiniNode(1, doc, tag);
        },
        querySelector(selector) { return doc.documentElement.querySelector(selector); },
        querySelectorAll(selector) { return doc.documentElement.querySelectorAll(selector); },
    };
    doc.documentElement = new MiniNode(1, doc, "html");
    doc.body = doc.createElement("body");
    doc.documentElement.appendChild(doc.body);
    return doc;
}

function parseHtml(parent, html) {
    const doc = parent.ownerDocument;
    let i = 0;
    const stack = [parent];
    while (i < html.length) {
        if (html.startsWith("</", i)) {
            const end = html.indexOf(">", i);
            if (end === -1) break;
            if (stack.length > 1) stack.pop();
            i = end + 1;
            continue;
        }
        if (html[i] === "<") {
            const end = html.indexOf(">", i);
            if (end === -1) break;
            const raw = html.slice(i + 1, end).trim();
            const selfClosing = raw.endsWith("/");
            const body = selfClosing ? raw.slice(0, -1).trim() : raw;
            const parts = body.match(/^([a-zA-Z][\w:-]*)([\s\S]*)$/);
            if (!parts) {
                i = end + 1;
                continue;
            }
            const element = doc.createElement(parts[1]);
            const attrSource = parts[2].trim();
            const attrRe = /([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|(\S+)))?/g;
            let attrMatch;
            while ((attrMatch = attrRe.exec(attrSource)) !== null) {
                element.setAttribute(attrMatch[1], attrMatch[2] !== undefined ? attrMatch[2] : (attrMatch[3] !== undefined ? attrMatch[3] : (attrMatch[4] !== undefined ? attrMatch[4] : "")));
            }
            stack[stack.length - 1].appendChild(element);
            if (!selfClosing && !VOID_TAGS.has(element.tagName)) stack.push(element);
            i = end + 1;
            continue;
        }
        const next = html.indexOf("<", i);
        const text = html.slice(i, next === -1 ? html.length : next);
        if (text) stack[stack.length - 1].appendChild(doc.createTextNode(text));
        i = next === -1 ? html.length : next;
    }
}

const WINTER_RECEIVED = '2026-12-01 07:00 <span class="zone" data-field="timezone">Europe/Madrid (UTC+01:00)</span>';
const SUMMER_ATA = '2026-07-01 09:00 <span class="zone" data-field="timezone">Europe/Madrid (UTC+02:00)</span>';

function applyFieldsFixture() {
    const doc = createMiniDocument();
    doc.body.innerHTML = [
        '<div data-live-region="discharge-rows" data-live-updated="09:00:00" data-live-zone="Europe/Madrid (UTC+01:00)"></div>',
        `<section data-live-facts><span data-field="discharge-list-received">${WINTER_RECEIVED}</span><span data-field="ata">-</span></section>`,
    ].join("");
    const status = {
        attributes: { "data-live-url": "/terminals/1/discharge-list/live/" },
        getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; },
        classList: { add() {}, remove() {}, contains() { return false; } },
        textContent: "",
    };
    const win = {
        scrollX: 0,
        scrollY: 0,
        setTimeout() { return 0; },
        clearTimeout() {},
        scrollTo() {},
        addEventListener() {},
        fetch: async () => { throw new Error("fetch should not run in the applyFields fixture"); },
    };
    return { controller: live.createController(status, doc, win), doc };
}

test("applyFields keeps each field's own nested timezone after an update with different DST offsets", () => {
    const fixture = applyFieldsFixture();
    const received = fixture.doc.querySelector('[data-field="discharge-list-received"]');
    const ata = fixture.doc.querySelector('[data-field="ata"]');
    assert.equal(received.querySelector('[data-field="timezone"]').textContent, "Europe/Madrid (UTC+01:00)");
    assert.equal(ata.innerHTML, "-");
    assert.equal(ata.querySelector('[data-field="timezone"]'), null);

    const stamp = fixture.controller.apply([
        '<div data-live-region="discharge-rows" data-live-updated="09:00:03" data-live-zone="Europe/Madrid (UTC+01:00)"></div>',
        `<div data-live-fields><span data-field="discharge-list-received">${WINTER_RECEIVED}</span><span data-field="ata">${SUMMER_ATA}</span></div>`,
    ].join(""));
    assert.equal(stamp, "Updated 09:00:03 Europe/Madrid (UTC+01:00)");

    // Should-fix: the nested [data-field="timezone"] skip. Without it, the summer
    // ATA zone is written into the first timezone target (the winter received field).
    assert.equal(received.querySelector('[data-field="timezone"]').textContent, "Europe/Madrid (UTC+01:00)");
    assert.equal(received.innerHTML, WINTER_RECEIVED);
    assert.equal(ata.querySelector('[data-field="timezone"]').textContent, "Europe/Madrid (UTC+02:00)");

    // Minor: innerHTML, not textContent. Setting textContent would flatten a newly
    // filled field to plain text and drop the span.zone markup (and POL-8 styling).
    assert.equal(ata.innerHTML, SUMMER_ATA);
    assert.equal(ata.querySelector('[data-field="timezone"]').tagName, "span");
    assert.equal(ata.querySelector('[data-field="timezone"]').getAttribute("class"), "zone");
    assert.doesNotMatch(received.textContent, /UTC\+02:00/);
});
