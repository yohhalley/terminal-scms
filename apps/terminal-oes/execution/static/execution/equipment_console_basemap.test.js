"use strict";

// POL-10: the optional Street / Satellite base map under the OES drawn layout (D-096).
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const basemap = require("./equipment_console_basemap.js");

/* ---------- fakes: a document with the toolbar, and a MapLibre that we drive by hand ---------- */

class FakeNode {
    constructor(tag = "div") {
        this.tag = tag; this.attrs = {}; this.style = {}; this.children = []; this.parentNode = null;
        this.listeners = {}; this.textContent = ""; this.hidden = false; this.disabled = false;
    }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    click() { this.listeners.click(); }
    appendChild(node) { node.parentNode = this; this.children.push(node); return node; }
    removeChild(node) { this.children = this.children.filter((child) => child !== node); node.parentNode = null; }
    get firstChild() { return this.children[0] || null; }
}

function fakeDocument() {
    const buttons = ["off", "street", "satellite"].map((mode) => {
        const button = new FakeNode("button");
        button.setAttribute("data-map-mode", mode);
        button.setAttribute("aria-pressed", mode === "off" ? "true" : "false");
        return button;
    });
    const frame = new FakeNode("div");
    const container = new FakeNode("div");
    frame.appendChild(container);
    const note = new FakeNode("span");
    const credit = new FakeNode("span");
    const head = new FakeNode("head");
    return {
        head, buttons, frame, container, note, credit,
        documentElement: head,
        createElement: (tag) => new FakeNode(tag),
        createTextNode: (text) => { const node = new FakeNode("#text"); node.textContent = text; return node; },
        querySelectorAll: (selector) => (selector === "[data-map-mode]" ? buttons : []),
        querySelector: (selector) => ({ "[data-role=\"map-note\"]": note, "[data-role=\"map-attribution\"]": credit }[selector] || null),
        getElementById: (id) => (id === "equipment-basemap" ? container : null),
    };
}

// Records everything the console asks of MapLibre; tests fire its events.
class FakeMap {
    constructor(options) {
        this.options = options; this.handlers = {}; this.jumps = []; this.styles = []; this.resizes = 0; this.removed = false;
        FakeMap.instances.push(this);
    }
    on(name, fn) { (this.handlers[name] = this.handlers[name] || []).push(fn); }
    fire(name, event) { (this.handlers[name] || []).forEach((fn) => fn(event)); }
    jumpTo(camera) { this.jumps.push(camera); }
    setStyle(style, options) { this.styles.push([style, options]); }
    resize() { this.resizes += 1; }
    remove() { this.removed = true; }
}
FakeMap.instances = [];

function setup({ lib = { Map: FakeMap }, hasGeo = true, store = null, persist = true } = {}) {
    FakeMap.instances.length = 0;
    const doc = fakeDocument();
    const stored = store || {};
    const win = {
        maplibregl: undefined,
        sessionStorage: { getItem: (key) => (key in stored ? stored[key] : null), setItem: (key, value) => { stored[key] = value; } },
    };
    const changes = [];
    const timers = [];
    const pending = [];
    // A loader we resolve or reject by hand (the real one is tested separately).
    const loader = {
        requests: 0,
        load() { loader.requests += 1; return new Promise((resolve, reject) => pending.push({ resolve: () => resolve(lib), reject })); },
    };
    const controller = basemap.createController(win, doc, {
        hasGeo, loader, persist, onChange: (snapshot) => changes.push(snapshot),
        setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
        clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cancelled = true; },
    });
    const settleLoader = async () => { const item = pending.shift(); item.resolve(); await Promise.resolve(); await Promise.resolve(); };
    const rejectLoader = async () => { const item = pending.shift(); item.reject(new Error("offline")); await Promise.resolve(); await Promise.resolve(); };
    return { doc, win, stored, controller, changes, timers, pending, loader, settleLoader, rejectLoader };
}

const CAMERA = { center: [-102.1658, 17.9694], zoom: 17.2 };

/* ---------- styles: the MiniTOS editor's setup ---------- */

