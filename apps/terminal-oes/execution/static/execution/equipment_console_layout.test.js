"use strict";

// POL-9: drawn terminal layout, CHE icons and click-to-select on the OES console.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const map = require("./equipment_console_layout.js");

// The published import_v1 snapshot OES already uses in its scenario tests (#77 seed).
const FIXTURE = path.join(__dirname, "..", "..", "fixtures", "scenario_import_v1_events.json");
const SNAPSHOT = JSON.parse(fs.readFileSync(FIXTURE, "utf8")).snapshot_document.payload;

const M_LAT = 110574;
const M_LON = 111320;

function metres(a, b) {
    const cosine = Math.cos((a[1] + b[1]) / 2 * Math.PI / 180);
    return Math.hypot((b[0] - a[0]) * M_LON * cosine, (b[1] - a[1]) * M_LAT);
}

// What equipment_live_tags.site_layout embeds: the same lists, fewer fields.
function trimmed(snapshot) {
    const layout = snapshot.layout;
    return {
        site_id: 1, site_code: "site-a",
        assets: layout.assets, linear_axes: layout.linear_axes, linear_markers: layout.linear_markers,
        berth_segments: layout.berth_segments, storage_grids: layout.storage_grids, piles: layout.piles,
        transfer_interfaces: layout.transfer_interfaces, interface_positions: layout.interface_positions,
        route_nodes: layout.route_nodes, route_edges: layout.route_edges, even_bays: layout.even_bays,
    };
}

// CHE positions come from the snapshot's own CHEs (D-096: they move with the seed origin).
const CHE_TYPE = { QC01: "STS", TT01: "TT", TT02: "TT", RTG01: "RTG" };
const CHE_HEADING = { QC01: 0, TT01: 90, TT02: 90, RTG01: 90 };
const CHES = SNAPSHOT.equipment.ches.map((che) => ({
    id: che.id, name: che.name, type: CHE_TYPE[che.name], latitude: che.latitude, longitude: che.longitude,
    rotation: CHE_HEADING[che.name], powered_on: true,
}));

/* ---------- extraction ---------- */

test("extracts quay, berth and numbered bollards from the published snapshot", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const kinds = layout.areas.map((area) => area.kind);
    assert.deepEqual(kinds, ["terminal", "land", "water", "quay"], "drawn bottom to top, quay over the water");
    assert.equal(layout.berths.length, 1);
    const berth = layout.berths[0];
    assert.equal(berth.code, "BERTH-01");
    assert.equal(berth.waterSide, "left");
    // The berth runs 0-300 m along QUAY-01.FACE.
    assert.ok(Math.abs(metres(berth.points[0], berth.points[berth.points.length - 1]) - 300) < 0.5);
    assert.equal(layout.bollards.length, 13);
    assert.deepEqual(layout.bollards.map((bollard) => bollard.label), ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13"]);
});

test("extracts the yard block outline and one cell per pile, sized and placed like MiniTOS", () => {
    const layout = map.extractLayout(SNAPSHOT);
    assert.equal(layout.blocks.length, 1);
    const block = layout.blocks[0];
    assert.equal(block.name, "BLOCK01");
    assert.equal(block.outline.length, 5);
    assert.equal(block.cells.length, 40, "10 bays x 4 rows");
    const grid = SNAPSHOT.layout.storage_grids[0];
    const first = block.cells.find((cell) => cell.bay === 1 && cell.row === 1);
    // Heading 0, bays along the "right" (east) axis: 6.058 m east-west, 2.438 m north-south.
    assert.ok(Math.abs(metres(first.corners[0], first.corners[3]) - grid.pile_length_m) < 0.01);
    assert.ok(Math.abs(metres(first.corners[0], first.corners[1]) - grid.pile_width_m) < 0.01);
    // The first slot's corner is the block's anchor corner.
    assert.ok(metres(first.corners[0], [grid.longitude, grid.latitude]) < 0.05);
    // Every cell sits inside the block outline.
    const lons = block.outline.map((p) => p[0]);
    const lats = block.outline.map((p) => p[1]);
    for (const cell of block.cells) {
        for (const [lon, lat] of cell.corners) {
            assert.ok(lon >= Math.min(...lons) - 1e-6 && lon <= Math.max(...lons) + 1e-6);
            assert.ok(lat >= Math.min(...lats) - 1e-6 && lat <= Math.max(...lats) + 1e-6);
        }
    }
});

test("a turned block turns its cells (no 90 degree slip)", () => {
    const grid = { id: 9, heading_deg: 90, slot_heading_deg: 0, pile_length_m: 12, pile_width_m: 2.4, bay_use_heading_axis: false };
    const [cell] = map.pileCells(grid, [{ id: 1, bay: 1, row: 1, latitude: 40, longitude: -3 }]);
    // Heading 90: "right" points south, so the 12 m side now runs north-south.
    const northSouth = metres(cell.corners[0], cell.corners[3]);
    const eastWest = metres(cell.corners[0], cell.corners[1]);
    assert.ok(Math.abs(northSouth - 12) < 0.01, `north-south ${northSouth}`);
    assert.ok(Math.abs(eastWest - 2.4) < 0.01, `east-west ${eastWest}`);
});

test("extracts the road with its width, the transfer lanes and transfer positions", () => {
    const layout = map.extractLayout(SNAPSHOT);
    assert.deepEqual(layout.roads.map((road) => [road.code, road.widthM, road.points.length]), [["ROAD-01.CENTER", 14, 4]]);
    assert.deepEqual(layout.transferLanes.map((lane) => lane.code).sort(), ["BLOCK01-TL", "QC01-L1"]);
    assert.deepEqual(layout.transferPositions.map((position) => position.code).sort(), ["BLOCK01-TL.01", "BLOCK01-TL.02", "QC01-L1.01"]);
    assert.equal(layout.transferPositions.find((position) => position.code === "QC01-L1.01").heading, 90);
    assert.ok(layout.routeEdges.length > 0, "road route edges link lanes, positions and road");
    assert.ok(layout.routeEdges.every((edge) => edge.from.length === 2 && edge.to.length === 2));
});

/* ---------- D-115: odd cells from their own size, bay_name labels, even 40' bays ---------- */

const GRID = SNAPSHOT.layout.storage_grids[0];
const ODD_PILES = SNAPSHOT.layout.piles;
const EVEN_BAYS = SNAPSHOT.layout.even_bays;
// What the page embeds before D-115: no labels, no per-entry size, no even bays.
const LEGACY_LAYOUT = () => ({
    ...trimmed(SNAPSHOT),
    even_bays: undefined,
    piles: SNAPSHOT.layout.piles.map(({ id, storage_grid_id, bay, row, latitude, longitude }) => (
        { id, storage_grid_id, bay, row, latitude, longitude })),
});
const sizeOf = (cell) => ({
    along: metres(cell.corners[0], cell.corners[3]),
    across: metres(cell.corners[0], cell.corners[1]),
});
const meanOf = (corners) => [corners.reduce((sum, c) => sum + c[0], 0) / 4, corners.reduce((sum, c) => sum + c[1], 0) / 4];

test("the payload carries the fields the map reads (#135's serializer names)", () => {
    for (const key of ["bay", "bay_name", "row", "row_name", "latitude", "longitude", "length_m", "width_m"]) {
        assert.ok(key in ODD_PILES[0], `piles.${key}`);
    }
    for (const key of ["label", "bay_name", "row", "row_name", "latitude", "longitude", "length_m", "width_m"]) {
        assert.ok(key in EVEN_BAYS[0], `even_bays.${key}`);
    }
});

test("odd cells are sized from their own length_m x width_m and labelled with bay_name", () => {
    const block = map.extractLayout(SNAPSHOT).blocks[0];
    assert.equal(block.cells.length, 40);
    assert.deepEqual([...new Set(block.cells.map((cell) => cell.label))].sort((a, b) => a - b),
        ["1", "3", "5", "7", "9", "11", "13", "15", "17", "19"]);
    const cell = block.cells.find((item) => item.bay === 10 && item.row === 4);
    assert.equal(cell.label, "19", "bay is the physical index 10, the label is 19");
    assert.equal(cell.rowLabel, "4");
    // A pile that states its own size is drawn at that size, not the grid's.
    const [own] = map.pileCells({ ...GRID, pile_length_m: 6.058, pile_width_m: 2.438 }, [
        { ...ODD_PILES[0], length_m: 9, width_m: 3 },
    ]);
    assert.ok(Math.abs(sizeOf(own).along - 9) < 0.01 && Math.abs(sizeOf(own).across - 3) < 0.01);
    // The cell stays centred on the pile's own latitude / longitude.
    const centre = meanOf(own.corners);
    assert.ok(metres(centre, [ODD_PILES[0].longitude, ODD_PILES[0].latitude]) < 0.01);
    // A missing or unusable length_m / width_m falls back to the grid size, per field.
    const [half] = map.pileCells(GRID, [{ ...ODD_PILES[0], length_m: null, width_m: 0 }]);
    assert.ok(Math.abs(sizeOf(half).along - GRID.pile_length_m) < 0.01);
    assert.ok(Math.abs(sizeOf(half).across - GRID.pile_width_m) < 0.01);
});

test("even bays are drawn exactly as published: own centre, own length_m, no derived join", () => {
    const block = map.extractLayout(SNAPSHOT).blocks[0];
    assert.equal(block.evenCells.length, 36, "9 labels x 4 rows");
    assert.deepEqual([...new Set(block.evenCells.map((cell) => cell.label))].sort((a, b) => a - b),
        ["2", "4", "6", "8", "10", "12", "14", "16", "18"]);
    block.evenCells.forEach((cell, index) => {
        const item = EVEN_BAYS[index];
        assert.ok(metres(meanOf(cell.corners), [item.longitude, item.latitude]) < 0.01, `${item.label} is centred on its own point`);
        assert.ok(Math.abs(sizeOf(cell).along - item.length_m) < 0.01, `${item.label} uses length_m ${item.length_m}`);
        assert.ok(Math.abs(sizeOf(cell).across - item.width_m) < 0.01);
    });
    assert.ok(Math.abs(sizeOf(block.evenCells[0]).along - 12.516) < 0.01);
    // Moving an even bay's point moves the drawing with it: the map never recomputes a join.
    const moved = { ...EVEN_BAYS[0], latitude: EVEN_BAYS[0].latitude + 0.0002 };
    const [shifted] = map.evenBayCells(GRID, [moved]);
    assert.ok(metres(meanOf(shifted.corners), [moved.longitude, moved.latitude]) < 0.01);
    // No length_m, or no centre: skipped, nothing is invented.
    assert.equal(map.evenBayCells(GRID, [{ ...EVEN_BAYS[0], length_m: undefined }]).length, 0);
    assert.equal(map.evenBayCells(GRID, [{ ...EVEN_BAYS[0], length_m: 0 }]).length, 0);
    assert.equal(map.evenBayCells(GRID, [{ ...EVEN_BAYS[0], latitude: null }]).length, 0);
});

