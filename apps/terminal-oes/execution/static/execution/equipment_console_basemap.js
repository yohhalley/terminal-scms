/*
 * POL-10: the optional geographic base map under the drawn layout on the OES
 * equipment console (D-096).
 *
 * A "Map" toggle (Off / Street / Satellite) puts a MapLibre base map behind the
 * drawn layout. Same setup as the MiniTOS terminal editor
 * (terminal_editor_map_tools.js basemapStyle): OpenFreeMap "liberty" for Street,
 * Esri World Imagery raster for Satellite, MapLibre GL 4.7.1 from unpkg. The map
 * is only a picture behind the canvas: the console draws the layout and the live
 * CHEs itself and fits its own view to the Site (equipment_console_layout.js,
 * mercatorProjection / mapViewProjection), and this module moves the map camera
 * (centre, zoom and bearing: D-107 opens a Lazaro Cardenas Site turned to -92.8) to that
 * same view, so both always line up.
 *
 * Offline first:
 *  - Off is the default. Opening the console makes no external request.
 *  - MapLibre (JS and CSS) is only fetched when Street or Satellite is chosen,
 *    once; the loader promise is cached, so switching again is instant.
 *  - If the library or the tiles do not load (offline, blocked, no WebGL), the map
 *    is dropped, a short note says so, and the drawn layout carries on unchanged.
 *    Nothing here throws into the page.
 *
 * The OES container serves no static files, so the page inlines this file; Node
 * tests load the same file.
 */