test("Street and Satellite use the same style URLs and raster setup as the MiniTOS terminal editor", () => {
    let tools = null;
    try {
        tools = require("../../../../minitos/minitos_core/static/terminal_editor_map_tools.js");
    } catch (error) {
        // Only the OES app is checked out: nothing to compare with.
    }
    assert.equal(basemap.basemapStyle("street"), "https://tiles.openfreemap.org/styles/liberty");
    const satellite = basemap.basemapStyle("satellite");
    assert.equal(satellite.sources.basemap.tiles[0], "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}");
    assert.equal(satellite.sources.basemap.attribution, "Tiles &copy; Esri and data providers");
    if (tools) {
        assert.equal(basemap.basemapStyle("street"), tools.basemapStyle("streets"));
        assert.deepEqual(satellite, tools.basemapStyle("satellite"));
    }
});

test("the library is MapLibre 4.7.1, the version the terminal editor loads", () => {
    assert.equal(basemap.MAPLIBRE_VERSION, "4.7.1");
    assert.equal(basemap.MAPLIBRE_JS, "https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js");
    assert.equal(basemap.MAPLIBRE_CSS, "https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css");
    const editor = path.join(__dirname, "..", "..", "..", "..", "minitos", "minitos_core", "templates", "terminal_editor.html");
    if (fs.existsSync(editor)) {
        const html = fs.readFileSync(editor, "utf8");
        assert.ok(html.includes(basemap.MAPLIBRE_JS) && html.includes(basemap.MAPLIBRE_CSS), "same files as the editor");
    }
});

