// POL-5: pure helpers for the berth plan (templates/berth_plan.html).
// Loaded as a classic script in the page (window.BerthPlanHelpers) and with
// require() from berth_plan_helpers.test.js (node --test). No DOM access here.
(function (global, factory) {
    "use strict";

    const helpers = factory();
    if (typeof module === "object" && module.exports) module.exports = helpers;
    if (global) global.BerthPlanHelpers = helpers;
}(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    // Same rule as minitos_core/berth_plan_window.py: only Departed visits
    // are gone from the plan (Complete is still alongside).
    const EXCLUDED_STATUSES = new Set(["Departed"]);
    const MINUTES_PER_DAY = 1440;
    // berth_plan.html draws one day as 120 px of track height.
    const PX_PER_DAY = 120;
    // Room for the visit name and its detail line (2 x 13 px + padding/border).
    const MIN_BLOCK_PX = 36;
    const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

    function pad(value) { return String(value).padStart(2, "0"); }

    function isoDate(date) {
        return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
    }

    // A wall-clock Date (local fields = terminal time) for an instant.
    function wallDate(instant, timeZone) {
        let parts;
        try {
            parts = new Intl.DateTimeFormat("en-CA", {
                timeZone: timeZone || "UTC", year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
            }).formatToParts(instant);
        } catch (error) {
            return wallDate(instant, "UTC");
        }
        const fields = Object.fromEntries(parts.filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
        return new Date(fields.year, fields.month - 1, fields.day, fields.hour, fields.minute, fields.second);
    }

    // Monday (00:00) of the week containing a wall-clock Date.
    function weekStart(date) {
        const result = new Date(date.getFullYear(), date.getMonth(), date.getDate());
        result.setDate(result.getDate() - ((result.getDay() + 6) % 7));
        return result;
    }

    function visitPlanTime(visit) {
        const value = visit && (visit.eta || visit.ata);
        if (!value) return null;
        const instant = new Date(value);
        return Number.isNaN(instant.getTime()) ? null : instant;
    }

    function byPlanTime(a, b) {
        return (visitPlanTime(a) - visitPlanTime(b)) || String(a.name).localeCompare(String(b.name));
    }

    function earliestActiveVisit(visits) {
        const candidates = (visits || []).filter((visit) => !EXCLUDED_STATUSES.has(visit.status) && visitPlanTime(visit));
        const berthed = candidates.filter((visit) => visit.planned_berth);
        const pool = berthed.length ? berthed : candidates;
        return pool.length ? pool.slice().sort(byPlanTime)[0] : null;
    }

    // The plan's first day (wall-clock Date): the week of the earliest visit
    // not yet Departed, else today (``today`` is a terminal wall-clock Date).
    function openingPlanStart(visits, today, timeZone) {
        const visit = earliestActiveVisit(visits);
        if (!visit) return new Date(today.getFullYear(), today.getMonth(), today.getDate());
        return weekStart(wallDate(visitPlanTime(visit), timeZone));
    }

    function visitWeekStart(visit, timeZone) {
        const instant = visitPlanTime(visit);
        return instant ? weekStart(wallDate(instant, timeZone)) : null;
    }

    // "V001 · BERTH-01 · Sun 25 Oct 00:00" (terminal time), like the server's
    // berth_plan_window.goto_visit_options.
    function visitOptionLabel(visit, timeZone, berthName) {
        const instant = visitPlanTime(visit);
        const parts = [visit.name];
        if (berthName) parts.push(berthName);
        if (instant) {
            const wall = wallDate(instant, timeZone);
            parts.push(`${WEEKDAYS[wall.getDay()]} ${pad(wall.getDate())} ${MONTHS[wall.getMonth()]} ${pad(wall.getHours())}:${pad(wall.getMinutes())}`);
        }
        return parts.join(" · ") + (visit.status === "Departed" ? " (Departed)" : "");
    }

    function gotoVisitOptions(visits, timeZone, berthNames) {
        return (visits || []).filter((visit) => visitPlanTime(visit)).sort(byPlanTime).map((visit) => ({
            id: visit.id,
            label: visitOptionLabel(visit, timeZone, (berthNames || {})[visit.planned_berth] || visit.planned_berth_name || ""),
            weekStart: isoDate(visitWeekStart(visit, timeZone)),
            departed: visit.status === "Departed",
        }));
    }

    // Vertical placement of a visit block, in % of the track height. The real
    // span is kept proportional; a very short visit (a few minutes) is grown
    // to ``minPx`` so it stays readable and clickable. The timestamps are
    // never changed: callers show the real ETA/ETD in the tooltip.
    function blockSpan(start, end, horizonStart, days, options = {}) {
        const pxPerDay = options.pxPerDay || PX_PER_DAY;
        const minPx = options.minPx === undefined ? MIN_BLOCK_PX : options.minPx;
        const totalMinutes = days * MINUTES_PER_DAY;
        const trackPx = days * pxPerDay;
        const top = 100 * ((start - horizonStart) / 60000) / totalMinutes;
        const realHeight = 100 * Math.max(0, (end - start) / 60000) / totalMinutes;
        const minHeight = 100 * minPx / trackPx;
        const minimumApplied = realHeight < minHeight;
        const height = minimumApplied ? minHeight : realHeight;
        // A grown block that would run past the end of the plan is pulled up
        // so it is not cut off; its real start stays in the tooltip.
        const shiftedTop = minimumApplied && top + height > 100 ? Math.max(0, 100 - height) : top;
        return { top: shiftedTop, height, realHeight, minimumApplied, heightPx: height * trackPx / 100 };
    }

    function durationLabel(start, end) {
        const minutes = Math.round((end - start) / 60000);
        if (minutes < 60) return `${minutes} min`;
        const hours = Math.floor(minutes / 60), rest = minutes % 60;
        return rest ? `${hours} h ${rest} min` : `${hours} h`;
    }

    // "2026-10-25 00:00" in the terminal zone.
    function formatWall(instant, timeZone) {
        const wall = wallDate(instant, timeZone);
        return `${isoDate(wall)} ${pad(wall.getHours())}:${pad(wall.getMinutes())}`;
    }

    // POL-15 G3: berth-row subtitle. Length is shown as a whole number of
    // metres when it is within 0.05 m of an integer (so 299.996… → "300 m"),
    // otherwise one decimal. bollard_count is write-only on the serializer,
    // so the GET payload often has none. Only a positive integer count is
    // used; null, "", false, 0 or a non-integer fall back to
    // berth.bollards.length. If the count is still missing, omit the
    // bollards part rather than printing "undefined".
    function formatLengthM(length) {
        if (length == null || length === "") return "";
        const n = Number(length);
        if (!Number.isFinite(n)) return "";
        const toTenth = Math.round(n * 10) / 10;
        if (Math.abs(toTenth - Math.round(toTenth)) < 1e-9) {
            return `${Math.round(toTenth)} m`;
        }
        return `${toTenth.toFixed(1)} m`;
    }

    function berthBollardCount(berth) {
        if (!berth || typeof berth !== "object") return null;
        const raw = berth.bollard_count;
        const direct = Number(raw);
        if ((typeof raw === "number" || typeof raw === "string") && Number.isInteger(direct) && direct > 0) return direct;
        if (Array.isArray(berth.bollards)) return berth.bollards.length;
        return null;
    }

    function formatBerthLabel(berth) {
        const length = formatLengthM(berth && berth.length_m);
        const count = berthBollardCount(berth);
        if (count == null) return length;
        const noun = count === 1 ? "bollard" : "bollards";
        const bollards = `${count} ${noun}`;
        return length ? `${length} · ${bollards}` : bollards;
    }

    // Tooltip with the exact, unmodified times.
    function visitTooltip(visit, timeZone, zoneLabel) {
        const lines = [visit.vessel_name ? `${visit.name} · ${visit.vessel_name}` : visit.name];
        if (visit.eta) lines.push(`ETA ${formatWall(new Date(visit.eta), timeZone)} ${zoneLabel || timeZone}`);
        if (visit.etd) lines.push(`ETD ${formatWall(new Date(visit.etd), timeZone)} ${zoneLabel || timeZone}`);
        if (visit.eta && visit.etd) lines.push(`Duration ${durationLabel(new Date(visit.eta), new Date(visit.etd))}`);
        if (visit.status_display || visit.status) lines.push(`Status ${visit.status_display || visit.status}`);
        return lines.join("\n");
    }

    return {
        MIN_BLOCK_PX,
        PX_PER_DAY,
        blockSpan,
        durationLabel,
        earliestActiveVisit,
        formatWall,
        gotoVisitOptions,
        isoDate,
        openingPlanStart,
        visitOptionLabel,
        visitPlanTime,
        berthBollardCount,
        formatBerthLabel,
        formatLengthM,
        visitTooltip,
        visitWeekStart,
        wallDate,
        weekStart,
    };
}));