test("the view bounds are unchanged by the even bays: they sit inside the odd cells' box", () => {
    const withEvens = map.extractLayout(SNAPSHOT);
    const without = map.extractLayout(SNAPSHOT);
    without.blocks.forEach((block) => { block.evenCells = []; });
    assert.deepEqual(map.computeBounds(withEvens, CHES), map.computeBounds(without, CHES));
    const block = withEvens.blocks[0];
    const odd = block.cells.flatMap((cell) => cell.corners);
    const box = { minLon: Math.min(...odd.map((c) => c[0])), maxLon: Math.max(...odd.map((c) => c[0])),
        minLat: Math.min(...odd.map((c) => c[1])), maxLat: Math.max(...odd.map((c) => c[1])) };
    const slack = 1e-8;
    block.evenCells.forEach((cell) => cell.corners.forEach((c) => {
        assert.ok(c[0] >= box.minLon - slack && c[0] <= box.maxLon + slack && c[1] >= box.minLat - slack && c[1] <= box.maxLat + slack,
            `even ${cell.label} stays inside the odd cells' box`);
    }));
    // The block is the 64.18 m of ten 20' cells.
    assert.ok(Math.abs(metres([box.minLon, box.minLat], [box.maxLon, box.minLat]) - 64.18) < 0.05);
});

test("without the D-115 fields the map draws as before: grid-sized cells, no labels, no even bays", () => {
    const block = map.extractLayout(LEGACY_LAYOUT()).blocks[0];
    assert.equal(block.cells.length, 40);
    assert.equal(block.evenCells.length, 0);
    assert.ok(block.cells.every((cell) => cell.label === "" && cell.rowLabel === ""));
    block.cells.forEach((cell) => {
        assert.ok(Math.abs(sizeOf(cell).along - GRID.pile_length_m) < 0.01);
        assert.ok(Math.abs(sizeOf(cell).across - GRID.pile_width_m) < 0.01);
    });
    const legacy = map.extractLayout(LEGACY_LAYOUT());
    const ctx = new FakeContext();
    const { projection } = map.drawScene(ctx, { width: 900, height: 600, layout: legacy, ches: CHES, selectedId: 1 });
    assert.deepEqual(map.bayLabelPlan(legacy.blocks[0], (point) => projection.project(point)), { odd: [], even: [] }, "no bay labels");
    const bare = map.extractLayout(LEGACY_LAYOUT());
    bare.blocks.forEach((item) => { item.cells = []; });
    const bareCtx = new FakeContext();
    map.drawScene(bareCtx, { width: 900, height: 600, layout: bare, ches: CHES, selectedId: 1 });
    const textCount = (c) => c.calls.filter((call) => call[0] === "fillText").length;
    assert.equal(textCount(ctx), textCount(bareCtx), "the cells add no text");
    assert.equal(ctx.calls.some((call) => call[0] === "setLineDash" && JSON.stringify(call[1][0]) === "[3,2]"), false, "no dashed even-bay stroke");
    // Same cells as the grid-sized drawing of the full payload's odd piles.
    const full = map.extractLayout(SNAPSHOT).blocks[0].cells;
    block.cells.forEach((cell, index) => {
        assert.ok(metres(cell.centre, full[index].centre) < 1e-6);
        assert.ok(metres(cell.corners[0], full[index].corners[0]) < 0.01, "6.058 x 2.438 from the grid equals the entry's own size");
    });
});

test("drawScene: dashed outline-only even bays under the labels and the CHEs; bay_name labels drawn", () => {
    const ctx = new FakeContext();
    const layout = map.extractLayout(SNAPSHOT);
    const { points } = map.drawScene(ctx, { width: 3000, height: 2000, layout, ches: CHES, selectedId: 1 });
    // One dashed pass, reset afterwards, 36 outlines, no fill of the even bays.
    const evenDash = (call) => call[0] === "setLineDash" && JSON.stringify(call[1][0]) === "[3,2]";
    assert.equal(ctx.calls.filter(evenDash).length, 1, "one dashed pass");
    const start = ctx.calls.findIndex(evenDash);
    const end = ctx.calls.findIndex((call, index) => index > start && call[0] === "setLineDash" && call[1][0].length === 0);
    assert.ok(start > 0 && end > start);
    const span = ctx.calls.slice(start, end);
    assert.equal(span.filter((call) => call[0] === "stroke").length, 36);
    assert.equal(span.some((call) => call[0] === "fill" || call[0] === "fillRect"), false, "the fill never hides the cells, labels or CHEs under it");
    // Labels: every odd and even bay name shows (the block is wide enough on this canvas), after all cell strokes.
    const texts = ctx.calls.filter((call) => call[0] === "fillText").map((call) => call[1][0]);
    const lastStroke = ctx.calls.map((call) => call[0]).lastIndexOf("stroke");
    const firstLabel = ctx.calls.findIndex((call) => call[0] === "fillText");
    assert.ok(firstLabel >= 0 && lastStroke > start, "labels come after the layout strokes");
    for (const name of ["1", "19", "2", "18"]) assert.ok(texts.includes(name), `label ${name}`);
    assert.equal(points.length, 4, "the CHEs are still drawn on top");
    // Every CHE is drawn after the dashed pass, so an even bay never covers equipment.
    const firstChe = ctx.calls.findIndex((call, index) => index > end && call[0] === "rotate");
    assert.ok(firstChe > end);
});

test("bay labels sit outside the block: odd past the first row, even past the last, never on a cell", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const ctx = new FakeContext();
    const { projection } = map.drawScene(ctx, { width: 3000, height: 2000, layout, ches: CHES, selectedId: 1 });
    const project = (point) => projection.project(point);
    const block = layout.blocks[0];
    const plan = map.bayLabelPlan(block, project);
    assert.ok(plan.odd.length > 0 && plan.even.length > 0);
    const rects = block.cells.concat(block.evenCells).map((cell) => {
        const xs = cell.corners.map((c) => project(c).x);
        const ys = cell.corners.map((c) => project(c).y);
        return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
    });
    const inside = (item) => rects.some((r) => item.x > r.x0 && item.x < r.x1 && item.y > r.y0 && item.y < r.y1);
    plan.odd.concat(plan.even).forEach((item) => assert.equal(inside(item), false, `label ${item.text} is clear of every cell`));
    const oddY = plan.odd.map((item) => item.y);
    const evenY = plan.even.map((item) => item.y);
    // Row 1 is the south row of this seed (north is up): odd labels go past it, below the block,
    // even labels past the last row, above it.
    const cellYs = block.cells.flatMap((cell) => cell.corners.map((c) => project(c).y));
    assert.ok(Math.min(...oddY) > Math.max(...cellYs), "odd labels are below the block");
    assert.ok(Math.max(...evenY) < Math.min(...cellYs), "even labels are above the block");
    // The canvas is wide enough for every label here; a narrow one shows every second.
    assert.equal(plan.odd.length, 10);
    assert.equal(plan.even.length, 9);
});

// Boxes as drawn: text width from the measured system-ui glyphs (about 0.57 em per digit, 0.63 em
// per capital), height from the font size.
const BAY_NUMBERS = new Set(["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15", "16", "17", "18", "19"]);
const textBox = (text, x, y, px, em) => {
    const hw = String(text).length * px * em / 2 + 1;
    const hh = px / 2 + 1;
    return { x0: x - hw, x1: x + hw, y0: y - hh, y1: y + hh };
};
const overlap = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
function drawnTexts(ctx) {
    return ctx.calls.filter((call) => call[0] === "fillText").map((call, index) => ({ text: call[1][0], x: call[1][1], y: call[1][2], index: ctx.calls.indexOf(call) }));
}

for (const [width, height, overlay] of [[590, 708, false], [910, 809, false], [590, 708, true], [910, 809, true]]) {
    const view = `${width}x${height} ${overlay ? "Street (rotated)" : "Map off"}`;
    test(`the block name keeps off every bay number, at the default fit and rotated (${view})`, () => {
        const ctx = new FakeContext();
        const layout = map.extractLayout(SNAPSHOT);
        map.drawScene(ctx, { width, height, layout, ches: CHES, basemap: overlay });
        const texts = drawnTexts(ctx);
        const name = texts.find((item) => item.text === "BLOCK01");
        assert.ok(name, "block name drawn");
        const nameBox = textBox(name.text, name.x, name.y, 12, 0.64);
        const yard = texts.filter((item) => BAY_NUMBERS.has(item.text));
        assert.ok(yard.length >= 6, "bay numbers are drawn");
        yard.forEach((item) => {
            assert.equal(overlap(nameBox, textBox(item.text, item.x, item.y, 9, 0.58)), false, `bay ${item.text} is clear of the block name`);
        });
    });

    test(`bay numbers are drawn after the CHE icons, so a machine on the block cannot cover one (${view})`, () => {
        const ctx = new FakeContext();
        const layout = map.extractLayout(SNAPSHOT);
        const { points } = map.drawScene(ctx, { width, height, layout, ches: CHES, basemap: overlay });
        const texts = drawnTexts(ctx);
        const lastChe = lastCheCall(ctx);
        const yard = texts.filter((item) => BAY_NUMBERS.has(item.text) && item.index > lastChe);
        assert.ok(yard.length >= 6, "the bay numbers come after the CHEs");
        // Odd label 1 and the even labels on the RTG's side are among them.
        assert.ok(yard.some((item) => item.text === "1"));
        assert.ok(points.length === 4);
    });
}

// TL #145 n-3: the bay-label helpers below take "after the last CHE icon" from the canvas calls, so
// they must tell a CHE icon's transform apart from any other. Today drawChe is the only code that
// calls save, translate, rotate or restore on the canvas (one of each per CHE), and it always draws
// an icon as `save; translate(x, y); rotate(heading); ...shapes...; restore`. cheIconDraws matches
// exactly that shape and fails on any save, translate, rotate or restore outside it, so another
// rotated or saved element added later cannot silently be read as a CHE icon. If such an element is
// added on purpose, teach this helper to tell it apart (for example by what it draws).
function cheIconDraws(ctx) {
    const calls = ctx.calls;
    const icons = [];
    const isCheShape = (i) => calls[i][0] === "save" && calls[i + 1] && calls[i + 1][0] === "translate"
        && calls[i + 2] && calls[i + 2][0] === "rotate";
    for (let i = 0; i < calls.length; i += 1) {
        const name = calls[i][0];
        if (!["save", "translate", "rotate", "restore"].includes(name)) continue;
        assert.ok(isCheShape(i), `${name} at call ${i} does not start a CHE icon (save, translate, rotate, ..., restore)`);
        const restore = calls.findIndex((call, j) => j > i + 2 && call[0] === "restore");
        assert.ok(restore > 0, `the CHE icon at call ${i} is not closed by restore`);
        const inner = calls.slice(i + 3, restore).map((call) => call[0]);
        assert.equal(inner.some((n) => ["save", "translate", "rotate"].includes(n)), false, `the CHE icon at call ${i} holds another transform`);
        icons.push({ x: calls[i + 1][1][0], y: calls[i + 1][1][1], start: i, rotate: i + 2, restore });
        i = restore;
    }
    return icons;
}

// Index of the last call that belongs to a CHE icon (-1 when no CHE is drawn).
function lastCheCall(ctx) {
    const icons = cheIconDraws(ctx);
    return icons.length ? icons[icons.length - 1].restore : -1;
}

