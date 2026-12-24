/*
 * POL-11 FE (D-098): live refresh of the "Crane plan & work queues" section of the
 * MiniTOS vessel visit discharge list. No dependencies.
 *
 * The page is complete without this script (server-rendered, minitos_core/crane_plan_ui.py).
 * With it, the section polls crane-plan.json and redraws itself:
 *   - one request at a time (never overlapping), every 5 s; a response that is not the
 *     newest request is dropped (out-of-order guard);
 *   - paused while the tab is hidden, restarted on visibilitychange and on pageshow
 *     (back/forward cache);
 *   - redraws only when the data changed, and keeps the scroll position, which queues
 *     are open or closed, each queue's current page, the horizontal scroll of each job
 *     table and the focused queue control;
 *   - "Updated HH:MM:SS <zone>" is a non-live text (aria-live="off"), so a screen reader
 *     is not read the time every 5 s; a failed poll (network, HTTP error, redirect to the
 *     login page, bad JSON) fills the red "Connection lost" alert once and it clears
 *     when the server answers again.
 *
 * renderBody() draws the same markup as templates/_crane_plan_body.html; both are checked
 * against one golden HTML file in the tests. The words (Discharge / Load, Done, Remaining,
 * Quay crane (QC)) come from the page's JSON config, which Python builds
 * (crane_plan_ui.ui_config), so there is one copy of them.
 */
