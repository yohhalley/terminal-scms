/*
 * Plan 1: container ID search, multi-select Order status filter and paging of the
 * discharge list (/terminals/<id>/vessel-visits/<visit_id>/discharge-list/).
 *
 * The server filters and paginates (20 moves per page) from the query string:
 *   ?q=<container id>&status=<comma-separated order statuses>&page=<n>
 * (`status` absent = every status; `status=` = none; `none` = no discharge order.)
 * This script keeps that query string in step with the controls, without a form
 * (the page is read-only and live_refresh.js stops polling on a form submit):
 *
 * - Typing in the search box (debounced) or ticking a status checkbox resets to
 *   page 1, fetches the live URL with the new query and swaps in the rows and the
 *   pager. The search box and the checkboxes are never replaced, so typing and
 *   focus are not disturbed, not even by the 3 s live poll (they are outside the
 *   live regions).
 * - Previous / Next links and the page <select> change `page` the same way.
 * - The address bar follows (history.pushState), so reload, bookmark and the
 *   demo controls' "Refresh list" link keep the filters and the page; Back /
 *   Forward (popstate) restore them.
 * - The live poll URL (data-live-url of [data-live-status]) is updated to the
 *   same query, so every poll returns the current filters and page. If the server
 *   clamped the page (the filtered list got shorter), the pager says so and the
 *   address bar and poll URL follow it.
 * - A response that arrives after a newer change is dropped.
 *
 * Without JavaScript the list shows every move, 20 per page, and the Previous /
 * Next links still page through it.
 *
 * Exported for node tests (discharge_list_filters.test.js).
 */