// The bay numbers drawn in the bay-label pass, with their position and call index: numeric texts
// drawn after the last CHE icon. The bollard numbers are numeric too, but they are drawn with the
// layout labels, before the CHEs. TL #145 n-2: one helper serves drawnBayNumbers and the CHE ID test.
function drawnBayLabels(ctx) {
    const lastChe = lastCheCall(ctx);
    return ctx.calls.slice(lastChe + 1)
        .map((call, offset) => ({ call, index: lastChe + 1 + offset }))
        .filter(({ call }) => call[0] === "fillText" && BAY_NUMBERS.has(call[1][0]))
        .map(({ call, index }) => ({ text: call[1][0], x: call[1][1], y: call[1][2], index }));
}
function drawnBayNumbers(ctx) {
    return drawnBayLabels(ctx).map((item) => item.text);
}
const sortedNumbers = (list) => list.slice().sort((x, y) => Number(x) - Number(y));
const EVERY_ODD = ["1", "3", "5", "7", "9", "11", "13", "15", "17", "19"];
const EVERY_EVEN = ["2", "4", "6", "8", "10", "12", "14", "16", "18"];
const THINNED_ODD = ["1", "5", "9", "13", "17"];
const THINNED_EVEN = ["2", "6", "10", "14", "18"];

for (const [width, height, overlay, expected] of [
    [590, 708, false, THINNED_ODD.concat(THINNED_EVEN)],
    [590, 708, true, THINNED_ODD.concat(THINNED_EVEN)],
    [910, 809, false, EVERY_ODD.concat(EVERY_EVEN)],
    [910, 809, true, THINNED_ODD.concat(THINNED_EVEN)],
    [1280, 900, false, EVERY_ODD.concat(EVERY_EVEN)],
]) {
    const view = `${width}x${height} ${overlay ? "Street (rotated)" : "Map off"}`;
    test(`the exact set of bay numbers drawn (${view})`, () => {
        const ctx = new FakeContext();
        const layout = map.extractLayout(SNAPSHOT);
        map.drawScene(ctx, { width, height, layout, ches: CHES, basemap: overlay });
        assert.deepEqual(sortedNumbers(drawnBayNumbers(ctx)), sortedNumbers(expected));
    });
}

const outlineBox = (block, project) => {
    const pts = block.outline.map(project);
    return { x0: Math.min(...pts.map((p) => p.x)), x1: Math.max(...pts.map((p) => p.x)), y0: Math.min(...pts.map((p) => p.y)), y1: Math.max(...pts.map((p) => p.y)) };
};

test("at the default 590 px fit the BLOCK01 name does not straddle the east outline", () => {
    const ctx = new FakeContext();
    const layout = map.extractLayout(SNAPSHOT);
    const block = layout.blocks[0];
    const { projection } = map.drawScene(ctx, { width: 590, height: 708, layout, ches: CHES });
    const project = (point) => projection.project(point);
    const placed = map.blockNamePlacement(block, project, map.blockObstacles(block, project, map.cheScreenBoxes(CHES, projection), layout));
    const outline = outlineBox(block, project);
    // Along the bays (east-west here) the whole name is inside the outline's span ...
    assert.ok(placed.box.x1 <= outline.x1, `name right ${placed.box.x1.toFixed(1)} <= outline east ${outline.x1.toFixed(1)}`);
    assert.ok(placed.box.x0 >= outline.x0, "name left inside the outline");
    // ... and it sits just outside the even-label lane, north of the outline, clear of the bay numbers.
    assert.ok(placed.box.y1 <= outline.y0 + 8, "the name is at the north edge, not inside the label lanes");
    const plan = map.bayLabelPlan(block, project);
    plan.odd.concat(plan.even).forEach((item) => {
        const box = textBox(item.text, item.x, item.y, 9, 0.58);
        assert.equal(overlap(placed.box, box), false, `bay ${item.text} clear of the name`);
    });
});

test("a wide canvas keeps the name in the spare east end, fully inside the outline", () => {
    const ctx = new FakeContext();
    const layout = map.extractLayout(SNAPSHOT);
    const block = layout.blocks[0];
    const { projection } = map.drawScene(ctx, { width: 1280, height: 900, layout, ches: CHES });
    const project = (point) => projection.project(point);
    const placed = map.blockNamePlacement(block, project, map.blockObstacles(block, project, map.cheScreenBoxes(CHES, projection), layout));
    const outline = outlineBox(block, project);
    assert.ok(placed.box.x1 <= outline.x1 && placed.box.x0 >= outline.x0 && placed.box.y0 >= outline.y0 && placed.box.y1 <= outline.y1, "inside the outline");
    const cellRight = Math.max(...block.cells.flatMap((cell) => cell.corners).map((c) => project(c).x));
    assert.ok(placed.box.x0 >= cellRight - 1, "past the cells, in the spare end");
});

test("a floating-point sliver of spare end is not a candidate for the block name", () => {
    const ctx = new FakeContext();
    const layout = map.extractLayout(SNAPSHOT);
    const block = layout.blocks[0];
    const { projection } = map.drawScene(ctx, { width: 590, height: 708, layout, ches: CHES });
    const project = (point) => projection.project(point);
    // Outline = the cells' own extent: no real spare end on either side (only rounding noise).
    const cs = block.cells.flatMap((cell) => cell.corners);
    const xs = cs.map((c) => c[0]);
    const ys = cs.map((c) => c[1]);
    const shrunk = { ...block, outline: [[Math.min(...xs), Math.min(...ys)], [Math.max(...xs), Math.min(...ys)], [Math.max(...xs), Math.max(...ys)], [Math.min(...xs), Math.max(...ys)], [Math.min(...xs), Math.min(...ys)]] };
    const obstacles = map.blockObstacles(shrunk, project, [], layout);
    const placed = map.blockNamePlacement(shrunk, project, obstacles);
    const outline = outlineBox(shrunk, project);
    // It must not be pushed out past the west end of the outline along the bays.
    assert.ok(placed.x >= outline.x0 - 1, `name x ${placed.x.toFixed(1)} is not west of the outline (${outline.x0.toFixed(1)})`);
});

test("the block name keeps off the transfer-lane labels", () => {
    const ctx = new FakeContext();
    const layout = map.extractLayout(SNAPSHOT);
    const block = layout.blocks[0];
    for (const [width, height, overlay] of [[590, 708, false], [910, 809, false], [590, 708, true], [910, 809, true]]) {
        const { projection } = map.drawScene(ctx, { width, height, layout, ches: CHES, basemap: overlay });
        const project = (point) => projection.project(point);
        const placed = map.blockNamePlacement(block, project, map.blockObstacles(block, project, map.cheScreenBoxes(CHES, projection), layout));
        map.laneLabelBoxes(layout, project).forEach((lane) => {
            assert.equal(overlap(placed.box, lane), false, `${width}x${height} ${overlay ? "street" : "off"}: name clear of a lane label`);
        });
    }
});

test("the odd bay numbers are drawn in weight 600 at 9 px, the even ones regular 9 px", () => {
    const ctx = new FakeContext();
    const layout = map.extractLayout(SNAPSHOT);
    map.drawScene(ctx, { width: 910, height: 809, layout, ches: CHES });
    const bayCalls = drawnBayLabels(ctx);
    const fontOf = (bay) => ctx.calls[bay.index][3];
    const odd = bayCalls.filter((bay) => Number(bay.text) % 2 === 1);
    const even = bayCalls.filter((bay) => Number(bay.text) % 2 === 0);
    assert.ok(odd.length > 0 && even.length > 0);
    odd.forEach((bay) => assert.equal(fontOf(bay), "600 9px system-ui, sans-serif", `odd ${bay.text}`));
    even.forEach((bay) => assert.equal(fontOf(bay), "9px system-ui, sans-serif", `even ${bay.text}`));
});

test("without labelled bays the block name stays where the payload puts it", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const block = layout.blocks[0];
    const plain = { ...block, cells: block.cells.map((cell) => ({ ...cell, label: "" })), evenCells: [] };
    const ctx = new FakeContext();
    const { projection } = map.drawScene(ctx, { width: 590, height: 708, layout, ches: CHES });
    const project = (point) => projection.project(point);
    const placed = map.blockNamePlacement(plain, project, []);
    const base = project(block.labelAt);
    assert.equal(placed.x, base.x);
    assert.equal(placed.y, base.y);
});

test("a crowded block thins its labels instead of smearing them; a rotated view keeps them outside", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const block = layout.blocks[0];
    const ctx = new FakeContext();
    const { projection } = map.drawScene(ctx, { width: 900, height: 600, layout, ches: CHES, selectedId: 1 });
    // Shrink the picture: the same plan, a quarter of the pixels per metre.
    const centre = projection.project([block.cells[0].centre[0], block.cells[0].centre[1]]);
    const tiny = (point) => {
        const at = projection.project(point);
        return { x: centre.x + (at.x - centre.x) * 0.25, y: centre.y + (at.y - centre.y) * 0.25 };
    };
    const thin = map.bayLabelPlan(block, tiny);
    assert.ok(thin.odd.length < 10 && thin.odd.length >= 1, `odd thinned to ${thin.odd.length}`);
    for (let i = 1; i < thin.odd.length; i += 1) {
        assert.ok(Math.hypot(thin.odd[i].x - thin.odd[i - 1].x, thin.odd[i].y - thin.odd[i - 1].y) >= 12, "labels keep their room");
    }
    // A view turned a quarter (west up, like the base-map default): labels follow the row axis.
    const turned = (point) => {
        const at = projection.project(point);
        return { x: -(at.y - centre.y) + centre.x, y: (at.x - centre.x) + centre.y };
    };
    const plan = map.bayLabelPlan(block, turned);
    const rects = block.cells.concat(block.evenCells).map((cell) => {
        const xs = cell.corners.map((c) => turned(c).x);
        const ys = cell.corners.map((c) => turned(c).y);
        return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
    });
    plan.odd.concat(plan.even).forEach((item) => {
        assert.equal(rects.some((r) => item.x > r.x0 && item.x < r.x1 && item.y > r.y0 && item.y < r.y1), false, `label ${item.text} clear when turned`);
    });
    assert.ok(Math.max(...plan.odd.map((item) => item.x)) < Math.min(...plan.even.map((item) => item.x)), "still opposite sides when turned (south, row 1, is now left)");
});

test("the trimmed per-Site layout the page embeds gives the same drawing as the whole snapshot", () => {
    const whole = map.extractLayout(SNAPSHOT);
    assert.deepEqual(map.extractLayout(trimmed(SNAPSHOT)), whole);
    assert.deepEqual(map.extractLayout([trimmed(SNAPSHOT)]), whole);
});

test("missing, empty or malformed snapshots give an empty layout, never a throw", () => {
    const junk = [null, undefined, 5, "x", [], {}, { layout: null }, { layout: [] }, { layout: {} },
        { assets: "nope", piles: [null, 3, "x"], linear_axes: [{ points: "bad" }] },
        { assets: [{ asset_kind: "quay", geometry: { type: "Polygon", coordinates: [[[999, 999], ["a", 1]]] } }] },
        { berth_segments: [{ quay_face_axis_id: 77, end_chainage_m: 10 }], route_edges: [{ from_node_id: 1, to_node_id: 2, movement_mode: "road" }] },
        { linear_markers: [{ marker_kind: "bollard", latitude: null, longitude: 4 }] }];
    for (const value of junk) {
        const layout = map.extractLayout(value);
        assert.equal(map.isEmptyLayout(layout), true, JSON.stringify(value));
    }
});

