"use strict";

// POL-10 (D-096): the map origin, the Web Mercator view used over a base map, the
// Map toggle wired into the console, and the two POL-9 QA fold-ins (empty-shell
// snapshots and the no-layout padding).
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const layoutModule = require("./equipment_console_layout.js");
const basemap = require("./equipment_console_basemap.js");

const FIXTURE = path.join(__dirname, "..", "..", "fixtures", "scenario_import_v1_events.json");
const SNAPSHOT = JSON.parse(fs.readFileSync(FIXTURE, "utf8")).snapshot_document.payload;

// D-096: Yael's point, Lazaro Cardenas, GeoJSON order [longitude, latitude].
const D096_ORIGIN = [-102.1677284, 17.9680731];
const EARTH = 6378137.0;

// An independent Web Mercator, written the textbook way (MapLibre MercatorCoordinate), in 0..1.
function reference(lon, lat) {
    const x = (180 + lon) / 360;
    const y = (180 - (180 / Math.PI) * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360))) / 360;
    return [x, y];
}

// What MapLibre does with a camera: screen = (mercator - centre) * 512 * 2^zoom + size / 2.
function mapLibreProject(camera, width, height, [lon, lat]) {
    const world = 512 * Math.pow(2, camera.zoom);
    const centre = reference(camera.center[0], camera.center[1]);
    const point = reference(lon, lat);
    return { x: (point[0] - centre[0]) * world + width / 2, y: (point[1] - centre[1]) * world + height / 2 };
}

// Ground metres on the sphere MiniTOS builds the seed on (EARTH_RADIUS_M in coordinates.py).
function metres(a, b) {
    const cosine = Math.cos((a[1] + b[1]) / 2 * Math.PI / 180);
    return Math.hypot((b[0] - a[0]) * Math.PI / 180 * EARTH * cosine, (b[1] - a[1]) * Math.PI / 180 * EARTH);
}

function trimmed(snapshot) {
    const layout = snapshot.layout;
    return {
        site_id: 1, site_code: "site-a",
        assets: layout.assets, linear_axes: layout.linear_axes, linear_markers: layout.linear_markers,
        berth_segments: layout.berth_segments, storage_grids: layout.storage_grids, piles: layout.piles,
        transfer_interfaces: layout.transfer_interfaces, interface_positions: layout.interface_positions,
        route_nodes: layout.route_nodes, route_edges: layout.route_edges,
    };
}

const CHE_TYPE = { QC01: "STS", TT01: "TT", TT02: "TT", RTG01: "RTG" };
const CHES = SNAPSHOT.equipment.ches.map((che) => ({
    id: che.id, name: che.name, type: CHE_TYPE[che.name], latitude: che.latitude, longitude: che.longitude,
    rotation: 0, powered_on: true,
}));

class FakeContext {
    constructor() { this.calls = []; this.fillStyle = ""; this.strokeStyle = ""; this.font = ""; this.globalAlpha = 1; }
}
for (const name of ["clearRect", "fillRect", "strokeRect", "beginPath", "moveTo", "lineTo", "closePath", "arc", "fill",
    "stroke", "save", "restore", "translate", "rotate", "fillText", "strokeText", "setLineDash", "setTransform"]) {
    FakeContext.prototype[name] = function (...args) {
        this.calls.push([name, args, this.fillStyle, this.globalAlpha]);
    };
}

/* ---------- D-096: the seed origin ---------- */

test("the published import_v1 location and map origin are Yael's D-096 point", () => {
    assert.equal(SNAPSHOT.location.map_origin_longitude, D096_ORIGIN[0]);
    assert.equal(SNAPSHOT.location.map_origin_latitude, D096_ORIGIN[1]);
    assert.equal(SNAPSHOT.location.longitude, D096_ORIGIN[0]);
    assert.equal(SNAPSHOT.location.latitude, D096_ORIGIN[1]);
    assert.equal(SNAPSHOT.location.timezone, "UTC", "D-089 neutral zone stays");
});

test("the drawn terminal starts at the map origin: its south-west corner is the origin and it is 400 x 300 m", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const terminal = layout.areas.find((area) => area.kind === "terminal");
    const ring = terminal.rings[0];
    const west = Math.min(...ring.map((p) => p[0]));
    const south = Math.min(...ring.map((p) => p[1]));
    const east = Math.max(...ring.map((p) => p[0]));
    const north = Math.max(...ring.map((p) => p[1]));
    assert.ok(metres([west, south], D096_ORIGIN) < 0.01, "SW corner = origin");
    assert.ok(Math.abs(metres([west, south], [east, south]) - 400) < 1);
    assert.ok(Math.abs(metres([west, south], [west, north]) - 300) < 1);
    // Every CHE and the pile grid are inside the terminal.
    layoutModule.layoutPoints(layout).concat(CHES.map((che) => [che.longitude, che.latitude])).forEach(([lon, lat]) => {
        assert.ok(lon >= west - 1e-9 && lon <= east + 1e-9 && lat >= south - 1e-9 && lat <= north + 1e-9);
    });
});

/* ---------- the Web Mercator view ---------- */

test("mercatorProjection lands every point where MapLibre puts it for the camera it returns", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const bounds = layoutModule.computeBounds(layout, CHES, D096_ORIGIN);
    for (const [width, height] of [[900, 600], [640, 480], [1400, 520], [300, 700]]) {
        const projection = layoutModule.mercatorProjection(bounds, width, height, 36);
        for (const point of layoutModule.layoutPoints(layout).concat(CHES.map((che) => [che.longitude, che.latitude]), [D096_ORIGIN])) {
            const ours = projection.project(point);
            const theirs = mapLibreProject(projection.camera, width, height, point);
            assert.ok(Math.abs(ours.x - theirs.x) < 1e-6 && Math.abs(ours.y - theirs.y) < 1e-6,
                `${width}x${height} ${point}: ${JSON.stringify(ours)} vs ${JSON.stringify(theirs)}`);
        }
    }
});