(function (root, factory) {
    "use strict";
    const api = factory();
    if (typeof module === "object" && module.exports) {
        module.exports = api;
    } else {
        root.MiniTOSDischargeListFilters = api;
        if (root.document) {
            const start = () => api.startAll(root.document, root);
            if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", start);
            else start();
        }
    }
})(typeof window !== "undefined" ? window : globalThis, function () {
    "use strict";

    const SEARCH_DEBOUNCE_MS = 300;
    const REQUEST_TIMEOUT_MS = 10000;
    const STATUS_ORDER = ["draft", "planned", "released", "in_progress", "complete", "failed", "cancelled", "none"];
    const DONE = "complete";

    function parsePage(value) {
        const text = String(value === null || value === undefined ? "" : value).trim();
        if (!/^[0-9]+$/.test(text)) return 1;
        return Math.max(1, parseInt(text, 10));
    }

    function normalizeStatuses(statuses) {
        if (statuses === null || statuses === undefined) return null;
        const set = new Set(statuses);
        return STATUS_ORDER.filter((status) => set.has(status));
    }

    /* State from a query string ("?q=..&status=..&page=.." or without "?"). */
    function parseQuery(search) {
        const params = new URLSearchParams(String(search || "").replace(/^\?/, ""));
        let statuses = null;
        if (params.has("status")) {
            const chosen = [];
            for (const value of params.getAll("status")) {
                for (let part of value.split(",")) {
                    part = part.trim().toLowerCase();
                    if (part === "-") part = "none";
                    if (STATUS_ORDER.includes(part)) chosen.push(part);
                }
            }
            statuses = normalizeStatuses(chosen);
        }
        return { q: (params.get("q") || "").trim().slice(0, 32), statuses, page: parsePage(params.get("page")) };
    }

    /* The canonical query string of a state ("" for the default view), same rules as discharge_list_page.py. */
    function buildQuery(state) {
        const params = new URLSearchParams();
        const q = String(state.q || "").trim();
        if (q) params.set("q", q);
        if (state.statuses !== null && state.statuses !== undefined) {
            params.set("status", normalizeStatuses(state.statuses).join(","));
        }
        if (state.page && state.page > 1) params.set("page", String(state.page));
        const text = params.toString();
        // URLSearchParams writes "," as %2C; the server accepts both, keep it readable.
        return text ? "?" + text.replace(/%2C/g, ",") : "";
    }

    function sameStatuses(a, b) {
        if (a === null || a === undefined || b === null || b === undefined) {
            return (a === null || a === undefined) && (b === null || b === undefined);
        }
        return normalizeStatuses(a).join(",") === normalizeStatuses(b).join(",");
    }

    function createFilters(doc, win, options) {
        const settings = Object.assign({ debounceMs: SEARCH_DEBOUNCE_MS }, options || {});
        const bar = doc.querySelector("[data-dl-filters]");
        const statusElement = doc.querySelector("[data-live-status][data-live-url]");
        const pager = doc.querySelector("[data-dl-pager]");
        if (!bar || !statusElement || !pager) return null;
        const livePath = statusElement.getAttribute("data-live-url").split("?")[0];
        const listPath = win.location.pathname;
        const searchInput = bar.querySelector("[data-dl-search]");
        const boxes = () => Array.from(bar.querySelectorAll("[data-dl-status]"));
        const clearButton = bar.querySelector("[data-dl-clear]");
        const state = { current: parseQuery(win.location.search), seq: 0, debounce: null, inFlight: 0 };

        function checkedStatuses() {
            const all = boxes();
            const checked = all.filter((box) => box.checked).map((box) => box.value);
            // Every box ticked is "every status" (no status parameter).
            return checked.length === all.length ? null : normalizeStatuses(checked);
        }

        function syncControls(current) {
            if (searchInput && doc.activeElement !== searchInput && searchInput.value !== current.q) {
                searchInput.value = current.q;
            }
            for (const box of boxes()) {
                box.checked = current.statuses === null || current.statuses.includes(box.value);
            }
            if (clearButton) clearButton.hidden = !(current.q || current.statuses !== null);
        }

        function writeUrl(query, push) {
            const target = listPath + query + (win.location.hash || "");
            const history = win.history;
            if (!history) return;
            if (push && typeof history.pushState === "function") history.pushState(null, "", target);
            else if (typeof history.replaceState === "function") history.replaceState(null, "", target);
        }

        function setLiveUrl(query) {
            statusElement.setAttribute("data-live-url", livePath + query);
        }

        function parseFragment(html) {
            const template = doc.createElement("template");
            template.innerHTML = html;
            return template.content;
        }

        /* Swap the live regions (rows, pager) and the facts fields of a live response. */
        function applyResponse(html) {
            const fragment = parseFragment(html);
            const regions = Array.from(fragment.querySelectorAll("[data-live-region]"));
            if (!regions.length) throw new Error("live response without live regions");
            for (const fresh of regions) {
                const region = doc.querySelector('[data-live-region="' + fresh.getAttribute("data-live-region") + '"]');
                if (region) region.replaceChildren(...Array.from(fresh.children));
            }
            const facts = doc.querySelector("[data-live-facts]");
            const fields = fragment.querySelector("[data-live-fields]");
            if (facts && fields) {
                for (const field of fields.querySelectorAll("[data-field]")) {
                    if (field.parentElement && field.parentElement.closest && field.parentElement.closest("[data-field]")) continue;
                    const target = facts.querySelector('[data-field="' + field.getAttribute("data-field") + '"]');
                    if (target && target.innerHTML !== field.innerHTML) target.innerHTML = field.innerHTML;
                }
            }
        }

        /* After any swap of the pager (ours or a live poll): follow a clamped page. */
        function syncFromPager() {
            // The state attributes sit on the inner row, which live_refresh.js replaces on each poll
            // (attributes of the region element itself are not updated by a poll).
            const nav = doc.querySelector("[data-dl-pager] [data-dl-query]");
            if (!nav) return;
            const shown = parsePage(nav.getAttribute("data-dl-page"));
            const query = nav.getAttribute("data-dl-query");
            if (query !== null && query !== undefined) {
                const server = parseQuery(query);
                if (server.page !== state.current.page || shown !== state.current.page) {
                    state.current = Object.assign({}, state.current, { page: server.page });
                }
                const canonical = buildQuery(state.current);
                if (statusElement.getAttribute("data-live-url") !== livePath + canonical) setLiveUrl(canonical);
                if ((win.location.search || "") !== canonical) writeUrl(canonical, false);
            }
        }

        async function load(next, push) {
            state.current = next;
            const query = buildQuery(next);
            const seq = ++state.seq;
            setLiveUrl(query);
            writeUrl(query, push);
            if (clearButton) clearButton.hidden = !(next.q || next.statuses !== null);
            const abort = typeof AbortController === "function" ? new AbortController() : null;
            const timeout = abort ? win.setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS) : null;
            try {
                const response = await win.fetch(livePath + query, {
                    credentials: "same-origin",
                    cache: "no-store",
                    redirect: "manual",
                    headers: { "X-Requested-With": "XMLHttpRequest", Accept: "text/html" },
                    signal: abort ? abort.signal : undefined,
                });
                if (response.type === "opaqueredirect" || response.redirected || !response.ok) {
                    throw new Error("filter request failed: " + (response.status || response.type));
                }
                const html = await response.text();
                if (seq !== state.seq) return false;
                applyResponse(html);
                syncFromPager();
                return true;
            } catch (error) {
                // Leave the current rows; the live poll shows "Connection lost" and retries with the new query.
                return false;
            } finally {
                if (timeout) win.clearTimeout(timeout);
            }
        }

        function applyFilters(push) {
            const q = searchInput ? searchInput.value : state.current.q;
            return load({ q: String(q || "").trim(), statuses: checkedStatuses(), page: 1 }, push !== false);
        }

        function goToPage(page) {
            const target = parsePage(page);
            if (target === state.current.page) return Promise.resolve(false);
            return load(Object.assign({}, state.current, { page: target }), true);
        }

        function setBoxes(predicate) {
            for (const box of boxes()) box.checked = predicate(box.value);
        }

        if (searchInput) {
            searchInput.addEventListener("input", () => {
                win.clearTimeout(state.debounce);
                state.debounce = win.setTimeout(() => applyFilters(true), settings.debounceMs);
            });
            searchInput.addEventListener("keydown", (event) => {
                if (event.key === "Enter") {
                    event.preventDefault();
                    win.clearTimeout(state.debounce);
                    applyFilters(true);
                } else if (event.key === "Escape" && searchInput.value) {
                    searchInput.value = "";
                    win.clearTimeout(state.debounce);
                    applyFilters(true);
                }
            });
            // The browser's clear (x) button of <input type=search> fires "search".
            searchInput.addEventListener("search", () => {
                win.clearTimeout(state.debounce);
                applyFilters(true);
            });
        }
        for (const box of boxes()) {
            box.addEventListener("change", () => applyFilters(true));
        }
        const allButton = bar.querySelector("[data-dl-all]");
        if (allButton) allButton.addEventListener("click", () => { setBoxes(() => true); applyFilters(true); });
        const openButton = bar.querySelector("[data-dl-open]");
        // "Hide Done": every status except Done (complete), a one-click version of the usual view.
        if (openButton) openButton.addEventListener("click", () => { setBoxes((value) => value !== DONE); applyFilters(true); });
        if (clearButton) {
            clearButton.addEventListener("click", () => {
                if (searchInput) searchInput.value = "";
                setBoxes(() => true);
                win.clearTimeout(state.debounce);
                applyFilters(true);
            });
        }

        doc.addEventListener("click", (event) => {
            const link = event.target && event.target.closest ? event.target.closest("[data-dl-page-link]") : null;
            if (!link || event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            const href = link.getAttribute("href") || "";
            event.preventDefault();
            goToPage(parseQuery(href.slice(href.indexOf("?"))).page);
        });
        doc.addEventListener("change", (event) => {
            const select = event.target;
            if (select && select.matches && select.matches("[data-dl-page-select]")) goToPage(select.value);
        });

        win.addEventListener("popstate", () => {
            const next = parseQuery(win.location.search);
            state.current = next;
            if (searchInput) searchInput.value = next.q;
            syncControls(next);
            load(next, false);
        });

        // A live poll (live_refresh.js) may clamp the page; it rewrites the stamp after each poll.
        const Observer = win.MutationObserver || (typeof MutationObserver !== "undefined" ? MutationObserver : null);
        if (Observer) {
            const observer = new Observer(() => syncFromPager());
            observer.observe(pager, { attributes: true, childList: true, subtree: true });
        }

        return {
            state, load, applyFilters, goToPage, syncFromPager, syncControls, applyResponse,
            livePath, listPath,
        };
    }

    function startAll(doc, win, options) {
        return createFilters(doc, win, options);
    }

    return {
        SEARCH_DEBOUNCE_MS, STATUS_ORDER, parsePage, parseQuery, buildQuery, sameStatuses, createFilters, startAll,
    };
});