test("hidden or inactive assets and disabled lanes are not drawn", () => {
    const layout = trimmed(SNAPSHOT);
    layout.assets = layout.assets.map((asset) => (asset.code === "WATER" ? { ...asset, is_visible: false } : asset));
    layout.transfer_interfaces = layout.transfer_interfaces.map((item) => (item.code === "QC01-L1" ? { ...item, is_enabled: false } : item));
    const drawn = map.extractLayout(layout);
    assert.equal(drawn.areas.some((area) => area.code === "WATER"), false);
    assert.deepEqual(drawn.transferLanes.map((lane) => lane.code), ["BLOCK01-TL"]);
});

/* ---------- bounds and projection ---------- */

test("bounds fit the terminal, not just the CHEs", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const bounds = map.computeBounds(layout, CHES);
    assert.equal(bounds.source, "layout");
    const terminal = SNAPSHOT.layout.assets.find((asset) => asset.code === "TERMINAL").geometry.coordinates[0];
    assert.equal(bounds.minLon, Math.min(...terminal.map((p) => p[0])));
    assert.equal(bounds.maxLon, Math.max(...terminal.map((p) => p[0])));
    assert.equal(bounds.minLat, Math.min(...terminal.map((p) => p[1])));
    assert.equal(bounds.maxLat, Math.max(...terminal.map((p) => p[1])));
});

test("a CHE just outside the terminal is included; one far away is not allowed to shrink the map", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const base = map.computeBounds(layout, []);
    const nearby = { id: 9, name: "TT09", latitude: base.minLat - 20 / M_LAT, longitude: base.minLon };
    const near = map.computeBounds(layout, [nearby]);
    assert.ok(near.minLat < base.minLat, "the nearby CHE stays in view");
    const lost = { id: 10, name: "TT10", latitude: 0, longitude: 0 };
    assert.deepEqual(map.computeBounds(layout, [lost]), base);
});

test("without a layout the CHEs decide the bounds, as before POL-9", () => {
    const bounds = map.computeBounds(map.extractLayout(null), CHES);
    assert.equal(bounds.source, "equipment");
    assert.equal(bounds.minLon, Math.min(...CHES.map((che) => che.longitude)));
    assert.equal(bounds.maxLat, Math.max(...CHES.map((che) => che.latitude)));
    const empty = map.computeBounds(map.extractLayout(null), []);
    assert.equal(empty.source, "empty");
});

test("the projection keeps real proportions (cos(lat) scaling) and centres the terminal", () => {
    const layout = map.extractLayout(SNAPSHOT);
    const bounds = map.computeBounds(layout, []);
    const projection = map.createProjection(bounds, 800, 800, 0);
    const sw = projection.project([bounds.minLon, bounds.minLat]);
    const ne = projection.project([bounds.maxLon, bounds.maxLat]);
    const widthPx = ne.x - sw.x;
    const heightPx = sw.y - ne.y;
    const widthM = metres([bounds.minLon, bounds.minLat], [bounds.maxLon, bounds.minLat]);
    const heightM = metres([bounds.minLon, bounds.minLat], [bounds.minLon, bounds.maxLat]);
    // The terminal is about 400 m x 300 m: 4:3 on screen too, not stretched to the square canvas.
    assert.ok(Math.abs(widthM - 400) < 3 && Math.abs(heightM - 300) < 3, `${widthM} x ${heightM}`);
    assert.ok(Math.abs(widthPx / heightPx - widthM / heightM) < 0.01);
    assert.ok(Math.abs(widthPx - 800) < 0.5, "fills the width");
    assert.ok(Math.abs((sw.y + ne.y) / 2 - 400) < 0.5, "centred vertically");
    assert.ok(ne.y < sw.y, "north is up");
    const back = projection.unproject(sw.x, sw.y);
    assert.ok(Math.abs(back[0] - bounds.minLon) < 1e-9 && Math.abs(back[1] - bounds.minLat) < 1e-9);
});

/* ---------- icons, colours, hit-test ---------- */

test("CHE icons: STS/QC, RTG and TT by type code, then by name, else a fallback", () => {
    assert.equal(map.classifyChe("STS", "X"), "qc");
    assert.equal(map.classifyChe("qc", "X"), "qc");
    assert.equal(map.classifyChe("RTG", "X"), "rtg");
    assert.equal(map.classifyChe("RMG", "X"), "rtg");
    assert.equal(map.classifyChe("TT", "X"), "tt");
    assert.equal(map.classifyChe("AGV", "X"), "tt");
    assert.equal(map.classifyChe("CHE", "QC01"), "qc");
    assert.equal(map.classifyChe("", "RTG01"), "rtg");
    assert.equal(map.classifyChe(null, "TT02"), "tt");
    assert.equal(map.classifyChe("CHE", "FORK1"), "other");
    assert.equal(map.classifyChe("RS", "TT01"), "other", "a real type code wins over the name");
});

test("icon colour follows the current action group; stale wins; flags before the first poll", () => {
    assert.equal(map.cheState({ action_category: "work" }), "work");
    assert.equal(map.cheState({ action_category: "wait" }), "wait");
    assert.equal(map.cheState({ action_category: "idle", working: true }), "idle");
    assert.equal(map.cheState({ action_category: "alert" }), "alert");
    assert.equal(map.cheState({ action_category: "off" }), "off");
    assert.equal(map.cheState({ action_category: "work", stale: true }), "stale");
    assert.equal(map.cheState({ powered_on: false }), "off");
    assert.equal(map.cheState({ powered_on: true, working: true }), "work");
    assert.equal(map.cheState({ powered_on: true }), "idle");
    assert.equal(map.cheState({ action_category: "bogus", powered_on: true }), "idle");
    const fills = new Set(Object.values(map.STATE_STYLE).map((style) => style.fill));
    assert.equal(fills.size, 6, "every group has its own colour");
    assert.equal(map.cheColour({ action_category: "work" }), map.STATE_STYLE.work.fill);
});

test("hit-test picks the nearest CHE within its icon or a comfortable radius", () => {
    const points = [{ id: 1, x: 100, y: 100, r: 20 }, { id: 2, x: 130, y: 100, r: 8 }, { id: 3, x: 300, y: 300, r: 6 }];
    assert.equal(map.hitTest(points, 101, 99), 1);
    assert.equal(map.hitTest(points, 126, 100), 2, "nearest wins where icons overlap");
    assert.equal(map.hitTest(points, 312, 300), 3, "small icons still get the 16 px minimum");
    assert.equal(map.hitTest(points, 320, 300), null);
    assert.equal(map.hitTest([], 1, 1), null);
});

/* ---------- drawing ---------- */

class FakeContext {
    constructor() { this.calls = []; this.fillStyle = ""; this.strokeStyle = ""; this.font = ""; this.globalAlpha = 1; }
}
for (const name of ["clearRect", "fillRect", "strokeRect", "beginPath", "moveTo", "lineTo", "closePath", "arc", "fill",
    "stroke", "save", "restore", "translate", "rotate", "fillText", "strokeText", "setLineDash", "setTransform"]) {
    FakeContext.prototype[name] = function (...args) {
        this.calls.push([name, args, name === "fillText" || name === "fill" || name === "fillRect" ? this.fillStyle : undefined, name === "fillText" ? this.font : undefined]);
    };
}

test("drawScene draws the layout under the CHEs and returns hit points for every placed CHE", () => {
    const ctx = new FakeContext();
    const ches = CHES.map((item) => ({ ...item, action_category: item.id === 2 ? "wait" : "work" }));
    const { points } = map.drawScene(ctx, { width: 900, height: 600, layout: map.extractLayout(SNAPSHOT), ches, selectedId: 4 });
    const texts = ctx.calls.filter((call) => call[0] === "fillText").map((call) => call[1][0]);
    for (const expected of ["BLOCK01", "BERTH-01", "QC01-L1", "BLOCK01-TL", "1", "13", "QC01", "TT01", "TT02", "RTG01", "N"]) {
        assert.ok(texts.includes(expected), `label ${expected}`);
    }
    // Layout first, CHE names after it; the selected CHE drawn last (on top).
    assert.ok(texts.indexOf("BLOCK01") < texts.indexOf("QC01"));
    const names = texts.filter((value) => ["QC01", "TT01", "TT02", "RTG01"].includes(value));
    assert.equal(names[names.length - 1], "RTG01");
    assert.deepEqual(points.map((point) => point.id).sort(), [1, 2, 3, 4]);
    assert.deepEqual(Object.fromEntries(points.map((point) => [point.id, point.kind])), { 1: "qc", 2: "tt", 3: "tt", 4: "rtg" });
    assert.equal(points.find((point) => point.id === 2).state, "wait");
    // Each icon is turned to its heading (degrees from north, clockwise).
    const rotations = ctx.calls.filter((call) => call[0] === "rotate").map((call) => Math.round(call[1][0] * 180 / Math.PI));
    assert.deepEqual(rotations.sort((a, b) => a - b), [0, 90, 90, 90]);
    // The waiting TT01 is painted in the waiting colour.
    assert.ok(ctx.calls.some((call) => call[0] === "fillRect" && call[2] === map.STATE_STYLE.wait.fill));
    // CHEs are inside the canvas and hit-testable at their drawn spot.
    for (const point of points) {
        assert.ok(point.x > 0 && point.x < 900 && point.y > 0 && point.y < 600);
        assert.equal(map.hitTest(points, point.x + 2, point.y + 2), point.id);
    }
});

test("drawScene without a layout still draws and places the CHEs (fallback grid)", () => {
    const ctx = new FakeContext();
    const { points } = map.drawScene(ctx, { width: 600, height: 400, layout: map.extractLayout(null), ches: CHES, selectedId: null });
    assert.equal(points.length, 4);
    const texts = ctx.calls.filter((call) => call[0] === "fillText").map((call) => call[1][0]);
    assert.equal(texts.includes("BLOCK01"), false);
});

test("live updates tween positions and take the short way round for headings", () => {
    const before = [{ id: 1, latitude: 10, longitude: 20, rotation: 350 }];
    const after = [{ id: 1, latitude: 12, longitude: 22, rotation: 10 }, { id: 2, latitude: 1, longitude: 1, rotation: 0 }];
    const half = map.interpolate(before, after, 0.5);
    assert.equal(half[0].latitude, 11);
    assert.equal(half[0].longitude, 21);
    assert.ok(Math.abs(half[0].rotation - 0) < 1e-9 || Math.abs(half[0].rotation - 360) < 1e-9);
    assert.deepEqual(half[1], after[1], "a new CHE appears where it is");
    assert.deepEqual(map.interpolate(before, after, 1)[0], after[0]);
});

/* ---------- the page: createMap ---------- */

