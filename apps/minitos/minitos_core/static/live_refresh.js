/*
 * POL-4: live refresh for the vessel visit panel and the discharge list.
 *
 * The page has one status element:
 *   <p data-live-status data-live-url="/terminals/1/vessel-visits/live/">Updated 09:41:07 UTC+00:00</p>
 * and one or more live regions (`[data-live-region="name"]`) whose children
 * carry a `data-live-key`. Every few seconds the script GETs the live URL
 * (same session, no cache) and, for each region in the response, swaps in only
 * the rows whose HTML changed. Rules:
 *
 * - Polling pauses while the tab is hidden and runs at once when it is shown.
 * - A row the user is working in (focus inside it, or a pointer pressed on it)
 *   is left alone until the next poll; a region whose row order changed is
 *   left alone while any of its rows is busy, so nothing focused is moved.
 * - Once a form in the page is submitted, polling stops (the page is leaving).
 * - CSRF tokens differ on every render, so they are ignored when comparing rows;
 *   a replaced row brings its own fresh, valid token (same session secret). An
 *   unchanged row keeps its DOM node, and the fresh token is copied into its
 *   csrfmiddlewaretoken inputs so a later click still posts after the secret
 *   has rotated (e.g. a login in another tab).
 * - The window scroll position is restored after every update.
 * - Status: "Updated HH:MM:SS <zone>" (server time in the terminal zone) after a
 *   good poll, "Connection lost" after a network error, a non-2xx status, a
 *   redirect (e.g. to the login page) or a response without the live regions.
 * - `[data-live-fields]` in the response: each top-level `[data-field]`'s HTML
 *   is copied to the same `[data-field]` inside the page's `[data-live-facts]`
 *   section (so a zone label inside a time field comes along; empty times stay
 *   a bare dash). Nested `[data-field]` nodes (the zone span) are not copied
 *   on their own.
 *
 * No dependencies; works offline. Exported for node tests (live_refresh.test.js).
 */
