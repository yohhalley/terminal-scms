/*
 * POL-6 (D-097): manual ETD on the vessel visits panel.
 *
 * Each visit row has an ETD cell (`[data-etd-cell]`, see _vessel_visit_etd.html)
 * with a compact inline editor. The planner types the ETD as terminal wall time
 * (the terminal's zone, `data-etd-zone`); this script converts it to a UTC
 * ISO-8601 instant and sends
 *   PATCH /minitos_core/locations/<location>/carrier-visits/<id>/
 *   {"etd": "2026-10-25T12:00:00Z", "etd_is_manual": true}     (Save)
 *   {"etd_is_manual": false}                                   (Use calculated)
 * with the session cookie and the X-CSRFToken header. A 200 updates the cell in
 * place from the response (etd, etd_is_manual, calculated_etd); a 400 shows the
 * server's message (e.g. "ETD cannot be earlier than ETA.") and keeps the input.
 *
 * - No <form>: a submit would stop POL-4's live refresh (live_refresh.js). The
 *   editor sits inside the row and its input has focus, so a poll leaves the
 *   row alone while it is open. Events are delegated on the document, so rows
 *   that live refresh replaced keep working.
 * - The CSRF token is the row's `csrfmiddlewaretoken` input (live refresh
 *   ignores it when comparing rows) or the `csrftoken` cookie.
 * - Never sends a new `etd` together with `etd_is_manual: false`.
 *
 * No dependencies; works offline. Pure helpers are exported for node tests
 * (manual_etd.test.js).
 */