(function (global, factory) {
    "use strict";

    const basemap = factory();
    if (typeof module === "object" && module.exports) module.exports = basemap;
    if (global) global.EquipmentConsoleBasemap = basemap;
}(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    const MAPLIBRE_VERSION = "4.7.1";
    const MAPLIBRE_BASE = `https://unpkg.com/maplibre-gl@${MAPLIBRE_VERSION}/dist/`;
    const MAPLIBRE_JS = `${MAPLIBRE_BASE}maplibre-gl.js`;
    const MAPLIBRE_CSS = `${MAPLIBRE_BASE}maplibre-gl.css`;
    // Subresource integrity for the pinned files: a changed or tampered file is not run.
    const MAPLIBRE_JS_INTEGRITY = "sha384-SYKAG6cglRMN0RVvhNeBY0r3FYKNOJtznwA0v7B5Vp9tr31xAHsZC0DqkQ/pZDmj";
    const MAPLIBRE_CSS_INTEGRITY = "sha384-MinO0mNliZ3vwppuPOUnGa+iq619pfMhLVUXfC4LHwSCvF9H+6P/KO4Q7qBOYV5V";
    const LOAD_TIMEOUT_MS = 15000;
    const STORAGE_KEY = "oes.console.basemap";
    const MODES = ["off", "street", "satellite"];

    const NOTES = {
        loading: "Loading the map\u2026",
        library: "The map could not be loaded (offline or blocked). Showing the drawn layout only. Click the map button again to retry.",
        webgl: "This browser cannot show the map (WebGL is unavailable). Showing the drawn layout only.",
        tiles: "Map tiles could not be loaded (offline or blocked). Showing the drawn layout only. Click the map button again to retry.",
        partial: "Some map tiles could not be loaded.",
        nogeo: "No map location is set for this site.",
    };

    // Street and Satellite styles: the same URLs and raster settings as MiniTOS
    // terminal_editor_map_tools.js basemapStyle() ("streets" there is "street" here).
    function basemapStyle(mode) {
        if (mode === "street") return "https://tiles.openfreemap.org/styles/liberty";
        return {
            version: 8,
            glyphs: "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf",
            sources: {
                basemap: {
                    type: "raster",
                    tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
                    tileSize: 256,
                    attribution: "Tiles &copy; Esri and data providers",
                },
            },
            layers: [{ id: "basemap", type: "raster", source: "basemap", paint: { "raster-saturation": -0.18, "raster-opacity": 0.86 } }],
        };
    }

    // The credits the providers ask for, shown under the map while it is on.
    const ATTRIBUTION = {
        street: [
            { text: "OpenFreeMap", href: "https://openfreemap.org" },
            { text: "\u00a9 OpenMapTiles", href: "https://openmaptiles.org/" },
            { text: "Data \u00a9 OpenStreetMap contributors", href: "https://www.openstreetmap.org/copyright" },
        ],
        satellite: [
            { text: "Tiles \u00a9 Esri and data providers", href: "https://www.esri.com/" },
        ],
    };

    function isMode(value) {
        return MODES.indexOf(value) !== -1;
    }

    /* ---------- lazy, cached MapLibre loader ---------- */

    // load() resolves with window.maplibregl. The first call adds the CSS and the
    // script to <head>; later calls (and calls made while it loads) share the same
    // promise. A failed load is forgotten, so a later click can try again.
    function createLoader(win, doc, options = {}) {
        const timeoutMs = options.timeoutMs || LOAD_TIMEOUT_MS;
        const setTimer = options.setTimeout || ((fn, ms) => win.setTimeout(fn, ms));
        const clearTimer = options.clearTimeout || ((id) => win.clearTimeout(id));
        let promise = null;
        const loader = {
            requests: 0,
            load() {
                if (win.maplibregl && typeof win.maplibregl.Map === "function") return Promise.resolve(win.maplibregl);
                if (promise) return promise;
                loader.requests += 1;
                const added = [];
                promise = new Promise((resolve, reject) => {
                    let pending = 2;
                    let done = false;
                    let timer = null;
                    const fail = (message) => {
                        if (done) return;
                        done = true;
                        if (timer !== null) clearTimer(timer);
                        reject(new Error(message));
                    };
                    const ok = () => {
                        pending -= 1;
                        if (pending > 0 || done) return;
                        if (!win.maplibregl || typeof win.maplibregl.Map !== "function") {
                            fail("MapLibre did not start");
                            return;
                        }
                        done = true;
                        if (timer !== null) clearTimer(timer);
                        resolve(win.maplibregl);
                    };
                    try {
                        const head = doc.head || doc.documentElement;
                        const link = doc.createElement("link");
                        link.rel = "stylesheet";
                        link.href = MAPLIBRE_CSS;
                        link.integrity = MAPLIBRE_CSS_INTEGRITY;
                        link.crossOrigin = "anonymous";
                        link.onload = ok;
                        link.onerror = () => fail("MapLibre CSS did not load");
                        const script = doc.createElement("script");
                        script.src = MAPLIBRE_JS;
                        script.integrity = MAPLIBRE_JS_INTEGRITY;
                        script.crossOrigin = "anonymous";
                        script.async = true;
                        script.onload = ok;
                        script.onerror = () => fail("MapLibre script did not load");
                        added.push(link, script);
                        head.appendChild(link);
                        head.appendChild(script);
                        timer = setTimer(() => fail("MapLibre load timed out"), timeoutMs);
                    } catch (error) {
                        fail(String(error && error.message || error));
                    }
                }).catch((error) => {
                    promise = null;
                    added.forEach((node) => { if (node.parentNode) node.parentNode.removeChild(node); });
                    throw error;
                });
                return promise;
            },
        };
        return loader;
    }

    /* ---------- the Map toggle ---------- */

    function sameCamera(a, b) {
        return a && b
            && Math.abs(a.center[0] - b.center[0]) < 1e-9
            && Math.abs(a.center[1] - b.center[1]) < 1e-9
            && Math.abs(a.zoom - b.zoom) < 1e-6
            && Math.abs((a.bearing || 0) - (b.bearing || 0)) < 1e-6;
    }

    function readStored(win) {
        try {
            const value = win.sessionStorage && win.sessionStorage.getItem(STORAGE_KEY);
            return isMode(value) ? value : "off";
        } catch (error) {
            return "off";
        }
    }

    function writeStored(win, mode) {
        try {
            if (win.sessionStorage) win.sessionStorage.setItem(STORAGE_KEY, mode);
        } catch (error) {
            /* storage can be blocked; the toggle still works */
        }
    }

    /*
     * State machine. mode: off | street | satellite (what the user chose).
     * status: off | loading | ready | partial | failed (what the map is doing).
     * overlay() is true while the map is showing (ready or partial): that is when
     * the layout is drawn see-through over it. In every other state the layout is
     * drawn exactly as with Map off.
     *
     * options: hasGeo (can a map be placed at all), onChange(state), loader,
     * persist (default true), setTimeout / clearTimeout (tests).
     */
    function createController(win, doc, options = {}) {
        const loader = options.loader || createLoader(win, doc, options);
        const setTimer = options.setTimeout || ((fn, ms) => win.setTimeout(fn, ms));
        const clearTimer = options.clearTimeout || ((id) => win.clearTimeout(id));
        const timeoutMs = options.timeoutMs || LOAD_TIMEOUT_MS;
        const persist = options.persist !== false;
        const buttons = Array.prototype.slice.call(doc.querySelectorAll("[data-map-mode]"));
        const noteElement = doc.querySelector("[data-role=\"map-note\"]");
        const creditElement = doc.querySelector("[data-role=\"map-attribution\"]");
        const container = doc.getElementById("equipment-basemap");
        const frame = container && container.parentNode;
        const state = { mode: "off", status: "off", reason: "", note: "", tilesLoaded: 0, tileErrors: 0 };
        let hasGeo = options.hasGeo !== false;
        let map = null;
        let mapStyleMode = null;
        let camera = null;
        let mapCamera = null;
        let size = null;
        let token = 0;
        let timer = null;
        let destroyed = false;

        function overlay() {
            return state.mode !== "off" && (state.status === "ready" || state.status === "partial");
        }

        function setNote(text) {
            state.note = text || "";
            if (!noteElement) return;
            noteElement.textContent = state.note;
            noteElement.hidden = !state.note;
        }

        function setCredit() {
            if (!creditElement) return;
            while (creditElement.firstChild) creditElement.removeChild(creditElement.firstChild);
            const links = overlay() || state.status === "loading" ? ATTRIBUTION[state.mode] || [] : [];
            creditElement.hidden = links.length === 0;
            links.forEach((entry, index) => {
                if (index) creditElement.appendChild(doc.createTextNode(" \u00b7 "));
                const anchor = doc.createElement("a");
                anchor.href = entry.href;
                anchor.target = "_blank";
                anchor.rel = "noopener noreferrer";
                anchor.textContent = entry.text;
                creditElement.appendChild(anchor);
            });
        }

        function publish() {
            buttons.forEach((button) => {
                const mode = button.getAttribute("data-map-mode");
                button.setAttribute("aria-pressed", mode === state.mode ? "true" : "false");
                if (mode !== "off") button.disabled = !hasGeo;
            });
            if (container) {
                container.setAttribute("data-status", state.status);
                container.style.visibility = overlay() ? "visible" : "hidden";
            }
            if (frame && frame.setAttribute) {
                frame.setAttribute("data-basemap", state.mode);
                frame.setAttribute("data-basemap-status", state.status);
            }
            setCredit();
            if (typeof options.onChange === "function") options.onChange(snapshot());
        }

        function snapshot() {
            return { mode: state.mode, status: state.status, reason: state.reason, note: state.note, overlay: overlay() };
        }

        function clearTimeoutTimer() {
            if (timer !== null) { clearTimer(timer); timer = null; }
        }

        function dropMap() {
            if (map) {
                try { map.remove(); } catch (error) { /* already gone */ }
            }
            map = null;
            mapStyleMode = null;
            mapCamera = null;
        }

        function fail(reason) {
            clearTimeoutTimer();
            dropMap();
            state.status = "failed";
            state.reason = reason;
            setNote(NOTES[reason] || NOTES.library);
            publish();
        }

        function settle() {
            // Everything the map asked for has arrived (or errored): decide how it went.
            if (destroyed || !map) return;
            if (state.tileErrors > 0 && state.tilesLoaded === 0) {
                fail("tiles");
                return;
            }
            clearTimeoutTimer();
            const status = state.tileErrors > 0 ? "partial" : "ready";
            const note = state.tileErrors > 0 ? NOTES.partial : "";
            if (state.status === status && state.note === note) return;   // MapLibre fires idle after every move
            state.status = status;
            state.reason = state.tileErrors > 0 ? "partial" : "";
            setNote(note);
            publish();
        }

        // One set of listeners per map instance (a style change reuses the instance).
        function watch(instance) {
            const live = () => !destroyed && map === instance;
            instance.on("data", (event) => {
                if (!live() || !event || !event.tile || event.dataType !== "source") return;
                state.tilesLoaded += 1;
                // A first tile means the map works: show it without waiting for the rest.
                if (state.status === "loading") settle();
            });
            instance.on("error", (event) => {
                if (!live()) return;
                state.tileErrors += 1;
                const tileError = Boolean(event && (event.tile || event.sourceId));
                if (state.status === "loading" && !tileError) {
                    // Nothing drew yet and it was not a tile: the style itself did not load (Street).
                    fail("tiles");
                } else if (state.status !== "loading") {
                    settle();
                }
            });
            // Everything the map asked for has arrived or failed.
            instance.on("idle", () => { if (live()) settle(); });
        }

        function startTimeout(forToken) {
            clearTimeoutTimer();
            timer = setTimer(() => {
                timer = null;
                if (!destroyed && forToken === token && state.status === "loading") fail("tiles");
            }, timeoutMs);
        }

        function createMap(lib, forToken) {
            const start = camera || { center: [0, 0], zoom: 2, bearing: 0 };
            try {
                map = new lib.Map({
                    container,
                    style: basemapStyle(state.mode),
                    center: start.center,
                    zoom: start.zoom,
                    bearing: start.bearing || 0,
                    interactive: false,
                    attributionControl: false,
                    fadeDuration: 0,
                });
            } catch (error) {
                map = null;
                fail("webgl");
                return;
            }
            mapStyleMode = state.mode;
            mapCamera = camera ? { center: camera.center.slice(), zoom: camera.zoom, bearing: camera.bearing || 0 } : null;
            watch(map);
        }

        function applyMode(forToken) {
            return loader.load().then((lib) => {
                if (destroyed || forToken !== token || state.mode === "off") return;
                state.tilesLoaded = 0;
                state.tileErrors = 0;
                if (!map) {
                    createMap(lib, forToken);
                } else {
                    // Another style (Street <-> Satellite), or a retry of the same one.
                    mapStyleMode = state.mode;
                    map.setStyle(basemapStyle(state.mode), { diff: false });
                }
                if (map) startTimeout(forToken);
            }, () => {
                if (destroyed || forToken !== token || state.mode === "off") return;
                fail("library");
            });
        }

        function syncCamera(force) {
            if (!map || !camera || !size) return;
            try {
                if (force || !sameCamera(mapCamera, camera)) {
                    map.jumpTo({ center: camera.center, zoom: camera.zoom, bearing: camera.bearing || 0, pitch: 0 });
                    mapCamera = { center: camera.center.slice(), zoom: camera.zoom, bearing: camera.bearing || 0 };
                }
            } catch (error) {
                /* a map that cannot move is dropped, the layout carries on */
                fail("webgl");
            }
        }

        // Called on every redraw with the view the canvas uses and its CSS size.
        function sync(nextCamera, width, height) {
            camera = nextCamera;
            const changed = !size || size.width !== width || size.height !== height;
            size = { width, height };
            if (!map) return;
            try {
                if (changed && typeof map.resize === "function") map.resize();
            } catch (error) {
                fail("webgl");
                return;
            }
            syncCamera(changed);
        }

        function setMode(mode) {
            if (destroyed) return snapshot();
            const next = isMode(mode) ? mode : "off";
            if (next !== "off" && !hasGeo) {
                setNote(NOTES.nogeo);
                publish();
                return snapshot();
            }
            const retry = next === state.mode && state.status === "failed";
            if (next === state.mode && !retry) return snapshot();
            token += 1;
            clearTimeoutTimer();
            state.mode = next;
            state.reason = "";
            if (persist) writeStored(win, next);
            if (next === "off") {
                state.status = "off";
                setNote("");
                publish();
                return snapshot();
            }
            state.status = "loading";
            state.tilesLoaded = 0;
            state.tileErrors = 0;
            setNote(NOTES.loading);
            publish();
            applyMode(token);
            return snapshot();
        }

        function setGeo(value) {
            if (Boolean(value) === hasGeo) return;
            hasGeo = Boolean(value);
            if (!hasGeo && state.mode !== "off") setMode("off");
            if (!hasGeo) {
                setNote(NOTES.nogeo);
            } else if (state.note === NOTES.nogeo) {
                setNote("");
            }
            publish();
        }

        buttons.forEach((button) => {
            button.addEventListener("click", () => setMode(button.getAttribute("data-map-mode")));
        });
        setNote(hasGeo ? "" : NOTES.nogeo);
        publish();

        return {
            state,
            overlay,
            setMode,
            setGeo,
            sync,
            snapshot,
            loader,
            // The saved choice of this tab (the toggle survives a click on a CHE, which reloads the page).
            restore() { return setMode(persist ? readStored(win) : "off"); },
            getMap() { return map; },
            destroy() { destroyed = true; clearTimeoutTimer(); dropMap(); },
        };
    }

    return {
        ATTRIBUTION,
        LOAD_TIMEOUT_MS,
        MAPLIBRE_CSS,
        MAPLIBRE_JS,
        MAPLIBRE_VERSION,
        MODES,
        NOTES,
        STORAGE_KEY,
        basemapStyle,
        createController,
        createLoader,
        isMode,
    };
}));
