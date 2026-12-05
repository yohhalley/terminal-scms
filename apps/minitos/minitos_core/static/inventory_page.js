/*
 * POL-7 UI (D-099, D-100): the terminal Inventory page, live.
 *
 * The page is server-rendered (views.terminal_inventory_view, the same
 * services.inventory dict) and works with JS off: tabs, pager and the search
 * form are plain GET links/forms. With JS on, this script:
 *
 * - switches tabs, pages and searches in place from `/terminals/<id>/inventory.json`
 *   (search debounced 250 ms, resets to page 1) and keeps the URL in step with
 *   history.replaceState (`?tab=..&q=..&page=..`, same shape as the server's links);
 * - polls the same URL every 5 s for the active tab / search / page
 *   (same-origin credentials, no cache, redirect "manual", 10 s timeout, never two
 *   polls at once), pauses while the tab is hidden, polls at once when it is
 *   shown again and restarts on a bfcache `pageshow` (Back/Forward);
 * - drops stale responses: every request takes a sequence number and only the
 *   latest one may render, so fast tab switches or typing can't paint old rows;
 * - never writes the search input (value, focus or cursor) and keeps the window
 *   scroll position across renders;
 * - shows "Updated HH:MM:SS <zone>" after a good response and a red
 *   "Connection lost" banner after a network error, timeout, non-2xx, a redirect
 *   (e.g. to the login page) or a body that isn't inventory JSON; the banner
 *   clears on the next good response.
 *
 * Times: terminal zone, `YYYY-MM-DD HH:MM` plus the zone and the UTC offset at
 * that instant (`Europe/Madrid (UTC+02:00)`, plain `UTC+00:00` for UTC), exactly
 * as minitos_core/inventory_page.py; a missing time is `-` with no zone.
 *
 * No dependencies; works offline. Exported for node tests (inventory_page.test.js).
 */