test("the view fits the terminal inside the padding and is centred", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const bounds = layoutModule.computeBounds(layout, [], D096_ORIGIN);
    const projection = layoutModule.mercatorProjection(bounds, 900, 600, 36);
    const sw = projection.project([bounds.minLon, bounds.minLat]);
    const ne = projection.project([bounds.maxLon, bounds.maxLat]);
    assert.ok(sw.x >= 36 - 1e-6 && ne.x <= 900 - 36 + 1e-6 && ne.y >= 36 - 1e-6 && sw.y <= 600 - 36 + 1e-6, "inside the padding");
    assert.ok(Math.abs((sw.x + ne.x) / 2 - 450) < 1e-6 && Math.abs((sw.y + ne.y) / 2 - 300) < 1e-6, "centred");
    // One scale for both axes: the tighter side touches the padding (the 400 x 300 m terminal in 900 x 600 is limited by height).
    const widthPx = ne.x - sw.x;
    const heightPx = sw.y - ne.y;
    assert.ok(Math.abs(heightPx - (600 - 72)) < 1e-6 || Math.abs(widthPx - (900 - 72)) < 1e-6);
    assert.ok(Math.abs(widthPx / heightPx - 400 / 300) < 0.01, "4:3 stays 4:3");
});

test("scale is real ground resolution: 512 px tiles, cos(lat), and a 400 m terminal measures 400 m on screen", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const bounds = layoutModule.computeBounds(layout, [], D096_ORIGIN);
    const projection = layoutModule.mercatorProjection(bounds, 900, 600, 36);
    const metresPerPixel = 78271.51696 * Math.cos(projection.camera.center[1] * Math.PI / 180) / Math.pow(2, projection.camera.zoom);
    assert.ok(Math.abs(1 / projection.scale - metresPerPixel) / metresPerPixel < 1e-4);
    const west = projection.project([bounds.minLon, bounds.minLat]);
    const east = projection.project([bounds.maxLon, bounds.minLat]);
    assert.ok(Math.abs((east.x - west.x) * metresPerPixel - 400) < 2, "400 m wide");
    const north = projection.project([bounds.minLon, bounds.maxLat]);
    assert.ok(Math.abs((west.y - north.y) * metresPerPixel - 300) < 2, "300 m tall: no stretching");
    assert.ok(projection.camera.zoom > 16 && projection.camera.zoom < 18, `zoom ${projection.camera.zoom}`);
});

test("project and unproject are inverses, and the camera centre is the middle of the canvas", () => {
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout(SNAPSHOT), CHES, D096_ORIGIN);
    const projection = layoutModule.mercatorProjection(bounds, 777, 513, 36);
    const centre = projection.project(projection.camera.center);
    assert.ok(Math.abs(centre.x - 777 / 2) < 1e-6 && Math.abs(centre.y - 513 / 2) < 1e-6);
    [[10, 10], [700, 400], [388, 256]].forEach(([x, y]) => {
        const back = projection.project(projection.unproject(x, y));
        assert.ok(Math.abs(back.x - x) < 1e-6 && Math.abs(back.y - y) < 1e-6);
    });
});

test("a resize keeps every point on the same longitude and latitude", () => {
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout(SNAPSHOT), CHES, D096_ORIGIN);
    const wide = layoutModule.mercatorProjection(bounds, 1000, 560, 36);
    const narrow = layoutModule.mercatorProjection(bounds, 420, 700, 36);
    const probe = [CHES[0].longitude, CHES[0].latitude];
    const a = wide.unproject(wide.project(probe).x, wide.project(probe).y);
    const b = narrow.unproject(narrow.project(probe).x, narrow.project(probe).y);
    assert.ok(metres(a, probe) < 1e-6 && metres(b, probe) < 1e-6);
    assert.notEqual(wide.camera.zoom, narrow.camera.zoom, "the zoom follows the canvas, the geography does not");
});

test("the fitted zoom is capped where tiles still exist and a tiny layout does not blow up", () => {
    const tiny = { minLon: -102.1677284, maxLon: -102.1677284, minLat: 17.9680731, maxLat: 17.9680731 };
    const projection = layoutModule.mercatorProjection(tiny, 900, 600, 36);
    assert.ok(projection.camera.zoom <= 19 && Number.isFinite(projection.scale));
    const world = layoutModule.mercatorProjection({ minLon: -179, maxLon: 179, minLat: -80, maxLat: 80 }, 900, 600, 36);
    assert.ok(world.camera.zoom >= 0 && Number.isFinite(world.camera.center[0]));
    const polar = layoutModule.mercatorProjection({ minLon: 0, maxLon: 1, minLat: 89, maxLat: 90 }, 900, 600, 36);
    assert.ok(Number.isFinite(polar.camera.center[1]) && Number.isFinite(polar.scale));
});

test("with nothing to draw the view is centred on the map origin", () => {
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout(null), [], D096_ORIGIN);
    assert.equal(bounds.source, "empty");
    assert.ok(Math.abs((bounds.minLon + bounds.maxLon) / 2 - D096_ORIGIN[0]) < 1e-9);
    assert.ok(Math.abs((bounds.minLat + bounds.maxLat) / 2 - D096_ORIGIN[1]) < 1e-9);
    const projection = layoutModule.mercatorProjection(bounds, 900, 600, layoutModule.FALLBACK_PADDING_PX);
    assert.ok(metres(projection.camera.center, D096_ORIGIN) < 0.5);
    // No origin either: the old default box (0, 0).
    assert.equal(layoutModule.computeBounds(layoutModule.extractLayout(null), [], null).minLon, -0.0005);
    assert.equal(layoutModule.computeBounds(layoutModule.extractLayout(null), [], [999, 999]).minLon, -0.0005);
});