(function (root, factory) {
    "use strict";
    const api = factory();
    if (typeof module === "object" && module.exports) {
        module.exports = api;
    } else {
        root.CranePlanLive = api;
        if (root.document && root.document.querySelector("[data-crane-plan]")) {
            const start = () => api.startAll(root.document, root);
            if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", start);
            else start();
        }
    }
})(typeof self !== "undefined" ? self : this, function () {
    "use strict";

    const DEFAULT_INTERVAL_MS = 5000;
    const REQUEST_TIMEOUT_MS = 8000;
    const DEFAULT_PAGE_SIZE = 20;
    const LOST_TEXT = "Connection lost. Showing the last update; retrying every 5 seconds.";

    function esc(value) {
        return String(value === null || value === undefined ? "" : value)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/'/g, "&#x27;");
    }

    function num(value) {
        return Number.isFinite(value) ? value : 0;
    }

    function parsePositiveInt(value) {
        const text = String(value === null || value === undefined ? "" : value).trim();
        if (!/^[0-9]+$/.test(text)) return null;
        const parsed = parseInt(text, 10);
        return parsed >= 1 ? parsed : null;
    }

    // ---- words and numbers -------------------------------------------------------------------

    function countItems(counts, config) {
        const values = Object.assign({}, counts || {});
        values.remaining = config.remaining_from.reduce((sum, key) => sum + num(values[key]), 0);
        const items = config.always_counts.map((key) => ({ key, label: config.count_labels[key], value: num(values[key]) }));
        config.when_nonzero_counts.forEach((key) => {
            if (num(values[key])) items.push({ key, label: config.count_labels[key], value: num(values[key]) });
        });
        return items;
    }

    function orderTypeLabel(code, config) {
        if (!code) return config.missing;
        return config.order_type_labels[code] || (config.order_type_fallback + " (" + code + ")");
    }

    function statusLabel(job, config) {
        return config.status_labels[job.status] || job.status_display || job.status || config.missing;
    }

    function offsetText(value, timeZone) {
        let text = "";
        try {
            const part = new Intl.DateTimeFormat("en-US", { timeZone, timeZoneName: "longOffset" })
                .formatToParts(value).find((item) => item.type === "timeZoneName");
            text = part ? part.value : "";
        } catch (error) {
            text = "";
        }
        const match = /^GMT(?:([+\u2212-])(\d{1,2})(?::(\d{2}))?)?$/.exec(text);
        if (!match) return "UTC+00:00";
        if (!match[1]) return "UTC+00:00";
        const sign = match[1] === "+" ? "+" : "-";
        return "UTC" + sign + match[2].padStart(2, "0") + ":" + (match[3] || "00");
    }

    // "2026-12-02 13:40" and "UTC+01:00" of an ISO time in the display zone; "-" and "" when empty.
    function localTime(iso, config) {
        if (!iso) return { text: config.missing, zone: "" };
        const value = new Date(iso);
        if (Number.isNaN(value.getTime())) return { text: String(iso), zone: "" };
        let zoneName = config.timezone || "UTC";
        let parts;
        const options = {
            year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
            hourCycle: "h23",
        };
        try {
            parts = new Intl.DateTimeFormat("en-US", Object.assign({ timeZone: zoneName }, options)).formatToParts(value);
        } catch (error) {
            zoneName = "UTC";
            parts = new Intl.DateTimeFormat("en-US", Object.assign({ timeZone: "UTC" }, options)).formatToParts(value);
        }
        const get = (type) => (parts.find((item) => item.type === type) || { value: "" }).value;
        const hour = get("hour") === "24" ? "00" : get("hour");
        return {
            text: get("year") + "-" + get("month") + "-" + get("day") + " " + hour + ":" + get("minute"),
            zone: offsetText(value, zoneName),
        };
    }

    function stampFrom(date, config) {
        let zoneName = config.timezone || "UTC";
        const options = { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" };
        let parts;
        try {
            parts = new Intl.DateTimeFormat("en-US", Object.assign({ timeZone: zoneName }, options)).formatToParts(date);
        } catch (error) {
            zoneName = "UTC";
            parts = new Intl.DateTimeFormat("en-US", Object.assign({ timeZone: "UTC" }, options)).formatToParts(date);
        }
        const get = (type) => (parts.find((item) => item.type === type) || { value: "00" }).value;
        const hour = get("hour") === "24" ? "00" : get("hour");
        const offset = offsetText(date, zoneName);
        return {
            time: hour + ":" + get("minute") + ":" + get("second"),
            zone: zoneName === "UTC" ? offset : zoneName + " (" + offset + ")",
        };
    }

    function stampText(stamp) {
        return "Updated " + stamp.time + " " + stamp.zone;
    }

    // ---- pagination helpers -------------------------------------------------------------------

    function formatQueuePages(queuePages) {
        if (!queuePages || typeof queuePages !== "object") return "";
        return Object.keys(queuePages)
            .map((key) => ({ id: parsePositiveInt(key), page: parsePositiveInt(queuePages[key]) }))
            .filter((entry) => entry.id && entry.page)
            .sort((a, b) => a.id - b.id)
            .map((entry) => entry.id + ":" + entry.page)
            .join(",");
    }

    function buildPollUrl(baseUrl, pageSize, queuePages) {
        if (!baseUrl) return baseUrl;
        const size = parsePositiveInt(pageSize);
        if (!size) return baseUrl;
        const sep = baseUrl.includes("?") ? "&" : "?";
        let query = "page_size=" + size;
        const qp = formatQueuePages(queuePages);
        if (qp) query += "&qp=" + qp;
        return baseUrl + sep + query;
    }

    function extractQueuePages(plan) {
        const pages = {};
        if (!plan || !Array.isArray(plan.cranes)) return pages;
        plan.cranes.forEach((item) => {
            (item.queues || []).forEach((queue) => {
                if (queue && queue.pagination) {
                    const page = parsePositiveInt(queue.pagination.page);
                    if (page) pages[String(queue.id)] = page;
                }
            });
        });
        return pages;
    }

    function detectPageSize(section, initialPlan) {
        const attr = section && section.getAttribute ? parsePositiveInt(section.getAttribute("data-cp-page-size")) : null;
        if (attr) return attr;
        if (initialPlan && Array.isArray(initialPlan.cranes)) {
            for (const item of initialPlan.cranes) {
                for (const queue of (item.queues || [])) {
                    const size = queue && queue.pagination ? parsePositiveInt(queue.pagination.page_size) : null;
                    if (size) return size;
                }
            }
        }
        return null;
    }

    // The page each queue's pager shows in the rendered DOM ({queue id: page}).
    function readRenderedQueuePages(body) {
        const pages = {};
        if (!body || typeof body.querySelectorAll !== "function") return pages;
        let nodes = [];
        try {
            nodes = Array.from(body.querySelectorAll("[data-cp-pager]") || []);
        } catch (error) {
            return pages;
        }
        nodes.forEach((node) => {
            if (!node || typeof node.getAttribute !== "function") return;
            const id = parsePositiveInt(node.getAttribute("data-queue-id"));
            const page = parsePositiveInt(node.getAttribute("data-cp-page"));
            if (id && page) pages[String(id)] = page;
        });
        return pages;
    }

    function activePageOf(p, totalPages) {
        const active = p ? parsePositiveInt(p.active_page) : null;
        return active && active <= totalPages ? active : null;
    }

    // ---- markup (same as templates/_crane_plan_body.html) -------------------------------------

    function countsHtml(items) {
        return items.map((item) =>
            '<li class="cp-count-' + esc(item.key) + '" data-count="' + esc(item.key) + '">'
            + esc(item.label) + " <b>" + esc(item.value) + "</b></li>").join("");
    }

    function jobHtml(job, config) {
        const released = localTime(job.released_at, config);
        const completed = localTime(job.completed_at, config);
        const missing = config.missing;
        const field = (name, className, text) =>
            "<td" + (className ? ' class="' + className + '"' : "") + ' data-cp-field="' + name + '">' + esc(text) + "</td>";
        const stamp = (name, time) =>
            '<td data-cp-field="' + name + '">' + esc(time.text)
            + (time.zone ? '<span class="zone">' + esc(time.zone) + "</span>" : "") + "</td>";
        return '<tr data-cp="job" data-job-id="' + esc(job.order_id) + '">'
            + '<td class="cp-seq">' + esc(job.sequence) + "</td>"
            + field("container", "mono", job.container_number_display || missing)
            + field("iso-type", "", job.iso_type || missing)
            + field("move", "", orderTypeLabel(job.order_type, config))
            + field("slot", "mono", job.vessel_slot_display || missing)
            + field("from", "mono", job.from_position || missing)
            + field("to", "mono", job.to_position || missing)
            + field("che", "", job.current_che || missing)
            + '<td data-cp-field="status"><span class="cp-pill cp-pill-' + esc(job.status || "") + '">'
            + esc(statusLabel(job, config)) + "</span></td>"
            + stamp("released", released)
            + stamp("completed", completed)
            + "</tr>";
    }

    function pagerHtml(queue) {
        const p = queue.pagination;
        if (!p) return "";
        const totalJobs = Math.max(0, num(p.total_jobs));
        const totalPages = Math.max(1, num(p.total_pages) || 1);
        const page = Math.max(1, Math.min(num(p.page) || 1, totalPages));
        const start = Math.max(0, num(p.start));
        const end = Math.max(0, num(p.end));
        const hasPrev = page > 1;
        const prevPage = Math.max(1, page - 1);
        const hasNext = page < totalPages;
        const nextPage = Math.min(totalPages, page + 1);
        const summary = totalJobs
            ? "Showing " + start + "\u2013" + end + " of " + totalJobs + " moves \u00b7 Page " + page + " of " + totalPages
            : "0 moves";
        let options = "";
        for (let n = 1; n <= totalPages; n += 1) {
            options += '<option value="' + n + '"' + (n === page ? " selected" : "") + ">" + n + "</option>";
        }
        return '<nav class="cp-pager" aria-label="Pages of ' + esc(queue.name)
            + '" data-cp-pager data-queue-id="' + esc(queue.id)
            + '" data-cp-page="' + page + '" data-cp-pages="' + totalPages + '">'
            + '<span class="cp-pager-summary" data-cp-pager-summary>' + esc(summary) + "</span>"
            + '<span class="cp-pager-controls">'
            + '<button type="button" class="cp-page-btn" data-cp-page-btn="prev" data-queue-id="' + esc(queue.id)
            + '" data-target-page="' + prevPage + '"' + (hasPrev ? "" : " disabled") + ">&larr; Previous</button>"
            + '<label class="cp-page-select">Page <select data-cp-page-select data-queue-id="' + esc(queue.id)
            + '" aria-label="Go to page for ' + esc(queue.name) + '">' + options + "</select> of " + totalPages + "</label>"
            + '<button type="button" class="cp-page-btn" data-cp-page-btn="next" data-queue-id="' + esc(queue.id)
            + '" data-target-page="' + nextPage + '"' + (hasNext ? "" : " disabled") + ">Next &rarr;</button>"
            + jumpHtml(queue, p, page, totalPages)
            + "</span></nav>";
    }

    function jumpHtml(queue, p, page, totalPages) {
        const activePage = activePageOf(p, totalPages);
        if (activePage === null || totalPages <= 1 || activePage === page) return "";
        return '<button type="button" class="cp-page-btn cp-jump-active" data-cp-page-btn="jump" data-queue-id="'
            + esc(queue.id) + '" data-target-page="' + activePage + '" data-cp-active-page="' + activePage
            + '">Jump to active (p. ' + activePage + ")</button>";
    }

    function queueHtml(queue, config) {
        const active = Boolean(queue.is_active);
        const jobs = queue.jobs || [];
        const head = '<summary><span class="cp-queue-name mono">' + esc(queue.name) + "</span>"
            + '<span class="cp-badge ' + (active ? "cp-badge-active" : "cp-badge-inactive") + '" data-cp="queue-active">'
            + (active ? "Active" : "Inactive") + "</span>"
            + (queue.description ? '<span class="cp-queue-desc">' + esc(queue.description) + "</span>" : "")
            + '<ul class="cp-counts cp-counts-queue" data-cp="queue-counts">'
            + countsHtml(countItems(queue.job_counts, config)) + "</ul></summary>";
        const body = jobs.length
            ? '<div class="cp-scroll"><table class="cp-jobs" aria-label="Jobs of ' + esc(queue.name) + '">'
              + "<thead><tr><th>#</th><th>Container</th><th>Size-type</th><th>Move</th><th>Vessel slot</th><th>From</th><th>To</th>"
              + "<th>Current CHE</th><th>Status</th><th>Released</th><th>Done at</th></tr></thead><tbody>"
              + jobs.map((job) => jobHtml(job, config)).join("") + "</tbody></table></div>" + pagerHtml(queue)
            : '<p class="cp-empty" data-cp="no-jobs">No jobs in this queue yet.</p>';
        return '<details class="cp-queue" data-cp="queue" data-queue-id="' + esc(queue.id) + '" open>' + head + body + "</details>";
    }

    function craneHtml(item, config) {
        const crane = item.crane;
        const title = crane
            ? '<span class="cp-crane-label">' + esc(config.crane_column_label) + '</span><span class="cp-crane-name mono">' + esc(crane.name) + "</span>"
            : '<span class="cp-crane-name">' + esc(config.unassigned_crane_label) + "</span>";
        return '<article class="cp-crane" data-cp="crane" data-crane-key="' + (crane ? "crane-" + esc(crane.id) : "unassigned") + '">'
            + '<h3 class="cp-crane-title">' + title + "</h3>"
            + '<ul class="cp-counts" data-cp="crane-counts">' + countsHtml(countItems(item.job_counts, config)) + "</ul>"
            + (item.queues || []).map((queue) => queueHtml(queue, config)).join("")
            + "</article>";
    }

    function renderBody(plan, config) {
        const chips = countItems(plan.job_counts, config).map((item) =>
            '<div class="cp-chip cp-chip-' + esc(item.key) + '" data-count="' + esc(item.key) + '">'
            + '<span class="cp-chip-label">' + esc(item.label) + '</span><span class="cp-chip-value">' + esc(item.value) + "</span></div>").join("");
        const cranes = plan.cranes || [];
        return '<div class="cp-summary" data-cp="summary">' + chips + "</div>"
            + (cranes.length
                ? cranes.map((item) => craneHtml(item, config)).join("")
                : '<p class="cp-empty" data-cp="no-queues">No work queues are linked to this vessel visit yet.</p>');
    }

    function isPlan(data) {
        return Boolean(data) && typeof data === "object" && Array.isArray(data.cranes)
            && Boolean(data.job_counts) && typeof data.job_counts === "object";
    }

    // ---- the poll loop ------------------------------------------------------------------------

    function readJson(doc, id) {
        const element = doc.getElementById(id);
        if (!element) return null;
        try {
            return JSON.parse(element.textContent);
        } catch (error) {
            return null;
        }
    }

    function createController(section, doc, win, config, initialPlan, options) {
        const settings = Object.assign({ intervalMs: DEFAULT_INTERVAL_MS, timeoutMs: REQUEST_TIMEOUT_MS }, options || {});
        const baseUrl = section.getAttribute("data-cp-url");
        const body = section.querySelector("[data-cp-body]");
        const statusElement = section.querySelector("[data-cp-status]");
        const lostElement = section.querySelector("[data-cp-lost]");
        const state = {
            timer: null, inFlight: false, requestId: 0, appliedId: 0, abort: null,
            lastKey: initialPlan ? JSON.stringify(initialPlan) : null, lost: false,
            lastStamp: statusElement ? statusElement.textContent : "", renders: 0, polls: 0,
            pageSize: detectPageSize(section, initialPlan),
            // Seed from the page each queue's pager shows right now (the server opened
            // queues without an explicit qp on their active page), falling back to the
            // embedded plan. Every later poll then pins each queue's current page with
            // qp=<id>:<page>, so live refresh never yanks the user to the active page.
            queuePages: (() => {
                const rendered = readRenderedQueuePages(body);
                return Object.keys(rendered).length ? rendered : extractQueuePages(initialPlan);
            })(),
        };

        function currentUrl() {
            return buildPollUrl(baseUrl, state.pageSize, state.queuePages);
        }

        function showUpdated(stamp) {
            state.lastStamp = stampText(stamp);
            if (statusElement && statusElement.textContent !== state.lastStamp) statusElement.textContent = state.lastStamp;
            if (state.lost) {
                state.lost = false;
                if (lostElement) lostElement.textContent = "";
            }
        }

        function showLost() {
            if (state.lost) return;
            state.lost = true;
            if (lostElement) lostElement.textContent = LOST_TEXT;
        }

        function captureUi() {
            const open = {};
            const scrollLeft = {};
            body.querySelectorAll("details[data-queue-id]").forEach((details) => {
                const id = details.getAttribute("data-queue-id");
                open[id] = Boolean(details.open);
                const scroller = details.querySelector(".cp-scroll");
                if (scroller && scroller.scrollLeft) scrollLeft[id] = scroller.scrollLeft;
            });
            let focus = null;
            const active = doc.activeElement;
            if (active && body.contains(active) && active.closest) {
                const details = active.closest("details[data-queue-id]");
                if (details) {
                    const qid = details.getAttribute("data-queue-id");
                    if (active.tagName === "SUMMARY") focus = { queueId: qid, kind: "summary" };
                    else if (active.getAttribute && active.getAttribute("data-cp-page-btn")) {
                        focus = { queueId: qid, kind: "btn", dir: active.getAttribute("data-cp-page-btn") };
                    } else if (active.hasAttribute && active.hasAttribute("data-cp-page-select")) {
                        focus = { queueId: qid, kind: "select" };
                    }
                }
            }
            return { open, scrollLeft, focus, scrollX: win.scrollX, scrollY: win.scrollY };
        }

        function restoreUi(saved) {
            body.querySelectorAll("details[data-queue-id]").forEach((details) => {
                const id = details.getAttribute("data-queue-id");
                if (Object.prototype.hasOwnProperty.call(saved.open, id)) details.open = saved.open[id];
                const scroller = details.querySelector(".cp-scroll");
                if (scroller && saved.scrollLeft[id]) scroller.scrollLeft = saved.scrollLeft[id];
                if (saved.focus && saved.focus.queueId === id) {
                    let target = null;
                    if (saved.focus.kind === "summary") target = details.querySelector("summary");
                    else if (saved.focus.kind === "select") target = details.querySelector("[data-cp-page-select]");
                    else if (saved.focus.kind === "btn") {
                        const btn = details.querySelector('[data-cp-page-btn="' + saved.focus.dir + '"]');
                        target = (btn && !btn.disabled) ? btn : details.querySelector("[data-cp-page-select]");
                    }
                    if (target && target.focus) target.focus({ preventScroll: true });
                }
            });
            if (win.scrollX !== saved.scrollX || win.scrollY !== saved.scrollY) win.scrollTo(saved.scrollX, saved.scrollY);
        }

        function syncQueuePagesFromPlan(plan) {
            let hasPagination = false;
            const nextPages = {};
            (plan.cranes || []).forEach((item) => {
                (item.queues || []).forEach((queue) => {
                    if (queue && queue.pagination) {
                        hasPagination = true;
                        const page = parsePositiveInt(queue.pagination.page);
                        if (page) nextPages[String(queue.id)] = page;
                    }
                });
            });
            if (hasPagination) {
                state.queuePages = nextPages;
            }
        }

        // Draws ``plan`` if it differs from what is on the page. Returns true when it redrew.
        function apply(plan, force) {
            if (!isPlan(plan)) throw new Error("not a crane plan");
            syncQueuePagesFromPlan(plan);
            const key = JSON.stringify(plan);
            if (!force && key === state.lastKey) return false;
            const saved = captureUi();
            body.innerHTML = renderBody(plan, config);
            state.lastKey = key;
            state.renders += 1;
            restoreUi(saved);
            return true;
        }

        function schedule(delay) {
            win.clearTimeout(state.timer);
            state.timer = null;
            if (doc.hidden) return;
            state.timer = win.setTimeout(poll, delay === undefined ? settings.intervalMs : delay);
        }

        async function poll() {
            state.timer = null;
            if (state.inFlight || doc.hidden) return;
            state.inFlight = true;
            state.polls += 1;
            const requestId = ++state.requestId;
            const abort = typeof win.AbortController === "function" ? new win.AbortController() : null;
            state.abort = abort;
            const timeout = abort ? win.setTimeout(() => abort.abort(), settings.timeoutMs) : null;
            try {
                const response = await win.fetch(currentUrl(), {
                    credentials: "same-origin",
                    cache: "no-store",
                    redirect: "manual",
                    headers: { Accept: "application/json", "X-Requested-With": "XMLHttpRequest" },
                    signal: abort ? abort.signal : undefined,
                });
                // A redirect (to the login page) is an error here, not a page to follow.
                if (response.type === "opaqueredirect" || response.redirected || !response.ok) {
                    throw new Error("crane plan poll failed: " + (response.status || response.type));
                }
                const plan = await response.json();
                if (requestId !== state.requestId || requestId <= state.appliedId) return; // stale answer
                apply(plan, false);
                state.appliedId = requestId;
                const dateHeader = response.headers && response.headers.get ? response.headers.get("Date") : null;
                const serverTime = dateHeader ? new Date(dateHeader) : null;
                showUpdated(stampFrom(serverTime && !Number.isNaN(serverTime.getTime()) ? serverTime : new Date(), config));
            } catch (error) {
                if (requestId === state.requestId) showLost();
            } finally {
                if (timeout) win.clearTimeout(timeout);
                if (requestId === state.requestId) {
                    state.inFlight = false;
                    state.abort = null;
                    schedule();
                }
            }
        }

        function restart() {
            // A request frozen in the back/forward cache never settles: drop it, start fresh.
            if (state.abort) {
                try { state.abort.abort(); } catch (error) { /* already settled */ }
            }
            state.requestId += 1;
            state.inFlight = false;
            state.abort = null;
            schedule(0);
        }

        function setQueuePage(queueId, targetPage) {
            const qid = parsePositiveInt(queueId);
            const page = parsePositiveInt(targetPage) || 1;
            if (!qid) return;
            if (!state.pageSize) state.pageSize = DEFAULT_PAGE_SIZE;
            state.queuePages[String(qid)] = page;
            if (state.abort) {
                try { state.abort.abort(); } catch (error) { /* already settled */ }
            }
            win.clearTimeout(state.timer);
            state.timer = null;
            state.requestId += 1;
            state.inFlight = false;
            state.abort = null;
            poll();
        }

        if (body && typeof body.addEventListener === "function") {
            body.addEventListener("click", (event) => {
                const btn = event.target && event.target.closest ? event.target.closest("[data-cp-page-btn]") : null;
                if (!btn || btn.disabled) return;
                setQueuePage(btn.getAttribute("data-queue-id"), btn.getAttribute("data-target-page"));
            });
            body.addEventListener("change", (event) => {
                const select = event.target && event.target.closest ? event.target.closest("[data-cp-page-select]") : null;
                if (!select) return;
                setQueuePage(select.getAttribute("data-queue-id"), select.value);
            });
        }

        doc.addEventListener("visibilitychange", () => {
            if (doc.hidden) {
                win.clearTimeout(state.timer);
                state.timer = null;
            } else if (!state.inFlight) {
                schedule(0);
            }
        });
        win.addEventListener("pageshow", (event) => {
            if (event.persisted) restart();
        });

        schedule();
        return { poll, apply, restart, setQueuePage, currentUrl, state, schedule };
    }

    function startAll(doc, win, options) {
        const config = readJson(doc, "crane-plan-config");
        if (!config) return [];
        const initialPlan = readJson(doc, "crane-plan-data");
        return Array.from(doc.querySelectorAll("[data-crane-plan][data-cp-url]")).map(
            (section) => createController(section, doc, win, config, initialPlan, options),
        );
    }

    return {
        DEFAULT_INTERVAL_MS, DEFAULT_PAGE_SIZE, LOST_TEXT, esc, countItems, orderTypeLabel, statusLabel,
        localTime, stampFrom, stampText, formatQueuePages, buildPollUrl, pagerHtml, renderBody, isPlan,
        createController, startAll,
    };
});