test("the script reaches only its map providers and never fetches by itself", () => {
    const source = fs.readFileSync(path.join(__dirname, "equipment_console_basemap.js"), "utf8");
    assert.equal(source.toLowerCase().includes("</" + "script"), false, "can be inlined");
    assert.equal(source.includes("<" + "!--"), false);
    assert.equal(/fetch\(|XMLHttpRequest|sendBeacon|WebSocket|new Image/.test(source), false);
    const hosts = new Set((source.match(/https?:\/\/[^/"'`\s)]+/g) || []).map((url) => url.replace(/^https?:\/\//, "")));
    const allowed = new Set(["unpkg.com", "tiles.openfreemap.org", "server.arcgisonline.com", "openfreemap.org",
        "openmaptiles.org", "www.openstreetmap.org", "www.esri.com"]);
    for (const host of hosts) assert.ok(allowed.has(host), `unexpected host ${host}`);
    assert.equal(/https:/.test(source) && /http:\/\//.test(source), false, "https only");
});

/* ---------- the lazy, cached loader ---------- */

function loaderPage() {
    const doc = fakeDocument();
    const win = { maplibregl: undefined };
    const timers = [];
    const loader = basemap.createLoader(win, doc, {
        timeoutMs: 5000,
        setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
        clearTimeout: (id) => { timers[id - 1].cancelled = true; },
    });
    return { doc, win, loader, timers, nodes: () => doc.head.children };
}

test("nothing is fetched until load() is called; then the CSS and the script are added to <head>, with integrity", async () => {
    const page = loaderPage();
    assert.equal(page.nodes().length, 0);
    assert.equal(page.loader.requests, 0);
    const promise = page.loader.load();
    const [link, script] = page.nodes();
    assert.equal(link.rel, "stylesheet");
    assert.equal(link.href, basemap.MAPLIBRE_CSS);
    assert.equal(script.src, basemap.MAPLIBRE_JS);
    assert.match(link.integrity, /^sha384-/);
    assert.match(script.integrity, /^sha384-/);
    assert.equal(script.crossOrigin, "anonymous");
    page.win.maplibregl = { Map: FakeMap };
    link.onload(); script.onload();
    assert.equal(await promise, page.win.maplibregl);
    assert.equal(page.timers[0].cancelled, true, "the timeout is cleared on success");
});

test("the loader promise is cached: later and concurrent calls add nothing and resolve at once", async () => {
    const page = loaderPage();
    const first = page.loader.load();
    const second = page.loader.load();
    assert.equal(first, second, "concurrent calls share one promise");
    assert.equal(page.nodes().length, 2);
    page.win.maplibregl = { Map: FakeMap };
    page.nodes().forEach((node) => node.onload());
    await first;
    assert.equal(await page.loader.load(), page.win.maplibregl);
    assert.equal(page.nodes().length, 2, "no second download");
    assert.equal(page.loader.requests, 1);
});

test("a script that does not load fails the loader, cleans up, and a later call tries again", async () => {
    const page = loaderPage();
    const failed = page.loader.load();
    page.nodes()[1].onerror();
    await assert.rejects(failed, /did not load/);
    assert.equal(page.nodes().length, 0, "failed tags removed");
    const again = page.loader.load();
    assert.equal(page.loader.requests, 2);
    assert.equal(page.nodes().length, 2);
    page.win.maplibregl = { Map: FakeMap };
    page.nodes().forEach((node) => node.onload());
    assert.ok(await again);
});

test("a stylesheet that does not load, a library that does not start and a timeout all fail the loader", async () => {
    let page = loaderPage();
    let result = page.loader.load();
    page.nodes()[0].onerror();
    await assert.rejects(result, /CSS did not load/);

    page = loaderPage();
    result = page.loader.load();
    page.nodes().forEach((node) => node.onload());   // loaded, but no window.maplibregl
    await assert.rejects(result, /did not start/);

    page = loaderPage();
    result = page.loader.load();
    assert.equal(page.timers[0].ms, 5000);
    page.timers[0].fn();
    await assert.rejects(result, /timed out/);
    assert.equal(page.nodes().length, 0);
});

test("a throwing document does not escape the loader", async () => {
    const doc = fakeDocument();
    doc.createElement = () => { throw new Error("no DOM"); };
    const loader = basemap.createLoader({}, doc, {});
    await assert.rejects(loader.load(), /no DOM/);
});

/* ---------- the Map toggle: Off / Street / Satellite ---------- */

test("starts Off: nothing loads and the map stays hidden", () => {
    const page = setup();
    assert.equal(page.controller.state.mode, "off");
    assert.equal(page.controller.state.status, "off");
    assert.equal(page.controller.overlay(), false);
    assert.equal(page.loader.requests, 0, "no library request on load");
    assert.equal(FakeMap.instances.length, 0);
    assert.equal(page.doc.container.style.visibility, "hidden");
    assert.deepEqual(page.doc.buttons.map((button) => button.getAttribute("aria-pressed")), ["true", "false", "false"]);
    assert.equal(page.doc.note.hidden, true);
    assert.equal(page.doc.credit.hidden, true);
});

test("choosing Street loads the library once, shows the map when its first tile arrives, and credits the providers", async () => {
    const page = setup();
    page.controller.sync(CAMERA, 900, 600);
    page.doc.buttons[1].click();
    assert.equal(page.controller.state.status, "loading");
    assert.equal(page.controller.overlay(), false, "the layout keeps its opaque look while the map loads");
    assert.equal(page.doc.note.textContent, basemap.NOTES.loading);
    assert.equal(page.loader.requests, 1);
    await page.settleLoader();
    const map = FakeMap.instances[0];
    assert.equal(map.options.container, page.doc.container);
    assert.equal(map.options.style, "https://tiles.openfreemap.org/styles/liberty");
    assert.deepEqual(map.options.center, CAMERA.center, "starts on the view the canvas uses");
    assert.equal(map.options.zoom, CAMERA.zoom);
    assert.equal(map.options.interactive, false, "the canvas on top owns the mouse");
    assert.equal(map.options.attributionControl, false, "credits are shown under the map instead");
    assert.equal(page.controller.state.status, "loading", "still waiting for a tile");
    map.fire("data", { dataType: "source", tile: {} });
    assert.equal(page.controller.state.status, "ready");
    assert.equal(page.controller.overlay(), true);
    assert.equal(page.doc.container.style.visibility, "visible");
    assert.equal(page.doc.note.hidden, true);
    assert.deepEqual(page.doc.buttons.map((button) => button.getAttribute("aria-pressed")), ["false", "true", "false"]);
    assert.equal(page.doc.frame.getAttribute("data-basemap"), "street");
    assert.equal(page.doc.frame.getAttribute("data-basemap-status"), "ready");
    const links = page.doc.credit.children.filter((node) => node.tag === "a");
    assert.ok(links.length >= 2 && links.every((link) => link.rel === "noopener noreferrer" && link.target === "_blank"));
    assert.match(page.doc.credit.children.map((node) => node.textContent).join(""), /OpenStreetMap contributors/);
});

test("Street, Satellite and Off switch cleanly; going back is instant (no second load, same map)", async () => {
    const page = setup();
    page.controller.sync(CAMERA, 900, 600);
    page.controller.setMode("street");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    map.fire("idle");
    assert.equal(page.controller.state.status, "ready");

    page.controller.setMode("satellite");
    assert.equal(page.controller.state.status, "loading");
    await page.settleLoader();
    assert.equal(FakeMap.instances.length, 1, "one map, restyled");
    assert.deepEqual(map.styles[0], [basemap.basemapStyle("satellite"), { diff: false }]);
    map.fire("idle");
    assert.equal(page.controller.state.status, "ready");
    assert.match(page.doc.credit.children.map((node) => node.textContent).join(""), /Esri/);

    page.controller.setMode("off");
    assert.equal(page.controller.state.status, "off");
    assert.equal(page.controller.overlay(), false);
    assert.equal(page.doc.container.style.visibility, "hidden");
    assert.equal(page.doc.credit.hidden, true);
    assert.equal(map.removed, false, "the map is kept for the next switch");

    const requests = page.loader.requests;
    page.controller.setMode("street");
    await page.settleLoader();
    assert.equal(FakeMap.instances.length, 1);
    assert.deepEqual(map.styles[1], ["https://tiles.openfreemap.org/styles/liberty", { diff: false }]);
    assert.equal(page.loader.requests, requests + 1, "load() is asked again but the loader is cached (see the loader tests)");
});

test("MapLibre's idle events after every move do not redraw the console again and again", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    map.fire("idle");
    const changes = page.changes.length;
    map.fire("idle"); map.fire("idle");
    map.fire("data", { dataType: "source", tile: {} });
    assert.equal(page.changes.length, changes, "status did not change: nothing to publish");
});

test("clicking the mode that is already on does nothing", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.settleLoader();
    FakeMap.instances[0].fire("idle");
    const before = page.changes.length;
    page.controller.setMode("street");
    assert.equal(page.changes.length, before);
    assert.equal(FakeMap.instances[0].styles.length, 0);
    page.controller.setMode("off");
    page.controller.setMode("off");
    assert.equal(page.controller.state.mode, "off");
    page.controller.setMode("bogus");
    assert.equal(page.controller.state.mode, "off", "an unknown mode is Off");
});

test("a quick Street -> Off before the library arrives never creates a map", async () => {
    const page = setup();
    page.controller.setMode("street");
    page.controller.setMode("off");
    await page.settleLoader();
    assert.equal(FakeMap.instances.length, 0);
    assert.equal(page.controller.state.status, "off");
    assert.equal(page.controller.overlay(), false);
});

test("Street -> Satellite while the first load is pending ends on Satellite only", async () => {
    const page = setup();
    page.controller.setMode("street");
    page.controller.setMode("satellite");
    await page.settleLoader();
    await page.settleLoader();
    assert.equal(FakeMap.instances.length, 1);
    assert.deepEqual(FakeMap.instances[0].options.style, basemap.basemapStyle("satellite"));
    assert.equal(page.controller.state.mode, "satellite");
});

/* ---------- offline / failure fallback ---------- */

test("the library does not load (CDN blocked or offline): drawn layout carries on, note says so, no throw", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.rejectLoader();
    assert.equal(page.controller.state.status, "failed");
    assert.equal(page.controller.state.reason, "library");
    assert.equal(page.controller.overlay(), false, "the layout is drawn as with Map off");
    assert.equal(page.doc.note.textContent, basemap.NOTES.library);
    assert.equal(page.doc.note.hidden, false);
    assert.equal(page.doc.container.style.visibility, "hidden");
    assert.equal(page.doc.credit.hidden, true);
    assert.equal(page.controller.state.mode, "street", "the choice is kept so a click can retry");
    // sync with no map is harmless
    page.controller.sync(CAMERA, 900, 600);
});

test("clicking the failed mode again retries; success clears the note", async () => {
    const page = setup();
    page.controller.setMode("satellite");
    await page.rejectLoader();
    page.controller.setMode("satellite");
    assert.equal(page.controller.state.status, "loading");
    await page.settleLoader();
    FakeMap.instances[0].fire("data", { dataType: "source", tile: {} });
    assert.equal(page.controller.state.status, "ready");
    assert.equal(page.doc.note.hidden, true);
    assert.equal(page.loader.requests, 2);
});

test("WebGL missing or a map that throws on creation falls back with its own note", async () => {
    const page = setup({ lib: { Map: function Broken() { throw new Error("WebGL not supported"); } } });
    page.controller.setMode("street");
    await page.settleLoader();
    assert.equal(page.controller.state.status, "failed");
    assert.equal(page.controller.state.reason, "webgl");
    assert.equal(page.doc.note.textContent, basemap.NOTES.webgl);
    assert.equal(page.controller.overlay(), false);
});

test("every tile fails (offline Satellite): the map is dropped at idle and the layout is drawn on its own", async () => {
    const page = setup();
    page.controller.setMode("satellite");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    map.fire("error", { error: new Error("Failed to fetch"), sourceId: "basemap", tile: {} });
    map.fire("error", { error: new Error("Failed to fetch"), sourceId: "basemap", tile: {} });
    assert.equal(page.controller.state.status, "loading", "waits until MapLibre is done asking");
    map.fire("idle");
    assert.equal(page.controller.state.status, "failed");
    assert.equal(page.controller.state.reason, "tiles");
    assert.equal(page.controller.overlay(), false);
    assert.equal(map.removed, true, "the WebGL context is released");
    assert.equal(page.doc.note.textContent, basemap.NOTES.tiles);
});

test("the Street style itself does not load (offline): failed at once, no overlay", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.settleLoader();
    FakeMap.instances[0].fire("error", { error: new Error("Failed to fetch") });
    assert.equal(page.controller.state.status, "failed");
    assert.equal(page.controller.overlay(), false);
    assert.equal(page.doc.note.textContent, basemap.NOTES.tiles);
});

test("some tiles fail but others draw: the map stays, with a small note", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    map.fire("data", { dataType: "source", tile: {} });
    assert.equal(page.controller.state.status, "ready");
    map.fire("error", { error: new Error("404"), sourceId: "openmaptiles", tile: {} });
    assert.equal(page.controller.state.status, "partial");
    assert.equal(page.controller.overlay(), true);
    assert.equal(page.doc.note.textContent, basemap.NOTES.partial);
    assert.equal(map.removed, false);
});

test("a map that never starts loading times out into the same fallback", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.settleLoader();
    const timeout = page.timers.filter((timer) => !timer.cancelled).pop();
    assert.equal(timeout.ms, basemap.LOAD_TIMEOUT_MS);
    timeout.fn();
    assert.equal(page.controller.state.status, "failed");
    assert.equal(page.controller.overlay(), false);
});