/* ---------- drawing over the map ---------- */

test("over a base map the canvas is transparent and the area fills are see-through; with Map off it is opaque as before", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const off = new FakeContext();
    layoutModule.drawScene(off, { width: 900, height: 600, layout, ches: CHES, selectedId: null, origin: D096_ORIGIN });
    const full = (call) => call[0] === "fillRect" && call[1][0] === 0 && call[1][1] === 0 && call[1][2] === 900 && call[1][3] === 600;
    assert.equal(off.calls.filter(full).length, 1, "background painted");
    const on = new FakeContext();
    const scene = layoutModule.drawScene(on, { width: 900, height: 600, layout, ches: CHES, selectedId: null, origin: D096_ORIGIN, basemap: true });
    assert.equal(on.calls.filter(full).length, 0, "no background: the map shows through");
    assert.ok(on.calls.some((call) => call[0] === "clearRect"));
    const alphas = on.calls.filter((call) => call[0] === "fill").map((call) => call[3]);
    assert.ok(alphas.some((alpha) => alpha < 0.5), "area fills are see-through");
    assert.ok(scene.projection.camera, "the Mercator view carries the camera");
    assert.equal(scene.points.length, 4, "every CHE is still drawn and hit-testable");
    const texts = on.calls.filter((call) => call[0] === "fillText").map((call) => call[1][0]);
    for (const expected of ["BLOCK01", "BERTH-01", "QC01", "N"]) assert.ok(texts.includes(expected), expected);
    // The alpha is put back, so the CHE icons are drawn solid.
    assert.equal(on.calls.filter((call) => call[0] === "fillRect").every((call) => call[3] === 1 || call[3] === 0.8), true);
});

test("the CHEs sit at the same spot relative to the layout over the map as without it (just a hair of projection difference)", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const off = layoutModule.drawScene(new FakeContext(), { width: 900, height: 600, layout, ches: CHES, selectedId: null }).points;
    const on = layoutModule.drawScene(new FakeContext(), { width: 900, height: 600, layout, ches: CHES, selectedId: null, basemap: true }).points;
    assert.equal(off.length, 4);
    assert.equal(on.length, 4);
    // Away from Lazaro Cardenas the view over the map is the fitted north-up one (D-107 applies only near it).
    const far = CHES.map((item) => ({ ...item, longitude: item.longitude + 40 }));
    const farOff = layoutModule.drawScene(new FakeContext(), { width: 900, height: 600, layout: layoutModule.extractLayout(null), ches: far, selectedId: null }).points;
    const farOn = layoutModule.drawScene(new FakeContext(), { width: 900, height: 600, layout: layoutModule.extractLayout(null), ches: far, selectedId: null, basemap: true }).points;
    farOff.forEach((point) => {
        const other = farOn.find((item) => item.id === point.id);
        assert.ok(Math.hypot(point.x - other.x, point.y - other.y) < 4, `CHE ${point.id} moves less than 4 px between Off and Map`);
    });
});

/* ---------- POL-9 QA fold-ins ---------- */

test("a snapshot with only empty shells is no layout (no blank canvas)", () => {
    const shells = {
        site_id: 1,
        assets: [{ id: 1, code: "T", asset_kind: "terminal", geometry: {} }, { id: 2, code: "L", asset_kind: "land", geometry: { type: "Polygon", coordinates: [] } }],
        storage_grids: [{ id: 1, name: "BLOCK01", layout_asset_id: 99, latitude: "x", longitude: null }],
        piles: [{ id: 1, storage_grid_id: 1, latitude: "x", longitude: "y" }],
        linear_axes: [{ id: 1, axis_kind: "road_centerline", points: [] }],
        transfer_interfaces: [{ id: 1, code: "QC01-L1", geometry: { type: "LineString", coordinates: [] } }],
        route_nodes: [{ id: 1, point: { coordinates: [] } }],
    };
    const layout = layoutModule.extractLayout([shells]);
    assert.ok(layout.blocks.length > 0, "the shell block exists in the extraction");
    assert.equal(layoutModule.layoutPoints(layout).length, 0);
    assert.equal(layoutModule.isEmptyLayout(layout), true);
    // The real layout and a partly usable one still count.
    assert.equal(layoutModule.isEmptyLayout(layoutModule.extractLayout(SNAPSHOT)), false);
    assert.equal(layoutModule.isEmptyLayout(layoutModule.extractLayout([shells, trimmed(SNAPSHOT)])), false);
    assert.equal(layoutModule.isEmptyLayout(null), true);
    assert.equal(layoutModule.isEmptyLayout(layoutModule.extractLayout(null)), true);
});

test("the console falls back to the CHE view (data-layout none, fallback grid) for an empty-shell snapshot", () => {
    const shells = { site_id: 1, storage_grids: [{ id: 1, latitude: "x" }], assets: [{ id: 1, asset_kind: "terminal", geometry: {} }] };
    const page = fakePage({ layout: [shells] });
    assert.equal(page.canvas.attrs["data-layout"], "none");
    assert.equal(page.canvas.attrs["data-che-count"], "4");
    // Fallback grid lines were drawn: strokes at the fallback colour before any CHE label.
    assert.ok(page.ctx.calls.some((call) => call[0] === "moveTo"));
    const texts = page.ctx.calls.filter((call) => call[0] === "fillText").map((call) => call[1][0]);
    assert.ok(!texts.includes("BLOCK01") && texts.includes("QC01"));
});

