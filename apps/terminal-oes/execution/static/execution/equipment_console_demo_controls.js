/*
 * POL-12 / POL-13 UI (D-101): "Scenario & dispatch controls" on the OES
 * equipment console.
 *
 * - "Run scenario (auto-dispatch)" switches auto-dispatch for one Site
 *   (POST /equipment/auto-dispatch.json {site_id, enabled}).
 * - A state pill shows the four backend states; "waiting" is always amber with
 *   its reason and is never shown as "Running".
 * - Live counters and failures[]: will_retry entries are amber "will retry",
 *   only real failures (will_retry false) are red.
 * - "Dispatch next step" (internal testing) POSTs /equipment/dispatch-next.json
 *   {site_id} and refreshes the status straight after.
 * - Status is polled every 3 s: never overlapping, stale answers dropped, paused
 *   while the tab is hidden, restarted on visibilitychange and pageshow.
 *
 * The page inlines this file (templatetags/demo_controls_tags.py) because the
 * OES container does not serve static files; Node tests load the same file.
 */
(function (global, factory) {
    "use strict";

    const controls = factory();
    if (typeof module === "object" && module.exports) module.exports = controls;
    if (global) {
        global.EquipmentDemoControls = controls;
        if (global.document) controls.autoInit(global, global.document);
    }
}(typeof window !== "undefined" ? window : null, function () {
    "use strict";

    const INTERVAL_MS = 3000;
    const TIMEOUT_MS = 10000;

    const WAITING_REASONS = {
        no_simulation: "Waiting for simulator to start",
        no_ready_equipment: "Waiting for ready equipment",
        equipment_busy: "Waiting for busy equipment",
    };

    const NOT_DISPATCHED = {
        no_dispatchable_order: "Nothing ready to dispatch: no released order is waiting.",
        waiting_for_handoff: "Waiting for the hand-off: the current step is still in progress.",
        already_dispatched: "Already dispatched: that step is in flight.",
        nothing_to_dispatch: "Nothing left to dispatch on that order.",
        earlier_operation_incomplete: "An earlier step of that order is still running.",
    };

    const REFUSED = {
        no_equipment: { tone: "warn", text: "No equipment can take this step right now." },
        no_simulation: { tone: "warn", text: "No simulation is running. Start the simulator first." },
        simulation_not_running: { tone: "warn", text: "The simulation for the step in flight is not running." },
        order_not_released: { tone: "error", text: "That order is not released yet." },
        dispatch_refused: { tone: "error", text: "Dispatch refused." },
    };

    function isCount(value) {
        return typeof value === "number" && Number.isFinite(value);
    }

    function sentence(text) {
        if (typeof text !== "string" || !text.trim()) return "";
        const trimmed = text.trim();
        return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
    }

    function joinText(...parts) {
        return parts.filter((part) => typeof part === "string" && part.trim()).map((part) => part.trim()).join(" ");
    }

    function withDetail(text, detail) {
        const extra = sentence(detail);
        return extra && extra !== text ? joinText(text, extra) : text;
    }

    /* ---------- auto-dispatch status ---------- */

    // OT-1 (b): why a run that is "Running" may not be moving. The backend lists each machine whose leg has
    // reported nothing for a while; this only joins their ready-made summaries ("QC01: No result since 08:12 UTC").
    // "" = nothing to say. It never changes the state or the label.
    const NO_RESULT_NAMED = 3;

    function noResultHint(status) {
        if (!status || status.no_result !== true || !Array.isArray(status.no_result_equipment)) return "";
        const rows = status.no_result_equipment.filter((row) => row && typeof row === "object");
        if (!rows.length) return "";
        const parts = rows.slice(0, NO_RESULT_NAMED).map((row) => {
            const code = typeof row.code === "string" ? row.code.trim() : "";
            const summary = typeof row.no_result_summary === "string" && row.no_result_summary.trim()
                ? row.no_result_summary.trim() : "No result";
            return code ? `${code}: ${summary}` : summary;
        });
        const more = rows.length - parts.length;
        return sentence(more > 0 ? `${parts.join("; ")}; and ${more} more` : parts.join("; "));
    }

    function stateView(status) {
        const view = baseStateView(status);
        const hint = view.tone === "off" ? "" : noResultHint(status);
        return hint ? { ...view, hint } : view;
    }

    function baseStateView(status) {
        const state = status && typeof status.state === "string" ? status.state : "";
        if (state === "running") {
            return { tone: "running", label: "Running", detail: "Dispatching orders as equipment frees up." };
        }
        if (state === "waiting") {
            const reason = status.waiting_reason;
            return {
                tone: "waiting",
                label: "Waiting",
                detail: WAITING_REASONS[reason] || "Waiting: nothing can be dispatched yet",
            };
        }
        if (state === "idle") {
            return { tone: "idle", label: "Idle", detail: "Idle \u2014 no pending orders." };
        }
        if (state === "off") {
            return { tone: "off", label: "Off", detail: "" };
        }
        return { tone: "off", label: "Unknown", detail: "" };
    }

    // G19 + auto-dispatch: why "Dispatch next step" is off right now ("" = usable). It needs a live status, like the
    // Run scenario button, so it stays off until the first answer. A simulator that stops between two
    // polls still gets the 409 no_simulation banner.
    const STEP_BLOCKED = {
        unknown: "Checking the simulator and auto-dispatch status\u2026",
        autoOn: "Auto-dispatch is on and dispatches the next step by itself. Stop auto-dispatch to dispatch a step by hand.",
        noSimulation: "No simulation is running. Start the simulator first.",
    };

    function stepBlockedReason(status) {
        if (!status || typeof status !== "object") return STEP_BLOCKED.unknown;
        // No simulator is the more fundamental reason: name it even when auto-dispatch is also on.
        if (status.simulation_running === false) return STEP_BLOCKED.noSimulation;
        const on = typeof status.auto_dispatch_enabled === "boolean"
            ? status.auto_dispatch_enabled
            : Boolean(status.state && status.state !== "off");
        if (on) return STEP_BLOCKED.autoOn;
        return "";
    }

    function isEnabled(status) {
        if (status && typeof status.auto_dispatch_enabled === "boolean") return status.auto_dispatch_enabled;
        return Boolean(status && status.state && status.state !== "off");
    }

    function counterItems(status) {
        const s = status || {};
        const items = [
            { key: "remaining_orders", label: "Remaining", tone: "", always: true },
            { key: "active_orders", label: "Active", tone: "", always: true },
            { key: "completed_orders", label: "Done", tone: "", always: true },
            { key: "failed_orders", label: "Failed", tone: "failed", always: true },
            { key: "dispatch_rejected_orders", label: "Dispatch rejected", tone: "retry", always: false },
            { key: "cancelled_orders", label: "Cancelled", tone: "failed", always: false },
        ];
        return items
            .filter((item) => isCount(s[item.key]) && (item.always || s[item.key] > 0))
            .map((item) => ({ key: item.key, label: item.label, value: s[item.key], tone: s[item.key] > 0 ? item.tone : "" }));
    }

    function failureItems(failures) {
        if (!Array.isArray(failures)) return [];
        return failures.filter((item) => item && typeof item === "object").map((item) => {
            const retry = item.will_retry === true;
            const who = item.container_number
                || (item.tos_order_id != null ? `Order ${item.tos_order_id}` : `Order ${item.order_id}`);
            const label = typeof item.failure_label === "string" && item.failure_label ? item.failure_label : "";
            const reason = typeof item.failure_reason === "string" && item.failure_reason ? item.failure_reason : "";
            const what = label && reason && reason !== label ? `${label} (${reason})` : (label || reason || (retry ? "not dispatched yet" : "failed"));
            let badge = "failed";
            if (retry) badge = "will retry";
            else if (item.status === "cancelled") badge = "cancelled";
            return {
                tone: retry ? "retry" : "failed",
                badge,
                text: `${who} \u2014 ${what}`,
                key: String(item.order_id),
            };
        });
    }

    /* ---------- action outcomes ---------- */

    function describeTransportFailure(result) {
        if (result.kind === "network") return { tone: "error", text: "Could not reach OES (network error). Nothing changed; try again." };
        if (result.kind === "timeout") return { tone: "error", text: "OES did not answer in time. The status below refreshes by itself." };
        if (result.kind === "login") return { tone: "error", text: "Your session has expired. Sign in again, then retry." };
        return null;
    }

    function describeHttpError(status, body) {
        const detail = body && typeof body.detail === "string" ? body.detail : "";
        if (status === 404) return { tone: "error", text: withDetail("That Site or order was not found. Reload the page.", detail) };
        if (status === 400) return { tone: "error", text: withDetail("OES rejected the request.", detail) };
        if (status === 403) return { tone: "error", text: "You do not have permission to do that." };
        if (status >= 500) return { tone: "error", text: `OES hit a server error (HTTP ${status}). Nothing changed; try again.` };
        return { tone: "error", text: withDetail(`Unexpected answer from OES (HTTP ${status}).`, detail) };
    }

    function describeToggle(result, enabling) {
        const transport = describeTransportFailure(result);
        if (transport) return transport;
        const { status, body } = result;
        if (status === 200 && body && typeof body.state === "string") {
            if (!isEnabled(body)) {
                return { tone: "neutral", text: "Auto-dispatch is off. Legs already in flight finish on their own.", status: body };
            }
            const count = isCount(body.dispatched_count) ? body.dispatched_count : 0;
            const view = stateView(body);
            let text = "Auto-dispatch is on.";
            if (count > 0) text = `Auto-dispatch is on: dispatched ${count} ${count === 1 ? "order" : "orders"} straight away.`;
            if (view.tone === "waiting") text = joinText(text, `${view.detail}; it starts by itself when that changes.`);
            else if (view.tone === "idle") text = joinText(text, "No pending orders yet.");
            return { tone: view.tone === "waiting" ? "warn" : "ok", text, status: body };
        }
        if (status === 200) return { tone: "error", text: "Unexpected answer from OES (not JSON)." };
        const outcome = describeHttpError(status, body);
        return { ...outcome, text: joinText(enabling ? "Could not start auto-dispatch." : "Could not stop auto-dispatch.", outcome.text) };
    }

    function describeDispatch(result) {
        const transport = describeTransportFailure(result);
        if (transport) return transport;
        const { status, body } = result;
        if (status === 200 && body && body.dispatched === true) {
            const who = body.container_number || `order ${body.tos_order_id != null ? body.tos_order_id : body.order_id}`;
            const step = isCount(body.operation_sequence) ? `step ${body.operation_sequence} of ` : "";
            const ches = Array.isArray(body.ches) ? body.ches.map((che) => che && che.name).filter(Boolean) : [];
            return {
                tone: "ok",
                text: `Dispatched ${step}${who}${ches.length ? ` to ${ches.join(", ")}` : ""}.`,
            };
        }
        if (status === 200 && body && body.dispatched === false) {
            const base = NOT_DISPATCHED[body.reason] || "Nothing was dispatched.";
            return { tone: "neutral", text: withDetail(base, body.detail) };
        }
        if (status === 409 && body) {
            const refused = REFUSED[body.reason] || { tone: "error", text: "Dispatch refused." };
            return { tone: refused.tone, text: withDetail(refused.text, body.detail) };
        }
        if (status === 200) return { tone: "error", text: "Unexpected answer from OES (not JSON)." };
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

    function statusUrl(baseUrl, siteId) {
        const joiner = baseUrl.includes("?") ? "&" : "?";
        return `${baseUrl}${joiner}site_id=${encodeURIComponent(String(siteId))}`;
    }

    async function request(deps, url, options) {
        const controller = deps.AbortController ? new deps.AbortController() : null;
        const timer = controller ? deps.setTimeout(() => controller.abort(), deps.timeoutMs || TIMEOUT_MS) : null;
        let response;
        try {
            response = await deps.fetch(url, {
                credentials: "same-origin",
                redirect: "manual",
                cache: "no-store",
                ...options,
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

    function postJson(deps, url, token, payload) {
        return request(deps, url, {
            method: "POST",
            headers: {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-CSRFToken": token,
                "X-Requested-With": "XMLHttpRequest",
            },
            body: JSON.stringify(payload || {}),
        });
    }

    function getJson(deps, url) {
        return request(deps, url, { method: "GET", headers: { "Accept": "application/json" } });
    }

    /* ---------- controller ---------- */

    function createControls(root, deps) {
        const doc = deps.document;
        const siteId = Number(root.getAttribute("data-dc-site-id"));
        const autoUrl = root.getAttribute("data-dc-auto-dispatch-url");
        const nextUrl = root.getAttribute("data-dc-dispatch-next-url");
        const intervalMs = Number(root.getAttribute("data-dc-interval-ms")) || deps.intervalMs || INTERVAL_MS;
        const el = (role) => root.querySelector(`[data-dc-role="${role}"]`);
        const toggle = root.querySelector('[data-dc-action="toggle"]');
        const nextButton = root.querySelector('[data-dc-action="dispatch-next"]');
        const pill = el("state");
        const stateDetail = el("state-detail");
        const counters = el("counters");
        const lost = el("connection-lost");
        const banner = el("banner");
        const failuresList = el("failures");

        let enabled = null;
        let busy = false;
        let stopped = true;
        let timer = null;
        let polling = false;
        let pendingRefresh = false;
        let generation = 0;
        let lastStatus = null;
        const nextTitle = nextButton ? (nextButton.getAttribute("data-dc-title") || nextButton.getAttribute("title")) : null;

        function stepBlocked() {
            return stepBlockedReason(lastStatus);
        }

        function setButtons() {
            if (toggle) {
                toggle.disabled = busy || enabled === null;
                toggle.setAttribute("data-dc-on", enabled ? "true" : "false");
                toggle.textContent = enabled ? "Stop auto-dispatch" : "Run scenario (auto-dispatch)";
            }
            if (nextButton) {
                const reason = stepBlocked();
                nextButton.disabled = busy || reason !== "";
                nextButton.setAttribute("aria-disabled", reason ? "true" : "false");
                if (reason) nextButton.setAttribute("title", reason);
                else if (nextTitle) nextButton.setAttribute("title", nextTitle);
                else if (nextButton.removeAttribute) nextButton.removeAttribute("title");
            }
            root.setAttribute("aria-busy", busy ? "true" : "false");
        }

        function make(tag) {
            return doc.createElement(tag);
        }

        function renderStatus(status) {
            lastStatus = status;
            enabled = isEnabled(status);
            const view = stateView(status);
            if (pill) {
                pill.setAttribute("data-dc-tone", view.tone);
                pill.textContent = `Auto-dispatch: ${view.label}`;
            }
            if (stateDetail) {
                const line = view.hint ? joinText(sentence(view.detail), view.hint) : view.detail;
                stateDetail.setAttribute("data-dc-tone", view.tone);
                stateDetail.setAttribute("data-dc-hint", view.hint ? "no-result" : "");
                stateDetail.textContent = line;
                stateDetail.hidden = !line;
            }
            if (counters) {
                counters.textContent = "";
                counterItems(status).forEach((item) => {
                    const li = make("li");
                    li.setAttribute("data-dc-counter", item.key);
                    if (item.tone) li.setAttribute("data-dc-tone", item.tone);
                    li.appendChild(doc.createTextNode(`${item.label} `));
                    const b = make("b");
                    b.textContent = String(item.value);
                    li.appendChild(b);
                    counters.appendChild(li);
                });
            }
            if (failuresList) {
                const items = failureItems(status.failures);
                failuresList.textContent = "";
                items.forEach((item) => {
                    const li = make("li");
                    li.setAttribute("data-dc-tone", item.tone);
                    li.setAttribute("data-dc-order", item.key);
                    const badge = make("span");
                    badge.className = "dc-badge";
                    badge.textContent = item.badge;
                    li.appendChild(badge);
                    li.appendChild(doc.createTextNode(item.text));
                    failuresList.appendChild(li);
                });
                failuresList.hidden = items.length === 0;
            }
            setButtons();
        }

        function showBanner(outcome) {
            if (!banner) return;
            banner.hidden = false;
            banner.setAttribute("data-dc-tone", outcome.tone);
            banner.setAttribute("role", outcome.tone === "warn" || outcome.tone === "error" ? "alert" : "status");
            banner.textContent = outcome.text;
        }

        function markLost(kind) {
            if (!lost) return;
            lost.hidden = false;
            lost.textContent = kind === "login" ? "Session expired \u2014 sign in again" : "Connection lost \u2014 retrying";
        }

        function markFresh() {
            if (lost) lost.hidden = true;
        }

        function schedule(delay) {
            if (stopped) return;
            if (timer !== null) deps.clearTimeout(timer);
            timer = deps.setTimeout(() => {
                timer = null;
                poll();
            }, delay);
        }

        async function poll() {
            if (stopped || polling) return;
            if (deps.isHidden && deps.isHidden()) return; // resumes on visibilitychange
            if (busy) {
                schedule(intervalMs);
                return;
            }
            polling = true;
            const mine = ++generation;
            let result;
            try {
                result = await getJson(deps, statusUrl(autoUrl, siteId));
            } finally {
                polling = false;
            }
            if (mine === generation && !busy && !stopped) {
                if (result.kind === "http" && result.status === 200 && result.body && typeof result.body.state === "string") {
                    renderStatus(result.body);
                    markFresh();
                } else {
                    markLost(result.kind);
                }
            }
            const again = pendingRefresh;
            pendingRefresh = false;
            schedule(again ? 0 : intervalMs);
        }

        function refreshNow() {
            if (stopped) return;
            if (timer !== null) {
                deps.clearTimeout(timer);
                timer = null;
            }
            if (polling) {
                generation += 1; // drop the in-flight answer, it predates the action
                pendingRefresh = true;
                return;
            }
            poll();
        }

        async function act(fn) {
            if (busy) return null;
            busy = true;
            generation += 1;
            setButtons();
            try {
                return await fn();
            } catch (error) {
                showBanner({ tone: "error", text: "Something went wrong in the page script. Nothing changed; try again." });
                return null;
            } finally {
                busy = false;
                setButtons();
            }
        }

        function toggleAutoDispatch() {
            return act(async () => {
                const enabling = !enabled;
                showBanner({ tone: "busy", text: enabling ? "Starting auto-dispatch\u2026" : "Stopping auto-dispatch\u2026" });
                const result = await postJson(deps, autoUrl, readCsrfToken(root, doc), { site_id: siteId, enabled: enabling });
                const outcome = describeToggle(result, enabling);
                if (outcome.status) {
                    renderStatus(outcome.status);
                    markFresh();
                }
                showBanner(outcome);
                return outcome;
            });
        }

        function dispatchNext() {
            if (stepBlocked()) return Promise.resolve(null); // the button is off: no request, so no 409
            return act(async () => {
                showBanner({ tone: "busy", text: "Dispatching the next step\u2026" });
                const result = await postJson(deps, nextUrl, readCsrfToken(root, doc), { site_id: siteId });
                const outcome = describeDispatch(result);
                showBanner(outcome);
                return outcome;
            }).then((outcome) => {
                refreshNow();
                return outcome;
            });
        }

        function start() {
            if (!stopped) return; // already polling (pageshow also fires on first load)
            stopped = false;
            poll();
        }

        function stop() {
            stopped = true;
            generation += 1;
            if (timer !== null) {
                deps.clearTimeout(timer);
                timer = null;
            }
        }

        function onVisibilityChange() {
            if (deps.isHidden && deps.isHidden()) {
                if (timer !== null) {
                    deps.clearTimeout(timer);
                    timer = null;
                }
                return;
            }
            if (!stopped) refreshNow();
        }

        if (toggle) toggle.addEventListener("click", (event) => { if (event && event.preventDefault) event.preventDefault(); toggleAutoDispatch(); });
        if (nextButton) nextButton.addEventListener("click", (event) => { if (event && event.preventDefault) event.preventDefault(); dispatchNext(); });
        setButtons();

        return {
            start,
            stop,
            poll,
            refreshNow,
            onVisibilityChange,
            toggleAutoDispatch,
            dispatchNext,
            isBusy: () => busy,
            stepBlockedReason: stepBlocked,
            isPolling: () => polling,
            lastStatus: () => lastStatus,
        };
    }

    function autoInit(win, doc) {
        const begin = () => {
            const roots = doc.querySelectorAll ? Array.from(doc.querySelectorAll('[data-dc-root="equipment"]')) : [];
            roots.forEach((root) => {
                if (root.getAttribute("data-dc-ready") === "true" || !root.getAttribute("data-dc-site-id")) return;
                root.setAttribute("data-dc-ready", "true");
                const controls = createControls(root, {
                    fetch: win.fetch.bind(win),
                    setTimeout: win.setTimeout.bind(win),
                    clearTimeout: win.clearTimeout.bind(win),
                    AbortController: win.AbortController,
                    document: doc,
                    isHidden: () => doc.hidden === true,
                });
                doc.addEventListener("visibilitychange", () => controls.onVisibilityChange());
                win.addEventListener("pagehide", () => controls.stop());
                win.addEventListener("pageshow", () => controls.start());
                controls.start();
            });
        };
        if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", begin);
        else begin();
    }

    return {
        INTERVAL_MS,
        NOT_DISPATCHED,
        REFUSED,
        TIMEOUT_MS,
        WAITING_REASONS,
        autoInit,
        counterItems,
        createControls,
        describeDispatch,
        describeToggle,
        failureItems,
        getJson,
        isEnabled,
        postJson,
        readCsrfToken,
        noResultHint,
        stateView,
        statusUrl,
        stepBlockedReason,
        STEP_BLOCKED,
    };
}));
