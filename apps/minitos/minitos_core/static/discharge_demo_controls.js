/*
 * POL-12 / POL-13 UI (D-101): "Scenario & release controls" on the MiniTOS
 * discharge list.
 *
 * "Run scenario (Release all)" POSTs release-all.json; "Release next" (internal
 * testing) POSTs release-next.json. Every outcome lands in one inline banner,
 * so the page (scroll position, the list, anything else on it) is never lost.
 * The CSRF token comes from the {% csrf_token %} input inside the bar, so an
 * HttpOnly CSRF cookie works too. No dependencies; Node tests load this file.
 */
(function (global, factory) {
    "use strict";

    const controls = factory();
    if (typeof module === "object" && module.exports) module.exports = controls;
    if (global) {
        global.DischargeDemoControls = controls;
        if (global.document) controls.autoInit(global, global.document);
    }
}(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    const TIMEOUT_MS = 15000;
    const RELEASED_EVENT = "minitos:discharge-released";
    const IN_OPERATION_STATUS = "InOperation";
    // D-131 Q2 C: MiniTOS accepts a release before the visit is In Operation (Created, Announced, Arrived);
    // only closed visits (Complete, Departed) are refused with 409 visit_not_in_operation.
    const CLOSED_STATUSES = ["Complete", "Departed"];
    // Kept for callers of the exported API: the status in which OES dispatches released work instructions.
    const RELEASABLE_STATUS = IN_OPERATION_STATUS;

    function plural(count, one, many) {
        return `${count} ${count === 1 ? one : many}`;
    }

    function isNumber(value) {
        return typeof value === "number" && Number.isFinite(value);
    }

    function remainingText(remaining) {
        if (!isNumber(remaining)) return "";
        if (remaining === 0) return "No planned discharge orders left.";
        return `${plural(remaining, "planned order", "planned orders")} left.`;
    }

    function joinText(...parts) {
        return parts.filter((part) => typeof part === "string" && part.trim()).map((part) => part.trim()).join(" ");
    }

    function sentence(text) {
        if (typeof text !== "string" || !text.trim()) return "";
        const trimmed = text.trim();
        return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
    }

    // "InOperation" -> "In Operation"; "Complete" -> "Work complete" (the discharge list label); others pass through.
    function statusLabel(status) {
        if (status === "Complete") return "Work complete";
        return typeof status === "string" ? status.replace(/([a-z])([A-Z])/g, "$1 $2") : "";
    }

    // The facts line shows display labels: "In Operation", and "Work complete" for the stored status Complete.
    function statusFromLabel(label) {
        const trimmed = typeof label === "string" ? label.trim() : "";
        if (!trimmed) return "";
        if (trimmed === "In Operation") return IN_OPERATION_STATUS;
        if (trimmed === "Work complete" || trimmed === "Completed") return "Complete";
        return trimmed;
    }

    function isClosedStatus(status, label) {
        const shown = typeof label === "string" ? label.trim() : "";
        return CLOSED_STATUSES.includes(status) || shown === "Work complete" || shown === "Completed";
    }

    function isInOperation(status, label) {
        const shown = typeof label === "string" ? label.trim() : "";
        return status === IN_OPERATION_STATUS || shown === "In Operation";
    }

    // Why the release buttons are off for a closed visit (tooltip and hint text).
    function blockedReason(status, label) {
        const shown = joinText(typeof label === "string" ? label : "") || statusLabel(status);
        return `Visit is ${shown || "closed"}. Closed visits cannot release work instructions.`;
    }

    // Hint for a visit that is not yet In Operation: early release is allowed, OES holds dispatch (D-131 Q2 C).
    function earlyReleaseNote(status, label) {
        const shown = joinText(typeof label === "string" ? label : "") || statusLabel(status);
        return `Visit is ${shown || "not yet In Operation"}. Work instructions can be released before the visit is In Operation; OES holds dispatch until the visit is In Operation.`;
    }

    /* ---------- errors shared by both buttons ---------- */

    function describeTransportFailure(result) {
        if (result.kind === "network") {
            return { tone: "error", text: "Could not reach MiniTOS (network error). Nothing changed on this page; try again." };
        }
        if (result.kind === "timeout") {
            return { tone: "error", text: "MiniTOS did not answer in time. Refresh the list to see whether anything was released." };
        }
        if (result.kind === "login") {
            return { tone: "error", text: "Your session has expired. Sign in again, then retry." };
        }
        return null;
    }

    function describeHttpError(status, body) {
        const detail = body && typeof body.detail === "string" ? body.detail : "";
        if (status === 403) {
            return { tone: "error", text: "You do not have permission to release discharge orders at this terminal (berth plan managers only)." };
        }
        if (status === 404) {
            return { tone: "error", text: joinText("This vessel visit, order or work queue was not found.", sentence(detail), "Reload the page.") };
        }
        if (status === 400) {
            return { tone: "error", text: joinText("MiniTOS rejected the request.", sentence(detail)) };
        }
        if (status === 405) {
            return { tone: "error", text: "MiniTOS refused the request method (HTTP 405)." };
        }
        if (status >= 500) {
            return { tone: "error", text: `MiniTOS hit a server error (HTTP ${status}). Nothing changed on this page; try again.` };
        }
        return { tone: "error", text: joinText(`Unexpected answer from MiniTOS (HTTP ${status}).`, sentence(detail)) };
    }

    function describeRefused(body, { releaseAll }) {
        const detail = body && typeof body.detail === "string" ? body.detail : "";
        const container = body && typeof body.container_number === "string" ? body.container_number : "";
        const head = container && !detail.includes(container)
            ? `Release refused for container ${container}.`
            : "Release refused.";
        return {
            tone: "error",
            text: joinText(head, sentence(detail), releaseAll ? "Nothing was released." : ""),
            container,
        };
    }

    // 409 visit_not_in_operation: under D-131 the server sends it only for a closed visit. A server that
    // still refuses visits before In Operation reports that status, and its detail is shown as it is.
    function describeNotInOperation(body) {
        const status = body && typeof body.visit_status === "string" ? body.visit_status : "";
        const detail = body && typeof body.detail === "string" ? body.detail : "";
        const head = isClosedStatus(status, "")
            ? `Closed visits cannot release work instructions (current status: ${statusLabel(status)}).`
            : `Release refused${status ? ` (current visit status: ${statusLabel(status)})` : ""}.`;
        return {
            tone: "warn",
            text: joinText(head, sentence(detail)),
            visitStatus: status,
        };
    }

    /* ---------- outcomes ---------- */

    function describeReleaseNext(result) {
        const transport = describeTransportFailure(result);
        if (transport) return transport;
        const { status, body } = result;
        if (status === 200 && body && body.released === true) {
            const container = body.container_number || `order ${body.order_id}`;
            const queue = body.work_queue ? ` to work queue ${body.work_queue}` : "";
            return {
                tone: "ok",
                text: joinText(`Released ${container}${queue}.`, remainingText(body.remaining_planned)),
                remaining: body.remaining_planned,
                changed: true,
            };
        }
        if (status === 200 && body && body.released === false) {
            if (body.reason === "no_planned_orders") {
                return { tone: "neutral", text: "No planned discharge orders left to release.", remaining: body.remaining_planned };
            }
            return { tone: "neutral", text: joinText("Nothing was released.", sentence(body.detail)), remaining: body.remaining_planned };
        }
        if (status === 409 && body) {
            const outcome = body.reason === "visit_not_in_operation"
                ? describeNotInOperation(body)
                : describeRefused(body, { releaseAll: false });
            return { ...outcome, remaining: body.remaining_planned };
        }
        if (status === 200) return { tone: "error", text: "Unexpected answer from MiniTOS (not JSON)." };
        return describeHttpError(status, body);
    }

    function describeReleaseAll(result) {
        const transport = describeTransportFailure(result);
        if (transport) return transport;
        const { status, body } = result;
        if (status === 200 && body && isNumber(body.released_count)) {
            if (body.released_count === 0) {
                return { tone: "neutral", text: "All planned orders are already released.", remaining: body.remaining_planned };
            }
            return {
                tone: "ok",
                text: joinText(
                    `Scenario running: released ${plural(body.released_count, "planned discharge order", "planned discharge orders")}.`,
                    remainingText(body.remaining_planned),
                ),
                remaining: body.remaining_planned,
                changed: true,
            };
        }
        if (status === 409 && body) {
            const outcome = body.reason === "visit_not_in_operation"
                ? describeNotInOperation(body)
                : describeRefused(body, { releaseAll: true });
            return { ...outcome, remaining: body.remaining_planned };
        }
        if (status === 200) return { tone: "error", text: "Unexpected answer from MiniTOS (not JSON)." };
        return describeHttpError(status, body);
    }

    /* ---------- transport ---------- */

    function readCsrfToken(root, doc) {
        const input = root && root.querySelector ? root.querySelector('input[name="csrfmiddlewaretoken"]') : null;
        if (input && input.value) return input.value;
        const cookie = doc && typeof doc.cookie === "string" ? doc.cookie : "";
        const match = cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith("csrftoken="));
        return match ? decodeURIComponent(match.slice("csrftoken=".length)) : "";
    }

    async function postJson(deps, url, token, payload) {
        const controller = deps.AbortController ? new deps.AbortController() : null;
        const timer = controller ? deps.setTimeout(() => controller.abort(), deps.timeoutMs || TIMEOUT_MS) : null;
        let response;
        try {
            response = await deps.fetch(url, {
                method: "POST",
                credentials: "same-origin",
                redirect: "manual",
                cache: "no-store",
                headers: {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-CSRFToken": token,
                    "X-Requested-With": "XMLHttpRequest",
                },
                body: JSON.stringify(payload || {}),
                signal: controller ? controller.signal : undefined,
            });
        } catch (error) {
            return { kind: error && error.name === "AbortError" ? "timeout" : "network" };
        } finally {
            if (timer !== null) deps.clearTimeout(timer);
        }
        if (response.type === "opaqueredirect" || response.redirected || (response.status >= 300 && response.status < 400)) {
            return { kind: "login", status: response.status };
        }
        let body = null;
        const type = response.headers && response.headers.get ? (response.headers.get("Content-Type") || "") : "";
        if (type.includes("application/json")) {
            try {
                body = await response.json();
            } catch (error) {
                body = null;
            }
        }
        return { kind: "http", status: response.status, body };
    }

    /* ---------- controller ---------- */

    function createControls(root, deps) {
        const buttons = Array.from(root.querySelectorAll("[data-dc-action]"));
        const banner = root.querySelector('[data-dc-role="banner"]');
        const bannerText = root.querySelector('[data-dc-role="banner-text"]');
        const reload = root.querySelector('[data-dc-role="reload"]');
        const remainingEl = root.querySelector('[data-dc-role="remaining"]');
        const urls = {
            "release-all": root.getAttribute("data-dc-release-all-url"),
            "release-next": root.getAttribute("data-dc-release-next-url"),
        };
        let busy = false;
        // D-131 Q2 C: the release buttons are off only for a closed visit (Complete, Departed); the server
        // answers 409 visit_not_in_operation then. Before In Operation they stay on.
        // No status attribute at all means "unknown": leave it to the server.
        let visitStatus = root.getAttribute("data-dc-visit-status");
        let visitLabel = root.getAttribute("data-dc-visit-status-label");
        const baseTitles = new Map(buttons.map((button) => [button, button.getAttribute("data-dc-title") || button.getAttribute("title")]));

        function known() {
            return !(visitStatus === null || visitStatus === "");
        }

        function closed() {
            return known() && isClosedStatus(visitStatus, visitLabel);
        }

        function releasable() {
            return !closed();
        }

        function early() {
            return known() && !closed() && !isInOperation(visitStatus, visitLabel);
        }

        function refreshHint() {
            const hint = root.querySelector('[data-dc-role="status-hint"]');
            if (!hint) return;
            if (closed()) {
                hint.hidden = false;
                hint.textContent = blockedReason(visitStatus, visitLabel);
                return;
            }
            if (early()) {
                hint.hidden = false;
                hint.textContent = earlyReleaseNote(visitStatus, visitLabel);
                return;
            }
            hint.hidden = true;
        }

        function refreshButtons() {
            const blocked = closed();
            buttons.forEach((button) => {
                button.disabled = busy || blocked;
                const title = blocked ? blockedReason(visitStatus, visitLabel) : baseTitles.get(button);
                if (title) button.setAttribute("title", title);
                else if (button.removeAttribute) button.removeAttribute("title");
                button.setAttribute("aria-disabled", blocked ? "true" : "false");
            });
            refreshHint();
        }

        function setBusy(value) {
            busy = value;
            refreshButtons();
            root.setAttribute("aria-busy", value ? "true" : "false");
        }

        function setVisit(status, label) {
            if (typeof status !== "string" || !status) return;
            const shown = joinText(typeof label === "string" ? label : "") || statusLabel(status);
            visitStatus = status;
            visitLabel = shown;
            root.setAttribute("data-dc-visit-status", visitStatus);
            root.setAttribute("data-dc-visit-status-label", visitLabel);
            refreshButtons();
        }

        // A 409 visit_not_in_operation means this page is stale: adopt the status the
        // server reports (body.visit_status). Also write that label into the facts
        // line, so a later live In Operation is a real change. live_refresh will not
        // rewrite identical HTML, and the observer would otherwise never fire.
        function adoptVisitStatus(outcome) {
            if (!outcome || typeof outcome.visitStatus !== "string" || !outcome.visitStatus) return;
            const shown = statusLabel(outcome.visitStatus);
            if (outcome.visitStatus !== visitStatus) setVisit(outcome.visitStatus, shown);
            writeFacts(shown);
        }

        // S-1: follow the same live-refresh update that rewrites the facts-line status (no reload).
        function factsField() {
            const doc = deps.document;
            if (!doc || typeof doc.querySelector !== "function") return null;
            return doc.querySelector('[data-live-facts] [data-field="visit-status"]');
        }

        function writeFacts(label) {
            const field = factsField();
            if (!field || typeof label !== "string" || !label) return;
            const current = typeof field.textContent === "string" ? field.textContent.trim() : "";
            if (current === label) return;
            field.textContent = label;
        }

        function syncFromFacts() {
            const field = factsField();
            if (!field) return false;
            const label = typeof field.textContent === "string" ? field.textContent.trim() : "";
            const status = statusFromLabel(label);
            if (!status) return false;
            setVisit(status, status === IN_OPERATION_STATUS ? "In Operation" : label);
            return true;
        }

        function onPageShow(event) {
            // Browser Back / bfcache: the bar may be stale; re-read the facts line (live_refresh also polls at once).
            if (event && event.persisted) syncFromFacts();
        }

        const Mut = deps.MutationObserver || (typeof MutationObserver !== "undefined" ? MutationObserver : null);
        const field = factsField();
        if (field && Mut) {
            const observer = new Mut(() => { syncFromFacts(); });
            observer.observe(field, { childList: true, characterData: true, subtree: true });
        }
        if (deps.window && typeof deps.window.addEventListener === "function") {
            deps.window.addEventListener("pageshow", onPageShow);
        }

        function show(outcome) {
            if (!banner) return;
            banner.hidden = false;
            banner.setAttribute("data-dc-tone", outcome.tone);
            banner.setAttribute("role", outcome.tone === "warn" || outcome.tone === "error" ? "alert" : "status");
            (bannerText || banner).textContent = outcome.text;
            if (reload) {
                reload.hidden = !outcome.changed;
                if (outcome.changed) reload.setAttribute("href", deps.currentUrl ? deps.currentUrl() : "");
            }
            if (remainingEl && isNumber(outcome.remaining)) remainingEl.textContent = String(outcome.remaining);
        }

        async function run(action) {
            if (busy || !urls[action] || !releasable()) return null;
            setBusy(true);
            show({ tone: "busy", text: action === "release-all" ? "Releasing all planned discharge orders\u2026" : "Releasing the next planned discharge order\u2026" });
            let outcome;
            try {
                const result = await postJson(deps, urls[action], readCsrfToken(root, deps.document), {});
                outcome = action === "release-all" ? describeReleaseAll(result) : describeReleaseNext(result);
            } catch (error) {
                outcome = { tone: "error", text: "Something went wrong in the page script. Nothing changed on this page; try again." };
            }
            show(outcome);
            adoptVisitStatus(outcome);
            setBusy(false);
            if (outcome.changed && deps.dispatch) deps.dispatch(RELEASED_EVENT, { action, remaining: outcome.remaining });
            return outcome;
        }

        buttons.forEach((button) => {
            button.addEventListener("click", (event) => {
                if (event && event.preventDefault) event.preventDefault();
                run(button.getAttribute("data-dc-action"));
            });
        });
        setBusy(false);
        return { run, isBusy: () => busy, isReleasable: releasable, show, syncFromFacts, onPageShow, setVisit };
    }

    function autoInit(win, doc) {
        const start = () => {
            const roots = doc.querySelectorAll ? doc.querySelectorAll('[data-dc-root="discharge"]') : [];
            Array.from(roots).forEach((root) => {
                if (root.getAttribute("data-dc-ready") === "true") return;
                root.setAttribute("data-dc-ready", "true");
                createControls(root, {
                    fetch: win.fetch.bind(win),
                    setTimeout: win.setTimeout.bind(win),
                    clearTimeout: win.clearTimeout.bind(win),
                    AbortController: win.AbortController,
                    document: doc,
                    window: win,
                    MutationObserver: win.MutationObserver,
                    currentUrl: () => win.location.pathname + win.location.search,
                    dispatch: (name, detail) => doc.dispatchEvent(new win.CustomEvent(name, { detail })),
                });
            });
        };
        if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", start);
        else start();
    }

    return {
        RELEASED_EVENT,
        CLOSED_STATUSES,
        RELEASABLE_STATUS,
        TIMEOUT_MS,
        autoInit,
        createControls,
        describeReleaseAll,
        describeReleaseNext,
        postJson,
        readCsrfToken,
        statusFromLabel,
        statusLabel,
    };
}));