(function (root, factory) {
    "use strict";
    const api = factory();
    if (typeof module === "object" && module.exports) {
        module.exports = api;
    } else {
        root.MiniTOSInventoryPage = api;
        if (root.document) {
            const start = () => api.boot(root.document, root);
            if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", start);
            else start();
        }
    }
})(typeof window !== "undefined" ? window : globalThis, function () {
    "use strict";

    const TABS = ["in_terminal", "inbound", "departed"];
    const TAB_LABELS = { in_terminal: "In terminal", inbound: "Inbound", departed: "Departed" };
    const DEFAULT_TAB = "in_terminal";
    const MISSING = "-";
    const DEFAULT_INTERVAL_MS = 5000;
    const REQUEST_TIMEOUT_MS = 10000;
    const SEARCH_DEBOUNCE_MS = 250;

    // ---------------------------------------------------------------- URLs

    function normalizeTab(tab) {
        return TABS.includes(tab) ? tab : DEFAULT_TAB;
    }

    function normalizePage(page) {
        const text = String(page == null ? "" : page).trim();
        if (!/^[0-9]+$/.test(text)) return 1;
        return Math.max(1, parseInt(text, 10));
    }

    /* `?tab=..&q=..&page=..` for the address bar and the no-JS links: q only when set, page only past 1. */
    function pageQuery(state) {
        const params = new URLSearchParams();
        params.set("tab", normalizeTab(state.tab));
        if (state.q) params.set("q", state.q);
        const page = normalizePage(state.page);
        if (page > 1) params.set("page", String(page));
        return "?" + params.toString();
    }

    /* The JSON URL for a state: always tab and page, q when set. */
    function dataUrl(base, state) {
        const params = new URLSearchParams();
        params.set("tab", normalizeTab(state.tab));
        if (state.q) params.set("q", state.q);
        params.set("page", String(normalizePage(state.page)));
        return base + (base.includes("?") ? "&" : "?") + params.toString();
    }

    function stateFromSearch(search) {
        const params = new URLSearchParams(search || "");
        return {
            tab: normalizeTab(params.get("tab")),
            q: (params.has("q") ? params.get("q") : params.get("search") || "").trim(),
            page: normalizePage(params.get("page")),
        };
    }

    // ---------------------------------------------------------------- time

    const formatterCache = new Map();

    function zoneFormatter(zone) {
        if (!formatterCache.has(zone)) {
            formatterCache.set(zone, new Intl.DateTimeFormat("en-US", {
                timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
            }));
        }
        return formatterCache.get(zone);
    }

    /* The terminal zone name to use: empty or unknown to this browser is UTC (as on the server). */
    function resolveZone(zone) {
        if (!zone) return "UTC";
        try {
            zoneFormatter(zone);
            return zone;
        } catch (error) {
            return "UTC";
        }
    }

    function pad(value, width) {
        return String(value).padStart(width || 2, "0");
    }

    /* Wall-clock parts of `date` in `zone`, and the zone's UTC offset at that instant (minutes). */
    function zonedParts(date, zone) {
        const name = resolveZone(zone);
        const parts = {};
        for (const part of zoneFormatter(name).formatToParts(date)) parts[part.type] = part.value;
        const hour = parts.hour === "24" ? 0 : Number(parts.hour);
        const wallAsUtc = Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day),
            hour, Number(parts.minute), Number(parts.second));
        const instant = Math.floor(date.getTime() / 1000) * 1000;
        return {
            zone: name, year: parts.year, month: parts.month, day: parts.day,
            hour: pad(hour), minute: parts.minute, second: parts.second,
            offsetMinutes: Math.round((wallAsUtc - instant) / 60000),
        };
    }

    function utcOffsetText(minutes) {
        const sign = minutes < 0 ? "-" : "+";
        const abs = Math.abs(minutes);
        return "UTC" + sign + pad(Math.floor(abs / 60)) + ":" + pad(abs % 60);
    }

    function zoneLabel(parts) {
        const offset = utcOffsetText(parts.offsetMinutes);
        return parts.zone === "UTC" ? offset : parts.zone + " (" + offset + ")";
    }

    /* {text, zone} for an ISO timestamp in the terminal zone; missing is {text: "-", zone: ""}. */
    function formatTerminalTime(iso, zone) {
        if (!iso) return { text: MISSING, zone: "" };
        const date = iso instanceof Date ? iso : new Date(iso);
        if (Number.isNaN(date.getTime())) return { text: MISSING, zone: "" };
        const p = zonedParts(date, zone);
        return { text: `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`, zone: zoneLabel(p) };
    }

    function updatedStamp(date, zone) {
        const p = zonedParts(date, zone);
        return `Updated ${p.hour}:${p.minute}:${p.second} ${zoneLabel(p)}`;
    }

    // ---------------------------------------------------------------- text

    function departedWindowText(days) {
        return days === 1 ? "last 1 day" : `last ${days} days`;
    }

    function summaryText(data) {
        const total = data.total;
        const first = total ? (data.page - 1) * data.page_size + 1 : 0;
        const last = Math.min(data.page * data.page_size, total);
        return `Showing ${first}\u2013${last} of ${total} \u00b7 Page ${data.page} of ${data.total_pages}`;
    }

    function emptyText(data) {
        if (data.search) return `No containers matching \u201c${data.search}\u201d on this tab.`;
        if (data.tab === "departed") {
            return `No containers departed in the ${departedWindowText(data.departed_window_days)}.`;
        }
        return "No containers in this tab.";
    }

    function escapeHtml(value) {
        return String(value).replace(/[&<>"']/g, (ch) => ({
            "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#x27;",
        })[ch]);
    }

    function statusClass(status) {
        return "status-" + String(status).toLowerCase().replace(/[^a-z0-9]/g, "");
    }

    // ---------------------------------------------------------------- rows

    function timeCell(field, iso, zone) {
        const t = formatTerminalTime(iso, zone);
        const zoneHtml = t.zone ? ` <span class="zone">${escapeHtml(t.zone)}</span>` : "";
        return `<td class="time" data-field="${field}"><span class="time-text">${escapeHtml(t.text)}</span>${zoneHtml}</td>`;
    }

    function isoCell(iso) {
        if (!iso) return `<td data-field="iso-type">${MISSING}</td>`;
        let html = `<span class="iso" title="${escapeHtml(iso.description || "")}">${escapeHtml(iso.code)}</span>`;
        if (iso.is_reefer) html += ' <span class="pill pill-reefer" data-flag="reefer">Reefer</span>';
        if (iso.is_oog) html += ' <span class="pill pill-oog" data-flag="oog">OOG</span>';
        return `<td data-field="iso-type">${html}</td>`;
    }

    function locationCell(row) {
        if (row.yard_slot) {
            return `<td data-field="location"><span class="mono" data-kind="yard">${escapeHtml(row.yard_slot)}</span></td>`;
        }
        if (row.carrying_che) {
            return `<td data-field="location"><span data-kind="che">CHE: ${escapeHtml(row.carrying_che.name)}</span></td>`;
        }
        return `<td data-field="location">${MISSING}</td>`;
    }

    function visitCell(field, visit) {
        if (!visit) return `<td data-field="${field}">${MISSING}</td>`;
        const sub = [visit.vessel, visit.voyage].filter(Boolean).map(escapeHtml).join(" \u00b7 ");
        const subHtml = sub ? `<span class="sub">${sub}</span>` : "";
        return `<td data-field="${field}"><span class="visit-name">${escapeHtml(visit.name || MISSING)}</span>${subHtml}</td>`;
    }

    function headHtml(tab) {
        const cols = ["Container", "ISO type", "Category", "Status", "Location / CHE", "Inbound visit", "Outbound visit"];
        if (tab === "departed") cols.push("Departed");
        cols.push("Last change");
        return "<tr>" + cols.map((c) => `<th scope="col">${c}</th>`).join("") + "</tr>";
    }

    function rowHtml(row, tab, zone) {
        const category = row.category && row.category.label ? row.category.label : MISSING;
        return `<tr data-row-key="${escapeHtml(row.container_visit_id)}">`
            + `<td class="mono" data-field="container-number">${escapeHtml(row.container_number || MISSING)}</td>`
            + isoCell(row.iso_type)
            + `<td data-field="category">${escapeHtml(category)}</td>`
            + `<td data-field="status"><span class="status ${statusClass(row.status)}" data-status="${escapeHtml(row.status)}">${escapeHtml(row.status_label)}</span></td>`
            + locationCell(row)
            + visitCell("inbound-visit", row.inbound_visit)
            + visitCell("outbound-visit", row.outbound_visit)
            + (tab === "departed" ? timeCell("departed", row.departed_at, zone) : "")
            + timeCell("last-updated", row.last_updated, zone)
            + "</tr>";
    }

    function bodyHtml(data, zone) {
        if (!data.rows.length) {
            const cols = data.tab === "departed" ? 9 : 8;
            return `<tr class="empty-row"><td colspan="${cols}" class="empty" data-field="empty">${escapeHtml(emptyText(data))}</td></tr>`;
        }
        return data.rows.map((row) => rowHtml(row, data.tab, zone)).join("");
    }

    function isInventoryPayload(data) {
        return Boolean(data && Array.isArray(data.rows) && data.counts && typeof data.counts === "object"
            && TABS.includes(data.tab) && typeof data.page === "number");
    }

    // ---------------------------------------------------------------- controller

    /*
     * The state machine, DOM-free. `view` gets render(data, state), setStatus(ok, text),
     * setActiveTab(tab), replaceUrl(query) and readSearch(). Timers, fetch, the clock,
     * the visibility check and AbortController are injectable for tests.
     */
    function createController(options) {
        const view = options.view;
        const fetchImpl = options.fetch;
        const baseUrl = options.url;
        const zone = resolveZone(options.zone);
        const intervalMs = options.intervalMs || DEFAULT_INTERVAL_MS;
        const timeoutMs = options.timeoutMs || REQUEST_TIMEOUT_MS;
        const debounceMs = options.debounceMs == null ? SEARCH_DEBOUNCE_MS : options.debounceMs;
        const setTimer = options.setTimeout || setTimeout;
        const clearTimer = options.clearTimeout || clearTimeout;
        const now = options.now || (() => new Date());
        const isHidden = options.isHidden || (() => false);
        const Abort = options.AbortController === undefined
            ? (typeof AbortController === "function" ? AbortController : null)
            : options.AbortController;

        const state = {
            tab: normalizeTab(options.state && options.state.tab),
            q: ((options.state && options.state.q) || "").trim(),
            page: normalizePage(options.state && options.state.page),
        };
        let seq = 0;
        let inFlight = null;
        let pollTimer = null;
        let debounceTimer = null;
        let running = false;
        let lastOk = true;

        function snapshot() {
            return { tab: state.tab, q: state.q, page: state.page };
        }

        function fail(text) {
            lastOk = false;
            view.setStatus(false, text || "Connection lost");
        }

        /* One request. kind "poll" never overlaps another request; any other kind supersedes. */
        function load(kind) {
            if (kind === "poll" && inFlight) return Promise.resolve("busy");
            if (inFlight && inFlight.abort) inFlight.abort();
            const mySeq = ++seq;
            const controller = Abort ? new Abort() : null;
            const request = { seq: mySeq, abort: controller ? () => controller.abort() : null };
            inFlight = request;
            let timer = null;
            const timeout = new Promise((resolve, reject) => {
                timer = setTimer(() => {
                    if (controller) controller.abort();
                    reject(new Error("timeout"));
                }, timeoutMs);
            });
            timeout.catch(() => {});  // settled by the race; never an unhandled rejection
            const url = dataUrl(baseUrl, state);
            const init = {
                credentials: "same-origin", cache: "no-store", redirect: "manual",
                headers: { Accept: "application/json" },
            };
            if (controller) init.signal = controller.signal;
            const done = () => {
                clearTimer(timer);
                if (inFlight === request) inFlight = null;
            };
            return Promise.resolve()
                .then(() => Promise.race([fetchImpl(url, init), timeout]))
                .then((response) => {
                    if (!response || response.type === "opaqueredirect" || response.status === 0
                        || response.redirected || !response.ok) {
                        throw new Error("bad response " + (response && response.status));
                    }
                    return Promise.race([response.json(), timeout]);
                })
                .then((data) => {
                    done();
                    if (mySeq !== seq) return "stale";
                    if (!isInventoryPayload(data)) throw new Error("not inventory json");
                    const clamped = data.page !== state.page;
                    state.page = data.page;
                    view.render(data, snapshot());
                    lastOk = true;
                    view.setStatus(true, updatedStamp(now(), zone));
                    if (clamped) view.replaceUrl(pageQuery(state));
                    return "ok";
                })
                .catch(() => {
                    done();
                    if (mySeq !== seq) return "stale";
                    fail("Connection lost");
                    return "error";
                });
        }

        function schedule() {
            if (pollTimer !== null) clearTimer(pollTimer);
            pollTimer = null;
            if (!running || isHidden()) return;
            pollTimer = setTimer(tick, intervalMs);
        }

        function tick() {
            pollTimer = null;
            if (!running || isHidden()) return Promise.resolve("paused");
            return load("poll").then((result) => {
                schedule();
                return result;
            });
        }

        function userLoad() {
            view.replaceUrl(pageQuery(state));
            view.setActiveTab(state.tab);
            const result = load("user");
            schedule();
            return result;
        }

        function cancelDebounce() {
            if (debounceTimer !== null) clearTimer(debounceTimer);
            debounceTimer = null;
        }

        /* Pick up a search typed but not yet applied, so a tab switch carries it. */
        function syncTypedSearch() {
            if (typeof view.readSearch !== "function") return;
            const typed = view.readSearch();
            if (typeof typed === "string") state.q = typed.trim();
        }

        return {
            state: snapshot,
            get sequence() { return seq; },
            get busy() { return inFlight !== null; },
            get ok() { return lastOk; },
            get polling() { return pollTimer !== null; },
            load,
            tick,
            start(immediate) {
                running = true;
                if (immediate) {
                    if (pollTimer !== null) clearTimer(pollTimer);
                    pollTimer = null;
                    return tick();
                }
                schedule();
                return Promise.resolve("scheduled");
            },
            stop() {
                running = false;
                if (pollTimer !== null) clearTimer(pollTimer);
                pollTimer = null;
                cancelDebounce();
            },
            visibilityChanged() {
                if (isHidden()) {
                    if (pollTimer !== null) clearTimer(pollTimer);
                    pollTimer = null;
                    return Promise.resolve("paused");
                }
                if (!running) return Promise.resolve("stopped");
                if (pollTimer !== null) clearTimer(pollTimer);
                pollTimer = null;
                return tick();
            },
            pageShow(persisted) {
                if (!persisted) return Promise.resolve("ignored");
                return this.start(true);
            },
            setTab(tab) {
                if (!TABS.includes(tab)) return Promise.resolve("ignored");
                cancelDebounce();
                syncTypedSearch();
                state.tab = tab;
                state.page = 1;
                return userLoad();
            },
            goToPage(page) {
                state.page = normalizePage(page);
                return userLoad();
            },
            /* Typing: wait `debounceMs` after the last keystroke, then search from page 1. */
            searchInput(value) {
                cancelDebounce();
                return new Promise((resolve) => {
                    debounceTimer = setTimer(() => {
                        debounceTimer = null;
                        const q = String(value || "").trim();
                        if (q === state.q) return resolve("unchanged");
                        state.q = q;
                        state.page = 1;
                        resolve(userLoad());
                    }, debounceMs);
                });
            },
            submitSearch(value) {
                cancelDebounce();
                state.q = String(value || "").trim();
                state.page = 1;
                return userLoad();
            },
            clearSearch() {
                return this.submitSearch("");
            },
        };
    }

    // ---------------------------------------------------------------- DOM

    function createDomView(root, doc, win) {
        const table = root.querySelector("[data-inventory-table]");
        const thead = table.querySelector("thead");
        const tbody = table.querySelector("tbody");
        const summary = root.querySelector("[data-inventory-summary]");
        const updated = root.querySelector("[data-inventory-updated]");
        const banner = root.querySelector("[data-inventory-connection]");
        const windowText = root.querySelector("[data-departed-window]");
        const input = root.querySelector("[data-inventory-search] input[name=q]");
        const zone = resolveZone(root.getAttribute("data-zone"));
        let lastHead = null;
        let lastBody = null;

        function setLink(link, query) {
            if (!link) return;
            if (query) {
                link.setAttribute("href", query);
                link.removeAttribute("aria-disabled");
                link.classList.remove("disabled");
            } else {
                link.removeAttribute("href");
                link.setAttribute("aria-disabled", "true");
                link.classList.add("disabled");
            }
        }

        return {
            readSearch() {
                return input ? input.value : null;
            },
            setActiveTab(active) {
                root.querySelectorAll("[data-inventory-tab]").forEach((tab) => {
                    const on = tab.getAttribute("data-inventory-tab") === active;
                    tab.classList.toggle("active", on);
                    if (on) tab.setAttribute("aria-current", "page");
                    else tab.removeAttribute("aria-current");
                });
            },
            render(data, state) {
                const x = win.scrollX;
                const y = win.scrollY;
                this.setActiveTab(data.tab);
                root.querySelectorAll("[data-inventory-tab]").forEach((tab) => {
                    const key = tab.getAttribute("data-inventory-tab");
                    tab.setAttribute("href", pageQuery({ tab: key, q: state.q, page: 1 }));
                    const badge = tab.querySelector("[data-count]");
                    const count = String(data.counts[key] == null ? 0 : data.counts[key]);
                    if (badge && badge.textContent !== count) badge.textContent = count;
                });
                if (windowText) {
                    const text = departedWindowText(data.departed_window_days);
                    if (windowText.textContent !== text) windowText.textContent = text;
                }
                const head = headHtml(data.tab);
                if (head !== lastHead && thead.innerHTML !== head) thead.innerHTML = head;
                lastHead = head;
                const body = bodyHtml(data, zone);
                if (body !== lastBody) tbody.innerHTML = body;
                lastBody = body;
                table.setAttribute("data-tab", data.tab);
                if (summary) summary.textContent = summaryText(data);
                setLink(root.querySelector("[data-page-link=prev]"),
                    data.has_previous ? pageQuery({ tab: data.tab, q: state.q, page: data.page - 1 }) : "");
                setLink(root.querySelector("[data-page-link=next]"),
                    data.has_next ? pageQuery({ tab: data.tab, q: state.q, page: data.page + 1 }) : "");
                if (win.scrollX !== x || win.scrollY !== y) win.scrollTo(x, y);
            },
            setStatus(ok, text) {
                if (ok) {
                    if (updated) updated.textContent = text;
                    if (banner) banner.hidden = true;
                    root.classList.remove("is-offline");
                } else {
                    if (banner) banner.hidden = false;
                    root.classList.add("is-offline");
                }
            },
            replaceUrl(query) {
                if (win.history && win.history.replaceState) {
                    win.history.replaceState(null, "", win.location.pathname + query);
                }
            },
        };
    }

    function plainClick(event) {
        return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
    }

    function boot(doc, win) {
        const root = doc.querySelector("[data-inventory-page]");
        if (!root || root.__inventoryController) return null;
        const view = createDomView(root, doc, win);
        const controller = createController({
            view,
            fetch: (url, init) => win.fetch(url, init),
            url: root.getAttribute("data-url"),
            zone: root.getAttribute("data-zone"),
            intervalMs: Number(root.getAttribute("data-interval-ms")) || DEFAULT_INTERVAL_MS,
            state: stateFromSearch(win.location.search),
            isHidden: () => doc.hidden === true,
            setTimeout: win.setTimeout.bind(win),
            clearTimeout: win.clearTimeout.bind(win),
        });
        root.__inventoryController = controller;

        root.querySelectorAll("[data-inventory-tab]").forEach((tab) => {
            tab.addEventListener("click", (event) => {
                if (!plainClick(event)) return;
                event.preventDefault();
                controller.setTab(tab.getAttribute("data-inventory-tab"));
            });
        });
        root.querySelectorAll("[data-page-link]").forEach((link) => {
            link.addEventListener("click", (event) => {
                if (!plainClick(event)) return;
                event.preventDefault();
                if (link.getAttribute("aria-disabled") === "true") return;
                const page = controller.state().page + (link.getAttribute("data-page-link") === "next" ? 1 : -1);
                controller.goToPage(page);
            });
        });
        const form = root.querySelector("[data-inventory-search]");
        const input = form && form.querySelector("input[name=q]");
        const clear = root.querySelector("[data-inventory-clear]");
        const syncClear = () => { if (clear && input) clear.hidden = input.value === ""; };
        if (form && input) {
            input.addEventListener("input", () => {
                syncClear();
                controller.searchInput(input.value);
            });
            form.addEventListener("submit", (event) => {
                event.preventDefault();
                controller.submitSearch(input.value);
            });
        }
        if (clear && input) {
            clear.addEventListener("click", (event) => {
                event.preventDefault();
                input.value = "";  // the user asked for it: the only time the script writes the input
                syncClear();
                input.focus();
                controller.clearSearch();
            });
        }
        syncClear();
        doc.addEventListener("visibilitychange", () => controller.visibilityChanged());
        win.addEventListener("pageshow", (event) => controller.pageShow(event.persisted));
        win.addEventListener("pagehide", () => controller.stop());
        root.setAttribute("data-live", "on");
        controller.start(false);
        return controller;
    }

    return {
        TABS, TAB_LABELS, DEFAULT_TAB, MISSING, DEFAULT_INTERVAL_MS, REQUEST_TIMEOUT_MS, SEARCH_DEBOUNCE_MS,
        normalizeTab, normalizePage, pageQuery, dataUrl, stateFromSearch,
        resolveZone, zonedParts, utcOffsetText, formatTerminalTime, updatedStamp,
        departedWindowText, summaryText, emptyText, escapeHtml, statusClass,
        headHtml, rowHtml, bodyHtml, isInventoryPayload,
        createController, createDomView, boot,
    };
});