test("events from a map that was dropped are ignored", async () => {
    const page = setup();
    page.controller.setMode("satellite");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    map.fire("error", { error: new Error("x"), sourceId: "basemap", tile: {} });
    map.fire("idle");
    assert.equal(page.controller.state.status, "failed");
    const changes = page.changes.length;
    map.fire("data", { dataType: "source", tile: {} });
    map.fire("idle");
    map.fire("error", { error: new Error("late") });
    assert.equal(page.changes.length, changes);
    assert.equal(page.controller.state.status, "failed");
});

/* ---------- following the canvas view ---------- */

test("sync moves the map camera to the canvas view, resizes it with the canvas and skips no-op moves", async () => {
    const page = setup();
    page.controller.sync(CAMERA, 900, 600);
    page.controller.setMode("street");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    page.controller.sync(CAMERA, 900, 600);
    assert.equal(map.jumps.length, 0, "created on the view: nothing to move");
    const moved = { center: [-102.1659, 17.9695], zoom: 17.5 };
    page.controller.sync(moved, 900, 600);
    assert.deepEqual(map.jumps, [{ center: moved.center, zoom: 17.5, bearing: 0, pitch: 0 }]);
    page.controller.sync(moved, 900, 600);
    assert.equal(map.jumps.length, 1, "same view: no jump");
    const resizes = map.resizes;
    page.controller.sync({ center: moved.center, zoom: 16.8 }, 600, 500);
    assert.equal(map.resizes, resizes + 1, "map follows a resize");
    assert.equal(map.jumps.length, 2);
    assert.equal(map.jumps[1].zoom, 16.8);
    page.controller.sync({ center: moved.center, zoom: 16.8 }, 600, 500);
    assert.equal(map.resizes, resizes + 1, "no resize when the size did not change");
});