// The tallest thing above a CHE centre: the selected halo (0.62 x icon + 5) or the selected name label
// (0.62 x icon + 12 up to the label centre; the text is about 12 px tall with a 3 px outline, so 9 px above that).
function clearanceAbove(point) {
    const size = layoutModule.iconSize(point.kind, point.scale);
    return size * 0.62 + 12 + 9;
}

function noLayoutScene(width, height, ches, selectedId, extra = {}) {
    const ctx = new FakeContext();
    const scene = layoutModule.drawScene(ctx, { width, height, layout: layoutModule.extractLayout(null), ches, selectedId, ...extra });
    const points = scene.points.map((point) => ({ ...point, scale: scene.projection.scale }));
    return { ctx, points, scene };
}

test("the no-layout view pads more than 36 px so the top CHE halo and name never clip", () => {
    assert.ok(layoutModule.FALLBACK_PADDING_PX > layoutModule.PADDING_PX);
    assert.equal(layoutModule.PADDING_PX, 36, "the drawn-layout padding is unchanged");
    const { points } = noLayoutScene(600, 400, CHES, CHES[0].id);
    const top = Math.min(...points.map((point) => point.y));
    assert.ok(top >= layoutModule.FALLBACK_PADDING_PX - 1e-6, `top CHE ${top.toFixed(1)} px down`);
    for (const point of points) {
        assert.ok(point.y - clearanceAbove(point) >= 0, `CHE ${point.id}: halo and label above the centre fit (${point.y.toFixed(1)} px down)`);
        assert.ok(point.x - clearanceAbove(point) >= 0 && point.x + clearanceAbove(point) <= 600);
        assert.ok(point.y + clearanceAbove(point) <= 400);
    }
});

test("when the CHEs are so close that icons are drawn at real size, the padding grows with them (no clipping at any zoom)", () => {
    // A tight cluster: 12 m apart, so the view is zoomed in and the gantry icon is at its biggest.
    const near = [
        { id: 1, name: "QC01", type: "STS", latitude: 17.9680731, longitude: -102.1677284, rotation: 0 },
        { id: 2, name: "RTG01", type: "RTG", latitude: 17.9681731, longitude: -102.1677284, rotation: 90 },
        { id: 3, name: "TT01", type: "TT", latitude: 17.9680731, longitude: -102.1676284, rotation: 90 },
    ];
    for (const [width, height] of [[810, 628], [600, 400], [420, 700], [1300, 520]]) {
        for (const selectedId of [1, 2, 3]) {
            for (const basemapOn of [false, true]) {
                const { points } = noLayoutScene(width, height, near, selectedId, { basemap: basemapOn });
                for (const point of points) {
                    const label = `${width}x${height} sel ${selectedId} map ${basemapOn} CHE ${point.id}`;
                    assert.ok(point.y - clearanceAbove(point) >= -1e-6, `${label}: top clips by ${(clearanceAbove(point) - point.y).toFixed(1)} px`);
                    assert.ok(point.x - clearanceAbove(point) >= -1e-6, `${label}: left`);
                    assert.ok(point.x + clearanceAbove(point) <= width + 1e-6, `${label}: right`);
                    assert.ok(point.y + clearanceAbove(point) <= height + 1e-6, `${label}: bottom`);
                }
            }
        }
    }
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout(null), near, null);
    assert.ok(layoutModule.viewPadding(layoutModule.extractLayout(null), near, bounds, 810, 628) > layoutModule.FALLBACK_PADDING_PX, "grew for the big icons");
    // A drawn layout keeps its 36 px; tiny canvases are capped.
    assert.equal(layoutModule.viewPadding(layoutModule.extractLayout(SNAPSHOT), near, bounds, 810, 628), layoutModule.PADDING_PX);
    assert.ok(layoutModule.viewPadding(layoutModule.extractLayout(null), near, bounds, 120, 120) <= layoutModule.FALLBACK_PADDING_PX + 1e-9);
});

test("the fallback grid is inset by the same padding as the CHE view", () => {
    const { ctx } = noLayoutScene(600, 400, CHES, null);
    const first = ctx.calls.find((call) => call[0] === "moveTo");
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout(null), CHES, null);
    assert.equal(first[1][0], layoutModule.viewPadding(layoutModule.extractLayout(null), CHES, bounds, 600, 400));
    assert.ok(first[1][0] >= layoutModule.FALLBACK_PADDING_PX);
});

/* ---------- the page: createMap with the Map toggle ---------- */

