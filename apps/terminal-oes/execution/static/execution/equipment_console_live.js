/*
 * POL-3 / POL-2 UI: live updates for the OES equipment console.
 *
 * Polls GET /equipment/live.json (POL-1) and updates the CHE list, the map and
 * the selected CHE's inspector in place. It has no dependencies and does not
 * touch the manual-override form or the "Raw telemetry" <details>, so what the
 * operator is typing or has opened survives every update.
 *
 * Operator text comes only from current_action.tag and current_action.summary
 * (Rabbid's POL-2 wording) plus a few plain facts (order, container, step,
 * hand-off partner, start time). Raw status and command fields are never shown.
 *
 * The page inlines this file (see equipment_live_tags.py) because the OES
 * container does not serve static files; Node tests load the same file.
 */
(function (global, factory) {
    "use strict";

    const live = factory();
    if (typeof module === "object" && module.exports) module.exports = live;
    if (global) global.EquipmentConsoleLive = live;
}(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    const INTERVAL_MS = 2000;
    const TIMEOUT_MS = 10000;
    const MISSING = "\u2014";
    const DEFAULT_ZONE = "UTC";

    // Rabbid's tag vocabulary, grouped for colour only.
    const TAG_CATEGORY = {
        "Assigned": "work",
        "Discharging": "work",
        "Loading": "work",
        "Driving": "work",
        "Moving": "work",
        "Stacking": "work",
        "Hand-off": "work",
        "Working": "work",
        "Waiting": "wait",
        "Idle": "idle",
        "Failed": "alert",
        "Cancelled": "alert",
        "Maintenance": "off",
        "Powered off": "off",
        "Unavailable": "off",
    };

    /* ---------- time ---------- */

    function safeZone(zone) {
        if (typeof zone !== "string" || !zone) return DEFAULT_ZONE;
        try {
            new Intl.DateTimeFormat("en-GB", { timeZone: zone });
            return zone;
        } catch (error) {
            return DEFAULT_ZONE;
        }
    }

    function parseTime(value) {
        if (value === null || value === undefined || value === "") return null;
        const date = value instanceof Date ? value : new Date(value);
        return Number.isNaN(date.getTime()) ? null : date;
    }

    function zoneParts(date, zone) {
        const formatter = new Intl.DateTimeFormat("en-GB", {
            timeZone: zone,
            hourCycle: "h23",
            year: "numeric",
            month: "2-digit",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
        });
        const parts = {};
        formatter.formatToParts(date).forEach((part) => { parts[part.type] = part.value; });
        const hour = parts.hour === "24" ? "00" : parts.hour;
        return {
            date: `${parts.year}-${parts.month}-${parts.day}`,
            clock: `${hour}:${parts.minute}:${parts.second}`,
            asUtc: Date.UTC(+parts.year, +parts.month - 1, +parts.day, +hour, +parts.minute, +parts.second),
        };
    }

    function offsetLabel(date, zone) {
        const parts = zoneParts(date, safeZone(zone));
        const minutes = Math.round((parts.asUtc - Math.floor(date.getTime() / 1000) * 1000) / 60000);
        const sign = minutes < 0 ? "-" : "+";
        const hours = Math.floor(Math.abs(minutes) / 60);
        const rest = Math.abs(minutes) % 60;
        return `UTC${sign}${String(hours).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
    }

    // Same label as POL-8: "Europe/Madrid (UTC+01:00)", plain "UTC+00:00" for UTC.
    function zoneLabel(date, zone) {
        const name = safeZone(zone);
        const offset = offsetLabel(date, name);
        return name === DEFAULT_ZONE ? offset : `${name} (${offset})`;
    }

    // "YYYY-MM-DD HH:MM:SS <zone label>"; a missing time is a dash with no zone.
    function formatTerminalTime(value, zone) {
        const date = parseTime(value);
        if (!date) return MISSING;
        const name = safeZone(zone);
        const parts = zoneParts(date, name);
        return `${parts.date} ${parts.clock} ${zoneLabel(date, name)}`;
    }

    function formatStamp(value, zone) {
        const date = parseTime(value);
        if (!date) return "";
        const name = safeZone(zone);
        return `Updated ${zoneParts(date, name).clock} ${offsetLabel(date, name)}`;
    }

    /* ---------- polling ---------- */

    function buildLiveUrl(baseUrl, siteId) {
        const id = siteId === null || siteId === undefined ? "" : String(siteId).trim();
        return id ? `${baseUrl}?site_id=${encodeURIComponent(id)}` : baseUrl;
    }

    function isRedirect(response) {
        return response.type === "opaqueredirect"
            || response.status === 0
            || (response.status >= 300 && response.status < 400 && response.status !== 304);
    }

    function createPoller(options) {
        const intervalMs = options.intervalMs || INTERVAL_MS;
        const timeoutMs = options.timeoutMs || TIMEOUT_MS;
        const now = options.now || (() => new Date());
        const isHidden = options.isHidden || (() => false);
        const state = {
            etag: null,
            inFlight: false,
            running: false,
            timer: null,
            controller: null,
            abortReason: null,
            pollAgain: false,
        };

        function clearTimer() {
            if (state.timer !== null) {
                options.clearTimeout(state.timer);
                state.timer = null;
            }
        }

        function schedule() {
            clearTimer();
            if (!state.running || isHidden() || state.inFlight) return;
            state.timer = options.setTimeout(() => {
                state.timer = null;
                poll();
            }, intervalMs);
        }

        function fail(reason, detail) {
            if (options.onFailure) options.onFailure(reason, detail);
            return reason;
        }

        async function poll() {
            if (state.inFlight) return "skipped";
            if (!state.running || isHidden()) return "hidden";
            clearTimer();
            state.inFlight = true;
            state.abortReason = null;
            const controller = options.AbortController ? new options.AbortController() : null;
            state.controller = controller;
            const timeoutId = options.setTimeout(() => {
                state.abortReason = state.abortReason || "timeout";
                if (controller) controller.abort();
            }, timeoutMs);
            let outcome;
            try {
                const headers = { "Accept": "application/json" };
                if (state.etag) headers["If-None-Match"] = state.etag;
                const request = {
                    credentials: "same-origin",
                    cache: "no-store",
                    redirect: "manual",
                    headers,
                };
                if (controller) request.signal = controller.signal;
                const racing = [options.fetch(options.url, request)];
                if (controller) {
                    racing.push(new Promise((resolve, reject) => {
                        controller.signal.addEventListener("abort", () => reject(new Error("aborted")));
                    }));
                }
                const response = await Promise.race(racing);
                if (isRedirect(response)) {
                    outcome = fail("redirect", response.status);
                } else if (response.status === 304) {
                    if (options.onNotModified) options.onNotModified(now());
                    outcome = "not-modified";
                } else if (response.status === 200) {
                    const payload = await response.json();
                    if (!payload || !Array.isArray(payload.equipment)) {
                        outcome = fail("invalid", 200);
                    } else {
                        try {
                            options.onPayload(payload, now());
                        } catch (error) {
                            throw Object.assign(new Error("render"), { render: true });
                        }
                        const etag = response.headers && response.headers.get ? response.headers.get("ETag") : null;
                        state.etag = etag || null;
                        outcome = "ok";
                    }
                } else {
                    outcome = fail("http", response.status);
                }
            } catch (error) {
                if (error && error.render) {
                    outcome = fail("render", 200);
                } else if (state.abortReason === "hidden" || state.abortReason === "stopped") {
                    outcome = "aborted";
                } else if (state.abortReason === "timeout") {
                    outcome = fail("timeout", null);
                } else {
                    outcome = fail("network", null);
                }
            } finally {
                options.clearTimeout(timeoutId);
                state.inFlight = false;
                state.controller = null;
            }
            if (state.pollAgain) {
                state.pollAgain = false;
                if (state.running && !isHidden()) {
                    poll();
                    return outcome;
                }
            }
            schedule();
            return outcome;
        }

        function abortInFlight(reason) {
            if (state.inFlight && state.controller) {
                state.abortReason = reason;
                state.controller.abort();
            }
        }

        return {
            state,
            poll,
            start() {
                state.running = true;
                return poll();
            },
            stop() {
                state.running = false;
                clearTimer();
                abortInFlight("stopped");
            },
            // Pause while the tab is hidden; poll at once when it is shown again.
            onVisibilityChange() {
                if (!state.running) return;
                if (isHidden()) {
                    clearTimer();
                    abortInFlight("hidden");
                    return;
                }
                clearTimer();
                if (state.inFlight) {
                    state.pollAgain = true;
                } else {
                    poll();
                }
            },
        };
    }

    /* ---------- current action (POL-2) ---------- */

    function tagCategory(tag) {
        return Object.prototype.hasOwnProperty.call(TAG_CATEGORY, tag) ? TAG_CATEGORY[tag] : "idle";
    }

    function text(value) {
        return typeof value === "string" ? value.trim() : "";
    }

    // Only tag and summary are operator wording; nothing else is read from the action.
    function actionSummary(action) {
        if (!action || typeof action !== "object") return { tag: "", summary: "", category: "idle" };
        const tag = text(action.tag);
        const summary = text(action.summary) || tag;
        return { tag, summary, category: tagCategory(tag) };
    }

    // OT-1 (b): the read-only "No result" hint on a leg that has reported nothing for a while. The words
    // (badge, summary, detail) are Rabbid's and come ready-made from the backend; nothing is built here.
    // It is additive: the current-action tag and summary above stay as they are. null = nothing to show.
    const NO_RESULT_BADGE = "No result";

    function noResultView(action) {
        if (!action || typeof action !== "object" || action.no_result !== true) return null;
        const badge = text(action.no_result_badge) || NO_RESULT_BADGE;
        const summary = text(action.no_result_summary) || badge;
        return { badge, summary, detail: text(action.no_result_detail) };
    }

    function actionDetails(action, zone) {
        const details = [];
        if (!action || typeof action !== "object") return details;
        if (action.order_id !== null && action.order_id !== undefined && action.order_id !== "") {
            details.push({ label: "Order", value: `#${action.order_id}` });
        }
        if (text(action.container_number)) {
            details.push({ label: "Container", value: text(action.container_number) });
        }
        const step = Number(action.step_number);
        const total = Number(action.total_steps);
        if (Number.isFinite(step) && action.step_number !== null && step > 0) {
            details.push({
                label: "Step",
                value: Number.isFinite(total) && action.total_steps !== null && total > 0
                    ? `Step ${step} of ${total}` : `Step ${step}`,
            });
        }
        if (text(action.handoff_partner)) {
            details.push({ label: "Hand-off partner", value: text(action.handoff_partner) });
        }
        if (parseTime(action.started_at)) {
            details.push({ label: "Started", value: formatTerminalTime(action.started_at, zone) });
        }
        return details;
    }

    /* ---------- list, facts and map data ---------- */

    // Same rule as the server-rendered dots.
    function statusDot(item) {
        if (!item.device_connected || !item.data_valid) return { className: "status-dot stale", title: "Device disconnected" };
        if (item.stale) return { className: "status-dot stale", title: "Stale" };
        if (!item.powered_on) return { className: "status-dot off", title: "Powered off" };
        if (item.working) return { className: "status-dot busy", title: "Working" };
        return { className: "status-dot live", title: "Online" };
    }

    function isNumber(value) {
        return typeof value === "number" && Number.isFinite(value);
    }

    function fixed(value, digits, suffix) {
        return isNumber(value) ? `${value.toFixed(digits)}${suffix || ""}` : MISSING;
    }

    function energyText(item) {
        if (isNumber(item.energy_level)) return `${Math.round(item.energy_level)}%`;
        if (isNumber(item.fuel_level)) return `${Math.round(item.fuel_level)}%`;
        return MISSING;
    }

    const SOURCE_LABELS = { simulator: "Simulator", manual: "Manual override", "import": "Imported state" };

    function factValues(item, zone) {
        return {
            "Latitude": fixed(item.latitude, 7),
            "Longitude": fixed(item.longitude, 7),
            "Heading": isNumber(item.heading) ? `${item.heading.toFixed(1)}\u00b0` : MISSING,
            "Speed": fixed(item.speed_mps, 2, " m/s"),
            "Fuel": fixed(item.fuel_level, 1, "%"),
            "Energy": fixed(item.energy_level, 1, "%"),
            "Source": SOURCE_LABELS[item.state_source] || text(item.state_source) || MISSING,
            "Device link": item.connected ? "Connected" : "Disconnected",
            "Session": item.simulation_session_id || MISSING,
            "Last seen": formatTerminalTime(item.last_seen, zone),
        };
    }

    function mapItems(equipment) {
        return equipment
            .filter((item) => isNumber(item.latitude) && isNumber(item.longitude))
            .map((item) => mapItem(item, actionSummary(item.current_action)));
    }

    // POL-9: the drawn map colours each CHE by its current-action group.
    function mapItem(item, action) {
        return {
            id: item.id,
            name: item.name,
            type: item.type || "CHE",
            latitude: item.latitude,
            longitude: item.longitude,
            rotation: isNumber(item.heading) ? item.heading : 0,
            powered_on: item.powered_on,
            working: item.working,
            available: item.available,
            stale: item.stale,
            action_tag: action.tag,
            action_category: action.tag ? action.category : "",
        };
    }

    function zoneFor(config, siteId) {
        const zones = (config && config.zones) || {};
        return safeZone(zones[String(siteId)]);
    }

    /* ---------- DOM ---------- */

    function createView(doc, config) {
        const find = (role, root) => (root || doc).querySelector(`[data-role="${role}"]`);
        const stamp = find("live-stamp");
        const lost = find("connection-lost");
        const rows = find("equipment-rows");
        const empty = find("equipment-empty");
        const count = find("equipment-count");
        const inspector = find("inspector-live");
        const selectedId = inspector ? Number(inspector.getAttribute("data-equipment-id")) : null;
        const siteParam = config && config.site_id ? `site_id=${encodeURIComponent(config.site_id)}&` : "";

        function setPill(element, summary, title) {
            if (!element) return;
            if (!summary.tag) {
                element.hidden = true;
                element.textContent = "";
                return;
            }
            element.hidden = false;
            element.className = `action-tag action-${summary.category}`;
            element.textContent = summary.tag;
            element.setAttribute("title", title || summary.summary);
        }

        // The alert-coloured "No result" pill under the action pill; hidden when the leg is not overdue.
        function setNoResultPill(element, view) {
            if (!element) return;
            if (!view) {
                element.hidden = true;
                element.textContent = "";
                element.setAttribute("title", "");
                return;
            }
            element.hidden = false;
            element.className = "action-tag action-alert";
            element.textContent = view.badge;
            element.setAttribute("title", view.detail || view.summary);
        }

        function updateRow(row, item) {
            const dot = find("status-dot", row);
            if (dot) {
                const state = statusDot(item);
                dot.className = state.className;
                dot.setAttribute("title", state.title);
            }
            const name = find("equipment-name", row);
            if (name) name.textContent = item.name;
            const energy = find("equipment-energy", row);
            if (energy) energy.textContent = energyText(item);
            setPill(find("action-tag", row), actionSummary(item.current_action));
            setNoResultPill(find("no-result-tag", row), noResultView(item.current_action));
            row.className = item.id === selectedId ? "selected" : "";
        }

        function createRow(item) {
            const row = doc.createElement("tr");
            row.setAttribute("data-equipment-id", String(item.id));
            const dotCell = doc.createElement("td");
            const dot = doc.createElement("span");
            dot.setAttribute("data-role", "status-dot");
            dotCell.appendChild(dot);
            const nameCell = doc.createElement("td");
            const link = doc.createElement("a");
            link.setAttribute("href", `?${siteParam}equipment=${item.id}`);
            const name = doc.createElement("span");
            name.className = "equipment-name";
            name.setAttribute("data-role", "equipment-name");
            const meta = doc.createElement("span");
            meta.className = "equipment-meta";
            meta.textContent = `${item.type || "CHE"} \u00b7 ${item.enterprise_code}/${item.site_code}`;
            link.appendChild(name);
            link.appendChild(meta);
            const pill = doc.createElement("span");
            pill.setAttribute("data-role", "action-tag");
            pill.hidden = true;
            const noResult = doc.createElement("span");
            noResult.setAttribute("data-role", "no-result-tag");
            noResult.hidden = true;
            nameCell.appendChild(link);
            nameCell.appendChild(pill);
            nameCell.appendChild(noResult);
            const energy = doc.createElement("td");
            energy.className = "equipment-energy";
            energy.setAttribute("data-role", "equipment-energy");
            row.appendChild(dotCell);
            row.appendChild(nameCell);
            row.appendChild(energy);
            updateRow(row, item);
            return row;
        }

        function syncList(equipment) {
            if (count) count.textContent = String(equipment.length);
            if (empty) empty.hidden = equipment.length > 0;
            if (!rows) return;
            const existing = Array.from(rows.querySelectorAll("[data-equipment-id]"));
            const sameSet = existing.length === equipment.length
                && existing.every((row, index) => Number(row.getAttribute("data-equipment-id")) === equipment[index].id);
            if (sameSet) {
                existing.forEach((row, index) => updateRow(row, equipment[index]));
                return;
            }
            // Equipment appeared or went away: rebuild only the list rows.
            rows.textContent = "";
            equipment.forEach((item) => rows.appendChild(createRow(item)));
        }

        function updateInspector(item) {
            if (!inspector || !item) return;
            const zone = zoneFor(config, item.site_id);
            const summary = actionSummary(item.current_action);
            const section = find("current-action", inspector);
            if (section) {
                setPill(find("action-tag-detail", section), summary);
                const line = find("action-summary", section);
                if (line) line.textContent = summary.summary || "No current action reported.";
                const hint = find("no-result", section);
                if (hint) {
                    const view = noResultView(item.current_action);
                    hint.hidden = !view;
                    setNoResultPill(find("no-result-tag-detail", hint), view);
                    const summaryLine = find("no-result-summary", hint);
                    if (summaryLine) summaryLine.textContent = view ? view.summary : "";
                    const detailLine = find("no-result-detail", hint);
                    if (detailLine) detailLine.textContent = view ? view.detail : "";
                }
                const list = find("action-details", section);
                if (list) {
                    list.textContent = "";
                    const details = actionDetails(item.current_action, zone);
                    list.hidden = details.length === 0;
                    details.forEach((entry) => {
                        const wrap = doc.createElement("div");
                        const term = doc.createElement("dt");
                        term.textContent = entry.label;
                        const value = doc.createElement("dd");
                        value.textContent = entry.value;
                        wrap.appendChild(term);
                        wrap.appendChild(value);
                        list.appendChild(wrap);
                    });
                }
            }
            const stale = find("stale-flag", inspector);
            if (stale) stale.hidden = !item.stale;
            const facts = find("live-facts", inspector);
            if (facts) {
                const values = factValues(item, zone);
                Array.from(facts.children).forEach((fact) => {
                    const label = fact.children[0] ? fact.children[0].textContent.trim() : "";
                    const target = fact.children[1];
                    if (target && Object.prototype.hasOwnProperty.call(values, label)) {
                        target.textContent = values[label];
                    }
                });
            }
        }

        return {
            selectedId,
            applyPayload(payload) {
                syncList(payload.equipment);
                updateInspector(payload.equipment.find((item) => item.id === selectedId));
                return mapItems(payload.equipment);
            },
            markFresh(at) {
                if (stamp) stamp.textContent = formatStamp(at, safeZone(config && config.stamp_zone));
                if (lost) lost.hidden = true;
            },
            markLost(reason) {
                if (!lost) return;
                lost.hidden = false;
                lost.setAttribute("data-reason", reason);
                lost.textContent = "Connection lost";
                lost.setAttribute("title", reason === "redirect"
                    ? "Your session may have expired. Use Refresh to sign in again."
                    : "Retrying every 2 seconds. Use Refresh to reload the page.");
            },
        };
    }

    function readConfig(doc) {
        const element = doc.getElementById("equipment-live-config");
        if (!element) return null;
        try {
            return JSON.parse(element.textContent);
        } catch (error) {
            return null;
        }
    }

    // Wire the page: called once from the console template.
    function init(win, doc) {
        const config = readConfig(doc);
        if (!config || !config.live_url || typeof win.fetch !== "function") return null;
        const view = createView(doc, config);
        let poller;
        poller = createPoller({
            url: buildLiveUrl(config.live_url, config.site_id),
            fetch: win.fetch.bind(win),
            setTimeout: win.setTimeout.bind(win),
            clearTimeout: win.clearTimeout.bind(win),
            AbortController: win.AbortController,
            isHidden: () => doc.hidden === true,
            intervalMs: config.interval_ms || INTERVAL_MS,
            onPayload(payload, at) {
                const items = view.applyPayload(payload);
                view.markFresh(at);
                // generated_at goes with the items so the map can judge a jump against the
                // real gap between payloads, not the configured 2 s poll interval.
                doc.dispatchEvent(new win.CustomEvent("oes:equipment-live", {
                    detail: { items, generated_at: payload && payload.generated_at },
                }));
            },
            onNotModified: (at) => {
                view.markFresh(at);
                // D-124: a 304 means the poll succeeded and nothing changed. Tell the map, so an
                // idle stretch does not look like missing polls. The map does not redraw for it.
                doc.dispatchEvent(new win.CustomEvent("oes:equipment-live-unchanged", {}));
            },
            onFailure: (reason) => view.markLost(reason),
        });
        doc.addEventListener("visibilitychange", () => poller.onVisibilityChange());
        win.addEventListener("pagehide", () => poller.stop());
        // Back/Forward from the bfcache: pagehide stopped the poller, so start it
        // again (an immediate poll, then every 2 seconds).
        win.addEventListener("pageshow", (event) => {
            if (event && event.persisted && !poller.state.running) poller.start();
        });
        poller.start();
        return poller;
    }

    return {
        INTERVAL_MS,
        TIMEOUT_MS,
        TAG_CATEGORY,
        actionDetails,
        actionSummary,
        buildLiveUrl,
        createPoller,
        createView,
        formatStamp,
        formatTerminalTime,
        init,
        mapItems,
        noResultView,
        offsetLabel,
        statusDot,
        tagCategory,
        zoneLabel,
    };
}));