test("D-107: the map is created on the canvas camera's bearing and follows later bearing changes", async () => {
    const d107 = { center: [-102.16437, 17.96939], zoom: 16.37, bearing: -92.8 };
    const page = setup();
    page.controller.sync(d107, 900, 600);
    page.controller.setMode("satellite");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    assert.deepEqual(map.options.center, d107.center);
    assert.equal(map.options.zoom, 16.37);
    assert.equal(map.options.bearing, -92.8, "opens turned to -92.8");
    page.controller.sync(d107, 900, 600);
    assert.equal(map.jumps.length, 0, "created on the view: nothing to move");
    // Same centre and zoom but another bearing is a different view (the fitted view is north-up).
    page.controller.sync({ ...d107, bearing: 0 }, 900, 600);
    assert.deepEqual(map.jumps, [{ center: d107.center, zoom: 16.37, bearing: 0, pitch: 0 }]);
    page.controller.sync(d107, 900, 600);
    assert.equal(map.jumps[1].bearing, -92.8);
    // A camera without a bearing (older callers) means north-up.
    page.controller.sync({ center: d107.center, zoom: 16.37 }, 900, 600);
    assert.equal(map.jumps[2].bearing, 0);
});

test("a map that throws when moved is dropped and the layout carries on", async () => {
    const page = setup();
    page.controller.sync(CAMERA, 900, 600);
    page.controller.setMode("street");
    await page.settleLoader();
    const map = FakeMap.instances[0];
    map.fire("idle");
    map.jumpTo = () => { throw new Error("lost context"); };
    page.controller.sync({ center: [-102.1, 17.9], zoom: 12 }, 900, 600);
    assert.equal(page.controller.state.status, "failed");
    assert.equal(page.controller.overlay(), false);
});