function fakePage({ layout = [trimmed(SNAPSHOT)], ches = CHES, origin = D096_ORIGIN, basemapApi, rect = { left: 0, top: 0, width: 900, height: 600 }, hasBasemapElement = true } = {}) {
    const ctx = new FakeContext();
    const listeners = {};
    const docListeners = {};
    const canvas = {
        width: 0, height: 0, style: {}, attrs: {},
        getContext: () => ctx,
        getBoundingClientRect: () => rect,
        addEventListener() {},
        setAttribute(name, value) { this.attrs[name] = value; },
    };
    const json = (value) => ({ textContent: JSON.stringify(value) });
    const elements = {
        "equipment-map": canvas, "equipment-map-data": json(ches), "equipment-layout-data": json(layout),
        "equipment-live-config": json({ site_id: "" }), "equipment-map-origin": json(origin),
    };
    if (hasBasemapElement) elements["equipment-basemap"] = { style: {} };
    const doc = {
        getElementById: (id) => elements[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener: (name, fn) => { docListeners[name] = fn; },
    };
    const frames = [];
    let clock = 0;
    const win = { devicePixelRatio: 1, addEventListener: (name, fn) => { listeners[name] = fn; } };
    const handle = layoutModule.createMap(win, doc, {
        basemap: basemapApi, requestAnimationFrame: (fn) => frames.push(fn), now: () => clock, navigate() {},
    });
    return {
        handle, ctx, canvas, listeners, docListeners,
        tick(ms) { clock += ms; frames.splice(0).forEach((fn) => fn()); },
        resize(next) { Object.assign(rect, next); listeners.resize(); },
    };
}

// A controller that records what the console tells it, and whose overlay we flip.
function fakeBasemapApi() {
    const log = { created: [], syncs: [], geo: [], restores: 0, overlayOn: false, onChange: null };
    return {
        log,
        createController(win, doc, options) {
            log.created.push(options);
            log.onChange = options.onChange;
            return {
                overlay: () => log.overlayOn,
                sync: (camera, width, height) => log.syncs.push({ camera, width, height }),
                setGeo: (value) => log.geo.push(value),
                restore: () => { log.restores += 1; },
                destroy() {},
            };
        },
    };
}

test("the console starts with Map off: it draws opaque and the base map only gets the view to follow", () => {
    const api = fakeBasemapApi();
    const page = fakePage({ basemapApi: api });
    assert.equal(api.log.created.length, 1);
    assert.equal(api.log.created[0].hasGeo, true);
    assert.equal(page.canvas.attrs["data-basemap"], "off");
    assert.equal(page.handle.origin[0], D096_ORIGIN[0]);
    assert.equal(api.log.restores, 1, "the tab's saved choice is restored after the first draw");
    const last = api.log.syncs[api.log.syncs.length - 1];
    assert.equal(last.width, 900);
    assert.equal(last.height, 600);
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout([trimmed(SNAPSHOT)]), CHES, D096_ORIGIN);
    assert.deepEqual(last.camera, layoutModule.mapViewProjection(bounds, 900, 600, layoutModule.PADDING_PX).camera);
    assert.deepEqual(last.camera, { center: [-102.16437, 17.96939], zoom: 16.37, bearing: -92.8 }, "D-107: the map is told to open on Yael's default view");
});

test("when the map is ready the canvas switches to the Mercator view over it, and back when it is dropped", () => {
    const api = fakeBasemapApi();
    const page = fakePage({ basemapApi: api });
    const offPoints = page.handle.state.points.map((point) => ({ ...point }));
    api.log.overlayOn = true;
    api.log.onChange({ mode: "street", status: "ready", overlay: true });
    assert.equal(page.canvas.attrs["data-basemap"], "on");
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout([trimmed(SNAPSHOT)]), CHES, D096_ORIGIN);
    const projection = layoutModule.mapViewProjection(bounds, 900, 600, layoutModule.PADDING_PX);
    page.handle.state.points.forEach((point) => {
        const che = CHES.find((item) => item.id === point.id);
        const expected = projection.project([che.longitude, che.latitude]);
        assert.ok(Math.abs(point.x - expected.x) < 1e-6 && Math.abs(point.y - expected.y) < 1e-6, "CHE where MapLibre will show that spot");
    });
    api.log.overlayOn = false;
    api.log.onChange({ mode: "street", status: "failed", overlay: false });
    assert.equal(page.canvas.attrs["data-basemap"], "off");
    assert.deepEqual(page.handle.state.points.map((point) => ({ x: point.x, y: point.y })), offPoints.map((point) => ({ x: point.x, y: point.y })));
});

test("resizing the console redraws, re-fits and tells the map the new size and view", () => {
    const api = fakeBasemapApi();
    const page = fakePage({ basemapApi: api });
    const before = api.log.syncs[api.log.syncs.length - 1];
    page.resize({ width: 500, height: 640 });
    const after = api.log.syncs[api.log.syncs.length - 1];
    assert.equal(after.width, 500);
    assert.equal(after.height, 640);
    assert.deepEqual(after.camera, before.camera, "D-107: the default view does not change with the canvas size");
    // A canvas so small that the default view would leave the terminal off it falls back to the fitted view.
    page.resize({ width: 220, height: 200 });
    const tiny = api.log.syncs[api.log.syncs.length - 1];
    assert.equal(tiny.camera.bearing, 0);
    assert.notEqual(tiny.camera.zoom, 16.37);
});

test("live polls keep drawing the CHEs on top, aligned with the map view; CHE moves do not move the view", () => {
    const api = fakeBasemapApi();
    api.log.overlayOn = true;
    const page = fakePage({ basemapApi: api });
    const camera = api.log.syncs[api.log.syncs.length - 1].camera;
    const moved = CHES.map((item) => (item.id === 2 ? { ...item, longitude: item.longitude + 0.0003, action_category: "work" } : item));
    page.docListeners["oes:equipment-live"]({ detail: { items: moved } });
    page.tick(1000);
    const final = api.log.syncs[api.log.syncs.length - 1];
    assert.deepEqual(final.camera, camera, "the layout decides the view, so the map does not jitter");
    const bounds = layoutModule.computeBounds(layoutModule.extractLayout([trimmed(SNAPSHOT)]), moved, D096_ORIGIN);
    const projection = layoutModule.mapViewProjection(bounds, 900, 600, layoutModule.PADDING_PX);
    const point = page.handle.state.points.find((item) => item.id === 2);
    const expected = projection.project([moved[1].longitude, moved[1].latitude]);
    assert.ok(Math.abs(point.x - expected.x) < 1e-6 && Math.abs(point.y - expected.y) < 1e-6);
    assert.equal(point.state, "work");
    assert.deepEqual(api.log.geo.every((value) => value === true), true);
});

