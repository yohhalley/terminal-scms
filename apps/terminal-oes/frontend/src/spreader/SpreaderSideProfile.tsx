// Live QC/RTG spreader side-profile section in the React detail island (FE spec v0.2).
// The plot is built as an SVG markup string (numbers and escaped text only) to keep
// the committed IIFE bundle small.
import { useEffect, useMemo, useState } from "react";
import { useEnv } from "../env";
import { createPoller } from "../poller";
import { applyPayload, isReset, sinceOf, type SpreaderBuffer } from "./buffer";
import { caveatFor, headerChips, phaseLabel } from "./chips";
import { computeRanges, deckMode, truckShapes, fmt, growRanges, guidesFor, makePlot, refNum, SVG_H, SVG_W, type Ranges } from "./geometry";
import { directions, displayTime, positionAt, steppedPosition, toPoints, trailSegments, unmovedForCadence, type Anchor } from "./motion";
import { isSpreaderPayload, type SpreaderPayload } from "./types";
import { rowPitch, rtgContextOf } from "./rtgContext";
import { rtgBayView } from "./rtgBayView";

const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)";

interface State {
  id: number;
  buffer: SpreaderBuffer | null;
  lost: boolean;
  hidden: boolean;
  anchor: Anchor | null;
}

const EMPTY: Omit<State, "id"> = { buffer: null, lost: false, hidden: false, anchor: null };

const esc = (v: unknown) => String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const n1 = (v: number) => String(Math.round(v * 10) / 10);

type Attrs = Array<string | number | null | undefined>;
/** Tag builder: attrs are [name, value] pairs; null/undefined values are skipped. */
function tag(name: string, attrs: Attrs, inner?: string) {
  let out = "<" + name;
  for (let i = 0; i < attrs.length; i += 2) {
    const v = attrs[i + 1];
    if (v !== null && v !== undefined) out += ` ${attrs[i]}="${typeof v === "number" ? n1(v) : esc(v)}"`;
  }
  return inner === undefined ? out + "/>" : `${out}>${inner}</${name}>`;
}
const txt = (cls: string, x: number, y: number, body: string, anchor?: string) =>
  tag("text", ["class", cls, "text-anchor", anchor, "x", x, "y", y], esc(body));