function fakePage({
    selected = 1, layout = [trimmed(SNAPSHOT)], ches = CHES, siteId = "", intervalMs, reducedMotion = false,
} = {}) {
    const listeners = {};
    const docListeners = {};
    const ctx = new FakeContext();
    const canvasListeners = {};
    const canvas = {
        width: 0, height: 0, style: {}, attrs: {},
        getContext: () => ctx,
        getBoundingClientRect: () => ({ left: 10, top: 20, width: 900, height: 600 }),
        addEventListener: (name, fn) => { canvasListeners[name] = fn; },
        setAttribute(name, value) { this.attrs[name] = value; },
    };
    const script = (value) => ({ textContent: JSON.stringify(value) });
    const elements = {
        "equipment-map": canvas,
        "equipment-map-data": script(ches),
        "equipment-layout-data": script(layout),
        "equipment-live-config": script(intervalMs === undefined ? { site_id: siteId } : { site_id: siteId, interval_ms: intervalMs }),
    };
    const rows = ches.map((item) => ({
        tagName: "TR", className: item.id === selected ? "selected" : "",
        getAttribute: () => String(item.id),
    }));
    const doc = {
        getElementById: (id) => elements[id] || null,
        querySelector: (selector) => (selector === "[data-role=\"inspector-live\"]" && selected
            ? { getAttribute: () => String(selected) } : null),
        querySelectorAll: () => rows,
        addEventListener: (name, fn) => { docListeners[name] = fn; },
        hidden: false,
    };
    const frames = [];
    let clock = 0;
    const navigations = [];
    const win = {
        devicePixelRatio: 2,
        addEventListener: (name, fn) => { listeners[name] = fn; },
        matchMedia: (query) => ({ matches: reducedMotion && query.includes("prefers-reduced-motion") }),
    };
    const handle = map.createMap(win, doc, {
        navigate: (url) => navigations.push(url),
        requestAnimationFrame: (fn) => frames.push(fn),
        now: () => clock,
    });
    return {
        handle, ctx, canvas, rows, navigations, frames, canvasListeners, docListeners, doc, win,
        tick(ms) { clock += ms; const pending = frames.splice(0); pending.forEach((fn) => fn()); },
    };
}

test("createMap draws at devicePixelRatio and marks the layout as drawn", () => {
    const page = fakePage();
    assert.equal(page.canvas.width, 1800);
    assert.equal(page.canvas.height, 1200);
    assert.deepEqual(page.ctx.calls.find((call) => call[0] === "setTransform")[1], [2, 0, 0, 2, 0, 0]);
    assert.equal(page.canvas.attrs["data-layout"], "drawn");
    assert.equal(page.canvas.attrs["data-che-count"], "4");
});

test("clicking a CHE on the canvas selects it like the list does (row highlight, then its inspector)", () => {
    const page = fakePage({ selected: 1, siteId: "7" });
    const target = page.handle.state.points.find((point) => point.id === 4);
    page.canvasListeners.click({ clientX: target.x + 10 + 3, clientY: target.y + 20 - 2 });
    assert.equal(page.handle.state.selectedId, 4);
    assert.deepEqual(page.rows.map((row) => row.className), ["", "", "", "selected"]);
    assert.deepEqual(page.navigations, ["?site_id=7&equipment=4"]);
    // Clicking empty ground does nothing.
    page.canvasListeners.click({ clientX: 12, clientY: 22 });
    assert.equal(page.navigations.length, 1);
});

test("hovering a CHE shows a pointer and its name", () => {
    const page = fakePage();
    const target = page.handle.state.points.find((point) => point.id === 2);
    page.canvasListeners.mousemove({ clientX: target.x + 10, clientY: target.y + 20 });
    assert.equal(page.canvas.style.cursor, "pointer");
    assert.equal(page.canvas.attrs.title, "TT01");
    page.canvasListeners.mousemove({ clientX: 12, clientY: 22 });
    assert.equal(page.canvas.style.cursor, "default");
});

test("a live poll moves and recolours CHEs on the canvas without losing the layout or the selection", () => {
    const page = fakePage({ selected: 2 });
    const before = page.handle.state.points.find((point) => point.id === 2);
    const moved = CHES.map((item) => (item.id === 2
        ? { ...item, longitude: item.longitude + 0.0005, rotation: 180, action_category: "alert" }
        : item));
    page.docListeners["oes:equipment-live"]({ detail: { items: moved } });
    page.tick(1000);
    const after = page.handle.state.points.find((point) => point.id === 2);
    assert.ok(after.x > before.x + 20, `moved east on screen: ${before.x} -> ${after.x}`);
    assert.equal(after.state, "alert");
    assert.equal(page.handle.state.selectedId, 2, "selection kept");
    assert.equal(page.canvas.attrs["data-layout"], "drawn", "layout kept");
    assert.equal(page.handle.state.tween, null, "tween finished");
    assert.equal(page.navigations.length, 0, "a live update never navigates");
    // Hit-testing follows the new spot.
    assert.equal(map.hitTest(page.handle.state.points, after.x, after.y), 2);
});

/* ---------- glide between polls ---------- */

const eastOf = (item, metresEast, extra = {}) => ({
    ...item, longitude: item.longitude + metresEast / (M_LON * Math.cos(item.latitude * Math.PI / 180)), ...extra,
});
const TT = (items = CHES) => items.find((item) => item.id === 2);
const withTT = (change) => CHES.map((item) => (item.id === 2 ? change(item) : item));
const push = (page, items, extra = {}) => page.docListeners["oes:equipment-live"]({ detail: { items, ...extra } });
const drawnTT = (page) => (page.handle.state.drawn || page.handle.state.ches).find((item) => item.id === 2);
const progress = (page, item, target) => (drawnTT(page).longitude - item.longitude) / (target.longitude - item.longitude);

test("interpolation: position by ratio, heading the short way round (350 to 10 passes through 0)", () => {
    const before = [{ id: 1, latitude: 10, longitude: 20, rotation: 350 }];
    const after = [{ id: 1, latitude: 12, longitude: 22, rotation: 10 }];
    const at = (ratio) => map.interpolate(before, after, ratio)[0];
    assert.equal(at(0.25).latitude, 10.5);
    assert.equal(at(0.25).longitude, 20.5);
    assert.ok(Math.abs(at(0.25).rotation - 355) < 1e-9);
    assert.ok(Math.abs(at(0.5).rotation % 360) < 1e-9, "halfway is north");
    assert.ok(Math.abs(at(0.75).rotation - 5) < 1e-9);
    assert.equal(at(1).rotation, 10);
    const back = map.interpolate(after, before, 0.25)[0];
    assert.ok(Math.abs(back.rotation - 5) < 1e-9, "10 to 350 turns 20 degrees, not 340");
    assert.equal(map.interpolate(before, after, -1)[0].latitude, 10, "ratio is clamped");
    assert.equal(map.interpolate(before, after, 7)[0].latitude, 12);
});

test("the jump threshold: a speed ceiling per machine kind times a time-scale headroom times the poll interval", () => {
    assert.deepEqual({ ...map.GLIDE_SPEED_CEILING_MPS }, { qc: 4, rtg: 4, tt: 10, other: 10 });
    assert.equal(map.GLIDE_TIME_SCALE_HEADROOM, 5);
    assert.equal(map.maxGlideStepM("tt", 2000), 100);
    assert.equal(map.maxGlideStepM("rtg", 2000), 40);
    assert.equal(map.maxGlideStepM("qc", 2000), 40);
    assert.equal(map.maxGlideStepM("tt", 1000), 50, "it follows the interval");
    const items = [
        { id: 1, type: "STS", name: "QC01", latitude: 18, longitude: -102 },
        { id: 2, type: "TT", name: "TT01", latitude: 18, longitude: -102 },
        { id: 3, type: "RTG", name: "RTG01", latitude: 18, longitude: -102 },
    ];
    const moved = (metres) => items.map((item) => eastOf(item, metres));
    assert.deepEqual([...map.glideSnapIds(items, moved(39), 2000)], [], "39 m is under the QC/RTG limit");
    assert.deepEqual([...map.glideSnapIds(items, moved(41), 2000)].sort(), [1, 3], "41 m is a QC/RTG skip");
    assert.deepEqual([...map.glideSnapIds(items, moved(99), 2000)].sort(), [1, 3]);
    assert.deepEqual([...map.glideSnapIds(items, moved(101), 2000)].sort(), [1, 2, 3], "a TT over 100 m");
    assert.deepEqual([...map.glideSnapIds(items, [{ id: 9, type: "TT", latitude: 1, longitude: 1 }], 2000)], [], "a new CHE is not a jump");
    assert.equal(map.interpolate(items, moved(101), 0.5, new Set([2]))[1].longitude, moved(101)[1].longitude);
});

test("a 4 m/s QC or RTG still glides at the ×5 limit (40 m in 2 s); a step above it jumps", () => {
    // Headless sim (testing server): SIMULATOR_DEFAULT_SPEED_MPS = 4. The time-scale headroom is
    // exactly ×5: 4 m/s × 5 × 2 s = 40 m. The check is a strict greater-than, so 40 m still
    // glides when the gap used for the limit is the same 2 s. A 39 m step (1 m under, so lon/lat
    // rounding cannot trip the check) must still glide; 41 m must jump. There is no margin above ×5.
    const intervalMs = 2000;
    const atX5 = 4 * map.GLIDE_TIME_SCALE_HEADROOM * (intervalMs / 1000);
    assert.equal(atX5, 40);
    assert.equal(map.maxGlideStepM("qc", intervalMs), 40);
    assert.equal(map.maxGlideStepM("rtg", intervalMs), 40);
    const under = atX5 - 1;
    const over = atX5 + 1;

    const startQc = CHES.find((item) => item.name === "QC01");
    const startRtg = CHES.find((item) => item.name === "RTG01");
    const page = fakePage({ intervalMs });
    const atLimit = CHES.map((item) => (
        item.id === startQc.id || item.id === startRtg.id ? eastOf(item, under) : item
    ));
    push(page, atLimit);
    assert.ok(page.handle.state.tween, "gliding at the x5 step");
    assert.equal(page.handle.state.drawn.find((item) => item.id === startQc.id).longitude, startQc.longitude, "QC starts from where it was drawn");
    assert.equal(page.handle.state.drawn.find((item) => item.id === startRtg.id).longitude, startRtg.longitude, "RTG starts from where it was drawn");
    page.tick(1000);
    assert.ok(page.handle.state.drawn.find((item) => item.id === startQc.id).longitude > startQc.longitude, "QC mid-glide");
    assert.ok(page.handle.state.drawn.find((item) => item.id === startRtg.id).longitude > startRtg.longitude, "RTG mid-glide");
    page.tick(1000);
    assert.equal(page.handle.state.tween, null);
    assert.equal(page.handle.state.ches.find((item) => item.id === startQc.id).longitude, eastOf(startQc, under).longitude);
    assert.equal(page.handle.state.ches.find((item) => item.id === startRtg.id).longitude, eastOf(startRtg, under).longitude);

    const jump = fakePage({ intervalMs });
    const overLimit = CHES.map((item) => (
        item.id === startQc.id || item.id === startRtg.id ? eastOf(item, over) : item
    ));
    push(jump, overLimit);
    assert.equal(jump.handle.state.drawn.find((item) => item.id === startQc.id).longitude, eastOf(startQc, over).longitude, "QC jumps");
    assert.equal(jump.handle.state.drawn.find((item) => item.id === startRtg.id).longitude, eastOf(startRtg, over).longitude, "RTG jumps");
    const startTt = TT();
    assert.equal(jump.handle.state.drawn.find((item) => item.id === startTt.id).longitude, startTt.longitude, "an unmoved TT is not jumped");
});