test("a site with no origin, no layout and no CHE position has no map; one with only an origin does", () => {
    const none = fakeBasemapApi();
    fakePage({ basemapApi: none, layout: [], ches: [], origin: null });
    assert.equal(none.log.created[0].hasGeo, false);
    const originOnly = fakeBasemapApi();
    const page = fakePage({ basemapApi: originOnly, layout: [], ches: [], origin: D096_ORIGIN });
    assert.equal(originOnly.log.created[0].hasGeo, true);
    assert.equal(page.canvas.attrs["data-layout"], "none");
    const last = originOnly.log.syncs[originOnly.log.syncs.length - 1];
    // The origin alone is 380 m from the D-107 centre: off a 900 x 600 canvas turned to -92.8, so the view is fitted to it.
    assert.ok(metres(last.camera.center, D096_ORIGIN) < 0.5, "centred on the origin");
    assert.equal(last.camera.bearing, 0);
    const junkOrigin = fakeBasemapApi();
    fakePage({ basemapApi: junkOrigin, layout: [], ches: [], origin: ["x", 5] });
    assert.equal(junkOrigin.log.created[0].hasGeo, false);
});

test("CHE positions alone are enough for a map (a site with no origin set)", () => {
    const api = fakeBasemapApi();
    fakePage({ basemapApi: api, layout: [], origin: null });
    assert.equal(api.log.created[0].hasGeo, true);
});

test("without the base map module, or without its element, the console is Map-off only and unchanged", () => {
    const page = fakePage({ basemapApi: undefined });
    assert.equal(page.canvas.attrs["data-basemap"], "off");
    assert.equal(page.canvas.attrs["data-layout"], "drawn");
    const noElement = fakePage({ basemapApi: fakeBasemapApi(), hasBasemapElement: false });
    assert.equal(noElement.canvas.attrs["data-basemap"], "off");
    const throwing = fakePage({ basemapApi: { createController() { throw new Error("boom"); } } });
    assert.equal(throwing.canvas.attrs["data-che-count"], "4", "a broken toggle never breaks the layout");
});

test("the console is its own current instance (a hook for browser checks)", () => {
    const page = fakePage({ basemapApi: fakeBasemapApi() });
    assert.equal(layoutModule.current, page.handle);
});

test("end to end with the real controller: Off makes no request, Street asks the loader once, a failed library leaves the layout drawn", async () => {
    // Real EquipmentConsoleBasemap + real createMap, a loader that is "offline".
    const doc = {
        head: { appendChild() {}, children: [] }, createElement: () => ({}), createTextNode: (text) => ({ textContent: text }),
    };
    const requests = [];
    const buttons = ["off", "street", "satellite"].map((mode) => {
        const button = { attrs: { "data-map-mode": mode }, disabled: false, listeners: {} };
        button.getAttribute = (name) => button.attrs[name];
        button.setAttribute = (name, value) => { button.attrs[name] = String(value); };
        button.addEventListener = (name, fn) => { button.listeners[name] = fn; };
        return button;
    });
    const note = { hidden: true, textContent: "" };
    const elements = {};
    const ctx = new FakeContext();
    const canvas = { width: 0, height: 0, style: {}, attrs: {}, getContext: () => ctx, getBoundingClientRect: () => ({ left: 0, top: 0, width: 900, height: 600 }), addEventListener() {}, setAttribute(name, value) { this.attrs[name] = value; } };
    const json = (value) => ({ textContent: JSON.stringify(value) });
    Object.assign(elements, {
        "equipment-map": canvas, "equipment-map-data": json(CHES), "equipment-layout-data": json([trimmed(SNAPSHOT)]),
        "equipment-live-config": json({}), "equipment-map-origin": json(D096_ORIGIN),
        "equipment-basemap": { style: {}, parentNode: { setAttribute() {} }, setAttribute() {} },
    });
    const page = {
        getElementById: (id) => elements[id] || null,
        querySelector: (selector) => (selector === "[data-role=\"map-note\"]" ? note : null),
        querySelectorAll: (selector) => (selector === "[data-map-mode]" ? buttons : []),
        addEventListener() {},
    };
    const stored = {};
    const win = {
        devicePixelRatio: 1, addEventListener() {},
        sessionStorage: { getItem: (key) => stored[key] || null, setItem: (key, value) => { stored[key] = value; } },
    };
    const loader = { requests: 0, load() { requests.push("load"); return Promise.reject(new Error("offline")); } };
    const realApi = {
        createController: (w, d, options) => basemap.createController(w, d, { ...options, loader }),
    };
    const handle = layoutModule.createMap(win, page, { basemap: realApi });
    assert.equal(requests.length, 0, "Map off by default: no external request when the console opens");
    assert.equal(canvas.attrs["data-basemap"], "off");
    buttons[1].listeners.click();
    assert.equal(requests.length, 1);
    await Promise.resolve(); await Promise.resolve();
    assert.equal(handle.basemap.state.status, "failed");
    assert.equal(note.hidden, false);
    assert.equal(canvas.attrs["data-basemap"], "off", "the drawn layout is untouched");
    assert.equal(canvas.attrs["data-layout"], "drawn");
    assert.equal(canvas.attrs["data-che-count"], "4");
    // Offline again: clicking retries without throwing.
    buttons[2].listeners.click();
    await Promise.resolve(); await Promise.resolve();
    assert.equal(handle.basemap.state.status, "failed");
    buttons[0].listeners.click();
    assert.equal(handle.basemap.state.status, "off");
    assert.equal(note.hidden, true);
});

/* ---------- D-107: the default view over the map ---------- */

const D107 = { center: [-102.16437, 17.96939], zoom: 16.37, bearing: -92.8 };