(function (root, factory) {
    "use strict";
    const api = factory();
    if (typeof module === "object" && module.exports) {
        module.exports = api;
    } else {
        root.MiniTOSLiveRefresh = api;
        if (root.document) {
            const start = () => api.startAll(root.document, root);
            if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", start);
            else start();
        }
    }
})(typeof window !== "undefined" ? window : globalThis, function () {
    "use strict";

    const DEFAULT_INTERVAL_MS = 3000;
    const REQUEST_TIMEOUT_MS = 10000;
    const CSRF_INPUT_RE = /(<input\b[^>]*\bname="csrfmiddlewaretoken"[^>]*\bvalue=")[^"]*"/g;

    function comparableHtml(html) {
        return String(html).replace(CSRF_INPUT_RE, '$1"');
    }

    function sameRow(a, b) {
        return comparableHtml(a.outerHTML) === comparableHtml(b.outerHTML);
    }

    function csrfInputs(row) {
        if (!row || typeof row.querySelectorAll !== "function") return [];
        return Array.from(row.querySelectorAll('input[name="csrfmiddlewaretoken"]'));
    }

    function copyCsrfTokens(currentRow, freshRow) {
        const currentInputs = csrfInputs(currentRow);
        const freshInputs = csrfInputs(freshRow);
        const count = Math.min(currentInputs.length, freshInputs.length);
        for (let i = 0; i < count; i++) currentInputs[i].value = freshInputs[i].value;
    }

    function keyOf(element, index) {
        return (element.getAttribute && element.getAttribute("data-live-key")) || "#" + index;
    }

    function elementChildren(parent) {
        return Array.from(parent.children);
    }

    /*
     * Make `current`'s children match `fresh`'s, keyed by data-live-key.
     * Unchanged and busy rows keep their DOM node; changed rows are replaced;
     * new rows are inserted; vanished rows are removed (busy ones wait).
     * Returns {changed, skipped} (skipped: whole region left for the next poll).
     */
    function reconcile(current, fresh, isBusy) {
        const oldRows = elementChildren(current);
        const oldByKey = new Map();
        oldRows.forEach((row, index) => oldByKey.set(keyOf(row, index), row));
        const freshRows = elementChildren(fresh);
        const freshKeys = freshRows.map((row, index) => keyOf(row, index));
        const anyBusy = oldRows.some((row) => isBusy(row));
        if (anyBusy) {
            const keptOrder = oldRows.map((row, index) => keyOf(row, index)).filter((key) => freshKeys.includes(key));
            const freshOrder = freshKeys.filter((key) => oldByKey.has(key));
            if (keptOrder.join("\u0000") !== freshOrder.join("\u0000")) return { changed: 0, skipped: true };
        }
        let changed = 0;
        const wanted = freshRows.map((row, index) => {
            const old = oldByKey.get(freshKeys[index]);
            if (old) {
                oldByKey.delete(freshKeys[index]);
                const unchanged = sameRow(old, row);
                if (isBusy(old) || unchanged) {
                    if (unchanged) copyCsrfTokens(old, row);
                    return old;
                }
            }
            changed += 1;
            return row;
        });
        const wantedSet = new Set(wanted);
        let cursor = current.firstElementChild;
        for (const node of wanted) {
            if (node === cursor) {
                cursor = cursor.nextElementSibling;
                continue;
            }
            current.insertBefore(node, cursor);
        }
        const freshKeySet = new Set(freshKeys);
        elementChildren(current).forEach((leftover, index) => {
            if (wantedSet.has(leftover) || isBusy(leftover)) return;
            // A replaced row was already counted; a vanished one counts once here.
            if (!freshKeySet.has(keyOf(leftover, index))) changed += 1;
            leftover.remove();
        });
        return { changed, skipped: false };
    }

    function parseFragment(doc, html) {
        // A <template> parses table rows (<tbody>, <tr>) without a <table> around them.
        const template = doc.createElement("template");
        template.innerHTML = html;
        return template.content;
    }

    function stampText(time, zone) {
        return "Updated " + time + (zone ? " " + zone : "");
    }

    function createController(statusElement, doc, win, options) {
        const settings = Object.assign({ intervalMs: DEFAULT_INTERVAL_MS }, options || {});
        const url = statusElement.getAttribute("data-live-url");
        const state = { timer: null, inFlight: false, stopped: false, pointerTarget: null, lastStamp: null, lost: false };

        const initialRegion = doc.querySelector("[data-live-updated]");
        if (initialRegion) {
            state.lastStamp = stampText(initialRegion.getAttribute("data-live-updated"), initialRegion.getAttribute("data-live-zone"));
        }

        function isBusy(row) {
            const active = doc.activeElement;
            if (active && active !== doc.body && row.contains(active)) return true;
            if (state.pointerTarget && row.contains(state.pointerTarget)) return true;
            // POL-6: an open (or dirty) ETD editor holds the row across polls
            // even after focus leaves it (QA #88 S-1).
            if (row.hasAttribute && row.hasAttribute("data-live-hold")) return true;
            if (row.matches && row.matches("[data-live-hold]")) return true;
            if (row.querySelector && row.querySelector("[data-live-hold]")) return true;
            return false;
        }

        function showUpdated(stamp) {
            state.lost = false;
            state.lastStamp = stamp;
            statusElement.classList.remove("is-lost");
            statusElement.textContent = stamp;
        }

        function showLost() {
            state.lost = true;
            statusElement.classList.add("is-lost");
            statusElement.textContent = "Connection lost" + (state.lastStamp ? " · last " + state.lastStamp.charAt(0).toLowerCase() + state.lastStamp.slice(1) : "") + " · retrying";
        }

        function applyFields(fragment) {
            const facts = doc.querySelector("[data-live-facts]");
            const fields = fragment.querySelector("[data-live-fields]");
            if (!facts || !fields) return;
            for (const field of fields.querySelectorAll("[data-field]")) {
                // Zone labels live inside the time field as a nested [data-field="timezone"];
                // copying them on their own would write the last one into the first target.
                if (field.parentElement && typeof field.parentElement.closest === "function"
                    && field.parentElement.closest("[data-field]")) continue;
                const target = facts.querySelector('[data-field="' + field.getAttribute("data-field") + '"]');
                if (target && target.innerHTML !== field.innerHTML) target.innerHTML = field.innerHTML;
            }
        }

        function apply(html) {
            const fragment = parseFragment(doc, html);
            const regions = Array.from(fragment.querySelectorAll("[data-live-region]"));
            if (!regions.length) throw new Error("live response without live regions");
            const scrollX = win.scrollX, scrollY = win.scrollY;
            let stamp = null;
            for (const freshRegion of regions) {
                const name = freshRegion.getAttribute("data-live-region");
                const region = doc.querySelector('[data-live-region="' + name + '"]');
                if (!region) throw new Error("live region missing in page: " + name);
                reconcile(region, freshRegion, isBusy);
                if (freshRegion.hasAttribute("data-live-updated")) {
                    stamp = stampText(freshRegion.getAttribute("data-live-updated"), freshRegion.getAttribute("data-live-zone"));
                }
            }
            applyFields(fragment);
            if (win.scrollX !== scrollX || win.scrollY !== scrollY) win.scrollTo(scrollX, scrollY);
            return stamp;
        }

        function schedule(delay) {
            win.clearTimeout(state.timer);
            state.timer = null;
            if (state.stopped || doc.hidden) return;
            state.timer = win.setTimeout(poll, delay === undefined ? settings.intervalMs : delay);
        }

        async function poll() {
            if (state.stopped || state.inFlight || doc.hidden) return;
            state.inFlight = true;
            const abort = typeof AbortController === "function" ? new AbortController() : null;
            const timeout = abort ? win.setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS) : null;
            // Plan 1: the discharge list filters change data-live-url; a poll started for the
            // previous filters must not paint their rows over the new ones.
            const requestedUrl = statusElement.getAttribute("data-live-url");
            try {
                const response = await win.fetch(requestedUrl, {
                    credentials: "same-origin",
                    cache: "no-store",
                    redirect: "manual",
                    headers: { "X-Requested-With": "XMLHttpRequest", Accept: "text/html" },
                    signal: abort ? abort.signal : undefined,
                });
                if (response.type === "opaqueredirect" || response.redirected || !response.ok) {
                    throw new Error("live poll failed: " + (response.status || response.type));
                }
                const html = await response.text();
                if (state.stopped) return;
                if (statusElement.getAttribute("data-live-url") !== requestedUrl) return;
                const stamp = apply(html);
                showUpdated(stamp || state.lastStamp || "Updated");
            } catch (error) {
                if (!state.stopped) showLost();
            } finally {
                if (timeout) win.clearTimeout(timeout);
                state.inFlight = false;
                schedule();
            }
        }

        function stop() {
            state.stopped = true;
            win.clearTimeout(state.timer);
            state.timer = null;
        }

        doc.addEventListener("visibilitychange", () => {
            if (doc.hidden) {
                win.clearTimeout(state.timer);
                state.timer = null;
            } else {
                schedule(0);
            }
        });
        doc.addEventListener("pointerdown", (event) => { state.pointerTarget = event.target; }, true);
        const release = () => { state.pointerTarget = null; };
        doc.addEventListener("pointerup", release, true);
        doc.addEventListener("pointercancel", release, true);
        // A status form is being submitted: the page is about to reload, so never swap it away.
        doc.addEventListener("submit", stop, true);
        // Back/forward cache: the page is shown again without a reload.
        win.addEventListener("pageshow", (event) => {
            if (event.persisted) {
                state.stopped = false;
                schedule(0);
            }
        });

        schedule();
        return { poll, stop, state, isBusy, apply };
    }

    function startAll(doc, win, options) {
        return Array.from(doc.querySelectorAll("[data-live-status][data-live-url]")).map(
            (element) => createController(element, doc, win, options),
        );
    }

    return { DEFAULT_INTERVAL_MS, comparableHtml, reconcile, stampText, createController, startAll };
});