test("a live poll glides each machine over one poll interval, read from the live config", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    const target = eastOf(start, 20, { rotation: 10 });
    assert.equal(start.rotation, 90);
    push(page, withTT(() => target));
    assert.equal(page.handle.state.tween.duration, 2000);
    assert.ok(Math.abs(progress(page, start, target)) < 1e-9, "starts where it was drawn");
    page.tick(500);
    assert.ok(Math.abs(progress(page, start, target) - 0.25) < 1e-6, "a quarter of the way");
    page.tick(500);
    assert.ok(Math.abs(progress(page, start, target) - 0.5) < 1e-6, "halfway at 1 s");
    assert.ok(Math.abs(drawnTT(page).rotation - 50) < 1e-6, "heading 90 to 10 turns the short way");
    page.tick(1000);
    assert.equal(page.handle.state.tween, null);
    assert.equal(page.handle.state.drawn, null);
    assert.equal(page.handle.state.ches.find((item) => item.id === 2).longitude, target.longitude);
    // The duration is the config's interval, not a copy: a 3 s poll glides over 3 s.
    const slow = fakePage({ intervalMs: 3000 });
    push(slow, withTT(() => target));
    slow.tick(2000);
    assert.ok(Math.abs(progress(slow, start, target) - 2 / 3) < 1e-6);
    // Without the config the live script's INTERVAL_MS is the source; with neither, markers snap.
    const live = fakePage();
    live.win.EquipmentConsoleLive = { INTERVAL_MS: 1000 };
    push(live, withTT(() => target));
    assert.equal(live.handle.state.tween.duration, 1000);
    const none = fakePage();
    push(none, withTT(() => target));
    assert.equal(none.handle.state.tween, null);
    assert.equal(drawnTT(none).longitude, target.longitude);
});

test("a newer point mid-glide retargets from where the marker is drawn: no snap back", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    const first = eastOf(start, 20);
    push(page, withTT(() => first));
    page.tick(1000);
    const drawn = drawnTT(page).longitude;
    assert.ok(drawn > start.longitude && drawn < first.longitude);
    const second = eastOf(start, 36);
    push(page, withTT(() => second));
    assert.equal(drawnTT(page).longitude, drawn, "no jump at the moment of the new point");
    assert.equal(page.frames.length, 1, "one frame loop, however many polls");
    page.tick(1000);
    assert.ok(Math.abs(drawnTT(page).longitude - (drawn + second.longitude) / 2) < 1e-12, "halfway from there to the new point");
    page.tick(1000);
    assert.equal(page.handle.state.drawn, null);
    assert.equal(page.handle.state.ches.find((item) => item.id === 2).longitude, second.longitude);
});

test("an implausibly large step jumps instead of gliding; the others still glide", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    const skipped = eastOf(start, 150);
    const other = CHES.find((item) => item.id === 3);
    const otherTarget = eastOf(other, 6);
    push(page, CHES.map((item) => (item.id === 2 ? skipped : (item.id === 3 ? otherTarget : item))));
    assert.equal(drawnTT(page).longitude, skipped.longitude, "the TT is at its new point at once");
    const drawnOther = page.handle.state.drawn.find((item) => item.id === 3);
    assert.equal(drawnOther.longitude, other.longitude, "TT02, a plausible step, starts its glide");
    page.tick(1000);
    assert.equal(drawnTT(page).longitude, skipped.longitude, "still there");
    assert.ok(page.handle.state.drawn.find((item) => item.id === 3).longitude > other.longitude);
    // The step is judged against the last reported point, so a glide that was in flight cannot hide a skip.
    const mid = fakePage({ intervalMs: 2000 });
    push(mid, withTT(() => eastOf(start, 40)));
    mid.tick(1000);
    push(mid, withTT(() => eastOf(start, 40 + 150)));
    assert.equal(drawnTT(mid).longitude, eastOf(start, 190).longitude);
});

test("reduced motion: markers snap to the new point", () => {
    const page = fakePage({ intervalMs: 2000, reducedMotion: true });
    const target = eastOf(TT(), 15, { rotation: 90 });
    push(page, withTT(() => target));
    assert.equal(page.handle.state.tween, null);
    assert.equal(page.handle.state.drawn, null);
    assert.equal(page.frames.length, 0, "no animation frame is requested");
    const point = page.handle.state.points.find((item) => item.id === 2);
    const expected = map.drawScene(new FakeContext(), {
        width: 900, height: 600, layout: map.extractLayout(trimmed(SNAPSHOT)), ches: withTT(() => target), selectedId: 1,
    }).points.find((item) => item.id === 2);
    assert.ok(Math.abs(point.x - expected.x) < 1e-6 && Math.abs(point.y - expected.y) < 1e-6);
});

test("a hidden tab does not glide, and the return snaps to the newest point", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => eastOf(start, 10)));
    page.tick(500);
    assert.ok(page.handle.state.tween, "gliding");
    // The tab is hidden: the glide stops where the data is.
    page.doc.hidden = true;
    page.docListeners.visibilitychange();
    assert.equal(page.handle.state.tween, null);
    assert.equal(drawnTT(page).longitude, eastOf(start, 10).longitude);
    page.tick(5000);
    assert.equal(page.frames.length, 0);
    // An update that lands while hidden is not animated.
    push(page, withTT(() => eastOf(start, 12)));
    assert.equal(page.handle.state.tween, null);
    // Back on the tab: nothing is in flight, and the first poll after the return snaps even for a small step.
    page.doc.hidden = false;
    page.docListeners.visibilitychange();
    assert.equal(page.handle.state.tween, null);
    assert.equal(page.handle.state.snapNext, true);
    push(page, withTT(() => eastOf(start, 18)));
    assert.equal(page.handle.state.tween, null, "the return snaps");
    assert.equal(drawnTT(page).longitude, eastOf(start, 18).longitude);
    // Then gliding is back.
    push(page, withTT(() => eastOf(start, 26)));
    assert.ok(page.handle.state.tween);
});

test("new markers appear in place and removed ones go at once", () => {
    const page = fakePage({ intervalMs: 2000 });
    const fresh = { id: 9, name: "TT09", type: "TT", latitude: TT().latitude, longitude: eastOf(TT(), 30).longitude, rotation: 0, powered_on: true };
    push(page, [...withTT((item) => eastOf(item, 5)), fresh]);
    assert.equal(page.canvas.attrs["data-che-count"], "5");
    assert.deepEqual(page.handle.state.drawn.find((item) => item.id === 9), fresh, "drawn at its own point, not glided in");
    page.tick(500);
    push(page, CHES.filter((item) => item.id !== 1));
    assert.equal(page.canvas.attrs["data-che-count"], "3", "QC01 is gone immediately");
});

test("the glide takes its interval from the live config: no second copy of the poll interval in the script", () => {
    const source = fs.readFileSync(path.join(__dirname, "equipment_console_layout.js"), "utf8");
    assert.equal(/(?:INTERVAL|TWEEN|GLIDE)_MS\s*=|duration\s*[:=]\s*\d/.test(source), false, "no hard-coded glide time");
    assert.ok(source.includes("config.interval_ms"), "the live config's interval is the source");
});

test("elapsed-time clamps: zero, negative or tiny gaps fall back to the nominal interval; huge gaps are capped", () => {
    assert.equal(map.GLIDE_ELAPSED_MIN_MS, 250);
    assert.equal(map.GLIDE_ELAPSED_MAX_MS, 12000);
    assert.equal(map.clampElapsed(null, 2000), 2000);
    assert.equal(map.clampElapsed(undefined, 2000), 2000);
    assert.equal(map.clampElapsed(NaN, 2000), 2000);
    assert.equal(map.clampElapsed(0, 2000), 2000);
    assert.equal(map.clampElapsed(-500, 2000), 2000);
    assert.equal(map.clampElapsed(249, 2000), 2000, "below MIN is not a real gap");
    assert.equal(map.clampElapsed(250, 2000), 250);
    assert.equal(map.clampElapsed(2021, 2000), 2021, "a slightly late poll keeps its real gap");
    assert.equal(map.clampElapsed(12000, 2000), 12000);
    assert.equal(map.clampElapsed(60000, 2000), 12000, "a minute is capped");
    assert.equal(map.clampElapsed(0, 0), map.GLIDE_ELAPSED_MIN_MS, "no usable nominal either");
});

test("a jump is judged against the actual gap, preferring the payload's generated_at", () => {
    const start = TT();
    // 130 m is a jump at the nominal 2 s (TT limit 100 m) but a glide at 3 s (limit 150 m).
    const page = fakePage({ intervalMs: 2000 });
    push(page, withTT(() => start), { generated_at: "2026-12-07T10:00:00.000Z" });
    page.tick(2000);
    push(page, withTT(() => eastOf(start, 130)), { generated_at: "2026-12-07T10:00:03.000Z" });
    assert.equal(page.handle.state.tween.elapsed, 3000, "generated_at delta is 3 s");
    assert.deepEqual([...page.handle.state.tween.snapIds], [], "130 m in 3 s still glides");
    assert.equal(drawnTT(page).longitude, start.longitude, "starts from where it was drawn");

    // The local clock barely moved; generated_at still wins.
    const prefer = fakePage({ intervalMs: 2000 });
    push(prefer, withTT(() => start), { generated_at: "2026-12-07T10:00:00.000Z" });
    prefer.tick(50);
    push(prefer, withTT(() => eastOf(start, 130)), { generated_at: "2026-12-07T10:00:03.000Z" });
    assert.equal(prefer.handle.state.tween.elapsed, 3000, "payload time beats the 50 ms clock");
    assert.deepEqual([...prefer.handle.state.tween.snapIds], []);

    // No payload time: the clock between events is the source.
    const clock = fakePage({ intervalMs: 2000 });
    push(clock, withTT(() => start));
    clock.tick(3000);
    push(clock, withTT(() => eastOf(start, 130)));
    assert.equal(clock.handle.state.tween.elapsed, 3000);
    assert.deepEqual([...clock.handle.state.tween.snapIds], []);

    // A 2 s payload gap: the same 130 m jumps.
    const tight = fakePage({ intervalMs: 2000 });
    push(tight, withTT(() => start), { generated_at: "2026-12-07T10:00:00.000Z" });
    tight.tick(2000);
    push(tight, withTT(() => eastOf(start, 130)), { generated_at: "2026-12-07T10:00:02.000Z" });
    assert.equal(tight.handle.state.tween.elapsed, 2000);
    assert.equal(drawnTT(tight).longitude, eastOf(start, 130).longitude, "130 m in 2 s jumps");

    // A backwards or identical generated_at is unusable: fall back to the nominal 2 s, so 130 m jumps.
    const bad = fakePage({ intervalMs: 2000 });
    push(bad, withTT(() => start), { generated_at: "2026-12-07T10:00:03.000Z" });
    bad.tick(2000);
    push(bad, withTT(() => eastOf(start, 130)), { generated_at: "2026-12-07T10:00:00.000Z" });
    assert.equal(bad.handle.state.tween.elapsed, 2000);
    assert.equal(drawnTT(bad).longitude, eastOf(start, 130).longitude);

    // The poller's ~2.02 s overshoot: a 4 m/s QC at ×5 moves 40.4 m and must still glide.
    const qc = CHES.find((item) => item.name === "QC01");
    const late = fakePage({ intervalMs: 2000 });
    const gap = 2020;
    const step = 4 * 5 * (gap / 1000); // 40.4 m
    push(late, CHES, { generated_at: "2026-12-07T10:00:00.000Z" });
    late.tick(gap);
    push(late, CHES.map((item) => (item.id === qc.id ? eastOf(item, step) : item)), { generated_at: "2026-12-07T10:00:02.020Z" });
    assert.equal(late.handle.state.tween.elapsed, 2020);
    assert.deepEqual([...late.handle.state.tween.snapIds], [], "40.4 m in 2.020 s is exactly ×5 against the real gap");
    assert.equal(late.handle.state.drawn.find((item) => item.id === qc.id).longitude, qc.longitude);
});