// MapLibre at pitch 0 with a bearing, written from MapLibre's own transform (angle = -bearing,
// world = 512 * 2^zoom px), apart from the layout module: a point `bearing` degrees from the
// centre is straight up the screen.
function mapLibreRotated(camera, width, height, [lon, lat]) {
    const world = 512 * Math.pow(2, camera.zoom);
    const centre = reference(camera.center[0], camera.center[1]);
    const point = reference(lon, lat);
    const dx = (point[0] - centre[0]) * world;
    const dy = (point[1] - centre[1]) * world;
    const angle = (-camera.bearing * Math.PI) / 180;
    return {
        x: width / 2 + dx * Math.cos(angle) - dy * Math.sin(angle),
        y: height / 2 + dx * Math.sin(angle) + dy * Math.cos(angle),
    };
}

// A point `metresAway` from `from` in compass direction `degrees` (flat Earth, fine at this size).
function compassOffset(from, degrees, metresAway) {
    const radians = degrees * Math.PI / 180;
    const east = Math.sin(radians) * metresAway;
    const north = Math.cos(radians) * metresAway;
    return [from[0] + east / (111320 * Math.cos(from[1] * Math.PI / 180)), from[1] + north / 110574];
}

test("D-107 default view constants: [-102.16437, 17.96939], zoom 16.37, bearing -92.8", () => {
    assert.deepEqual({ center: [...layoutModule.DEFAULT_VIEW.center], zoom: layoutModule.DEFAULT_VIEW.zoom, bearing: layoutModule.DEFAULT_VIEW.bearing }, D107);
    assert.ok(Object.isFrozen(layoutModule.DEFAULT_VIEW), "nobody edits the default at run time");
    // Longitude first: Lazaro Cardenas is near 102 W, 18 N (the labels in Yael's note are swapped).
    assert.ok(layoutModule.DEFAULT_VIEW.center[0] < -100 && layoutModule.DEFAULT_VIEW.center[1] > 17 && layoutModule.DEFAULT_VIEW.center[1] < 19);
    assert.deepEqual(layoutModule.viewProjection(layoutModule.DEFAULT_VIEW, 900, 600).camera, D107);
    // It is about 380 m from the D-096 map origin, i.e. on the seed terminal.
    assert.ok(metres(D107.center, D096_ORIGIN) > 300 && metres(D107.center, D096_ORIGIN) < 450);
});

test("the rotated view puts every point where MapLibre does for bearing -92.8 (well under 0.01 px)", () => {
    const points = [D107.center, D096_ORIGIN, [-102.16395, 17.97077], [-102.1677, 17.9681], [-102.1658, 17.9694], [-102.1631, 17.9703]];
    for (const [width, height] of [[900, 600], [1500, 760], [670, 708], [321, 480]]) {
        const projection = layoutModule.viewProjection(D107, width, height);
        const centre = projection.project(D107.center);
        assert.ok(Math.abs(centre.x - width / 2) < 1e-9 && Math.abs(centre.y - height / 2) < 1e-9, "the camera centre is the middle of the canvas");
        for (const point of points) {
            const ours = projection.project(point);
            const theirs = mapLibreRotated(D107, width, height, point);
            assert.ok(Math.hypot(ours.x - theirs.x, ours.y - theirs.y) < 0.01, `${point} on ${width}x${height}: ${ours.x},${ours.y} vs ${theirs.x},${theirs.y}`);
        }
    }
});

test("bearing -92.8 turns the map: west is (almost) up and north is to the right", () => {
    const projection = layoutModule.viewProjection(D107, 900, 600);
    const centre = projection.project(D107.center);
    const west = projection.project(compassOffset(D107.center, 270, 100));
    const north = projection.project(compassOffset(D107.center, 0, 100));
    assert.ok(west.y < centre.y && Math.abs(west.x - centre.x) < Math.abs(west.y - centre.y) * 0.1, "west is up the screen");
    assert.ok(north.x > centre.x && Math.abs(north.y - centre.y) < Math.abs(north.x - centre.x) * 0.1, "north is to the right");
    // The compass direction 267.2 deg (= 360 - 92.8) is exactly straight up.
    const up = projection.project(compassOffset(D107.center, 267.2, 100));
    assert.ok(Math.abs(up.x - centre.x) < 0.2 && up.y < centre.y, `straight up, x off by ${up.x - centre.x}`);
});

test("viewProjection project and unproject are inverses under rotation (round trip)", () => {
    const projection = layoutModule.viewProjection(D107, 777, 513);
    for (const [x, y] of [[0, 0], [777, 513], [388.5, 256.5], [100, 450], [700, 30]]) {
        const [lon, lat] = projection.unproject(x, y);
        const back = projection.project([lon, lat]);
        assert.ok(Math.abs(back.x - x) < 1e-6 && Math.abs(back.y - y) < 1e-6, `${x},${y} -> ${back.x},${back.y}`);
    }
    const middle = projection.unproject(777 / 2, 513 / 2);
    assert.ok(Math.abs(middle[0] - D107.center[0]) < 1e-9 && Math.abs(middle[1] - D107.center[1]) < 1e-9);
    // The scale (px per ground metre) is the Mercator scale in every direction: rotation does not stretch.
    const a = projection.project(D107.center);
    for (const direction of [0, 33, 90, 267.2]) {
        const b = projection.project(compassOffset(D107.center, direction, 200));
        assert.ok(Math.abs(Math.hypot(b.x - a.x, b.y - a.y) / 200 - projection.scale) / projection.scale < 0.01, `direction ${direction}`);
    }
});

