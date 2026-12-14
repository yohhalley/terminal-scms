/*
 * POL-9: the drawn terminal layout on the OES equipment console.
 *
 * Draws the Site's published layout (from SiteProjection.snapshot_payload,
 * embedded in the page by equipment_live_tags.equipment_layout_data) on the
 * console <canvas>, with the CHEs on top as type icons (QC / RTG / TT) turned
 * to their heading and coloured by their current action. Clicking a CHE selects
 * it, the same as clicking it in the CHE list.
 *
 * Conventions (same as MiniTOS terminal_editor_map_tools.js):
 *  - coordinates are WGS-84 [longitude, latitude];
 *  - headings are degrees from true north, clockwise (0 = north, 90 = east);
 *    "forward" is (sin h, cos h) in (east, north) metres, so on the canvas
 *    (y grows downwards) an icon drawn pointing up is rotated by +h;
 *  - an STS heading faces the water (che_rails.py), so the QC boom points forward;
 *  - CHE GPS is the machine centre; a pile's latitude/longitude is the slot centre.
 *
 * With Map off the view is a local equirectangular projection (longitude scaled
 * by cos(lat)), so shapes keep their real proportions. Nothing is fetched: the
 * drawn layer works offline.
 *
 * POL-10 (D-096): with Map set to Street or Satellite (equipment_console_basemap.js)
 * the same layout and live CHEs are drawn see-through over a MapLibre base map.
 * Then the view is Web Mercator, the projection MapLibre uses, fitted to the same
 * bounds; the map camera is set to that view, so every point lands on the same
 * longitude/latitude in the picture and on the canvas. If the map is off, still
 * loading or fails, the layout is drawn as before.
 *
 * POL-10 (D-107): over the map, a Site near Lazaro Cardenas opens on Yael's view:
 * centre [-102.16437, 17.96939], zoom 16.37, rotation (bearing) -92.8. That view is
 * rotated, so the canvas projection turns every point by the bearing exactly as
 * MapLibre does and the CHE icons turn by heading - bearing. A Site elsewhere (or
 * whose layout the default view would leave off the canvas) keeps the fitted,
 * north-up view. Map off is never rotated.
 *
 * The page inlines this file (the OES container serves no static files); Node
 * tests load the same file.
 */