/* ---------- D-124: smooth movement setting, measured interval, stale gap ---------- */

test("D-124: the glide lasts the measured poll interval when the poll is late, never less than the configured one", () => {
    assert.equal(map.glideSpan(null, 2000), 2000, "no measured gap: the configured interval");
    assert.equal(map.glideSpan(1000, 2000), 2000, "an early update keeps the configured interval");
    assert.equal(map.glideSpan(2000, 2000), 2000);
    assert.equal(map.glideSpan(2021, 2000), 2021, "a slightly late poll stretches the glide to its real gap");
    assert.equal(map.glideSpan(4500, 2000), 4500);
    assert.equal(map.glideSpan(9000, 2000), 5000, "capped at the stale limit, 2.5 x 2 s");
    assert.equal(map.glideSpan(100, 2000), 2000, "a tiny gap is not a real interval");
    assert.equal(map.glideSpan(-3000, 2000), 2000, "a backwards stamp");
    assert.equal(map.glideSpan(3100, 3000), 3100, "follows a 3 s poll");

    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    page.tick(2000);
    const target = eastOf(start, 20);
    push(page, withTT(() => target), { generated_at: "2026-12-14T10:00:02.400Z" });
    assert.equal(page.handle.state.tween.duration, 2400, "2.4 s gap: glide over 2.4 s");
    page.tick(1200);
    assert.ok(Math.abs(progress(page, start, target) - 0.5) < 1e-6, "halfway at 1.2 s");
    page.tick(1200);
    assert.equal(page.handle.state.tween, null, "arrives at 2.4 s, when the next poll is due");
    assert.equal(drawnTT(page).longitude, target.longitude);
});

test("D-124: a stale or missing update (gap over 2.5 x the poll interval) snaps every marker", () => {
    assert.equal(map.GLIDE_STALE_GAP_FACTOR, 2.5);
    assert.equal(map.isStaleGap(5000, 2000), false, "exactly 2.5 x is not stale");
    assert.equal(map.isStaleGap(5001, 2000), true);
    assert.equal(map.isStaleGap(null, 2000), false, "no previous update");
    assert.equal(map.isStaleGap(7501, 3000), true, "follows a 3 s poll");

    const start = TT();
    // 5.5 s since the last payload: a small step that would glide, but the update is stale.
    const stale = fakePage({ intervalMs: 2000 });
    push(stale, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    stale.tick(2000);
    push(stale, withTT(() => eastOf(start, 6)), { generated_at: "2026-12-14T10:00:05.500Z" });
    assert.equal(stale.handle.state.tween, null, "stale: no glide");
    assert.equal(drawnTT(stale).longitude, eastOf(start, 6).longitude, "at the new point at once");
    // The next normal poll glides again.
    stale.tick(2000);
    push(stale, withTT(() => eastOf(start, 12)), { generated_at: "2026-12-14T10:00:07.500Z" });
    assert.ok(stale.handle.state.tween, "gliding resumes");
    assert.equal(drawnTT(stale).longitude, eastOf(start, 6).longitude, "starts from where it was drawn");

    // Exactly 5 s still glides.
    const edge = fakePage({ intervalMs: 2000 });
    push(edge, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    edge.tick(2000);
    push(edge, withTT(() => eastOf(start, 6)), { generated_at: "2026-12-14T10:00:05.000Z" });
    assert.ok(edge.handle.state.tween, "5 s is not stale");
    assert.equal(edge.handle.state.tween.duration, 5000);

    // No payload time: the clock between events decides.
    const clock = fakePage({ intervalMs: 2000 });
    push(clock, withTT(() => start));
    clock.tick(6000);
    push(clock, withTT(() => eastOf(start, 6)));
    assert.equal(clock.handle.state.tween, null, "6 s on the clock is stale");
    assert.equal(drawnTT(clock).longitude, eastOf(start, 6).longitude);
});

test("D-124: smooth_movement false in the live config gives the old instant behaviour; true or missing glides", () => {
    const start = TT();
    for (const [value, glides] of [[false, false], [true, true], [undefined, true]]) {
        const page = fakePage({ intervalMs: 2000 });
        const config = page.doc.getElementById("equipment-live-config");
        const parsed = JSON.parse(config.textContent);
        if (value !== undefined) parsed.smooth_movement = value;
        config.textContent = JSON.stringify(parsed);
        // The map reads the config once, when it starts.
        const fresh = map.createMap(page.win, page.doc, {
            navigate() {}, requestAnimationFrame: (fn) => page.frames.push(fn), now: () => 0,
        });
        page.docListeners["oes:equipment-live"]({ detail: { items: withTT(() => eastOf(start, 12)) } });
        const drawn = (fresh.state.drawn || fresh.state.ches).find((item) => item.id === 2).longitude;
        if (glides) {
            assert.ok(fresh.state.tween, "smooth_movement " + value + ": glides");
            assert.equal(drawn, start.longitude, "starts from where it was drawn");
        } else {
            assert.equal(fresh.state.tween, null, "smooth_movement false: snaps");
            assert.equal(fresh.state.drawn, null);
            assert.equal(drawn, eastOf(start, 12).longitude, "at the new point at once");
            assert.equal(page.frames.length, 0, "no animation frame");
        }
    }
});

test("D-124: clicking a marker while it glides selects it at its drawn spot", () => {
    const page = fakePage({ selected: 1, siteId: "7", intervalMs: 2000 });
    const start = TT();
    const before = page.handle.state.points.find((point) => point.id === 2);
    push(page, withTT(() => eastOf(start, 30)));
    page.tick(1000);
    const mid = page.handle.state.points.find((point) => point.id === 2);
    assert.ok(page.handle.state.tween, "still gliding");
    assert.ok(mid.x > before.x + 5, "moved part of the way");
    page.canvasListeners.click({ clientX: mid.x + 10, clientY: mid.y + 20 });
    assert.equal(page.handle.state.selectedId, 2, "the moving marker was hit");
    assert.deepEqual(page.navigations, ["?site_id=7&equipment=2"]);
    // Its old spot, far behind by the end of the glide, no longer selects it.
    const old = fakePage({ selected: 1, siteId: "7", intervalMs: 2000 });
    push(old, withTT(() => eastOf(start, 30)));
    old.tick(1900);
    old.canvasListeners.click({ clientX: before.x + 10, clientY: before.y + 20 });
    assert.notEqual(old.handle.state.selectedId, 2, "the spot it left does not select it");
});

/* ---------- D-124 follow-up: 304 polls are heartbeats ---------- */

const unchanged = (page) => page.docListeners["oes:equipment-live-unchanged"]();

test("D-124: an idle machine, then a run of 304 polls, then a move: it glides", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    page.tick(2000);
    // Four 304 no-change polls, ~2 s apart: the server confirms nothing changed.
    for (let i = 0; i < 4; i += 1) {
        unchanged(page);
        assert.equal(page.handle.state.tween, null, "a 304 starts no glide");
        page.tick(2025);
    }
    const drawnBefore = page.handle.state.points.find((point) => point.id === 2);
    unchanged(page);
    assert.deepEqual(page.handle.state.points.find((point) => point.id === 2), drawnBefore, "a 304 does not redraw");
    page.tick(2030);
    // ~10 s after the last payload, TT01 starts moving: 6 m.
    const target = eastOf(start, 6);
    push(page, withTT(() => target), { generated_at: "2026-12-14T10:00:10.100Z" });
    assert.ok(page.handle.state.tween, "glides on its first move after idling");
    assert.equal(page.handle.state.tween.duration, 2030, "glide length from the last heartbeat, ~2 s");
    assert.equal(drawnTT(page).longitude, start.longitude, "starts from where it was drawn");
    page.tick(1000);
    assert.ok(drawnTT(page).longitude > start.longitude && drawnTT(page).longitude < target.longitude, "mid-glide");
});

test("D-124: a failed or missing poll gap over 5 s, then a move: it snaps", () => {
    const start = TT();
    // No successful poll (no payload, no 304) for 6 s.
    const failed = fakePage({ intervalMs: 2000 });
    push(failed, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    failed.tick(6000);
    push(failed, withTT(() => eastOf(start, 6)), { generated_at: "2026-12-14T10:00:06.000Z" });
    assert.equal(failed.handle.state.tween, null, "snaps");
    assert.equal(drawnTT(failed).longitude, eastOf(start, 6).longitude, "at the new point at once");

    // Heartbeats, then polls fail for 6 s: still a real gap, so it snaps.
    const later = fakePage({ intervalMs: 2000 });
    push(later, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    later.tick(2000);
    unchanged(later);
    later.tick(6000);
    push(later, withTT(() => eastOf(start, 6)), { generated_at: "2026-12-14T10:00:08.000Z" });
    assert.equal(later.handle.state.tween, null, "6 s since the last heartbeat: snaps");
    assert.equal(drawnTT(later).longitude, eastOf(start, 6).longitude);

    // A heartbeat does not hide a real skip: a 150 m step 2 s after a 304 still jumps.
    const skip = fakePage({ intervalMs: 2000 });
    push(skip, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    skip.tick(2000);
    unchanged(skip);
    skip.tick(2000);
    push(skip, withTT(() => eastOf(start, 150)), { generated_at: "2026-12-14T10:00:30.000Z" });
    assert.equal(drawnTT(skip).longitude, eastOf(start, 150).longitude, "150 m in ~2 s jumps");
});

test("D-124: a 304 heartbeat while the tab is hidden is ignored", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => start), { generated_at: "2026-12-14T10:00:00.000Z" });
    page.tick(2000);
    page.doc.hidden = true;
    page.docListeners.visibilitychange();
    page.tick(1500);
    unchanged(page);
    assert.equal(page.handle.state.heartbeatNow, null, "a 304 while hidden does not record a heartbeat");
    // Returning to the tab and getting a 304 records a heartbeat normally.
    page.doc.hidden = false;
    page.docListeners.visibilitychange();
    page.tick(1500);
    unchanged(page);
    assert.equal(page.handle.state.heartbeatNow, 5000, "a 304 while visible records the heartbeat");
});

test("D-124: an update during a short hidden spell (1-2 s) snaps rather than starting a glide", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => eastOf(start, 6)), { generated_at: "2026-12-14T10:00:00.000Z" });
    page.tick(500);
    assert.ok(page.handle.state.tween, "gliding while visible");
    page.doc.hidden = true;
    page.docListeners.visibilitychange();
    assert.equal(page.handle.state.tween, null, "hiding settles the glide");
    // Short hidden spell (1.5 s): total gap is 2 s, well below the 5 s stale-gap threshold.
    page.tick(1500);
    assert.equal(page.frames.length, 0);
    const target = eastOf(start, 12);
    push(page, withTT(() => target), { generated_at: "2026-12-14T10:00:02.000Z" });
    assert.equal(page.handle.state.tween, null, "snaps while hidden even when the gap is not stale");
    assert.equal(page.handle.state.drawn, null);
    assert.equal(drawnTT(page).longitude, target.longitude, "at the new point at once");
    assert.equal(page.frames.length, 0, "no animation frame while hidden");
});