(function (root, factory) {
    "use strict";
    const api = factory();
    if (typeof module === "object" && module.exports) {
        module.exports = api;
    } else {
        root.MiniTOSManualEtd = api;
        if (root.document) {
            const start = () => api.attach(root.document, root);
            if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", start);
            else start();
        }
    }
})(typeof window !== "undefined" ? window : globalThis, function () {
    "use strict";

    const LABEL_PLANNED = "ETD (planned)";
    const LABEL_CALCULATED = "ETD (calculated)";
    const WALL_RE = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?$/;
    const DEFAULT_MISSING = "-";

    // ---- time zone arithmetic (Intl only; no tz database shipped) ----

    function normalizeZone(zone) {
        try {
            new Intl.DateTimeFormat("en-US", { timeZone: zone });
            return zone;
        } catch (error) {
            return "UTC";
        }
    }

    const formatters = new Map();
    function partsFormatter(zone) {
        if (!formatters.has(zone)) {
            formatters.set(zone, new Intl.DateTimeFormat("en-US", {
                timeZone: zone, hourCycle: "h23",
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit",
            }));
        }
        return formatters.get(zone);
    }

    function wallParts(ms, zone) {
        const out = {};
        for (const part of partsFormatter(zone).formatToParts(new Date(ms))) out[part.type] = part.value;
        return {
            year: Number(out.year), month: Number(out.month), day: Number(out.day),
            hour: Number(out.hour) % 24, minute: Number(out.minute), second: Number(out.second),
        };
    }

    /** UTC offset of `zone` at the instant `ms`, in minutes (Madrid in summer: 120). */
    function offsetMinutes(zone, ms) {
        const p = wallParts(ms, zone);
        const asUtc = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
        return Math.round((asUtc - Math.floor(ms / 1000) * 1000) / 60000);
    }

    function pad(value, size) {
        return String(value).padStart(size || 2, "0");
    }

    function parseWall(wall) {
        const match = WALL_RE.exec(String(wall || "").trim());
        if (!match) return null;
        const [year, month, day, hour, minute] = match.slice(1, 6).map(Number);
        const second = match[6] === undefined ? 0 : Number(match[6]);
        const ms = Date.UTC(year, month - 1, day, hour, minute, second);
        const check = new Date(ms);
        if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day
            || hour > 23 || minute > 59 || second > 59) return null;
        return { ms, year, month, day, hour, minute, second };
    }

    /**
     * Terminal wall time ("2026-10-25T02:30", in `zone`) -> UTC ISO-8601
     * ("2026-10-25T00:30:00Z"), or null when `wall` is not a date and time.
     * A wall time that happens twice (clocks go back) is the earlier instant;
     * one that never happens (clocks go forward) moves forward by the gap.
     */
    function wallToIso(wall, zone) {
        const parsed = parseWall(wall);
        if (!parsed) return null;
        const tz = normalizeZone(zone);
        const DAY = 86400000;
        const before = offsetMinutes(tz, parsed.ms - DAY);
        const after = offsetMinutes(tz, parsed.ms + DAY);
        const candidates = [];
        for (const offset of new Set([before, after])) {
            const instant = parsed.ms - offset * 60000;
            if (offsetMinutes(tz, instant) === offset) candidates.push(instant);
        }
        const instant = candidates.length ? Math.min(...candidates) : parsed.ms - before * 60000;
        return new Date(instant).toISOString().replace(/\.\d{3}Z$/, "Z");
    }

    function validInstant(iso) {
        if (!iso) return null;
        const ms = Date.parse(iso);
        return Number.isNaN(ms) ? null : ms;
    }

    /** UTC/offset ISO-8601 -> "YYYY-MM-DDTHH:MM" terminal wall time (a datetime-local value). */
    function isoToWall(iso, zone) {
        const ms = validInstant(iso);
        if (ms === null) return "";
        const p = wallParts(ms, normalizeZone(zone));
        return `${pad(p.year, 4)}-${pad(p.month)}-${pad(p.day)}T${pad(p.hour)}:${pad(p.minute)}`;
    }

    /** UTC/offset ISO-8601 -> "YYYY-MM-DD HH:MM" terminal time (demo_display.TIME_FORMAT), or `missing`. */
    function formatTime(iso, zone, missing) {
        const wall = isoToWall(iso, zone);
        return wall ? wall.replace("T", " ") : (missing === undefined ? DEFAULT_MISSING : missing);
    }

    function offsetText(iso, zone) {
        const minutes = offsetMinutes(normalizeZone(zone), validInstant(iso));
        const sign = minutes < 0 ? "-" : "+";
        return `UTC${sign}${pad(Math.floor(Math.abs(minutes) / 60))}:${pad(Math.abs(minutes) % 60)}`;
    }

    /** The label after a time: the zone name, or with `withOffset` also the UTC offset (POL-8: "Europe/Madrid (UTC+02:00)"). */
    function zoneLabel(iso, zone, withOffset) {
        if (!withOffset) return zone;
        const offset = offsetText(iso, zone);
        return zone === "UTC" ? offset : `${zone} (${offset})`;
    }

    // ---- label, view model, payloads, errors ----

    function etdLabel(manual) {
        return manual ? LABEL_PLANNED : LABEL_CALCULATED;
    }

    function escapeHtml(text) {
        return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    /**
     * What the cell shows for an API record ({etd, etd_is_manual, calculated_etd}).
     * `options`: {zone, withOffset, missing}.
     */
    function viewModel(data, options) {
        const opts = options || {};
        const zone = normalizeZone(opts.zone || "UTC");
        const missing = opts.missing === undefined ? DEFAULT_MISSING : opts.missing;
        const manual = Boolean(data && data.etd_is_manual === true);
        const etd = data && validInstant(data.etd) !== null ? data.etd : null;
        const calculated = data && validInstant(data.calculated_etd) !== null ? data.calculated_etd : null;
        return {
            manual,
            label: etdLabel(manual),
            hasEtd: etd !== null,
            etdText: etd === null ? missing : formatTime(etd, zone, missing),
            zoneLabel: etd === null ? "" : zoneLabel(etd, zone, opts.withOffset),
            showHint: manual && calculated !== null,
            hintTime: calculated === null ? "" : formatTime(calculated, zone, missing),
            hintZoneLabel: calculated === null ? "" : zoneLabel(calculated, zone, opts.withOffset),
            inputValue: etd === null ? "" : isoToWall(etd, zone),
            iso: etd === null ? "" : new Date(Date.parse(etd)).toISOString().replace(/\.\d{3}Z$/, "Z"),
            canClear: manual && calculated !== null,
        };
    }

    /** `<b>ETD</b> 2026-10-25 12:00 <span ...>zone</span>`; an empty ETD is "-" with no zone (POL-8). */
    function lineHtml(vm) {
        const zone = vm.hasEtd ? ` <span class="zone" data-field="timezone">${escapeHtml(vm.zoneLabel)}</span>` : "";
        return `<b>ETD</b> ${escapeHtml(vm.etdText)}${zone}`;
    }

    /** The muted "Calculated: ..." hint, shown next to a planned ETD. */
    function hintHtml(vm) {
        if (!vm.showHint) return "";
        return `Calculated: <span data-field="etd-calculated">${escapeHtml(vm.hintTime)}</span>`
            + ` <span class="zone" data-field="etd-calculated-zone">${escapeHtml(vm.hintZoneLabel)}</span>`;
    }

    /**
     * Payload for Save. `wall` is the input value; `original` is {wall, iso} of
     * the ETD shown when the editor opened: an unchanged input resends the
     * stored instant, so seconds the minute-precision input cannot show survive.
     * Returns {payload} or {error}.
     */
    function setPayload(wall, zone, original) {
        const text = String(wall || "").trim();
        if (!text) return { error: "Enter an ETD date and time, or choose Use calculated." };
        let iso = null;
        if (original && original.iso && original.wall === text) iso = original.iso;
        else iso = wallToIso(text, zone);
        if (!iso) return { error: "Enter a valid ETD date and time." };
        return { payload: { etd: iso, etd_is_manual: true } };
    }

    /** Payload for Use calculated: only the flag, never together with a new etd. */
    function clearPayload() {
        return { payload: { etd_is_manual: false } };
    }

    function flattenMessages(value) {
        if (Array.isArray(value)) return value.flatMap(flattenMessages);
        if (value && typeof value === "object") return Object.values(value).flatMap(flattenMessages);
        return value === undefined || value === null || value === "" ? [] : [String(value)];
    }

    /**
     * The message to show for a failed PATCH: DRF field errors
     * ({"etd": ["ETD cannot be earlier than ETA."]}), {"detail": "..."},
     * non_field_errors, other fields as "field: message", else the HTTP status.
     */
    function errorMessage(status, body) {
        const fallback = status ? `Could not save the ETD (HTTP ${status}).` : "Could not save the ETD.";
        if (typeof body === "string") return body.trim() && body.length < 200 && !/^\s*</.test(body) ? body.trim() : fallback;
        if (Array.isArray(body)) return flattenMessages(body).join(" ") || fallback;
        if (!body || typeof body !== "object") return fallback;
        if (body.detail !== undefined) return flattenMessages(body.detail).join(" ") || fallback;
        const parts = [];
        for (const [field, value] of Object.entries(body)) {
            const messages = flattenMessages(value);
            if (!messages.length) continue;
            const text = messages.join(" ");
            parts.push(field === "etd" || field === "non_field_errors" ? text : `${field}: ${text}`);
        }
        return parts.join(" ") || fallback;
    }

    function cookieValue(cookieString, name) {
        for (const piece of String(cookieString || "").split(";")) {
            const [key, ...rest] = piece.trim().split("=");
            if (key === name) return decodeURIComponent(rest.join("="));
        }
        return "";
    }

    // ---- DOM ----

    function controls(cell) {
        return {
            line: cell.querySelector("[data-etd-line]"),
            label: cell.querySelector("[data-etd-label]"),
            hint: cell.querySelector("[data-etd-hint]"),
            edit: cell.querySelector('[data-etd-action="edit"]'),
            editor: cell.querySelector("[data-etd-editor]"),
            input: cell.querySelector("[data-etd-input]"),
            clear: cell.querySelector('[data-etd-action="clear"]'),
            error: cell.querySelector("[data-etd-error]"),
            csrf: cell.querySelector('input[name="csrfmiddlewaretoken"]'),
        };
    }

    function cellOptions(cell) {
        const missing = cell.getAttribute("data-etd-missing");
        return {
            zone: cell.getAttribute("data-etd-zone") || "UTC",
            withOffset: cell.getAttribute("data-etd-offset") === "true",
            missing: missing === null ? DEFAULT_MISSING : missing,
        };
    }

    function showError(cell, message) {
        const c = controls(cell);
        c.error.textContent = message;
        c.error.hidden = false;
    }

    function hideError(cell) {
        const c = controls(cell);
        c.error.textContent = "";
        c.error.hidden = true;
    }

    function visitRow(cell) {
        return cell && cell.closest ? cell.closest(".visit-row") : null;
    }

    function setLiveHold(cell, hold) {
        const row = visitRow(cell);
        if (!row) return;
        if (hold) row.setAttribute("data-live-hold", "true");
        else if (row.removeAttribute) row.removeAttribute("data-live-hold");
    }

    function openEditor(cell) {
        const c = controls(cell);
        c.input.value = cell.getAttribute("data-etd-input") || "";
        hideError(cell);
        c.editor.hidden = false;
        c.edit.hidden = true;
        c.edit.setAttribute("aria-expanded", "true");
        setLiveHold(cell, true);
        if (c.input.focus) c.input.focus();
    }

    function closeEditor(cell) {
        const c = controls(cell);
        hideError(cell);
        c.editor.hidden = true;
        c.edit.hidden = false;
        c.edit.setAttribute("aria-expanded", "false");
        setLiveHold(cell, false);
        if (c.edit.focus) c.edit.focus();
    }

    /** Show an API record in the cell (value, label, hint, editor state) without a reload. */
    function applyRecord(cell, data) {
        const c = controls(cell);
        const vm = viewModel(data, cellOptions(cell));
        c.line.innerHTML = lineHtml(vm);
        c.label.textContent = vm.label;
        c.label.classList.toggle("is-planned", vm.manual);
        c.hint.innerHTML = hintHtml(vm);
        c.hint.hidden = !vm.showHint;
        c.clear.hidden = !vm.canClear;
        c.input.value = vm.inputValue;
        cell.setAttribute("data-etd-manual", vm.manual ? "true" : "false");
        cell.setAttribute("data-etd-input", vm.inputValue);
        cell.setAttribute("data-etd-iso", vm.iso);
        return vm;
    }

    function csrfToken(cell, doc) {
        const c = controls(cell);
        return (c.csrf && c.csrf.value) || cookieValue(doc && doc.cookie, "csrftoken");
    }

    async function readBody(response) {
        let text = "";
        try {
            text = await response.text();
        } catch (error) {
            return null;
        }
        try {
            return JSON.parse(text);
        } catch (error) {
            return text;
        }
    }

    /** PATCH the visit and update the cell. Resolves to {ok, message?}. */
    async function send(cell, built, doc, win) {
        if (built.error) {
            showError(cell, built.error);
            return { ok: false, message: built.error };
        }
        if (cell.getAttribute("aria-busy") === "true") return { ok: false, message: "busy" };
        cell.setAttribute("aria-busy", "true");
        hideError(cell);
        try {
            let response;
            try {
                response = await win.fetch(cell.getAttribute("data-etd-url"), {
                    method: "PATCH",
                    credentials: "same-origin",
                    headers: {
                        "Content-Type": "application/json",
                        Accept: "application/json",
                        "X-CSRFToken": csrfToken(cell, doc),
                    },
                    body: JSON.stringify(built.payload),
                });
            } catch (error) {
                const message = "Could not reach the server. Your input was kept; try again.";
                showError(cell, message);
                return { ok: false, message };
            }
            const body = await readBody(response);
            if (!response.ok) {
                const message = errorMessage(response.status, body);
                showError(cell, message);
                return { ok: false, message, status: response.status };
            }
            if (!body || typeof body !== "object" || !("etd_is_manual" in body)) {
                const message = "The server did not confirm a manual ETD (etd_is_manual missing). Nothing was changed.";
                showError(cell, message);
                return { ok: false, message, status: response.status };
            }
            applyRecord(cell, body);
            closeEditor(cell);
            return { ok: true, status: response.status };
        } finally {
            cell.setAttribute("aria-busy", "false");
        }
    }

    function save(cell, doc, win) {
        const c = controls(cell);
        const built = setPayload(c.input.value, cellOptions(cell).zone, {
            wall: cell.getAttribute("data-etd-input") || "",
            iso: cell.getAttribute("data-etd-iso") || "",
        });
        return send(cell, built, doc, win);
    }

    function clearManual(cell, doc, win) {
        return send(cell, clearPayload(), doc, win);
    }

    function closestCell(target) {
        return target && target.closest ? target.closest("[data-etd-cell]") : null;
    }

    function attach(doc, win) {
        doc.addEventListener("click", (event) => {
            const button = event.target && event.target.closest ? event.target.closest("[data-etd-action]") : null;
            const cell = closestCell(button);
            if (!button || !cell) return;
            const action = button.getAttribute("data-etd-action");
            if (action === "edit") openEditor(cell);
            else if (action === "cancel") closeEditor(cell);
            else if (action === "save") save(cell, doc, win);
            else if (action === "clear") clearManual(cell, doc, win);
        });
        doc.addEventListener("keydown", (event) => {
            const input = event.target && event.target.matches && event.target.matches("[data-etd-input]") ? event.target : null;
            const cell = closestCell(input);
            if (!input || !cell) return;
            if (event.key === "Enter") {
                event.preventDefault();
                save(cell, doc, win);
            } else if (event.key === "Escape") {
                event.preventDefault();
                closeEditor(cell);
            }
        });
    }

    return {
        LABEL_PLANNED, LABEL_CALCULATED,
        normalizeZone, offsetMinutes, wallToIso, isoToWall, formatTime, zoneLabel,
        etdLabel, viewModel, lineHtml, hintHtml, setPayload, clearPayload, errorMessage, cookieValue,
        controls, applyRecord, openEditor, closeEditor, send, save, clearManual, attach,
    };
});