test("over the map a Site at Lazaro Cardenas gets the D-107 view; a Site elsewhere gets the fitted north-up view", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const bounds = layoutModule.computeBounds(layout, CHES, D096_ORIGIN);
    const near = layoutModule.mapViewProjection(bounds, 900, 600, layoutModule.PADDING_PX);
    assert.deepEqual(near.camera, D107);
    assert.equal(near.bearing, -92.8);
    // A Site on the other side of the world: the fitted view, bearing 0, and it is on the canvas.
    const farBounds = { minLon: 10, maxLon: 10.004, minLat: 50, maxLat: 50.003 };
    const far = layoutModule.mapViewProjection(farBounds, 900, 600, layoutModule.PADDING_PX);
    assert.equal(far.camera.bearing, 0);
    assert.equal(far.bearing, 0);
    assert.deepEqual(far.camera, layoutModule.mercatorProjection(farBounds, 900, 600, layoutModule.PADDING_PX).camera);
    const spot = far.project([10.002, 50.0015]);
    assert.ok(spot.x > 0 && spot.x < 900 && spot.y > 0 && spot.y < 600, "the Site is on the canvas");
    // 10 km from the default view (in Lazaro Cardenas, but off the canvas): fitted too.
    const tenKm = { minLon: -102.07, maxLon: -102.066, minLat: 17.968, maxLat: 17.971 };
    assert.equal(layoutModule.mapViewProjection(tenKm, 900, 600, layoutModule.PADDING_PX).camera.bearing, 0);
});

test("drawScene over the map uses D-107 for the layout, the CHEs and the hit points; Map off stays north-up and fitted", () => {
    const layout = layoutModule.extractLayout(SNAPSHOT);
    const scene = layoutModule.drawScene(new FakeContext(), { width: 900, height: 600, layout, ches: CHES, selectedId: null, origin: D096_ORIGIN, basemap: true });
    assert.deepEqual(scene.projection.camera, D107);
    CHES.forEach((che) => {
        const point = scene.points.find((item) => item.id === che.id);
        const expected = mapLibreRotated(D107, 900, 600, [che.longitude, che.latitude]);
        assert.ok(Math.hypot(point.x - expected.x, point.y - expected.y) < 0.01, `CHE ${che.name} at MapLibre's spot`);
    });
    // The drawn layout is traced through the same projection: the terminal's SW corner (the origin) is where MapLibre puts it.
    const ctx = new FakeContext();
    layoutModule.drawScene(ctx, { width: 900, height: 600, layout, ches: [], selectedId: null, origin: D096_ORIGIN, basemap: true });
    const corner = mapLibreRotated(D107, 900, 600, D096_ORIGIN);
    assert.ok(ctx.calls.some((call) => (call[0] === "moveTo" || call[0] === "lineTo")
        && Math.hypot(call[1][0] - corner.x, call[1][1] - corner.y) < 0.01), "a drawn vertex lands on the projected map origin");
    const off = layoutModule.drawScene(new FakeContext(), { width: 900, height: 600, layout, ches: CHES, selectedId: null, origin: D096_ORIGIN });
    assert.equal(off.projection.camera, undefined, "Map off is the local equirectangular view");
    assert.equal(off.projection.bearing, undefined);
});

test("CHE icons turn by heading minus bearing over the D-107 map; Map off and a fitted Site keep the plain heading", () => {
    const turned = (rotation, basemap, che = {}, layout = layoutModule.extractLayout(SNAPSHOT)) => {
        const ctx = new FakeContext();
        layoutModule.drawScene(ctx, {
            width: 900, height: 600, layout, selectedId: null, basemap,
            ches: [{ id: 9, name: "TT09", type: "TT", latitude: 17.96939, longitude: -102.16437, rotation, powered_on: true, ...che }],
        });
        return ctx.calls.filter((call) => call[0] === "rotate").map((call) => call[1][0]);
    };
    const deg = (radians) => radians * 180 / Math.PI;
    assert.ok(Math.abs(deg(turned(0, true)[0]) - 92.8) < 1e-9, "heading north points right (north is on the right)");
    assert.ok(Math.abs(deg(turned(267.2, true)[0]) - 360) < 1e-9, "heading 267.2 (the bearing direction) points straight up");
    assert.ok(Math.abs(deg(turned(90, true)[0]) - 182.8) < 1e-9, "east points down");
    assert.ok(Math.abs(deg(turned(0, false)[0])) < 1e-9);
    assert.ok(Math.abs(deg(turned(90, false)[0]) - 90) < 1e-9);
    assert.ok(Math.abs(deg(turned(90, true, { longitude: 10, latitude: 50 }, layoutModule.extractLayout(null))[0]) - 90) < 1e-9, "a Site elsewhere over the map is fitted and north-up");
});

test("the north arrow follows the bearing over the D-107 map and stays a plain upward arrow otherwise", () => {
    const arrow = (basemap) => {
        const ctx = new FakeContext();
        layoutModule.drawScene(ctx, { width: 900, height: 600, layout: layoutModule.extractLayout(SNAPSHOT), ches: [], selectedId: null, basemap, origin: D096_ORIGIN });
        return {
            label: ctx.calls.find((call) => call[0] === "fillText" && call[1][0] === "N"),
            tip: ctx.calls.filter((call) => call[0] === "moveTo").slice(-1)[0][1],
        };
    };
    const plain = arrow(false);
    assert.deepEqual(plain.label[1].slice(1), [878, 38], "the old arrow, label under it");
    assert.deepEqual(plain.tip, [878, 14]);
    const turned = arrow(true);
    const [, x, y] = turned.label[1];
    // North is to the right of the arrow's centre (width - 34, 34), 92.8 deg clockwise from up: a hair below level.
    assert.ok(x < 900 - 34 && Math.abs(y - 34) < 4, `the N sits behind the arrow: ${x},${y}`);
    assert.ok(turned.tip[0] > 900 - 34 + 10 && Math.abs(turned.tip[1] - 34) < 2, `the arrow points right: ${turned.tip}`);
});