/* ---------- QA proposals (PR #129 review) ---------- */

test("QA: the jump limit is exact to the millimetre, per kind, with the config interval", () => {
    const items = [
        { id: 1, type: "STS", name: "QC01", latitude: 18, longitude: -102 },
        { id: 2, type: "TT", name: "TT01", latitude: 18, longitude: -102 },
        { id: 3, type: "RTG", name: "RTG01", latitude: 18, longitude: -102 },
    ];
    const moved = (metres) => items.map((item) => eastOf(item, metres));
    const snapped = (metres, interval = 2000) => [...map.glideSnapIds(items, moved(metres), interval)].sort();
    assert.deepEqual(snapped(39.999), []);
    assert.deepEqual(snapped(40.001), [1, 3]);
    assert.deepEqual(snapped(99.999), [1, 3]);
    assert.deepEqual(snapped(100.001), [1, 2, 3]);
    assert.deepEqual(snapped(149.999, 3000), [1, 3], "at a 3 s poll the TT limit is 150 m, the cranes' 60 m");
    assert.deepEqual(snapped(150.001, 3000), [1, 2, 3]);
});

test("QA: the jump limit follows the interval the page was given (3 s poll: TT 150 m)", () => {
    const page = fakePage({ intervalMs: 3000 });
    const start = TT();
    push(page, withTT(() => eastOf(start, 130)));
    assert.deepEqual([...page.handle.state.tween.snapIds], [], "130 m at a 3 s poll is a glide");
    assert.equal(drawnTT(page).longitude, start.longitude, "starts from where it was drawn");
});

test("QA: a bare CHE type is classified by name for the jump limit", () => {
    const bare = (name) => [{ id: 1, type: "CHE", name, latitude: 18, longitude: -102 }];
    assert.deepEqual([...map.glideSnapIds(bare("QC07"), bare("QC07").map((i) => eastOf(i, 60)), 2000)], [1], "QC by name: 60 m jumps");
    assert.deepEqual([...map.glideSnapIds(bare("AGV3"), bare("AGV3").map((i) => eastOf(i, 60)), 2000)], [], "TT by name: 60 m glides");
    assert.deepEqual([...map.glideSnapIds(bare("RS01"), bare("RS01").map((i) => eastOf(i, 60)), 2000)], [], "other: 60 m glides");
});

test("QA: the jump is judged against the last reported point, not where the marker is drawn", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => eastOf(start, 40)));
    page.tick(1000);
    // Marker drawn ~20 m east. The new report is 105 m from the last report but only ~85 m from the drawn marker.
    push(page, withTT(() => eastOf(start, -65)));
    assert.equal(drawnTT(page).longitude, eastOf(start, -65).longitude, "a 105 m step from the last report is a jump");
});

test("QA: the reduced-motion query is the exact media query; turning it on mid-glide stops the glide", () => {
    const page = fakePage({ intervalMs: 2000 });
    const asked = [];
    page.win.matchMedia = (query) => { asked.push(query); return { matches: query === "(prefers-reduced-motion: reduce)" }; };
    const start = TT();
    push(page, withTT(() => eastOf(start, 10)));
    assert.deepEqual(asked, ["(prefers-reduced-motion: reduce)"]);
    assert.equal(page.handle.state.tween, null, "snapped");
    // Mid-glide with motion allowed, then the user turns reduced motion on.
    const mid = fakePage({ intervalMs: 2000 });
    push(mid, withTT(() => eastOf(start, 10)));
    mid.tick(500);
    assert.ok(mid.handle.state.tween);
    mid.win.matchMedia = () => ({ matches: true });
    push(mid, withTT(() => eastOf(start, 18)));
    assert.equal(mid.handle.state.tween, null);
    assert.equal(mid.handle.state.drawn, null, "no stale glide state is left behind");
    mid.tick(500);
    assert.equal(drawnTT(mid).longitude, eastOf(start, 18).longitude);
});

test("QA: coming back to the tab redraws at once (no stale marker until the next poll)", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    push(page, withTT(() => eastOf(start, 10)));
    page.tick(500);
    page.doc.hidden = true;
    page.docListeners.visibilitychange();
    const before = page.handle.state.points;
    page.doc.hidden = false;
    page.docListeners.visibilitychange();
    assert.notEqual(page.handle.state.points, before, "render ran on the return");
});

test("QA: a machine with a missing or NaN position is drawn where it is and does not poison the glide", () => {
    const page = fakePage({ intervalMs: 2000 });
    const start = TT();
    const bad = withTT((item) => ({ ...item, latitude: NaN }));
    push(page, bad);
    const drawn = page.handle.state.drawn.find((item) => item.id === 2);
    assert.ok(!Number.isFinite(drawn.latitude) || drawn.latitude === start.latitude, "no invented position");
    push(page, withTT(() => eastOf(start, 6)));
    page.tick(1000);
    assert.ok(Number.isFinite(drawnTT(page).longitude) && Number.isFinite(drawnTT(page).latitude), "recovers with finite numbers");
    push(page, withTT((item) => ({ ...item, longitude: undefined, latitude: undefined })));
    assert.ok(page.handle.state.points.every((point) => Number.isFinite(point.x) && Number.isFinite(point.y)), "every drawn point is finite");
});

test("createMap without a canvas or with junk JSON does not throw", () => {
    assert.equal(map.createMap({}, { getElementById: () => null }), null);
    const page = fakePage({ layout: null, ches: [] });
    assert.equal(page.canvas.attrs["data-layout"], "none");
    assert.equal(page.canvas.attrs["data-che-count"], "0");
});

test("the script can be inlined into a <script> element", () => {
    const source = fs.readFileSync(path.join(__dirname, "equipment_console_layout.js"), "utf8");
    assert.equal(source.toLowerCase().includes("</" + "script"), false);
    assert.equal(source.includes("<" + "!--"), false);
    assert.equal(/fetch\(|XMLHttpRequest|https?:\/\//.test(source), false, "no network: works offline");
});

// Rabbid's #141 minor (SME post-merge review, 10 Dec): "Tests prove bay numbers are clear of the
// block name, but nothing proves the CHE ID label stays legible when an RTG sits on a bay label.
// Post-demo: add a test that the CHE name box is not covered". The CHE ID is drawn above its icon
// (drawChe); bay numbers come later, in the bay-label pass. Each text carries a 3 px white halo
// (strokeText, lineWidth 3), so a box grows by 1.5 px a side for the halo.
const HALO_PX = 1.5;
const haloBox = (box) => ({ x0: box.x0 - HALO_PX, y0: box.y0 - HALO_PX, x1: box.x1 + HALO_PX, y1: box.y1 + HALO_PX });

// Each CHE icon (cheIconDraws, TL #145 n-3) with the ID label drawn above it: the fillText of its
// name at the icon's x, drawn after the icon's restore and before the next CHE icon.
function drawnChes(ctx) {
    const cheNames = new Set(CHES.map((che) => che.name));
    const icons = cheIconDraws(ctx);
    return icons.map((icon, k) => {
        const end = k + 1 < icons.length ? icons[k + 1].start : ctx.calls.length;
        let name = null;
        for (let index = icon.restore + 1; index < end && !name; index += 1) {
            const call = ctx.calls[index];
            if (call[0] === "fillText" && cheNames.has(call[1][0]) && call[1][1] === icon.x) {
                name = { text: call[1][0], x: call[1][1], y: call[1][2], index };
            }
        }
        return { ...icon, name };
    }).filter((che) => che.name);
}

// TL #145 n-1: the CHE icon's drawn size, read from the icon shapes inside its save/restore (drawn
// in icon units around the origin, see drawIcon), never from where the ID label sits. Each kind has
// one shape whose length is a fixed multiple of the icon size.
const ICON_SIZE_FROM_SHAPE = {
    // QC boom: fillRect(-s * 0.08, -s * 0.62, s * 0.16, s * 0.98).
    qc: (shapes) => shapes.find((a) => Math.abs(a[2] - a[3] * 0.16 / 0.98) < 1e-6 && a[3] > a[2])[3] / 0.98,
    // RTG tyre beam: fillRect(-w / 2, -l / 2, beam, l), l = s * 0.9.
    rtg: (shapes) => shapes.find((a) => Math.abs(a[1] + a[3] / 2) < 1e-6 && a[3] > a[2])[3] / 0.9,
    // TT chassis: fillRect(-w / 2, -s * 0.16, w, s * 0.66).
    tt: (shapes) => shapes.find((a) => Math.abs(a[1] + a[3] * 0.16 / 0.66) < 1e-6)[3] / 0.66,
};
function drawnIconSize(ctx, che) {
    const kind = map.classifyChe(CHES.find((item) => item.name === che.name.text).type, che.name.text);
    const shapes = ctx.calls.slice(che.rotate + 1, che.restore).filter((call) => call[0] === "fillRect").map((call) => call[1]);
    return ICON_SIZE_FROM_SHAPE[kind](shapes);
}

for (const [width, height, overlay] of [[590, 708, false], [910, 809, false], [590, 708, true], [910, 809, true], [1280, 900, false]]) {
    for (const selectedId of [null, ...[1, 2, 3, 4]]) {
        const view = `${width}x${height} ${overlay ? "Street (rotated)" : "Map off"}${selectedId ? `, CHE ${selectedId} selected` : ""}`;
        test(`the CHE ID label is not covered by the bay numbers drawn over the CHE icons (${view})`, () => {
            const ctx = new FakeContext();
            const layout = map.extractLayout(SNAPSHOT);
            const { points } = map.drawScene(ctx, { width, height, layout, ches: CHES, basemap: overlay, selectedId });
            const ches = drawnChes(ctx);
            const bays = drawnBayLabels(ctx);
            assert.equal(ches.length, 4, "every CHE and its ID label are drawn");
            assert.ok(bays.length >= 6, "bay numbers are drawn after the CHEs");
            let iconOverlaps = 0;
            ches.forEach((che) => {
                const selected = selectedId && CHES.find((item) => item.id === selectedId).name === che.name.text;
                const size = drawnIconSize(ctx, che);
                // The size read from the drawn shapes is the icon size drawChe used (hit radius r = 0.6 x size).
                const point = points.find((item) => item.x === che.x && item.y === che.y);
                assert.ok(point && Math.abs(point.r - size * 0.6) < 1e-6, `icon size of ${che.name.text} read from the drawn shapes`);
                const icon = { x0: che.x - size * 0.6, x1: che.x + size * 0.6, y0: che.y - size * 0.6, y1: che.y + size * 0.6 };
                const nameFont = selected ? 12 : 11;
                const name = haloBox(textBox(che.name.text, che.name.x, che.name.y, nameFont, 0.63));
                bays.forEach((bay) => {
                    if (bay.index <= che.name.index) return;
                    const bayBox = haloBox(textBox(bay.text, bay.x, bay.y, 9, 0.58));
                    if (overlap(icon, bayBox)) iconOverlaps += 1;
                    assert.equal(overlap(name, bayBox), false, `bay ${bay.text} covers the ID label of ${che.name.text}`);
                });
            });
            // The case Rabbid names really happens here: bay numbers are drawn over a CHE icon.
            assert.ok(iconOverlaps > 0, "bay numbers are drawn over a CHE icon in this view");
        });
    }
}