export function SpreaderSideProfile({ equipmentId, detailUrl }: { equipmentId: number; detailUrl: string }) {
  const { win, doc, intervalMs } = useEnv();
  const [state, setState] = useState<State>({ id: equipmentId, ...EMPTY });
  const [ranges, setRanges] = useState<Ranges | null>(null);
  const [, setTick] = useState(0);
  const reduced = useMemo(() => {
    try { return typeof win.matchMedia === "function" && win.matchMedia(REDUCED_MOTION_QUERY).matches; } catch { return false; }
  }, [win]);

  useEffect(() => {
    setState({ id: equipmentId, ...EMPTY });
    setRanges(null);
    const base = detailUrl.replace(/\/live\.json$/, "/spreader.json");
    let buffer: SpreaderBuffer | null = null;
    let requestedFull = true;
    let poller: ReturnType<typeof createPoller<SpreaderPayload>> | null = null;
    const wall = () => (performance.now());
    poller = createPoller<SpreaderPayload>({
      url: base,
      // Incremental URL without changing the shared poller (also bundled by /uns/).
      fetch: (_input, init) => {
        const since = requestedFull ? null : sinceOf(buffer);
        requestedFull = since === null;
        return win.fetch(since === null ? base : `${base}?since_sim_ms=${since}`, init);
      },
      setTimeout: (fn, ms) => win.setTimeout(fn, ms),
      clearTimeout: (id) => win.clearTimeout(id as number),
      isHidden: () => doc.visibilityState !== "visible",
      validate: isSpreaderPayload,
      intervalMs,
      onPayload: (payload) => {
        if (payload.equipment_id !== equipmentId) return;
        const incremental = !requestedFull && buffer !== null;
        const sessionEmpty = incremental && !!buffer && (!payload.latest || payload.latest.edge === null);
        if (buffer && (sessionEmpty || isReset(buffer, payload, incremental))) {
          buffer = null;
          requestedFull = true;
          setState({ id: equipmentId, ...EMPTY });
          // The current poll is still in flight here, so refetch once it ends.
          queueMicrotask(() => { if (poller && poller.running) void poller.poll(); });
          return;
        }
        buffer = applyPayload(buffer, payload, incremental);
        requestedFull = sinceOf(buffer) === null;
        const sim = payload.latest ? payload.latest.sim_time_ms : null;
        setState({ id: equipmentId, buffer, lost: false, hidden: false, anchor: typeof sim === "number" ? { sim, wall: wall() } : null });
      },
      onNotModified: () => setState((prev) => (prev.id === equipmentId && prev.lost ? { ...prev, lost: false } : prev)),
      onFailure: (_reason, status) => {
        if (status === 404) {
          // not_spreader_equipment (or unknown id): hide and stop polling this machine.
          poller?.stop();
          setState({ id: equipmentId, ...EMPTY, hidden: true });
          return;
        }
        setState((prev) => (prev.id === equipmentId ? { ...prev, lost: true } : prev));
      },
    });
    const active = poller;
    const onVisibility = () => active.onVisibilityChange();
    doc.addEventListener("visibilitychange", onVisibility);
    void active.start();
    return () => {
      doc.removeEventListener("visibilitychange", onVisibility);
      active.stop();
    };
  }, [equipmentId, detailUrl, win, doc, intervalMs]);

  const current = state.id === equipmentId ? state : null;
  const buffer = current ? current.buffer : null;
  const payload = buffer ? buffer.payload : null;
  const samples = buffer ? buffer.samples : [];
  const points = useMemo(() => toPoints(samples), [samples]);
  const kind = payload ? payload.kind : null;
  const reference = payload ? payload.reference : null;

  const bayContext = useMemo(() => (payload ? rtgContextOf(payload) : null), [payload]);

  useEffect(() => {
    if (!kind || !reference) return;
    let next = computeRanges(kind, reference, samples);
    if (next && bayContext) {
      // Keep the whole bay cross-section inside the plot even if reference lags behind it.
      const lastRow = Math.max(...bayContext.rows.map((r) => r.offset_m));
      const topTier = Math.max(...bayContext.tiers.map((t) => t.top_m));
      next = {
        ...next,
        xMax: Math.max(next.xMax, lastRow),
        hMax: Math.max(next.hMax, bayContext.h_top_m ?? topTier),
      };
    }
    setRanges((prev) => growRanges(prev, next));
  }, [kind, reference, samples, bayContext]);

  const chips = payload ? payload.chips : null;
  const frozen = !!chips && (chips.freshness.connected === false || chips.freshness.stale === true);
  const animate = !!payload && !reduced && !frozen && !!current?.anchor;

  useEffect(() => {
    if (!animate) return undefined;
    let raf = win.requestAnimationFrame(function loop() {
      setTick((n) => n + 1);
      raf = win.requestAnimationFrame(loop);
    });
    return () => win.cancelAnimationFrame(raf);
  }, [animate, win]);

  const ready = !!current && !current.hidden && !!payload && !!buffer;
  if (!current || current.hidden || (!payload && !current.lost)) return null;
  if (!payload) {
    return (
      <section className="sp-section" data-role="spreader-side-profile" aria-label="Spreader side-profile">
        <div className="sp-head">
          <h3>Spreader side-profile</h3>
          <span className="connection-lost" role="alert">Connection lost</span>
        </div>
      </section>
    );
  }

  const latest = payload.latest;
  const workingMs = payload.cadence.working_ms;
  const latestSim = latest && typeof latest.sim_time_ms === "number" ? latest.sim_time_ms : (points.length ? points[points.length - 1].sim : 0);
  const mode = deckMode(samples, payload.reference);
  // Rows and the truck lane are centred on their offsets: include half a cell on each side
  // so the truck lane is not clipped and the last row does not run into the right-hand labels.
  // Derived at render time only; fallback and QC plots keep the stored ranges.
  let plotRanges = ranges;
  if (ranges && bayContext) {
    const half = rowPitch(bayContext) / 2;
    const centres = [bayContext.lane_offset_m, ...bayContext.rows.map((r) => r.offset_m)];
    plotRanges = {
      ...ranges,
      xMin: Math.min(ranges.xMin, Math.min(...centres) - half),
      xMax: Math.max(ranges.xMax, Math.max(...centres) + half),
    };
  }
  const plot = plotRanges ? makePlot(plotRanges) : null;
  const qc = payload.kind === "QC";

  let pos: ReturnType<typeof positionAt> = null;
  if (points.length) {
    if (frozen || !current.anchor) {
      // Stale / disconnected: hold the newest sample and stop the display clock.
      pos = steppedPosition(points, Number.POSITIVE_INFINITY);
    } else {
      const t = displayTime(current.anchor, performance.now(), payload.cadence.time_scale, workingMs);
      // Reduced motion: step from sample to sample instead of gliding.
      pos = reduced ? steppedPosition(points, t) : positionAt(points, t, workingMs);
    }
  }
  const pausedUnmoved = unmovedForCadence(points, latestSim, workingMs);
  const chipsList = headerChips(payload.kind, payload.chips, latest, pausedUnmoved, bayContext?.truck);
  const caveat = caveatFor(payload.chips.representative);
  const dirs = directions(points);
  const laden = !!latest && latest.twistlock_locked === true;
  const lockText = latest && latest.twistlock_locked === true ? "Locked" : latest && latest.twistlock_locked === false ? "Open" : "—";

  let svg = "";
  let bayNotes: string[] = [];
  if (plot) {
    const right = plot.x0 + plot.plotW;
    const bottom = plot.yTop + plot.plotH;
    const datum = qc ? refNum(payload.reference, "quay_datum_m") : null;
    const below = datum !== null && plot.ranges.hMin < datum;
    const parts: string[] = [];
    if (below && datum !== null) {
      parts.push(tag("rect", ["class", "sp-below", "x", plot.x0, "y", plot.y(datum), "width", plot.plotW, "height", Math.max(0, bottom - plot.y(datum))]));
    }
    const bay = bayContext ? rtgBayView(bayContext, plot, payload.reference, SVG_H) : null;
    if (bay) parts.push(bay.back);
    bayNotes = bay ? bay.notes : [];
    if (!bay) parts.push(truckShapes(payload.kind, payload.reference, plot, payload.kind === "RTG"));
    for (const g of bay ? [] : guidesFor(payload.kind, payload.reference, mode)) {
      const tip = tag("title", [], esc(g.title));
      let inner: string;
      if (g.axis === "h") {
        const y = plot.y(g.value);
        inner = tag("line", ["class", `sp-guide${g.solid ? " solid" : ""}${g.subtle ? " subtle" : ""}`, "x1", plot.x0, "x2", right, "y1", y, "y2", y]) + tip
          + (g.label ? tag("text", ["class", "sp-label", "data-label", g.key, "x", right + 4, "y", y + 3], esc(g.label)) : "");
      } else {
        const x = plot.x(g.value);
        inner = tag("line", ["class", "sp-vguide", "x1", x, "x2", x, "y1", plot.yTop, "y2", bottom]) + tip
          + (g.label ? txt("sp-axis", x, SVG_H - 12, g.label, "middle") : "");
      }
      parts.push(tag("g", ["data-guide", g.key], inner));
    }
    if (below) parts.push(txt("sp-axis", plot.x0 + 2, bottom - 2, "below deck (hold)"));
    parts.push(txt("sp-axis", plot.x0, SVG_H - 2, qc ? "lane (land side)" : "truck lane"));
    parts.push(txt("sp-axis", right, SVG_H - 2, `${qc ? "vessel" : "stack rows"} →`, "end"));
    for (const s of trailSegments(points, latestSim, workingMs)) {
      const bx = plot.x(s.b.t);
      const by = plot.y(s.b.h);
      parts.push(tag("g", ["opacity", s.opacity.toFixed(3), "data-leg", s.laden ? "laden" : "empty"],
        tag("line", ["class", s.laden ? "sp-laden" : "sp-empty", "x1", plot.x(s.a.t), "y1", plot.y(s.a.h), "x2", bx, "y2", by])
        + (s.laden ? tag("rect", ["x", bx - 1.5, "y", by - 1.5, "width", 3, "height", 3, "fill", "#1f6fb2"]) : "")
        + (s.lockChange ? tag("circle", ["data-lock", s.lockChange, "cx", bx, "cy", by, "r", 3.5, "fill", "none", "stroke", "#1f4e79"], tag("title", [], s.lockChange)) : "")));
    }
    if (pos) {
      const px = plot.x(pos.t);
      const py = plot.y(pos.h);
      const containerH = refNum(payload.reference, "container_height_m");
      let inner = "";
      if (laden && containerH !== null) {
        inner += tag("rect", ["class", "sp-box", "data-role", "spreader-container", "x", px - 9, "y", py, "width", 18, "height", Math.max(2, containerH * plot.scale)],
          payload.chips.container_number ? tag("title", [], esc(payload.chips.container_number)) : "");
      }
      inner += tag("circle", ["class", `sp-dot${laden ? "" : " hollow"}`, "cx", px, "cy", py, "r", 6]);
      inner += txt("sp-label", px + 9, py - 6, `${fmt(pos.h)} / ${fmt(pos.t)}`);
      parts.push(tag("g", ["data-role", "spreader-dot"], inner));
    }
    const summary = `${payload.code || ""} spreader side-profile: ${phaseLabel(latest ? latest.phase : null)}, ${laden ? "laden" : "empty"}`
      + (pos ? `, height ${fmt(pos.h)} m, trolley ${fmt(pos.t)} m` : "");
    svg = tag("svg", ["class", "sp-svg", "viewBox", `0 0 ${SVG_W} ${SVG_H}`, "role", "img", "aria-label", summary, "data-deck", qc ? mode : null], parts.join(""));
  }

  const speed = (v: number | null | undefined, arrow: string) => (typeof v === "number" ? `${Math.abs(v).toFixed(2)} m/s${arrow ? ` ${arrow}` : ""}` : "—");

  return (
    <section className={`sp-section${ready && frozen ? " sp-frozen" : ""}`} data-role="spreader-side-profile" data-kind={payload.kind} aria-label="Spreader side-profile">
      <div className="sp-head">
        <h3>Spreader side-profile</h3>
        {current.lost ? <span className="connection-lost" role="alert">Connection lost</span> : null}
      </div>
      <div className="sp-chips">
        {chipsList.map((c) => <span key={c.key} className={`sp-chip${c.tone ? ` ${c.tone}` : ""}`} data-chip={c.key} title={c.title}>{c.text}</span>)}
      </div>
      {caveat ? (
        <p className="sp-note" data-role="spreader-caveat">
          <span className="sp-caveat">{caveat.badge}</span>{caveat.note ? ` ${caveat.note}` : ""}
        </p>
      ) : null}
      {svg ? <div dangerouslySetInnerHTML={{ __html: svg }} /> : null}
      {bayNotes.length ? <p className="sp-note" data-role="rtg-bay-notes">{bayNotes.join(" · ")}</p> : null}
      {!points.length ? <p className="sp-msg">No spreader telemetry yet.</p> : null}
      <div className="sp-legend" aria-label="Trail legend">
        <span><i />Laden (twistlock locked)</span>
        <span><i className="empty" />Empty</span>
      </div>
      <p className="sp-readout" data-role="spreader-readout">
        {`${phaseLabel(latest ? latest.phase : null)} · Twistlock ${lockText} · Hoist ${speed(latest?.hoist_speed_mps, dirs.hoist)} · Trolley ${speed(latest?.trolley_speed_mps, dirs.trolley)}`}
      </p>
    </section>
  );
}