/* ---------- no place to put a map ---------- */

test("without a map location the Street and Satellite buttons are disabled and say why", () => {
    const page = setup({ hasGeo: false });
    assert.deepEqual(page.doc.buttons.map((button) => button.disabled), [false, true, true]);
    assert.equal(page.doc.note.textContent, basemap.NOTES.nogeo);
    page.controller.setMode("street");
    assert.equal(page.controller.state.mode, "off");
    assert.equal(page.loader.requests, 0);
});

test("a location that appears later enables the map; one that goes away turns it off", async () => {
    const page = setup({ hasGeo: false });
    page.controller.setGeo(true);
    assert.deepEqual(page.doc.buttons.map((button) => button.disabled), [false, false, false]);
    assert.equal(page.doc.note.hidden, true);
    page.controller.setMode("street");
    await page.settleLoader();
    FakeMap.instances[0].fire("idle");
    page.controller.setGeo(false);
    assert.equal(page.controller.state.mode, "off");
    assert.equal(page.doc.note.textContent, basemap.NOTES.nogeo);
});

/* ---------- Off by default, the choice of this tab ---------- */

test("the choice is kept for this tab and restored after a page load; a new tab is Off", async () => {
    const first = setup();
    first.controller.setMode("satellite");
    await first.settleLoader();
    assert.equal(first.stored[basemap.STORAGE_KEY], "satellite");

    const reloaded = setup({ store: first.stored });
    assert.equal(reloaded.controller.state.mode, "off", "nothing happens until restore()");
    assert.equal(reloaded.loader.requests, 0);
    reloaded.controller.restore();
    assert.equal(reloaded.controller.state.mode, "satellite");
    assert.equal(reloaded.loader.requests, 1);

    const fresh = setup();
    fresh.controller.restore();
    assert.equal(fresh.controller.state.mode, "off");
    assert.equal(fresh.loader.requests, 0);

    const junk = setup({ store: { [basemap.STORAGE_KEY]: "<script>" } });
    junk.controller.restore();
    assert.equal(junk.controller.state.mode, "off");
});

test("blocked storage does not break the toggle", async () => {
    const page = setup();
    page.win.sessionStorage = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } };
    page.controller.restore();
    page.controller.setMode("street");
    assert.equal(page.controller.state.mode, "street");
    await page.settleLoader();
    page.win.sessionStorage = undefined;
    page.controller.setMode("off");
    assert.equal(page.controller.state.mode, "off");
});

test("destroy releases the map and ignores later calls", async () => {
    const page = setup();
    page.controller.setMode("street");
    await page.settleLoader();
    page.controller.destroy();
    assert.equal(FakeMap.instances[0].removed, true);
    page.controller.setMode("satellite");
    assert.equal(page.controller.state.mode, "street");
});

test("the toolbar works without a note, credit or map element in the page", async () => {
    const doc = fakeDocument();
    doc.querySelector = () => null;
    doc.getElementById = () => null;
    const win = { sessionStorage: undefined };
    FakeMap.instances.length = 0;
    const loader = { requests: 0, load() { loader.requests += 1; return Promise.reject(new Error("offline")); } };
    const controller = basemap.createController(win, doc, { loader });
    controller.setMode("street");
    await Promise.resolve(); await Promise.resolve();
    assert.equal(controller.state.status, "failed");
});