(function (global, factory) {
    "use strict";

    const layout = factory();
    if (typeof module === "object" && module.exports) module.exports = layout;
    if (global) global.EquipmentConsoleLayout = layout;
}(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    const M_PER_DEG_LAT = 110574;
    const M_PER_DEG_LON = 111320;
    const PADDING_PX = 36;
    // No layout: the CHEs alone fix the view, so a CHE can sit right at the edge, and its halo and
    // name stick out above and beside its icon (about 40 px for a gantry at the smallest size). The
    // edge needs more room than it does around a drawn layout; viewPadding() adds more when the
    // view is so close that the icons are drawn at real size.
    const FALLBACK_PADDING_PX = 56;
    const LABEL_CLEARANCE_PX = 24;
    const EARTH_CIRCUMFERENCE_M = 40075016.686;
    const MERCATOR_MAX_LAT = 85.051129;
    const MAPLIBRE_TILE_SIZE = 512;
    const MAX_FIT_ZOOM = 19;
    const MIN_SPAN_M = 40;
    // D-107 (Yael, 2 Dec 2026): the default Street / Satellite view. Her note labelled the numbers
    // longitude 17.96939 / latitude -102.16437; the team reads them swapped (Lazaro Cardenas is at
    // latitude 17.96939, longitude -102.16437). Bearing is MapLibre's: the compass direction that
    // points up on the screen, so -92.8 puts west (267.2 deg) at the top and north on the right.
    const DEFAULT_VIEW = Object.freeze({ center: Object.freeze([-102.16437, 17.96939]), zoom: 16.37, bearing: -92.8 });
    const HIT_RADIUS_PX = 16;
    // Live glide: a CHE slides from where it is drawn to its newest point over one poll interval
    // (the poller's own constant, read from the live config; see glideDuration). A step longer than
    // the farthest a machine can really travel between two polls is a snap (a simulator skip, a bad
    // fix, a reset), and the marker jumps instead of flying across the terminal. The limit is a
    // speed ceiling per machine kind (m/s) times GLIDE_TIME_SCALE_HEADROOM times the actual
    // elapsed time between polls: the payload's generated_at when two successive updates have
    // one, else the time between oes:equipment-live events. That gap is clamped (see
    // GLIDE_ELAPSED_MIN_MS / GLIDE_ELAPSED_MAX_MS) so a zero, negative or huge gap cannot shrink
    // or inflate the limit without bound; a missing or unusable gap falls back to the configured
    // poll interval.
    // QC and RTG use 4 m/s: the headless simulator (testing server and compose) drives every
    // machine at SIMULATOR_DEFAULT_SPEED_MPS, default 4.0 (HeadlessSimulator.gd reads the env;
    // compose.yaml and .env.example set 4.0). import_v1 does not set driving_speed_empty_kmh, so
    // that default applies. TT stays 10 m/s (above the 7 m/s 3D truck profile).
    // For a 4 m/s machine the time-scale headroom is exactly ×5: the 40 m limit at a 2 s gap is
    // 4 m/s × 5 × 2 s. The check is a strict greater-than, so a step of that size still glides.
    // Judging the step against the actual gap (not a fixed 2 s) keeps that true when the poller
    // runs a little over 2 s; there is no margin above ×5.
    const GLIDE_SPEED_CEILING_MPS = Object.freeze({ qc: 4, rtg: 4, tt: 10, other: 10 });
    const GLIDE_TIME_SCALE_HEADROOM = 5;
    // Gaps shorter than this (including zero or negative) are not a real poll interval: use the
    // configured interval instead, so a double-fire cannot shrink the limit and force a jump.
    const GLIDE_ELAPSED_MIN_MS = 250;
    // Cap at the poller's 10 s timeout plus one 2 s interval, so a stalled or hidden tab cannot
    // inflate the limit enough for a skip to glide across the yard.
    const GLIDE_ELAPSED_MAX_MS = 12000;
    const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)";
    // D-124: an update that arrives more than this many poll intervals after the previous one
    // (payload generated_at, else the clock between events) is stale or follows a missing
    // update: every marker snaps to its new point instead of gliding across the gap.
    const GLIDE_STALE_GAP_FACTOR = 2.5;

    /* ---------- small helpers ---------- */

    function num(value) {
        if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
        const number = Number(value);
        return Number.isFinite(number) ? number : null;
    }

    function lonLat(pair) {
        if (!Array.isArray(pair) || pair.length < 2) return null;
        const lon = num(pair[0]);
        const lat = num(pair[1]);
        if (lon === null || lat === null || Math.abs(lon) > 180 || Math.abs(lat) > 90) return null;
        return [lon, lat];
    }

    function pointOf(latitude, longitude) {
        return lonLat([longitude, latitude]);
    }

    function line(points) {
        if (!Array.isArray(points)) return [];
        return points.map(lonLat).filter(Boolean);
    }

    function list(value) {
        return Array.isArray(value) ? value.filter((item) => item && typeof item === "object") : [];
    }

    function enabled(row, key) {
        return row[key] !== false;
    }

    function text(value) {
        return typeof value === "string" ? value.trim() : (num(value) !== null ? String(value) : "");
    }

    function normalizeHeading(value) {
        const number = num(value);
        return number === null ? 0 : ((number % 360) + 360) % 360;
    }

    // Metres east/north of an origin, as [longitude, latitude].
    function offsetLonLat(origin, eastM, northM) {
        const cosine = Math.max(Math.cos(origin[1] * Math.PI / 180), 0.01);
        return [origin[0] + eastM / (M_PER_DEG_LON * cosine), origin[1] + northM / M_PER_DEG_LAT];
    }

    function headingVectors(headingDeg) {
        const heading = normalizeHeading(headingDeg) * Math.PI / 180;
        return { forward: [Math.sin(heading), Math.cos(heading)], right: [Math.cos(heading), -Math.sin(heading)] };
    }

    function distanceM(first, second) {
        const cosine = Math.cos((first[1] + second[1]) / 2 * Math.PI / 180);
        const east = (second[0] - first[0]) * M_PER_DEG_LON * cosine;
        const north = (second[1] - first[1]) * M_PER_DEG_LAT;
        return Math.hypot(east, north);
    }

    // The part of a polyline between two chainages (metres from its start).
    function slicePolyline(points, startM, endM) {
        if (points.length < 2) return points.slice();
        const low = Math.max(0, Math.min(startM, endM));
        const high = Math.max(startM, endM);
        const at = (a, b, ratio) => [a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio];
        const result = [];
        let walked = 0;
        for (let index = 1; index < points.length; index += 1) {
            const a = points[index - 1];
            const b = points[index];
            const length = distanceM(a, b);
            const from = walked;
            const to = walked + length;
            if (to >= low && from <= high && length > 0) {
                if (!result.length) result.push(at(a, b, Math.max(0, (low - from) / length)));
                result.push(at(a, b, Math.min(1, (high - from) / length)));
            }
            walked = to;
        }
        return result.length >= 2 ? result : points.slice();
    }

    function geometryLines(geometry) {
        if (!geometry || typeof geometry !== "object") return { lines: [], closed: false };
        const coordinates = geometry.coordinates;
        switch (geometry.type) {
        case "Polygon":
            return { lines: (Array.isArray(coordinates) ? coordinates.map(line) : []).filter((ring) => ring.length >= 3), closed: true };
        case "MultiPolygon":
            return {
                lines: (Array.isArray(coordinates) ? coordinates : [])
                    .flatMap((polygon) => (Array.isArray(polygon) ? polygon.map(line) : []))
                    .filter((ring) => ring.length >= 3),
                closed: true,
            };
        case "LineString":
            return { lines: [line(coordinates)].filter((points) => points.length >= 2), closed: false };
        case "MultiLineString":
            return { lines: (Array.isArray(coordinates) ? coordinates.map(line) : []).filter((points) => points.length >= 2), closed: false };
        default:
            return { lines: [], closed: false };
        }
    }

    function midpoint(points) {
        if (!points.length) return null;
        if (points.length === 1) return points[0];
        const total = points.slice(1).reduce((sum, point, index) => sum + distanceM(points[index], point), 0);
        const sliced = slicePolyline(points, total / 2, total / 2 + 0.001);
        return sliced[0] || points[0];
    }

    function centroid(ring) {
        const points = ring.length > 1 && ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]
            ? ring.slice(0, -1) : ring;
        if (!points.length) return null;
        const sum = points.reduce((acc, point) => [acc[0] + point[0], acc[1] + point[1]], [0, 0]);
        return [sum[0] / points.length, sum[1] / points.length];
    }

    /* ---------- extracting the layout from the snapshot ---------- */

    // Accepts a whole snapshot payload ({layout: {...}}), one trimmed layout
    // (what the page embeds) or a list of trimmed layouts (one per Site).
    function layoutSources(source) {
        if (Array.isArray(source)) return source.flatMap(layoutSources);
        if (!source || typeof source !== "object") return [];
        if (source.layout && typeof source.layout === "object" && !Array.isArray(source.layout)) return [source.layout];
        return [source];
    }

    const AREA_ORDER = ["terminal", "land", "yard", "parking", "gate_area", "rail_area", "workshop", "building",
        "transfer_zone", "other", "water", "quay"];

    function emptyLayout() {
        return {
            areas: [], roads: [], berths: [], bollards: [], blocks: [],
            transferLanes: [], transferPositions: [], routeEdges: [],
        };
    }

    function extractOne(source, result) {
        const assets = list(source.assets).filter((asset) => enabled(asset, "is_visible") && enabled(asset, "is_active"));
        const assetById = new Map(list(source.assets).map((asset) => [asset.id, asset]));
        const axes = list(source.linear_axes).filter((axis) => enabled(axis, "is_enabled"));
        const axisById = new Map(axes.map((axis) => [axis.id, axis]));

        // Areas (terminal, land, water, quay...) drawn underneath everything else.
        assets.forEach((asset) => {
            const kind = text(asset.asset_kind) || "other";
            if (kind === "yard_block" || kind === "road") return;
            const shape = geometryLines(asset.geometry);
            if (!shape.closed || !shape.lines.length) return;
            result.areas.push({ kind, code: text(asset.code), name: text(asset.name), rings: shape.lines });
        });

        // Roads: road centrelines with their width; a road asset without one draws its own line.
        const roadAssetsWithAxis = new Set();
        axes.forEach((axis) => {
            const kind = text(axis.axis_kind);
            if (kind !== "road_centerline" && kind !== "transfer_lane" && kind !== "free_drive_guide") return;
            const points = line(axis.points);
            if (points.length < 2) return;
            roadAssetsWithAxis.add(axis.asset_id);
            const lanes = Math.max(1, num(axis.lane_count) || 1);
            result.roads.push({ code: text(axis.code), points, widthM: num(axis.width_m) || lanes * 3.5 });
        });
        assets.forEach((asset) => {
            if (text(asset.asset_kind) !== "road" || roadAssetsWithAxis.has(asset.id)) return;
            const shape = geometryLines(asset.geometry);
            shape.lines.forEach((points) => {
                if (shape.closed) result.areas.push({ kind: "road", code: text(asset.code), name: text(asset.name), rings: [points] });
                else result.roads.push({ code: text(asset.code), points, widthM: 7 });
            });
        });

        // Berths along the quay face, and the bollards on that face.
        list(source.berth_segments).filter((segment) => enabled(segment, "is_active")).forEach((segment) => {
            const axis = axisById.get(segment.quay_face_axis_id);
            const face = axis ? line(axis.points) : [];
            if (face.length < 2) return;
            const start = num(segment.start_chainage_m) || 0;
            const end = num(segment.end_chainage_m);
            result.berths.push({
                code: text(segment.code),
                name: text(segment.name),
                points: end === null ? face : slicePolyline(face, start, end),
                waterSide: segment.water_side === "right" ? "right" : "left",
            });
        });
        list(source.linear_markers).forEach((marker) => {
            if (text(marker.marker_kind) !== "bollard") return;
            const at = pointOf(marker.latitude, marker.longitude);
            if (!at) return;
            result.bollards.push({ label: text(marker.name) || text(marker.sequence), code: text(marker.code), at });
        });

        // Yard blocks: the block outline, its label and one cell per pile.
        const grids = list(source.storage_grids);
        const gridByAsset = new Map(grids.map((grid) => [grid.layout_asset_id, grid]));
        const pilesByGrid = new Map();
        list(source.piles).forEach((pile) => {
            const key = pile.storage_grid_id;
            if (!pilesByGrid.has(key)) pilesByGrid.set(key, []);
            pilesByGrid.get(key).push(pile);
        });
        // D-115: even 40' bays are their own list (no Pile rows), also grouped by grid.
        const evensByGrid = new Map();
        list(source.even_bays).forEach((bay) => {
            const key = bay.storage_grid_id;
            if (!evensByGrid.has(key)) evensByGrid.set(key, []);
            evensByGrid.get(key).push(bay);
        });
        const blockFor = (grid, asset) => {
            const outline = asset ? geometryLines(asset.geometry) : { lines: [], closed: false };
            const ring = outline.closed && outline.lines.length ? outline.lines[0] : null;
            const anchor = grid ? pointOf(grid.latitude, grid.longitude) : null;
            return {
                code: text(asset && asset.code) || text(grid && grid.name),
                name: text(grid && grid.name) || text(asset && asset.code),
                outline: ring,
                labelAt: (ring && centroid(ring)) || anchor,
                cells: grid ? pileCells(grid, pilesByGrid.get(grid.id) || []) : [],
                evenCells: grid ? evenBayCells(grid, evensByGrid.get(grid.id) || []) : [],
            };
        };
        assets.filter((asset) => text(asset.asset_kind) === "yard_block").forEach((asset) => {
            result.blocks.push(blockFor(gridByAsset.get(asset.id), asset));
        });
        grids.filter((grid) => !assetById.has(grid.layout_asset_id)).forEach((grid) => {
            result.blocks.push(blockFor(grid, null));
        });

        // Transfer lanes (QC01-L1, BLOCK01-TL...) and their positions.
        const interfaces = list(source.transfer_interfaces).filter((item) => enabled(item, "is_enabled"));
        interfaces.forEach((item) => {
            const shape = geometryLines(item.geometry);
            const points = shape.lines[0] || [];
            if (!points.length) return;
            const lanes = Math.max(1, num(item.lane_count) || 1);
            result.transferLanes.push({
                code: text(item.code),
                name: text(item.name),
                points,
                widthM: lanes * (num(item.lane_spacing_m) || 3.5),
            });
        });
        list(source.interface_positions).filter((item) => enabled(item, "is_enabled")).forEach((item) => {
            const at = pointOf(item.latitude, item.longitude);
            if (!at) return;
            result.transferPositions.push({ code: text(item.code), at, heading: normalizeHeading(item.heading_deg) });
        });

        // Road route edges: thin links between the lanes, positions and roads.
        const nodes = new Map(list(source.route_nodes).filter((node) => enabled(node, "is_enabled"))
            .map((node) => [node.id, node.point && lonLat(node.point.coordinates)]));
        list(source.route_edges).forEach((edge) => {
            if (!enabled(edge, "is_enabled") || text(edge.movement_mode) !== "road") return;
            const from = nodes.get(edge.from_node_id);
            const to = nodes.get(edge.to_node_id);
            if (from && to) result.routeEdges.push({ from, to });
        });
    }

    function extractLayout(source) {
        const result = emptyLayout();
        layoutSources(source).forEach((item) => extractOne(item, result));
        result.areas.sort((a, b) => areaRank(a.kind) - areaRank(b.kind));
        return result;
    }

    function areaRank(kind) {
        const index = AREA_ORDER.indexOf(kind);
        return index === -1 ? AREA_ORDER.indexOf("other") : index;
    }

    // No layout, or only empty shells (rows with no usable coordinates, e.g. a block
    // with neither outline nor piles): nothing to draw, so the console falls back
    // to the CHE view instead of a blank canvas.
    function isEmptyLayout(layout) {
        return !layout || layoutPoints(layout).length === 0;
    }

    function positive(value) {
        const number = num(value);
        return number !== null && number > 0 ? number : null;
    }

    // The four corners of one yard rectangle: centred on the item's own latitude/longitude, turned
    // like MiniTOS yardGridGuides. length runs along the bay axis, width across it. Both come from
    // the caller; nothing about a centre or an extent is derived here.
    function yardCorners(grid, centre, length, width) {
        const bayUsesHeading = grid.bay_use_heading_axis === true || String(grid.bay_use_heading_axis) === "true";
        const forwardSize = bayUsesHeading ? length : width;
        const rightSize = bayUsesHeading ? width : length;
        const vectors = headingVectors((num(grid.heading_deg) || 0) + (num(grid.slot_heading_deg) || 0));
        return [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([f, r]) => offsetLonLat(
            centre,
            vectors.forward[0] * f * forwardSize / 2 + vectors.right[0] * r * rightSize / 2,
            vectors.forward[1] * f * forwardSize / 2 + vectors.right[1] * r * rightSize / 2,
        ));
    }

    // One cell per pile (an odd 20' cell on a D-115 grid): centred on the pile, sized from the
    // pile's own length_m x width_m when it has them (D-115), else from the grid's pile size, as
    // before. bay_name / row_name are the display labels; bay / row stay the physical indexes.
    function pileCells(grid, piles) {
        const gridLength = num(grid.pile_length_m) || 6.058;
        const gridWidth = num(grid.pile_width_m) || 2.438;
        return piles.map((pile) => {
            const centre = pointOf(pile.latitude, pile.longitude);
            if (!centre) return null;
            const length = positive(pile.length_m) || gridLength;
            const width = positive(pile.width_m) || gridWidth;
            return {
                bay: num(pile.bay),
                row: num(pile.row),
                label: text(pile.bay_name),
                rowLabel: text(pile.row_name),
                centre,
                corners: yardCorners(grid, centre, length, width),
            };
        }).filter(Boolean);
    }

    // D-115: the even 40' bays. MiniTOS publishes each one with its own centre and length_m
    // (two cells plus the gap) and width_m; they are drawn exactly as given. An entry without a
    // usable centre or length_m is skipped: its geometry is not ours to invent.
    function evenBayCells(grid, bays) {
        const gridWidth = num(grid.pile_width_m) || 2.438;
        return bays.map((bay) => {
            const centre = pointOf(bay.latitude, bay.longitude);
            const length = positive(bay.length_m);
            if (!centre || length === null) return null;
            const width = positive(bay.width_m) || gridWidth;
            return {
                label: text(bay.label) || text(bay.bay_name),
                row: num(bay.row),
                rowLabel: text(bay.row_name),
                centre,
                corners: yardCorners(grid, centre, length, width),
            };
        }).filter(Boolean);
    }

    function layoutPoints(layout) {
        if (!layout) return [];
        const points = [];
        layout.areas.forEach((area) => area.rings.forEach((ring) => points.push(...ring)));
        layout.roads.forEach((road) => points.push(...road.points));
        layout.berths.forEach((berth) => points.push(...berth.points));
        layout.bollards.forEach((bollard) => points.push(bollard.at));
        layout.blocks.forEach((block) => {
            if (block.outline) points.push(...block.outline);
            block.cells.forEach((cell) => points.push(...cell.corners));
        });
        layout.transferLanes.forEach((lane) => points.push(...lane.points));
        layout.transferPositions.forEach((position) => points.push(position.at));
        return points;
    }

    /* ---------- bounds and projection ---------- */

    function boxOf(points) {
        if (!points.length) return null;
        const box = { minLon: Infinity, maxLon: -Infinity, minLat: Infinity, maxLat: -Infinity };
        points.forEach(([lon, lat]) => {
            box.minLon = Math.min(box.minLon, lon);
            box.maxLon = Math.max(box.maxLon, lon);
            box.minLat = Math.min(box.minLat, lat);
            box.maxLat = Math.max(box.maxLat, lat);
        });
        return box;
    }

    function chePoint(item) {
        return item ? pointOf(item.latitude, item.longitude) : null;
    }

    // The terminal layout decides the view. A CHE just outside it is included;
    // one far away (bad telemetry) is not allowed to shrink the terminal to a dot.
    // Without a layout the CHEs decide, as before POL-9.
    // With neither, a small box around the Site's map origin (else around 0, 0).
    function computeBounds(layout, ches, origin) {
        const chePoints = (ches || []).map(chePoint).filter(Boolean);
        const layoutBox = boxOf(layoutPoints(layout));
        if (!layoutBox) {
            const box = boxOf(chePoints);
            if (box) return { ...box, source: "equipment" };
            const [lon, lat] = lonLat(origin) || [0, 0];
            return { minLon: lon - 0.0005, maxLon: lon + 0.0005, minLat: lat - 0.0005, maxLat: lat + 0.0005, source: "empty" };
        }
        const centre = [(layoutBox.minLon + layoutBox.maxLon) / 2, (layoutBox.minLat + layoutBox.maxLat) / 2];
        const spanM = Math.max(
            distanceM([layoutBox.minLon, centre[1]], [layoutBox.maxLon, centre[1]]),
            distanceM([centre[0], layoutBox.minLat], [centre[0], layoutBox.maxLat]),
            MIN_SPAN_M,
        );
        const reach = Math.max(spanM * 0.25, 50);
        const near = chePoints.filter(([lon, lat]) => {
            const east = Math.max(layoutBox.minLon - lon, lon - layoutBox.maxLon, 0);
            const north = Math.max(layoutBox.minLat - lat, lat - layoutBox.maxLat, 0);
            return Math.hypot(east * M_PER_DEG_LON * Math.cos(centre[1] * Math.PI / 180), north * M_PER_DEG_LAT) <= reach;
        });
        const box = boxOf([[layoutBox.minLon, layoutBox.minLat], [layoutBox.maxLon, layoutBox.maxLat], ...near]);
        return { ...box, source: "layout" };
    }

    // Local equirectangular projection fitted into the canvas (CSS pixels),
    // one scale for both axes so nothing is stretched.
    function createProjection(bounds, width, height, padding) {
        const pad = padding === undefined ? PADDING_PX : padding;
        const midLat = (bounds.minLat + bounds.maxLat) / 2;
        const cosine = Math.max(Math.cos(midLat * Math.PI / 180), 0.01);
        const toMetres = ([lon, lat]) => [(lon - bounds.minLon) * M_PER_DEG_LON * cosine, (bounds.maxLat - lat) * M_PER_DEG_LAT];
        const spanX = Math.max((bounds.maxLon - bounds.minLon) * M_PER_DEG_LON * cosine, MIN_SPAN_M);
        const spanY = Math.max((bounds.maxLat - bounds.minLat) * M_PER_DEG_LAT, MIN_SPAN_M);
        const usableW = Math.max(width - pad * 2, 1);
        const usableH = Math.max(height - pad * 2, 1);
        const scale = Math.min(usableW / spanX, usableH / spanY);
        const realX = (bounds.maxLon - bounds.minLon) * M_PER_DEG_LON * cosine;
        const realY = (bounds.maxLat - bounds.minLat) * M_PER_DEG_LAT;
        const offsetX = (width - realX * scale) / 2;
        const offsetY = (height - realY * scale) / 2;
        return {
            scale,
            project(point) {
                const [x, y] = toMetres(point);
                return { x: offsetX + x * scale, y: offsetY + y * scale };
            },
            unproject(x, y) {
                const mx = (x - offsetX) / scale;
                const my = (y - offsetY) / scale;
                return [bounds.minLon + mx / (M_PER_DEG_LON * cosine), bounds.maxLat - my / M_PER_DEG_LAT];
            },
        };
    }

    // Padding of the view: PADDING_PX around a drawn layout. With no layout the CHEs are at the edge,
    // so leave room for the biggest icon's selection halo (0.62 x icon + 5) or name label
    // (0.62 x icon + 12 to its centre, text about 12 px with a 3 px outline), at least FALLBACK_PADDING_PX, at most a third of the canvas.
    function viewPadding(layout, ches, bounds, width, height) {
        if (!isEmptyLayout(layout)) return PADDING_PX;
        const first = createProjection(bounds, width, height, FALLBACK_PADDING_PX);
        let needed = FALLBACK_PADDING_PX;
        (ches || []).forEach((item) => {
            if (!chePoint(item)) return;
            const size = iconSize(classifyChe(item.type, item.name), first.scale);
            needed = Math.max(needed, size * 0.62 + LABEL_CLEARANCE_PX);
        });
        return Math.min(needed, Math.max(FALLBACK_PADDING_PX, Math.min(width, height) * 0.35));
    }

    /* ---------- Web Mercator view (Map on) ---------- */

    function mercatorX(lon) {
        return (lon + 180) / 360;
    }

    function mercatorY(lat) {
        const clamped = Math.min(Math.max(lat, -MERCATOR_MAX_LAT), MERCATOR_MAX_LAT);
        const sine = Math.sin(clamped * Math.PI / 180);
        return 0.5 - Math.log((1 + sine) / (1 - sine)) / (4 * Math.PI);
    }

    function inverseMercatorLon(x) {
        return x * 360 - 180;
    }

    function inverseMercatorLat(y) {
        return Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI;
    }

    // The view that fits `bounds` into width x height CSS pixels (padding on every side),
    // in the Web Mercator projection MapLibre draws with: the camera {center, zoom} to give
    // the map, and project / unproject for the canvas. MapLibre's world is 512 px wide at zoom 0.
    function mercatorProjection(bounds, width, height, padding) {
        const pad = padding === undefined ? PADDING_PX : padding;
        const midLat = (bounds.minLat + bounds.maxLat) / 2;
        const metresPerUnit = EARTH_CIRCUMFERENCE_M * Math.max(Math.cos(midLat * Math.PI / 180), 0.01);
        const left = mercatorX(bounds.minLon);
        const right = mercatorX(bounds.maxLon);
        const top = mercatorY(bounds.maxLat);
        const bottom = mercatorY(bounds.minLat);
        const spanX = Math.max(right - left, MIN_SPAN_M / metresPerUnit);
        const spanY = Math.max(bottom - top, MIN_SPAN_M / metresPerUnit);
        const usableW = Math.max(width - pad * 2, 1);
        const usableH = Math.max(height - pad * 2, 1);
        const fit = Math.log2(Math.min(usableW / spanX, usableH / spanY) / MAPLIBRE_TILE_SIZE);
        const zoom = Math.min(Math.max(Number.isFinite(fit) ? fit : 0, 0), MAX_FIT_ZOOM);
        const world = MAPLIBRE_TILE_SIZE * Math.pow(2, zoom);
        const centreX = (left + right) / 2;
        const centreY = (top + bottom) / 2;
        const centre = [inverseMercatorLon(centreX), inverseMercatorLat(centreY)];
        return {
            scale: world / (EARTH_CIRCUMFERENCE_M * Math.max(Math.cos(centre[1] * Math.PI / 180), 0.01)),
            camera: { center: centre, zoom, bearing: 0 },
            bearing: 0,
            project(point) {
                return {
                    x: (mercatorX(point[0]) - centreX) * world + width / 2,
                    y: (mercatorY(point[1]) - centreY) * world + height / 2,
                };
            },
            unproject(x, y) {
                return [inverseMercatorLon(centreX + (x - width / 2) / world), inverseMercatorLat(centreY + (y - height / 2) / world)];
            },
        };
    }

    // A Web Mercator view with a fixed camera {center, zoom, bearing} over width x height CSS pixels,
    // as MapLibre draws it at pitch 0: the offset from the centre, in 512 * 2^zoom pixels per world,
    // is turned so that the bearing direction points up the screen (bearing 90 puts east on top).
    function viewProjection(view, width, height) {
        const world = MAPLIBRE_TILE_SIZE * Math.pow(2, view.zoom);
        const centreX = mercatorX(view.center[0]);
        const centreY = mercatorY(view.center[1]);
        const radians = view.bearing * Math.PI / 180;
        const cos = Math.cos(radians);
        const sin = Math.sin(radians);
        return {
            scale: world / (EARTH_CIRCUMFERENCE_M * Math.max(Math.cos(view.center[1] * Math.PI / 180), 0.01)),
            camera: { center: view.center.slice(), zoom: view.zoom, bearing: view.bearing },
            bearing: view.bearing,
            project(point) {
                const dx = (mercatorX(point[0]) - centreX) * world;
                const dy = (mercatorY(point[1]) - centreY) * world;
                return { x: dx * cos + dy * sin + width / 2, y: -dx * sin + dy * cos + height / 2 };
            },
            unproject(x, y) {
                const ux = x - width / 2;
                const uy = y - height / 2;
                const dx = ux * cos - uy * sin;
                const dy = ux * sin + uy * cos;
                return [inverseMercatorLon(centreX + dx / world), inverseMercatorLat(centreY + dy / world)];
            },
        };
    }

    // The view over a base map: the D-107 default while the data is on that canvas, else the
    // fitted north-up view. The data counts as there when the middle of its bounds falls inside
    // the canvas (less the padding), so a Site elsewhere in the world is never left off-screen.
    function mapViewProjection(bounds, width, height, padding) {
        const pad = padding === undefined ? PADDING_PX : padding;
        const view = viewProjection(DEFAULT_VIEW, width, height);
        const middle = view.project([(bounds.minLon + bounds.maxLon) / 2, (bounds.minLat + bounds.maxLat) / 2]);
        if (middle.x >= pad && middle.x <= width - pad && middle.y >= pad && middle.y <= height - pad) return view;
        return mercatorProjection(bounds, width, height, padding);
    }

    /* ---------- CHE icons, colours and hit-testing ---------- */

    const QC_TYPES = new Set(["STS", "QC"]);
    const GANTRY_TYPES = new Set(["RTG", "ARTG", "RGC", "RMG", "ARMG", "ASC"]);
    const VEHICLE_TYPES = new Set(["TT", "AVG", "AGV", "YT", "ITV", "TRUCK"]);

    // Type code first; for a bare "CHE" (no type in the snapshot) the name decides.
    function classifyChe(type, name) {
        const code = text(type).toUpperCase();
        if (QC_TYPES.has(code)) return "qc";
        if (GANTRY_TYPES.has(code)) return "rtg";
        if (VEHICLE_TYPES.has(code)) return "tt";
        if (!code || code === "CHE") {
            const label = text(name).toUpperCase();
            if (/^(QC|STS)/.test(label)) return "qc";
            if (/^(RTG|RMG|ASC)/.test(label)) return "rtg";
            if (/^(TT|AGV|YT)/.test(label)) return "tt";
        }
        return "other";
    }

    // Same groups as the action pills (equipment_console_live.js TAG_CATEGORY).
    const STATE_STYLE = {
        work: { fill: "#147d64", label: "Working" },
        wait: { fill: "#c27712", label: "Waiting" },
        idle: { fill: "#4f6f8f", label: "Idle" },
        alert: { fill: "#c03535", label: "Failed" },
        off: { fill: "#3d4544", label: "Off" },
        stale: { fill: "#a3aba9", label: "Stale" },
    };

    // Stale beats everything (the position may be old); then the reported
    // current action; before the first poll, the power and working flags.
    function cheState(item) {
        if (!item) return "idle";
        if (item.stale) return "stale";
        const category = text(item.action_category);
        if (category && Object.prototype.hasOwnProperty.call(STATE_STYLE, category) && category !== "stale") return category;
        if (item.powered_on === false) return "off";
        if (item.working) return "work";
        return "idle";
    }

    function cheColour(item) {
        return STATE_STYLE[cheState(item)].fill;
    }

    const ICON_PX = { qc: 34, rtg: 30, tt: 22, other: 20 };

    function iconSize(kind, scale) {
        // At least the fixed size; bigger only when zoomed in enough to show the real machine.
        const real = { qc: 30, rtg: 26, tt: 7, other: 6 }[kind] * (scale || 0);
        return Math.min(Math.max(ICON_PX[kind], real), ICON_PX[kind] * 2.5);
    }

    // Nearest CHE within its icon (or a comfortable minimum radius), else null.
    function hitTest(points, x, y, minRadius) {
        const floor = minRadius === undefined ? HIT_RADIUS_PX : minRadius;
        let best = null;
        let bestDistance = Infinity;
        (points || []).forEach((point) => {
            const distance = Math.hypot(point.x - x, point.y - y);
            if (distance <= Math.max(point.r || 0, floor) && distance < bestDistance) {
                best = point;
                bestDistance = distance;
            }
        });
        return best ? best.id : null;
    }

    /* ---------- drawing ---------- */

    const COLOURS = {
        background: "#eef2f0",
        terminal: "#f7f8f4",
        land: "#f1f2ec",
        water: "#cfe3ef",
        quay: "#d9d6cc",
        yard: "#ecebe4",
        road: "#cfd3d1",
        other: "#ecece6",
        outline: "#9da7a3",
        roadEdge: "#b3b9b6",
        roadCentre: "#ffffff",
        block: "#586663",
        cell: "#c3cbc8",
        evenBay: "#7f9a96",
        berth: "#1f5f8b",
        bollard: "#1d2b2a",
        lane: "#f3d98b",
        laneEdge: "#c9a43a",
        position: "#8a6a10",
        label: "#2c3836",
        muted: "#6f7a77",
        halo: "#111817",
    };

    function tracePath(ctx, points, project, closed) {
        ctx.beginPath();
        points.forEach((point, index) => {
            const { x, y } = project(point);
            if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        if (closed) ctx.closePath();
    }

    function label(ctx, value, x, y, options = {}) {
        if (!value) return;
        ctx.font = options.font || "11px system-ui, sans-serif";
        ctx.textAlign = options.align || "center";
        ctx.textBaseline = options.baseline || "middle";
        ctx.lineWidth = 3;
        ctx.strokeStyle = "rgba(255,255,255,0.85)";
        ctx.strokeText(value, x, y);
        ctx.fillStyle = options.colour || COLOURS.label;
        ctx.fillText(value, x, y);
    }

    // Even 40' bays (D-115) are drawn as dashed outlines only, over the odd 20' cells.
    const EVEN_BAY_DASH = [3, 2];
    // Yard bay labels (D-115): a label needs about this much room along the block, so a crowded
    // block shows every second (third...) label rather than a smear.
    const BAY_LABEL_GAP_PX = 13;
    const BAY_LABEL_PAD_PX = 7;
    // Over a base map (Map on) the fills are see-through so the streets or the
    // satellite picture show; outlines, cells, roads and labels stay readable.
    const OVERLAY_ALPHA = { terminal: 0.1, land: 0.12, yard: 0.3, parking: 0.3, water: 0.28, quay: 0.4, road: 0.55, other: 0.3 };

    function drawLayout(ctx, layout, projection, overlay) {
        const project = projection.project;
        const metres = (value) => Math.max(value * projection.scale, 1);

        layout.areas.forEach((area) => {
            area.rings.forEach((ring) => {
                tracePath(ctx, ring, project, true);
                ctx.fillStyle = COLOURS[area.kind] || COLOURS.other;
                if (overlay) ctx.globalAlpha = OVERLAY_ALPHA[area.kind] === undefined ? OVERLAY_ALPHA.other : OVERLAY_ALPHA[area.kind];
                ctx.fill();
                ctx.globalAlpha = 1;
                ctx.strokeStyle = area.kind === "terminal" ? COLOURS.block : COLOURS.outline;
                ctx.lineWidth = area.kind === "terminal" ? 1.5 : 1;
                ctx.stroke();
            });
        });

        // Route edges only stand in for roads when the layout has none drawn.
        (layout.roads.length ? [] : layout.routeEdges).forEach((edge) => {
            tracePath(ctx, [edge.from, edge.to], project, false);
            ctx.strokeStyle = "rgba(111,122,119,0.35)";
            ctx.lineWidth = 1;
            ctx.stroke();
        });

        layout.roads.forEach((road) => {
            tracePath(ctx, road.points, project, false);
            if (overlay) ctx.globalAlpha = 0.8;
            ctx.lineCap = "butt";
            ctx.lineJoin = "round";
            ctx.strokeStyle = COLOURS.roadEdge;
            ctx.lineWidth = metres(road.widthM) + 2;
            ctx.stroke();
            ctx.strokeStyle = COLOURS.road;
            ctx.lineWidth = metres(road.widthM);
            ctx.stroke();
            ctx.setLineDash([6, 6]);
            ctx.strokeStyle = COLOURS.roadCentre;
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.globalAlpha = 1;
        });

        layout.transferLanes.forEach((lane) => {
            tracePath(ctx, lane.points, project, false);
            ctx.strokeStyle = COLOURS.laneEdge;
            ctx.lineWidth = metres(lane.widthM) + 2;
            ctx.stroke();
            ctx.strokeStyle = COLOURS.lane;
            ctx.lineWidth = metres(lane.widthM);
            ctx.stroke();
        });

        layout.blocks.forEach((block) => {
            block.cells.forEach((cell) => {
                tracePath(ctx, cell.corners, project, true);
                ctx.fillStyle = overlay ? "rgba(255,255,255,0.38)" : "rgba(255,255,255,0.55)";
                ctx.fill();
                ctx.strokeStyle = COLOURS.cell;
                ctx.lineWidth = 1;
                ctx.stroke();
            });
            // D-115: the even 40' bays overlap the odd cells on purpose. Outline only, dashed and
            // lighter, so nothing underneath (cells, labels, equipment drawn later) is covered.
            if (block.evenCells.length) {
                ctx.setLineDash(EVEN_BAY_DASH);
                ctx.strokeStyle = COLOURS.evenBay;
                ctx.lineWidth = 1;
                block.evenCells.forEach((cell) => {
                    tracePath(ctx, cell.corners, project, true);
                    ctx.stroke();
                });
                ctx.setLineDash([]);
            }
            if (block.outline) {
                tracePath(ctx, block.outline, project, true);
                ctx.strokeStyle = COLOURS.block;
                ctx.lineWidth = 1.5;
                ctx.stroke();
            }
        });

        layout.berths.forEach((berth) => {
            tracePath(ctx, berth.points, project, false);
            ctx.strokeStyle = COLOURS.berth;
            ctx.lineWidth = 3;
            ctx.lineCap = "round";
            ctx.stroke();
            ctx.lineCap = "butt";
        });

        layout.bollards.forEach((bollard) => {
            const { x, y } = project(bollard.at);
            ctx.beginPath();
            ctx.arc(x, y, 2.5, 0, Math.PI * 2);
            ctx.fillStyle = COLOURS.bollard;
            ctx.fill();
        });

        layout.transferPositions.forEach((position) => {
            const { x, y } = project(position.at);
            ctx.beginPath();
            ctx.moveTo(x, y - 4);
            ctx.lineTo(x + 4, y);
            ctx.lineTo(x, y + 4);
            ctx.lineTo(x - 4, y);
            ctx.closePath();
            ctx.fillStyle = "#ffffff";
            ctx.fill();
            ctx.strokeStyle = COLOURS.position;
            ctx.lineWidth = 1.5;
            ctx.stroke();
        });
    }

    // Labels go on after the CHE-free layer, so lane and block names stay readable.
    // Where each bay label goes, in screen pixels (presentation only: the cells' own centres and
    // corners are projected, nothing is derived). Odd labels sit past the row-1 end of the block and
    // even labels past the last-row end, so the two sets never meet and neither covers a cell.
    // The row axis is read from the cells' screen positions, so it follows a rotated base map.
    // Screen-space unit vectors of a block, read from its cells' projected centres (so they follow a
    // rotated base map): `row` points from the last row to the first row (the odd-label side), `bay`
    // runs along the bays. Null when the block has no labelled cells.
    function blockAxes(block, project) {
        const all = block.cells.concat(block.evenCells).filter((cell) => cell.label && cell.row !== null);
        if (!all.length) return null;
        const rows = all.map((cell) => cell.row);
        const firstRow = Math.min(...rows);
        const lastRow = Math.max(...rows);
        const centreAt = (cells) => {
            const points = cells.map((cell) => project(cell.centre));
            return { x: points.reduce((sum, p) => sum + p.x, 0) / points.length, y: points.reduce((sum, p) => sum + p.y, 0) / points.length };
        };
        const first = centreAt(all.filter((cell) => cell.row === firstRow));
        const last = centreAt(all.filter((cell) => cell.row === lastRow));
        let dx = first.x - last.x;
        let dy = first.y - last.y;
        const size = Math.hypot(dx, dy);
        if (size < 1e-6) { dx = 0; dy = -1; } else { dx /= size; dy /= size; }
        return { row: { x: dx, y: dy }, bay: { x: -dy, y: dx }, firstRow, lastRow };
    }

    const dot = (p, axis) => p.x * axis.x + p.y * axis.y;
    // Half-extent of an axis-aligned box of half-width hw and half-height hh along a unit axis.
    const boxReach = (hw, hh, axis) => Math.abs(axis.x) * hw + Math.abs(axis.y) * hh;
    const boxesOverlap = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
    const boxAround = (x, y, hw, hh) => ({ x0: x - hw, x1: x + hw, y0: y - hh, y1: y + hh });

    // Text boxes, estimated from the font size (the fake canvas in tests has no measureText).
    const BLOCK_NAME_FONT_PX = 12;
    const BAY_LABEL_FONT_PX = 9;
    // Spare ends shorter than this are floating-point noise, not a place for the block name.
    const MIN_SPARE_END_PX = 2;
    const NAME_INSIDE_PAD_PX = 2;
    const nameHalfWidth = (name) => String(name).length * BLOCK_NAME_FONT_PX * 0.34 + 3;
    const bayHalfWidth = (text) => String(text).length * BAY_LABEL_FONT_PX * 0.3 + 2;

    function bayLabelPlan(block, project) {
        const odd = block.cells.filter((cell) => cell.label);
        const even = block.evenCells.filter((cell) => cell.label);
        const axes = blockAxes(block, project);
        if (!axes) return { odd: [], even: [] };
        const { firstRow, lastRow } = axes;
        const dx = axes.row.x;
        const dy = axes.row.y;
        const place = (cells, row, sign) => {
            const byLabel = new Map();
            cells.filter((cell) => cell.row === row).forEach((cell) => {
                if (!byLabel.has(cell.label)) byLabel.set(cell.label, cell);
            });
            const placed = [...byLabel.values()].map((cell) => {
                const at = project(cell.centre);
                const reach = Math.max(...cell.corners.map((corner) => {
                    const point = project(corner);
                    return Math.abs((point.x - at.x) * dx + (point.y - at.y) * dy);
                }));
                const distance = reach + BAY_LABEL_PAD_PX;
                return { text: cell.label, order: num(cell.label), x: at.x + sign * dx * distance, y: at.y + sign * dy * distance, at };
            });
            placed.sort((a, b) => (a.order === null || b.order === null ? 0 : a.order - b.order));
            let pitch = Infinity;
            for (let i = 1; i < placed.length; i += 1) {
                pitch = Math.min(pitch, Math.hypot(placed[i].at.x - placed[i - 1].at.x, placed[i].at.y - placed[i - 1].at.y));
            }
            const every = Number.isFinite(pitch) && pitch > 0 ? Math.max(1, Math.ceil(BAY_LABEL_GAP_PX / pitch)) : 1;
            return placed.filter((item, index) => index % every === 0);
        };
        return { odd: place(odd, firstRow, 1), even: place(even, lastRow, -1) };
    }

    // Where the block's own name goes (presentation only). The published labelAt is the middle of the
    // block outline, which on this yard is on the even-label lane, so the name covered the even
    // numbers. Candidates, in order: labelAt; the spare end of the outline past the cells along the
    // bay axis (both ways); just outside the even-label lane; just outside the odd-label lane. The
    // first whose text box is clear of every bay label, every CHE icon and the block's cells wins.
    // With no such place the name stays at labelAt.
    function blockNamePlacement(block, project, obstacles) {
        const name = block.name || block.code;
        if (!block.labelAt || !name) return null;
        const base = project(block.labelAt);
        const hw = nameHalfWidth(name);
        const hh = BLOCK_NAME_FONT_PX / 2 + 2;
        const result = (x, y) => ({ x, y, box: boxAround(x, y, hw, hh) });
        const axes = blockAxes(block, project);
        if (!axes) return result(base.x, base.y);
        const blocked = (box) => obstacles.some((other) => boxesOverlap(box, other));
        const candidates = [base];
        let ends = [];
        let oLoAll = 0;
        let oHiAll = 0;
        const outline = (block.outline || []).map(project);
        const cells = block.cells.concat(block.evenCells).flatMap((cell) => cell.corners).map(project);
        if (outline.length && cells.length) {
            const span = (points, axis) => [Math.min(...points.map((p) => dot(p, axis))), Math.max(...points.map((p) => dot(p, axis)))];
            const [oLo, oHi] = span(outline, axes.bay);
            oLoAll = oLo;
            oHiAll = oHi;
            const [cLo, cHi] = span(cells, axes.bay);
            const [rLo, rHi] = span(outline, axes.row);
            const rowMid = (rLo + rHi) / 2;
            const need = boxReach(hw, hh, axes.bay);
            ends = [[oHi - cHi, 1, cHi], [cLo - oLo, -1, cLo]].sort((a, b) => b[0] - a[0]);
            ends.forEach(([spare, sign, edge]) => {
                // A spare end counts only from MIN_SPARE_END_PX (a floating-point sliver is not a spare
                // end), and only when the whole name fits in it along the bay axis, so the name stays
                // inside the outline. Otherwise the next candidate is tried.
                if (spare < MIN_SPARE_END_PX || spare < 2 * need + 2 * NAME_INSIDE_PAD_PX) return;
                const along = edge + sign * spare / 2;
                const shift = along - dot(base, axes.bay);
                const rowShift = rowMid - dot(base, axes.row);
                candidates.push({
                    x: base.x + axes.bay.x * shift + axes.row.x * rowShift,
                    y: base.y + axes.bay.y * shift + axes.row.y * rowShift,
                });
            });
        }
        // Just outside each label lane.
        const plan = bayLabelPlan(block, project);
        [[plan.even, -1], [plan.odd, 1]].forEach(([lane, sign]) => {
            if (!lane.length) return;
            const laneOuter = Math.max(...lane.map((item) => sign * dot(item, axes.row) + boxReach(bayHalfWidth(item.text), BAY_LABEL_FONT_PX / 2 + 1, axes.row)));
            const target = sign * (laneOuter + boxReach(hw, hh, axes.row) + 3);
            const shift = target - dot(base, axes.row);
            const outside = { x: base.x + axes.row.x * shift, y: base.y + axes.row.y * shift };
            candidates.push(outside);
            // The same lane, slid along the bays toward the spare end of the outline: lined up with the
            // outline's outer end, so the name does not stick out past it, for when a CHE stands on the
            // labelAt-aligned spot.
            ends.forEach(([spare, sign2]) => {
                if (spare < MIN_SPARE_END_PX) return;
                const outer = sign2 > 0 ? oHiAll : oLoAll;
                const along = outer - sign2 * (boxReach(hw, hh, axes.bay) + NAME_INSIDE_PAD_PX);
                const bayShift = along - dot(outside, axes.bay);
                candidates.push({ x: outside.x + axes.bay.x * bayShift, y: outside.y + axes.bay.y * bayShift });
            });
        });
        for (const candidate of candidates) {
            if (!blocked(boxAround(candidate.x, candidate.y, hw, hh))) return result(candidate.x, candidate.y);
        }
        return result(base.x, base.y);
    }

    // Screen boxes of the CHE icons with their names above them, computed before anything is drawn
    // so the block name can keep off them.
    function cheScreenBoxes(ches, projection) {
        return (ches || []).map((item) => {
            const at = chePoint(item);
            if (!at) return null;
            const { x, y } = projection.project(at);
            const size = iconSize(classifyChe(item.type, item.name), projection.scale);
            const half = size * 0.72;
            return { x0: x - half, x1: x + half, y0: y - size * 0.62 - 16, y1: y + half };
        }).filter(Boolean);
    }

    function cellBoxes(block, project) {
        return block.cells.concat(block.evenCells).map((cell) => {
            const pts = cell.corners.map(project);
            return { x0: Math.min(...pts.map((p) => p.x)), x1: Math.max(...pts.map((p) => p.x)), y0: Math.min(...pts.map((p) => p.y)), y1: Math.max(...pts.map((p) => p.y)) };
        });
    }

    function bayLabelBoxes(plan) {
        return plan.odd.concat(plan.even).map((item) => boxAround(item.x, item.y, bayHalfWidth(item.text), BAY_LABEL_FONT_PX / 2 + 1));
    }

    // The transfer-lane labels (BLOCK01-TL ...), placed as drawLayoutLabels places them: the lane's
    // midpoint, 11 px down the screen.
    function laneLabelBoxes(layout, project) {
        return ((layout && layout.transferLanes) || []).map((lane) => {
            const at = midpoint(lane.points);
            if (!at || !lane.code) return null;
            const { x, y } = project(at);
            return boxAround(x, y + 11, String(lane.code).length * 10 * 0.32 + 2, 6);
        }).filter(Boolean);
    }

    function blockObstacles(block, project, cheBoxes, layout) {
        return bayLabelBoxes(bayLabelPlan(block, project)).concat(cheBoxes || [], cellBoxes(block, project), laneLabelBoxes(layout, project));
    }

    // Bay numbers are drawn after the CHEs, so a machine parked on the block (the RTG sits on bay 1
    // at the default fit) never covers one; the white halo keeps each number readable on the icon.
    function drawBayLabels(ctx, layout, projection) {
        const project = projection.project;
        layout.blocks.forEach((block) => {
            if (!block.cells.length && !block.evenCells.length) return;
            const plan = bayLabelPlan(block, project);
            plan.odd.forEach((item) => label(ctx, item.text, item.x, item.y, { font: "600 9px system-ui, sans-serif", colour: COLOURS.block }));
            plan.even.forEach((item) => label(ctx, item.text, item.x, item.y, { font: "9px system-ui, sans-serif", colour: COLOURS.evenBay }));
        });
    }

    function drawLayoutLabels(ctx, layout, projection, cheBoxes) {
        const project = projection.project;
        layout.areas.filter((area) => area.kind === "quay" || area.kind === "water").forEach((area) => {
            const at = centroid(area.rings[0]);
            if (!at) return;
            const { x, y } = project(at);
            label(ctx, area.code, x, y, { colour: COLOURS.muted, font: "10px system-ui, sans-serif" });
        });
        layout.blocks.forEach((block) => {
            const placed = blockNamePlacement(block, project, blockObstacles(block, project, cheBoxes, layout));
            if (!placed) return;
            label(ctx, block.name || block.code, placed.x, placed.y, { font: "700 12px system-ui, sans-serif", colour: COLOURS.block });
        });
        layout.berths.forEach((berth) => {
            const start = project(berth.points[0]);
            const end = project(berth.points[berth.points.length - 1]);
            // Under the berth line on the quay side, clear of the bollard numbers above it.
            const side = berth.waterSide === "right" ? -1 : 1;
            const dx = end.x - start.x;
            const dy = end.y - start.y;
            const length = Math.hypot(dx, dy) || 1;
            const nx = (-dy / length) * side;
            const ny = (dx / length) * side;
            label(ctx, berth.code || berth.name, start.x + dx / length * 6 + nx * 11, start.y + dy / length * 6 + ny * 11,
                { align: "left", font: "700 11px system-ui, sans-serif", colour: COLOURS.berth });
        });
        layout.bollards.forEach((bollard) => {
            const { x, y } = project(bollard.at);
            label(ctx, bollard.label, x, y - 8, { font: "9px system-ui, sans-serif", colour: COLOURS.muted });
        });
        layout.transferLanes.forEach((lane) => {
            const at = midpoint(lane.points);
            if (!at) return;
            const { x, y } = project(at);
            label(ctx, lane.code, x, y + 11, { font: "600 10px system-ui, sans-serif", colour: COLOURS.position });
        });
    }

    // Icons are drawn pointing up (canvas -y = forward) and rotated by the heading.
    function drawIcon(ctx, kind, size, fill) {
        const s = size;
        ctx.fillStyle = fill;
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.25;
        if (kind === "qc") {
            // Gantry portal on the quay, boom reaching forward over the water.
            ctx.fillRect(-s * 0.36, -s * 0.12, s * 0.72, s * 0.42);
            ctx.strokeRect(-s * 0.36, -s * 0.12, s * 0.72, s * 0.42);
            ctx.fillRect(-s * 0.08, -s * 0.62, s * 0.16, s * 0.98);
            ctx.strokeRect(-s * 0.08, -s * 0.62, s * 0.16, s * 0.98);
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(-s * 0.06, -s * 0.48, s * 0.12, s * 0.1);
            [[-0.36, -0.12], [0.36, -0.12], [-0.36, 0.3], [0.36, 0.3]].forEach(([x, y]) => {
                ctx.beginPath();
                ctx.arc(x * s, y * s, Math.max(s * 0.05, 1.5), 0, Math.PI * 2);
                ctx.fill();
            });
        } else if (kind === "rtg") {
            // Two tyre beams along the travel direction, joined by two girders.
            const w = s * 0.62;
            const l = s * 0.9;
            const beam = Math.max(s * 0.12, 3);
            ctx.fillRect(-w / 2, -l / 2, beam, l);
            ctx.strokeRect(-w / 2, -l / 2, beam, l);
            ctx.fillRect(w / 2 - beam, -l / 2, beam, l);
            ctx.strokeRect(w / 2 - beam, -l / 2, beam, l);
            ctx.fillRect(-w / 2, -l / 2, w, beam * 0.8);
            ctx.fillRect(-w / 2, l / 2 - beam * 0.8, w, beam * 0.8);
            ctx.beginPath();
            ctx.moveTo(0, -l / 2 - s * 0.22);
            ctx.lineTo(-s * 0.12, -l / 2 - s * 0.04);
            ctx.lineTo(s * 0.12, -l / 2 - s * 0.04);
            ctx.closePath();
            ctx.fill();
        } else if (kind === "tt") {
            // Tractor cab in front, chassis behind.
            const w = s * 0.46;
            ctx.fillRect(-w / 2, -s * 0.5, w, s * 0.3);
            ctx.strokeRect(-w / 2, -s * 0.5, w, s * 0.3);
            ctx.globalAlpha = 0.8;
            ctx.fillRect(-w / 2, -s * 0.16, w, s * 0.66);
            ctx.globalAlpha = 1;
            ctx.strokeRect(-w / 2, -s * 0.16, w, s * 0.66);
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(-w * 0.32, -s * 0.46, w * 0.64, s * 0.08);
        } else {
            ctx.fillRect(-s * 0.3, -s * 0.4, s * 0.6, s * 0.8);
            ctx.strokeRect(-s * 0.3, -s * 0.4, s * 0.6, s * 0.8);
            ctx.fillStyle = "#ffffff";
            ctx.beginPath();
            ctx.moveTo(0, -s * 0.34);
            ctx.lineTo(-s * 0.16, -s * 0.06);
            ctx.lineTo(s * 0.16, -s * 0.06);
            ctx.closePath();
            ctx.fill();
        }
    }

    function drawChe(ctx, item, projection, selected) {
        const at = chePoint(item);
        if (!at) return null;
        const { x, y } = projection.project(at);
        const kind = classifyChe(item.type, item.name);
        const size = iconSize(kind, projection.scale);
        const state = cheState(item);
        if (selected) {
            ctx.beginPath();
            ctx.arc(x, y, size * 0.62 + 5, 0, Math.PI * 2);
            ctx.fillStyle = "rgba(255,255,255,0.75)";
            ctx.fill();
            ctx.strokeStyle = COLOURS.halo;
            ctx.lineWidth = 2.5;
            ctx.stroke();
        }
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate((normalizeHeading(item.rotation) - (projection.bearing || 0)) * Math.PI / 180);
        if (state === "stale") ctx.globalAlpha = 0.75;
        drawIcon(ctx, kind, size, STATE_STYLE[state].fill);
        ctx.restore();
        label(ctx, item.name, x, y - size * 0.62 - (selected ? 12 : 8), {
            font: selected ? "700 12px system-ui, sans-serif" : "600 11px system-ui, sans-serif",
            colour: "#18201f",
        });
        return { id: item.id, x, y, r: size * 0.6, kind, state };
    }

    function drawScaleBar(ctx, projection, width, height, overlay) {
        const target = 90 / projection.scale;
        const steps = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000];
        const metres = steps.find((step) => step >= target) || steps[steps.length - 1];
        const px = metres * projection.scale;
        const x = width - px - 16;
        const y = height - 18;
        if (overlay) {
            // A pale backing, so the bar and the arrow read on a street or satellite picture.
            ctx.fillStyle = "rgba(255,255,255,0.8)";
            ctx.fillRect(x - 8, y - 25, px + 16, 33);
        }
        ctx.strokeStyle = COLOURS.label;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(x, y - 4); ctx.lineTo(x, y); ctx.lineTo(x + px, y); ctx.lineTo(x + px, y - 4);
        ctx.stroke();
        label(ctx, `${metres} m`, x + px / 2, y - 9, { font: "10px system-ui, sans-serif" });
        // North arrow: north is up unless the view is turned (D-107), then it points where north is.
        ctx.fillStyle = COLOURS.label;
        if (projection.bearing) {
            const cx = width - 34;
            const cy = 34;
            const angle = -projection.bearing * Math.PI / 180;
            const ux = Math.sin(angle);
            const uy = -Math.cos(angle);
            const at = (along, across) => [cx + ux * along - uy * across, cy + uy * along + ux * across];
            if (overlay) {
                ctx.fillStyle = "rgba(255,255,255,0.8)";
                ctx.beginPath();
                ctx.arc(cx, cy, 24, 0, Math.PI * 2);
                ctx.fill();
                ctx.fillStyle = COLOURS.label;
            }
            const tip = at(12, 0);
            const left = at(-6, -6);
            const right = at(-6, 6);
            ctx.beginPath();
            ctx.moveTo(tip[0], tip[1]); ctx.lineTo(left[0], left[1]); ctx.lineTo(right[0], right[1]);
            ctx.closePath();
            ctx.fill();
            const mark = at(-14, 0);
            label(ctx, "N", mark[0], mark[1], { font: "700 10px system-ui, sans-serif" });
            return;
        }
        if (overlay) {
            ctx.fillStyle = "rgba(255,255,255,0.8)";
            ctx.fillRect(width - 36, 8, 28, 40);
            ctx.fillStyle = COLOURS.label;
        }
        ctx.beginPath();
        ctx.moveTo(width - 22, 14); ctx.lineTo(width - 28, 30); ctx.lineTo(width - 16, 30);
        ctx.closePath();
        ctx.fill();
        label(ctx, "N", width - 22, 38, { font: "700 10px system-ui, sans-serif" });
    }

    function drawFallbackGrid(ctx, width, height, padding) {
        const pad = padding === undefined ? FALLBACK_PADDING_PX : padding;
        ctx.strokeStyle = "#dce3e0";
        ctx.lineWidth = 1;
        for (let i = 0; i <= 10; i += 1) {
            const x = pad + (width - pad * 2) * i / 10;
            const y = pad + (height - pad * 2) * i / 10;
            ctx.beginPath(); ctx.moveTo(x, pad); ctx.lineTo(x, height - pad); ctx.stroke();
            ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(width - pad, y); ctx.stroke();
        }
    }

    // Draws everything; returns the CHE hit points (CSS pixels), the projection used and,
    // for the base map, the camera that matches it. scene.basemap: draw see-through over the map
    // in Web Mercator (the caller shows the map behind the canvas).
    function drawScene(ctx, scene) {
        const { width, height } = scene;
        const layout = scene.layout || emptyLayout();
        const ches = scene.ches || [];
        const empty = isEmptyLayout(layout);
        const bounds = computeBounds(layout, ches, scene.origin);
        const padding = viewPadding(layout, ches, bounds, width, height);
        const overlay = Boolean(scene.basemap);
        const projection = overlay ? mapViewProjection(bounds, width, height, padding) : createProjection(bounds, width, height, padding);
        ctx.clearRect(0, 0, width, height);
        if (!overlay) {
            ctx.fillStyle = COLOURS.background;
            ctx.fillRect(0, 0, width, height);
        }
        if (empty) {
            if (!overlay) drawFallbackGrid(ctx, width, height, padding);
        } else {
            drawLayout(ctx, layout, projection, overlay);
            drawLayoutLabels(ctx, layout, projection, cheScreenBoxes(ches, projection));
        }
        const points = [];
        // The selected CHE goes last so its halo and label sit on top.
        const ordered = ches.filter((item) => item.id !== scene.selectedId)
            .concat(ches.filter((item) => item.id === scene.selectedId));
        ordered.forEach((item) => {
            const point = drawChe(ctx, item, projection, item.id === scene.selectedId);
            if (point) points.push(point);
        });
        if (!empty) drawBayLabels(ctx, layout, projection);
        drawScaleBar(ctx, projection, width, height, overlay);
        return { points, projection };
    }

    /* ---------- smooth live updates ---------- */

    function shortestTurn(from, to) {
        return ((to - from + 540) % 360) - 180;
    }

    // A Unix-ms stamp: the live payload's generated_at, or a Date / number already in ms.
    function parseStamp(value) {
        if (value === null || value === undefined || value === "") return null;
        if (typeof value === "number") return Number.isFinite(value) ? value : null;
        const date = value instanceof Date ? value : new Date(value);
        const time = date.getTime();
        return Number.isNaN(time) ? null : time;
    }

    // The gap used to judge a jump. Unusable, tiny, zero or negative values fall back to the
    // configured poll interval; a huge gap is capped.
    function clampElapsed(raw, nominalMs) {
        const fallback = num(nominalMs) !== null && nominalMs > 0 ? nominalMs : GLIDE_ELAPSED_MIN_MS;
        if (!Number.isFinite(raw) || raw < GLIDE_ELAPSED_MIN_MS) return fallback;
        if (raw > GLIDE_ELAPSED_MAX_MS) return GLIDE_ELAPSED_MAX_MS;
        return raw;
    }

    // The farthest (metres) a machine of this kind can plausibly move in elapsedMs.
    function maxGlideStepM(kind, elapsedMs) {
        const ceiling = GLIDE_SPEED_CEILING_MPS[kind] || GLIDE_SPEED_CEILING_MPS.other;
        return ceiling * GLIDE_TIME_SCALE_HEADROOM * (elapsedMs / 1000);
    }

    // Ids whose step from the previous reported point to the next one is too long to glide.
    function glideSnapIds(previous, next, intervalMs) {
        const before = new Map((previous || []).map((item) => [item.id, item]));
        const snapped = new Set();
        (next || []).forEach((item) => {
            const from = chePoint(before.get(item.id));
            const to = chePoint(item);
            if (!from || !to) return;
            if (distanceM(from, to) > maxGlideStepM(classifyChe(item.type, item.name), intervalMs)) snapped.add(item.id);
        });
        return snapped;
    }

    // Positions and headings between two polls, for a glide. A CHE that is new is drawn where it is,
    // and one in snapIds jumps to its new point.
    function interpolate(previous, next, ratio, snapIds) {
        const before = new Map((previous || []).map((item) => [item.id, item]));
        const t = Math.min(Math.max(ratio, 0), 1);
        return next.map((item) => {
            const old = before.get(item.id);
            if (!old || !chePoint(old) || !chePoint(item)) return item;
            if (snapIds && snapIds.has(item.id)) return item;
            const from = normalizeHeading(old.rotation);
            return {
                ...item,
                latitude: old.latitude + (item.latitude - old.latitude) * t,
                longitude: old.longitude + (item.longitude - old.longitude) * t,
                rotation: normalizeHeading(from + shortestTurn(from, normalizeHeading(item.rotation)) * t),
            };
        });
    }

    // Raw gap (ms) between two successive updates: null when there is no previous update or no
    // usable stamp pair and no clock pair. Not clamped, so a stale gap stays visible.
    function rawGap(previousPayloadTime, payloadTime, previousEventNow, eventNow) {
        if (payloadTime !== null && previousPayloadTime !== null) return payloadTime - previousPayloadTime;
        if (previousEventNow !== null) return eventNow - previousEventNow;
        return null;
    }

    // D-124: a gap longer than GLIDE_STALE_GAP_FACTOR times the nominal poll interval is stale.
    function isStaleGap(raw, nominalMs) {
        const nominal = num(nominalMs);
        if (raw === null || !Number.isFinite(raw) || nominal === null || nominal <= 0) return false;
        return raw > GLIDE_STALE_GAP_FACTOR * nominal;
    }

    // D-124: the glide lasts the measured poll interval, so a marker reaches its new point about
    // when the next update lands instead of arriving early and waiting. A late poll (gap above the
    // configured interval) stretches the glide to that gap. A gap that is missing, early, tiny,
    // zero or negative keeps the configured interval, so an update that lands early (mid-glide)
    // does not make the next glide rush. A long but not stale gap is capped at the stale limit.
    function glideSpan(raw, nominalMs) {
        const nominal = num(nominalMs) !== null && nominalMs > 0 ? nominalMs : 0;
        if (raw === null || !Number.isFinite(raw) || raw < GLIDE_ELAPSED_MIN_MS || raw <= nominal) return nominal;
        return Math.min(raw, GLIDE_STALE_GAP_FACTOR * nominal);
    }

    /* ---------- wiring ---------- */

    function readJson(doc, id, fallback) {
        const element = doc.getElementById(id);
        if (!element) return fallback;
        try {
            const value = JSON.parse(element.textContent);
            return value === null || value === undefined ? fallback : value;
        } catch (error) {
            return fallback;
        }
    }

    let current = null;

    function createMap(win, doc, options = {}) {
        const canvas = doc.getElementById("equipment-map");
        if (!canvas || typeof canvas.getContext !== "function") return null;
        const ctx = canvas.getContext("2d");
        if (!ctx) return null;
        const config = readJson(doc, "equipment-live-config", {}) || {};
        const layoutData = extractLayout(readJson(doc, "equipment-layout-data", []));
        const origin = lonLat(readJson(doc, "equipment-map-origin", null));
        const basemapApi = options.basemap || win.EquipmentConsoleBasemap || null;
        const inspector = doc.querySelector("[data-role=\"inspector-live\"]");
        const state = {
            ches: readJson(doc, "equipment-map-data", []),
            drawn: null,
            points: [],
            selectedId: inspector ? Number(inspector.getAttribute("data-equipment-id")) : null,
            width: 0,
            height: 0,
            tween: null,
            framePending: false,
            snapNext: false,
            lastPayloadTime: null,
            lastEventNow: null,
            heartbeatNow: null,
        };
        let basemap = null;
        const now = options.now || (() => (win.performance && win.performance.now ? win.performance.now() : Date.now()));
        const raf = options.requestAnimationFrame || (win.requestAnimationFrame ? win.requestAnimationFrame.bind(win) : null);
        const navigate = options.navigate || ((url) => { win.location.href = url; });

        function render() {
            const ratio = win.devicePixelRatio || 1;
            const rect = canvas.getBoundingClientRect();
            const width = Math.max(1, rect.width);
            const height = Math.max(1, rect.height);
            if (width !== state.width || height !== state.height || canvas.width !== Math.round(width * ratio)) {
                canvas.width = Math.max(1, Math.round(width * ratio));
                canvas.height = Math.max(1, Math.round(height * ratio));
                state.width = width;
                state.height = height;
            }
            ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
            const ches = state.drawn || state.ches;
            const overlay = Boolean(basemap && basemap.overlay());
            const scene = { width, height, layout: layoutData, ches, selectedId: state.selectedId, origin, basemap: overlay };
            state.points = drawScene(ctx, scene).points;
            canvas.setAttribute("data-che-count", String(state.points.length));
            canvas.setAttribute("data-layout", isEmptyLayout(layoutData) ? "none" : "drawn");
            canvas.setAttribute("data-basemap", overlay ? "on" : "off");
            if (basemap) {
                // The base map follows the view the canvas uses, also while it is still loading.
                const bounds = computeBounds(layoutData, ches, origin);
                const padding = viewPadding(layoutData, ches, bounds, width, height);
                basemap.sync(mapViewProjection(bounds, width, height, padding).camera, width, height);
            }
        }

        // Map toggle (POL-10). Without the module, or without a place to put a map, only Off exists.
        function hasGeo() {
            const ches = state.drawn || state.ches;
            return Boolean(origin) || !isEmptyLayout(layoutData) || (Array.isArray(ches) && ches.some((item) => chePoint(item)));
        }
        if (basemapApi && doc.getElementById("equipment-basemap")) {
            try {
                basemap = basemapApi.createController(win, doc, { hasGeo: hasGeo(), onChange: () => render() });
            } catch (error) {
                basemap = null;
            }
        }

        // The glide lasts one poll interval: the live config carries the poller's own interval, else
        // the live script's constant. With neither there is nothing to glide over, so markers snap.
        function glideDuration() {
            const live = win.EquipmentConsoleLive;
            const ms = [options.glideMs, config.interval_ms, live && live.INTERVAL_MS].map(num).find((value) => value !== null);
            return ms > 0 ? ms : 0;
        }

        function reducedMotion() {
            try {
                return Boolean(win.matchMedia && win.matchMedia(REDUCED_MOTION_QUERY).matches);
            } catch (error) {
                return false;
            }
        }

        // Stop gliding: the markers sit on their newest points.
        function settle() {
            state.tween = null;
            state.drawn = null;
        }

        function schedule() {
            if (state.framePending || !raf) return;
            state.framePending = true;
            raf(() => {
                state.framePending = false;
                step();
            });
        }

        function step() {
            const tween = state.tween;
            if (!tween) return;
            const ratio = (now() - tween.start) / tween.duration;
            if (ratio >= 1) {
                settle();
                render();
                return;
            }
            state.drawn = interpolate(tween.from, state.ches, ratio, tween.snapIds);
            render();
            schedule();
        }

        // Prefer the payload's generated_at (same clock on both updates); else the time between
        // these events (now()). The first update, or one with no usable stamp, uses the configured
        // interval. Times are recorded even when this update snaps, so the next gap is honest.
        function elapsedForStep(timing) {
            const payloadT = parseStamp(timing && timing.generated_at);
            const eventNow = now();
            let raw = rawGap(state.lastPayloadTime, payloadT, state.lastEventNow, eventNow);
            // D-124: successful 304 polls since the last payload are heartbeats. The gap is then
            // measured on the local clock from the last heartbeat (or the last payload if it is
            // later), not from the last payload's generated_at, so an idle stretch is not stale.
            if (state.heartbeatNow !== null && state.lastEventNow !== null) {
                raw = eventNow - Math.max(state.heartbeatNow, state.lastEventNow);
            }
            state.heartbeatNow = null;
            const elapsed = clampElapsed(raw, glideDuration());
            if (payloadT !== null) state.lastPayloadTime = payloadT;
            state.lastEventNow = eventNow;
            return { elapsed, raw };
        }

        // D-124: the setting OES_MAP_SMOOTH_MOVEMENT_ENABLED reaches the page as
        // smooth_movement in the live config. Only an explicit false switches gliding off;
        // a page without the key keeps gliding (the setting's default is on).
        function smoothMovement() {
            if (options.smoothMovement !== undefined) return options.smoothMovement !== false;
            return config.smooth_movement !== false;
        }

        function update(items, timing) {
            if (!Array.isArray(items)) return;
            const previousTargets = state.ches;
            // A newer point while gliding starts from where the marker is drawn now: no snap back.
            const from = state.drawn || state.ches;
            state.ches = items;
            if (basemap) basemap.setGeo(hasGeo());
            const nominal = glideDuration();
            const { elapsed, raw } = elapsedForStep(timing);
            const duration = glideSpan(raw, nominal);
            const snap = !smoothMovement() || state.snapNext || doc.hidden === true || reducedMotion()
                || !raf || duration <= 0 || isStaleGap(raw, nominal);
            state.snapNext = false;
            if (snap) {
                settle();
                render();
                return;
            }
            const snapIds = glideSnapIds(previousTargets, items, elapsed);
            state.tween = { from, start: now(), duration, snapIds, elapsed };
            state.drawn = interpolate(from, items, 0, snapIds);
            schedule();
            render();
        }

        // A hidden tab does not animate; coming back, the markers snap to the newest point and the
        // first poll after the return snaps too (the old position says nothing about the new one).
        doc.addEventListener("visibilitychange", () => {
            settle();
            if (doc.hidden !== true) state.snapNext = true;
            render();
        });

        function select(id) {
            state.selectedId = id;
            doc.querySelectorAll("[data-equipment-id]").forEach((row) => {
                if (row.tagName !== "TR") return;
                row.className = Number(row.getAttribute("data-equipment-id")) === id ? "selected" : "";
            });
            render();
            const site = config.site_id ? `site_id=${encodeURIComponent(config.site_id)}&` : "";
            navigate(`?${site}equipment=${id}`);
        }

        function eventPoint(event) {
            const rect = canvas.getBoundingClientRect();
            return [event.clientX - rect.left, event.clientY - rect.top];
        }

        canvas.addEventListener("click", (event) => {
            const [x, y] = eventPoint(event);
            const id = hitTest(state.points, x, y);
            if (id !== null) select(id);
        });
        canvas.addEventListener("mousemove", (event) => {
            const [x, y] = eventPoint(event);
            const id = hitTest(state.points, x, y);
            canvas.style.cursor = id === null ? "default" : "pointer";
            const item = id === null ? null : state.ches.find((che) => che.id === id);
            canvas.setAttribute("title", item ? item.name : "");
        });
        win.addEventListener("resize", render);
        // POL-3: each live poll hands over fresh positions, headings and actions.
        doc.addEventListener("oes:equipment-live", (event) => update(event.detail && event.detail.items, event.detail));
        // D-124: a 304 no-change poll is a heartbeat for gap timing only; nothing is redrawn.
        doc.addEventListener("oes:equipment-live-unchanged", () => {
            if (doc.hidden === true) return;
            state.heartbeatNow = now();
        });
        render();
        // The saved choice of this tab (a click on a CHE reloads the page); Off on a new tab.
        if (basemap) basemap.restore();
        const api = { state, render, update, select, layout: layoutData, basemap, origin };
        current = api;
        return api;
    }

    return {
        DEFAULT_VIEW,
        FALLBACK_PADDING_PX,
        GLIDE_SPEED_CEILING_MPS,
        GLIDE_TIME_SCALE_HEADROOM,
        GLIDE_ELAPSED_MIN_MS,
        GLIDE_ELAPSED_MAX_MS,
        GLIDE_STALE_GAP_FACTOR,
        glideSpan,
        isStaleGap,
        PADDING_PX,
        STATE_STYLE,
        classifyChe,
        cheColour,
        cheState,
        computeBounds,
        createMap,
        createProjection,
        drawScene,
        extractLayout,
        hitTest,
        iconSize,
        interpolate,
        glideSnapIds,
        maxGlideStepM,
        clampElapsed,
        parseStamp,
        isEmptyLayout,
        layoutPoints,
        mapViewProjection,
        mercatorProjection,
        pileCells,
        evenBayCells,
        bayLabelPlan,
        blockNamePlacement,
        blockObstacles,
        cheScreenBoxes,
        laneLabelBoxes,
        viewPadding,
        viewProjection,
        slicePolyline,
        // The console started on this page (a hook for browser checks).
        get current() { return current; },
    };
}));
