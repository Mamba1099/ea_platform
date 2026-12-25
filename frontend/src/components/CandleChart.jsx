import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronsRight, Crosshair, Maximize2, ZoomIn, ZoomOut } from "lucide-react";

const hhmm = (t) => new Date(t * 1000).toISOString().slice(11, 16);
const mmdd = (t) => new Date(t * 1000).toISOString().slice(5, 10);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

// Build candles of `tf` minutes from M5 bars (idx <= upto), so higher timeframes
// "form" candle by candle during the replay, exactly like a live chart.
function aggregate(bars, upto, tf) {
  const sec = tf * 60, out = [];
  for (const b of bars) {
    if (b.idx > upto) break;
    const key = Math.floor(b.time / sec) * sec;
    const last = out[out.length - 1];
    if (last && last.t === key) {
      last.h = Math.max(last.h, b.high);
      last.l = Math.min(last.l, b.low);
      last.c = b.close;
      last.last = b.idx;
    } else out.push({ t: key, o: b.open, h: b.high, l: b.low, c: b.close, first: b.idx, last: b.idx });
    if (b.forming) out[out.length - 1].forming = true;
  }
  return out;
}

const niceTicks = (lo, hi, n = 6) => {
  const raw = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
  return out;
};

// index of the last candle with t <= time (-1 if none)
function floorIdx(all, t) {
  let lo = 0, hi = all.length - 1, ans = -1;
  while (lo <= hi) {
    const m = (lo + hi) >> 1;
    if (all[m].t <= t) { ans = m; lo = m + 1; } else hi = m - 1;
  }
  return ans;
}

const RIGHT_GAP = 4; // empty candle slots kept to the right of the latest candle, like a live chart

/**
 * Interactive candlestick chart: wheel / pinch / buttons to zoom, drag to scroll, double-click to reset.
 * Fills its parent (give the parent a height).
 *
 *  bars       M5 bars with `idx` (replay) or already-aggregated candles (analysis, tf = their timeframe)
 *  upto       last idx to show
 *  trade      { direction, level, entry, sl, tp, fillIdx, exitIdx, exitPrice, r, status }
 *  plan       (Simulate) the story of one setup: mapped, the watch window, the break level, the confirmation, the new entry
 *  plans      (Analysis) the same story for every recent setup, live; each point is placed by its broker time
 *  candidates (Analysis) tracked-only setups from the internal structure: hollow dashed arrows, never traded
 *  focus      { idx, key }: jump to the candle holding `idx` (a new key re-centres the view)
 *  followKey  changing it snaps back to the latest candle and keeps following new ones
 *  trackHead  (replay) when the newest candle moves past the right edge, scroll along with it
 */
export default function CandleChart({ bars, upto, tf = 5, trade, structure, entries, candidates, focus, followKey, trackHead, levels, showExt = true, showEarly = true, showFiltered = true, plan, plans }) {
  const box = useRef();
  const [size, setSize] = useState({ w: 800, h: 420 });
  const [hover, setHover] = useState(null); // { x, y }
  const [dragging, setDragging] = useState(false);
  // span = candles on screen (null = automatic); right = index of the right-most slot (null = follow the latest)
  const [view, setView] = useState({ span: null, right: null });

  useEffect(() => {
    const ro = new ResizeObserver(([e]) =>
      setSize({ w: Math.max(260, Math.round(e.contentRect.width)), h: Math.max(220, Math.round(e.contentRect.height)) }),
    );
    ro.observe(box.current);
    return () => ro.disconnect();
  }, []);

  const { w: W, h: H } = size;
  const small = W < 520;
  const padR = small ? 62 : 76, padB = 24, padT = 10;
  const plotW = W - padR, plotH = H - padT - padB;

  const all = useMemo(() => aggregate(bars, upto, tf), [bars, upto, tf]);
  const len = all.length;
  const defSpan = Math.max(20, Math.floor(plotW / (small ? 7 : 9)));
  const minSpan = 12, maxSpan = Math.max(60, Math.min(700, len + 40));
  const span = clamp(view.span ?? defSpan, minSpan, maxSpan);
  const rightMin = Math.min(span * 0.35, len - 1), rightMax = len - 1 + RIGHT_GAP + Math.round(span * 0.4);
  const right = view.right == null ? len - 1 + RIGHT_GAP : clamp(view.right, rightMin, rightMax);
  const following = view.right == null;
  const step = plotW / span;
  const left = right - span + 1;
  const x = (i) => (i - left + 0.5) * step;
  const cw = Math.max(1, Math.min(step * 0.7, 22));

  // refs so the (non-React) wheel / pointer handlers always see current numbers
  const live = useRef({});
  useLayoutEffect(() => {
    live.current = { span, right, len, plotW, step, left, minSpan, maxSpan, rightMin, rightMax, following, defSpan };
  });

  const zoomAt = useCallback((factor, px) => {
    const L = live.current;
    const ns = clamp(L.span * factor, L.minSpan, L.maxSpan);
    if (L.following) { setView({ span: ns, right: null }); return; } // live: keep the latest candle pinned to the right
    const ci = L.left + px / L.step; // candle under the cursor stays under the cursor
    const nl = ci - px / (L.plotW / ns);
    setView({ span: ns, right: nl + ns - 1 });
  }, []);
  const panBy = useCallback((candles) => {
    const L = live.current;
    const r = clamp(L.right + candles, L.rightMin, L.rightMax);
    setView({ span: L.span, right: r >= L.len - 1 + RIGHT_GAP ? null : r });
  }, []);
  const reset = useCallback(() => setView({ span: null, right: null }), []);

  // jump to a candle (e.g. the signal): it sits about 65% across the screen
  const allRef = useRef(all);
  useLayoutEffect(() => { allRef.current = all; });
  const focusRef = useRef(focus);
  useLayoutEffect(() => { focusRef.current = focus; });
  const goFocus = useCallback(() => {
    const f = focusRef.current;
    if (!f) return;
    const a = allRef.current;
    let ci = f.t != null ? floorIdx(a, f.t) : a.findIndex((c) => f.idx >= c.first && f.idx <= c.last); // a time or a candle number
    const edge = a[a.length - 1];
    if (ci < 0) ci = (f.t != null ? f.t > (edge?.t ?? 0) : f.idx > (edge?.last ?? 0)) ? a.length - 1 : 0; // not shown yet: the edge of what is
    if (!a.length) return;
    const L = live.current;
    const sp = clamp(Math.round(L.defSpan * 0.8), L.minSpan, L.maxSpan);
    setView({ span: sp, right: ci + sp * 0.35 });
  }, []);
  useEffect(() => { goFocus(); }, [focus?.key, goFocus]); // eslint-disable-line react-hooks/exhaustive-deps
  const prevLen = useRef(len);
  useEffect(() => {
    if (trackHead && view.right != null && prevLen.current - 1 <= view.right && len - 1 > view.right) setView((v) => ({ ...v, right: null }));
    prevLen.current = len;
  }, [len]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (followKey != null) setView((v) => ({ ...v, right: null })); }, [followKey]);

  // wheel needs a non-passive listener to stop the page scrolling while the cursor is on the chart
  useEffect(() => {
    const el = box.current;
    const onWheel = (e) => {
      e.preventDefault();
      const L = live.current;
      if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) panBy(((e.deltaX || e.deltaY) / L.step) * 0.8);
      else zoomAt(Math.exp(e.deltaY * 0.0015), clamp(e.clientX - el.getBoundingClientRect().left, 0, L.plotW));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt, panBy]);

  // drag to scroll, two fingers to pinch
  const ptrs = useRef(new Map());
  const gesture = useRef(null);
  const onPointerDown = (e) => {
    e.currentTarget.setPointerCapture?.(e.pointerId);
    ptrs.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    setDragging(true);
    const L = live.current, rect = box.current.getBoundingClientRect();
    if (ptrs.current.size === 1) gesture.current = { kind: "pan", x0: e.clientX, right0: L.right, moved: false };
    else if (ptrs.current.size === 2) {
      const [a, b] = [...ptrs.current.values()];
      const mid = (a.x + b.x) / 2 - rect.left;
      gesture.current = { kind: "pinch", d0: Math.hypot(a.x - b.x, a.y - b.y) || 1, span0: L.span, mid, ci: L.left + mid / L.step };
    }
  };
  const onPointerMove = (e) => {
    const rect = box.current.getBoundingClientRect();
    if (ptrs.current.has(e.pointerId)) ptrs.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const g = gesture.current, L = live.current;
    if (g?.kind === "pan" && ptrs.current.size === 1 && (e.buttons !== 0 || e.pointerType === "touch")) {
      const dx = e.clientX - g.x0;
      if (Math.abs(dx) > 3) g.moved = true;
      if (g.moved) {
        const r = clamp(g.right0 - dx / L.step, L.rightMin, L.rightMax);
        setView({ span: L.span, right: r >= L.len - 1 + RIGHT_GAP ? null : r });
      }
    } else if (g?.kind === "pinch" && ptrs.current.size >= 2) {
      const [a, b] = [...ptrs.current.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const ns = clamp(g.span0 * (g.d0 / d), L.minSpan, L.maxSpan);
      const nl = g.ci - g.mid / (L.plotW / ns);
      setView({ span: ns, right: nl + ns - 1 });
    }
    if (e.pointerType !== "touch") setHover({ x: e.clientX - rect.left, y: e.clientY - rect.top });
  };
  const onPointerUp = (e) => {
    ptrs.current.delete(e.pointerId);
    gesture.current = null;
    if (!ptrs.current.size) setDragging(false);
    if (ptrs.current.size === 1) {
      const p = [...ptrs.current.values()][0];
      gesture.current = { kind: "pan", x0: p.x, right0: live.current.right, moved: false };
    }
  };

  // The story of each setup. Every point is placed by its broker time, so the same drawing works on any timeframe.
  const planList = plans ?? (plan ? [plan] : []);
  const endT = len ? all[len - 1].t + tf * 60 : 0; // the right edge of the last candle shown
  const xOfT = (t) => {
    const k = floorIdx(all, t);
    return k < 0 ? null : x(k) - step / 2 + clamp((t - all[k].t) / (tf * 60), 0, 1) * step;
  };
  const shown = planList.filter((p) => p.live || (p.signal_idx != null && upto >= p.signal_idx));
  const vis = (p) => ({ // a replay shows a point only once the replay has reached it; a live chart shows them all
    steps: p.live ? p.steps : p.steps.filter((q) => q.idx == null || q.idx <= upto),
    confirm: p.confirm && (p.live || upto >= p.confirm.idx) ? p.confirm : null,
    end: p.end && (p.live || upto >= p.end.idx) ? p.end : null,
    entry: p.live && p.entry ? p.entry : null,
  });
  const filled = trade?.fillIdx != null && upto >= trade.fillIdx;
  const exited = trade?.exitIdx != null && trade.exitPrice != null && upto >= trade.exitIdx && trade.status !== "no_fill";

  // everything that depends on the data but not on the scroll position
  const sSpan = (structure?.tf ?? 15) * 60;
  const swingMarks = useMemo(() => {
    if (!structure) return [];
    return (structure.swings_all ?? structure.swings ?? []).filter((sw) => sw.label.length === 2).map((sw) => {
      let best = -1;
      for (let k = Math.max(0, floorIdx(all, sw.t - 1) + 1); k < all.length && all[k].t < sw.t + sSpan; k++) {
        if (best < 0 || (sw.kind === "H" ? all[k].h > all[best].h : all[k].l < all[best].l)) best = k;
      }
      return { sw, k: best >= 0 ? best : floorIdx(all, sw.t) };
    }).filter((m) => m.k >= 0);
  }, [structure, all, sSpan]);
  // The trend follows EXTERNAL breaks (drawn bold); the minor internal ones are drawn faintly.
  const eventMarks = useMemo(() => {
    if (!structure) return [];
    const src = [...(structure.events_all ?? []).map((e) => ({ ...e, faint: true })), ...(structure.ext_events ?? []).map((e) => ({ ...e, faint: false }))];
    return src.map((e) => ({ e, k1: floorIdx(all, e.t), k0: Math.max(floorIdx(all, e.level_t ?? e.t), 0) })).filter((m) => m.k1 >= 0);
  }, [structure, all]);
  const extMarks = useMemo(() => {
    if (!structure?.ext_swings?.length) return [];
    return structure.ext_swings.map((s) => ({ s, k: floorIdx(all, s.t) })).filter((m) => m.k >= 0);
  }, [structure, all]);

  if (!len) return <div ref={box} className="w-full h-full" />;

  // price range of what is on screen
  const i0 = Math.max(0, Math.floor(left) - 1), i1 = Math.min(len - 1, Math.ceil(left + span));
  let lo0 = Infinity, hi0 = -Infinity;
  for (let i = i0; i <= i1; i++) { if (all[i].l < lo0) lo0 = all[i].l; if (all[i].h > hi0) hi0 = all[i].h; }
  if (!isFinite(lo0)) { lo0 = all[len - 1].l; hi0 = all[len - 1].h; }
  const rng = hi0 - lo0 || 1;
  [trade?.level, filled ? trade.entry : null, filled ? trade.sl : null, filled ? trade.tp : null,
    ...shown.filter((p) => !p.live || p.active).flatMap((p) => {
      const v = vis(p), st = v.steps[v.steps.length - 1];
      return [p.mapped.entry, st ? st.level : null, v.entry?.price, v.entry && !v.entry.pending ? v.entry.sl : null, ...(v.entry ? p.tps.map((q) => q.price) : [])];
    })].forEach((v) => {
    if (v != null && v > lo0 - rng * 0.35 && v < hi0 + rng * 0.35) { lo0 = Math.min(lo0, v); hi0 = Math.max(hi0, v); }
  });
  const pad = (hi0 - lo0) * 0.07 || 1;
  const lo = lo0 - pad, hi = hi0 + pad;
  const y = (p) => padT + ((hi - p) / (hi - lo)) * plotH;
  const cy = (p) => clamp(y(p), padT + 9, padT + plotH - 9); // for price tags: pinned inside the plot

  const idxOfCandle = (ix) => all.findIndex((c) => ix >= c.first && ix <= c.last);
  const fillK = filled ? idxOfCandle(trade.fillIdx) : -1;
  const exitK = exited ? idxOfCandle(trade.exitIdx) : -1;
  const lastK = len - 1;
  const lastC = all[lastK];
  const long = trade?.direction === "Reversal Up";

  const yTicks = niceTicks(lo, hi, small ? 5 : 7);
  const every = Math.max(1, Math.round(span / (small ? 4 : 8)));
  const dec = hi - lo < 20 ? 2 : hi - lo < 200 ? 1 : 0;

  const tag = (price, color, text, k = text) => (
    <g key={k}>
      <rect x={plotW + 1} y={cy(price) - 9} width={padR - 2} height={18} rx={3} fill={color} />
      <text x={plotW + padR / 2} y={cy(price) + 4} fill="#fff" fontSize={10} fontWeight={600} textAnchor="middle">{text}</text>
    </g>
  );
  const hline = (price, color, label, from = 0, dash = "6 4") => (
    <g key={label}>
      <line x1={from} x2={plotW} y1={y(price)} y2={y(price)} stroke={color} strokeWidth={1.2} strokeDasharray={dash} />
      {!small && <text x={Math.max(from, 0) + 6} y={y(price) - 4} fill={color} fontSize={10} fontWeight={600}>{label}</text>}
    </g>
  );

  const prot = structure?.protected;
  const hk = hover && hover.x < plotW ? clamp(Math.floor(left + hover.x / step), 0, lastK) : null;
  const hc = hk != null ? all[hk] : lastC;
  const clipId = `plot-${W}-${H}`;
  const btn = `${small ? "w-8 h-8" : "w-8 h-8"} flex items-center justify-center rounded-md bg-slate-900/70 backdrop-blur-sm border border-slate-700 text-slate-300 hover:text-white hover:bg-slate-800 active:scale-95`;

  return (
    <div ref={box} className="w-full h-full relative select-none">
      <svg width={W} height={H} className={`block bg-slate-950 ${dragging ? "cursor-grabbing" : "cursor-crosshair"}`} style={{ touchAction: "pan-y" }}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}
        onPointerLeave={() => setHover(null)} onDoubleClick={reset}>
        <defs><clipPath id={clipId}><rect x={0} y={padT} width={plotW} height={plotH} /></clipPath></defs>

        {/* grid + price axis */}
        {yTicks.map((v) => (
          <g key={v}>
            <line x1={0} x2={plotW} y1={y(v)} y2={y(v)} stroke="#1e293b" />
            <text x={plotW + 6} y={y(v) + 4} fill="#64748b" fontSize={10}>{v.toFixed(v % 1 ? Math.min(dec, 2) : 0)}</text>
          </g>
        ))}
        <line x1={plotW} x2={plotW} y1={0} y2={plotH + padT} stroke="#1e293b" />

        {/* time axis (ticks stay on the same candles while you scroll) */}
        {Array.from({ length: Math.max(0, i1 - i0 + 1) }, (_, n) => i0 + n).filter((i) => i % every === 0).map((i) => {
          const c = all[i], px = x(i);
          if (px < 20 || px > plotW - 20) return null;
          const prev = all[Math.max(0, i - every)];
          return (
            <g key={c.t}>
              <line x1={px} x2={px} y1={padT} y2={plotH + padT} stroke="#0f172a" />
              <text x={px} y={H - 7} fill="#64748b" fontSize={10} textAnchor="middle">
                {mmdd(c.t) !== mmdd(prev.t) || tf >= 240 ? `${mmdd(c.t)} ${hhmm(c.t)}` : hhmm(c.t)}
              </text>
            </g>
          );
        })}

        <g clipPath={`url(#${clipId})`}>
          {/* position boxes (like a trading platform's long/short tool) */}
          {filled && fillK >= 0 && (() => {
            const x0 = x(fillK), x1 = x(exitK >= 0 ? exitK : lastK + 1);
            return (
              <>
                {trade.tp != null && <rect x={x0} width={Math.max(0, x1 - x0)} y={Math.min(y(trade.entry), y(trade.tp))} height={Math.abs(y(trade.entry) - y(trade.tp))} fill="#10b981" opacity={0.12} />}
                <rect x={x0} width={Math.max(0, x1 - x0)} y={Math.min(y(trade.entry), y(trade.sl0 ?? trade.sl))} height={Math.abs(y(trade.entry) - y(trade.sl0 ?? trade.sl))} fill="#f43f5e" opacity={0.12} />
              </>
            );
          })()}

          {/* the story of each setup: the watch window, the mapped entry and stop, the level a close must get beyond, and (live) the new entry */}
          {shown.map((p, n) => {
            const v = vis(p), sell = p.side === "sell", faint = p.live && !p.active;
            const xs = xOfT(p.signal_t);
            if (xs == null) return null;
            const xw = xOfT(Math.max(p.signal_t, Math.min(p.window_end_t, endT))) ?? xs;
            const stopT = v.entry ? v.entry.t : v.end ? v.end.t + 300 : !p.live && p.entry && upto >= p.entry.idx ? p.entry.t : endT;
            const xm = Math.max(xOfT(Math.min(stopT, endT)) ?? xs, xs + 20);
            const ln = (key, price, color, label, x1, x2, dash, w = 1.2) => (
              <g key={key}>
                <line x1={x1} x2={x2} y1={y(price)} y2={y(price)} stroke={color} strokeWidth={w} strokeDasharray={dash} />
                {!small && label && <text x={x1 + 6} y={y(price) - 4} fill={color} fontSize={10} fontWeight={600}>{label}</text>}
              </g>
            );
            let d = "";
            v.steps.forEach((q) => {
              const xa = xOfT(q.t), xb = xOfT(q.t + 300);
              if (xa == null || xb == null) return;
              d += `${d ? " L" : "M"}${xa},${y(q.level)} L${xb},${y(q.level)}`;
            });
            const lastS = v.steps[v.steps.length - 1];
            const live = p.live && p.status === "watching" && lastS; // the level to beat right now
            const yo = padT + 12 + n * 26;
            return (
              <g key={`plan${n}`} opacity={faint ? 0.5 : 1}>
                <rect x={xs} y={padT} width={Math.max(0, xw - xs)} height={plotH} fill="#38bdf8" opacity={0.06} />
                <line x1={xs} x2={xs} y1={padT} y2={padT + plotH} stroke="#fbbf24" strokeWidth={1} strokeDasharray="2 4" />
                <g opacity={v.entry || (!p.live && p.entry && upto >= p.entry.idx) ? 0.55 : 1}>
                  {ln(`me${n}`, p.mapped.entry, "#fbbf24", `Mapped entry ${p.mapped.entry}`, xs, xm, "2 4")}
                </g>
                {d && <path d={d} fill="none" stroke="#38bdf8" strokeWidth={1.6} />}
                {live && <line x1={xOfT(lastS.t + 300) ?? xs} x2={Math.max(xw, xOfT(lastS.t + 300) ?? 0)} y1={y(lastS.level)} y2={y(lastS.level)} stroke="#38bdf8" strokeWidth={1.4} strokeDasharray="3 3" />}
                {lastS && !small && xOfT(lastS.t) != null && (
                  <text x={(xOfT(lastS.t + 300) ?? xs) + 4} y={y(lastS.level) - 5} fill="#7dd3fc" fontSize={10} fontWeight={600}>close {sell ? "below" : "above"} {lastS.level}</text>
                )}
                <text x={xs + 5} y={yo} fill="#fbbf24" fontSize={10} fontWeight={700}>MAPPED {sell ? "SELL" : "BUY"}</text>
                <text x={xs + 5} y={yo + 12} fill="#7dd3fc" fontSize={9}>{p.live && p.status === "watching" ? `watching, ${p.minutes_left} min left · no stop yet` : `watched ${p.minutes} min · no stop while waiting`}</text>
                {p.order && (p.live || upto >= (p.confirm?.idx ?? 0)) && (() => {
                  // confirmed, but no candle touched the entry level in time: no trade and no stop
                  const xa = xOfT(p.order.t), xb = xOfT(Math.min(p.order.t + p.order.minutes * 60, endT));
                  if (xa == null || xb == null) return null;
                  return ln(`od${n}`, p.order.price, "#94a3b8", `entry level ${p.order.price}: never touched, no trade and no stop`, xa, Math.max(xb, xa + 24), "4 3", 1.4);
                })()}
                {v.entry && (() => {
                  const x1 = xOfT(v.entry.t) ?? xs;
                  return (
                    <g>
                      {ln(`en${n}`, v.entry.level ?? v.entry.price, "#e2e8f0", v.entry.pending ? `entry level ${v.entry.price}: waiting for a candle to touch it, no stop yet` : `${sell ? "SELL" : "BUY"} ${v.entry.level ?? v.entry.price} (level touched)`, x1, plotW, "6 4", 1.6)}
                      {!v.entry.pending && ln(`sl${n}`, v.entry.sl, "#f43f5e", `SL ${v.entry.sl} (new stop, starts when the entry is touched)`, x1, plotW, "none", 1.6)}
                      {p.tps.filter((q) => q.price != null).map((q, i) => ln(`tp${n}${i}`, q.price, "#10b981", `TP${i + 1} ${q.r}R ${q.price}`, x1, plotW, "none", 1.4))}
                    </g>
                  );
                })()}
              </g>
            );
          })}

          {/* order level until filled, then entry / SL / TP */}
          {trade?.level != null && hline(trade.level, "#fbbf24", `${long ? "Buy" : "Sell"} limit ${trade.level}`, 0, "2 4")}
          {filled && fillK >= 0 && <>
            {hline(trade.entry, "#94a3b8", `${plan ? "New entry" : "Entry"} ${trade.entry} (level touched)`, x(fillK), "6 4")}
            {trade.sl0 != null && Math.abs(trade.sl0 - trade.sl) > 1e-6 && hline(trade.sl0, "#f43f5e", `SL ${trade.sl0} (start)`, x(fillK), "3 5")}
            {hline(trade.sl, "#f43f5e", `SL ${trade.sl}${plan?.entry && Math.abs(trade.sl - plan.entry.sl) < 1e-6 ? " (new stop)" : ""}`, x(fillK), "none")}
            {trade.tp != null && hline(trade.tp, "#10b981", `TP ${trade.tp}`, x(fillK), "none")}
            {(trade.tps ?? []).filter((t) => t.price != null && t.price !== trade.tp && t.price > lo && t.price < hi).map((t) => hline(t.price, "#10b981", `TP ${t.r}R ${t.price}`, x(fillK), "none"))}
          </>}

          {/* candles (only the ones on screen) */}
          {Array.from({ length: Math.max(0, i1 - i0 + 1) }, (_, n) => i0 + n).map((k) => {
            const c = all[k], up = c.c >= c.o, col = up ? "#26a69a" : "#ef5350";
            return (
              <g key={c.t} opacity={c.forming ? 0.75 : 1}>
                <line x1={x(k)} x2={x(k)} y1={y(c.h)} y2={y(c.l)} stroke={col} />
                <rect x={x(k) - cw / 2} width={cw} y={y(Math.max(c.o, c.c))} height={Math.max(1, Math.abs(y(c.o) - y(c.c)))} fill={col} />
              </g>
            );
          })}

          {/* liquidity levels: previous day / week, sessions, equal highs and lows */}
          {levels?.filter((l) => l.price >= lo && l.price <= hi).map((l, n) => (
            <g key={`lv${n}`}>
              <line x1={0} x2={plotW} y1={y(l.price)} y2={y(l.price)} stroke={l.kind === "high" ? "#f59e0b" : "#38bdf8"} strokeWidth={1} strokeDasharray="7 5" opacity={0.5} />
              {!small && <text x={4} y={y(l.price) - 3} fill={l.kind === "high" ? "#fbbf24" : "#7dd3fc"} fontSize={9} fontWeight={600}>{l.short}</text>}
            </g>
          ))}

          {/* market structure */}
          {structure && (
            <g>
              {prot && prot.price >= lo && prot.price <= hi && (
                <g>
                  <line x1={x(Math.max(floorIdx(all, prot.t), 0))} x2={plotW} y1={y(prot.price)} y2={y(prot.price)} stroke="#e879f9" strokeWidth={1} strokeDasharray="1 4" />
                  {!small && !(filled && Math.abs(y(prot.price) - y(trade.sl)) < 16) && <text x={plotW - 6} y={y(prot.price) - 4} fill="#e879f9" fontSize={10} textAnchor="end">protected {structure.bias === "bearish" ? "high" : "low"}</text>}
                </g>
              )}
              {showExt && extMarks.length > 1 && (
                <g>
                  <polyline fill="none" stroke="#fbbf24" strokeWidth={1.2} opacity={0.55}
                    points={extMarks.filter(({ k }) => k >= i0 - 60 && k <= i1 + 60).map(({ s, k }) => `${x(k)},${y(s.price)}`).join(" ")} />
                  {extMarks.filter(({ k }) => k >= i0 && k <= i1).map(({ s, k }, n) => <circle key={`x${n}`} cx={x(k)} cy={y(s.price)} r={2.8} fill="#0f172a" stroke="#fbbf24" strokeWidth={1.2} />)}
                </g>
              )}
              {eventMarks.filter(({ k0, k1 }) => k1 >= i0 && k0 <= i1).map(({ e, k0, k1 }, n) => {
                const col = e.kind === "MSS" ? "#e879f9" : "#38bdf8";
                const faint = e.faint;
                return (
                  <g key={`e${n}`} opacity={faint ? 0.38 : 1}>
                    <line x1={x(k0)} x2={x(k1)} y1={y(e.level)} y2={y(e.level)} stroke={col} strokeWidth={faint ? 0.8 : e.kind === "MSS" ? 1.8 : 1.3} strokeDasharray={faint || e.kind !== "MSS" ? "3 3" : ""} />
                    <text x={(x(k0) + x(k1)) / 2} y={e.dir === "down" ? y(e.level) + 11 : y(e.level) - 4} fill={col} fontSize={small ? 8 : faint ? 9 : 10} fontWeight={faint ? 500 : 800} textAnchor="middle">{faint ? `i${e.kind}` : e.kind}</text>
                  </g>
                );
              })}
              {swingMarks.filter(({ k }) => k >= i0 && k <= i1).map(({ sw, k }, n) => {
                const hi_ = sw.kind === "H";
                if (sw.valid === false) // no break of structure before it: just a dot, not a labelled swing
                  return <circle key={`s${n}`} cx={x(k)} cy={hi_ ? y(all[k].h) - 5 : y(all[k].l) + 5} r={2.5} fill="#475569" />;
                const col = sw.label === "HH" || sw.label === "HL" ? "#34d399" : "#fb7185";
                const weak = sw.valid_by === "internal"; // confirmed only by a small internal break: drawn faint, never anchors an entry
                return (
                  <text key={`s${n}`} x={x(k)} y={hi_ ? y(all[k].h) - 6 : y(all[k].l) + 14} fill={col} opacity={weak ? 0.42 : 1} fontSize={small ? 9 : 10} fontWeight={weak ? 500 : 700} textAnchor="middle">{sw.label}{weak ? "·i" : ""}</text>
                );
              })}
            </g>
          )}

          {/* the confirmation candle, or why the setup ended */}
          {shown.map((p, n) => {
            const v = vis(p), yo = padT + 38 + n * 26;
            const out = [];
            if (v.confirm) {
              const xc = xOfT(v.confirm.t + 150);
              if (xc != null) out.push(
                <g key={`c${n}`} opacity={p.live && !p.active ? 0.5 : 1}>
                  <line x1={xc} x2={xc} y1={padT} y2={padT + plotH} stroke="#38bdf8" strokeWidth={1} strokeDasharray="4 3" />
                  <circle cx={xc} cy={y(v.confirm.price)} r={6} fill="none" stroke="#38bdf8" strokeWidth={2} />
                  <text x={xc + 6} y={yo} fill="#38bdf8" fontSize={10} fontWeight={700}>CONFIRMED{v.confirm.grade ? ` · GRADE ${v.confirm.grade}` : ""}</text>
                  {!small && <text x={xc + 6} y={yo + 12} fill="#7dd3fc" fontSize={9}>{v.confirm.minutes} min after the signal{v.confirm.room != null ? ` · ${v.confirm.room}R of room` : ""}</text>}
                </g>,
              );
            }
            if (v.end) {
              const xe = xOfT(v.end.t + 150), col = v.end.status === "cancelled" ? "#fb7185" : "#94a3b8";
              if (xe != null) out.push(
                <g key={`e${n}`} opacity={p.live && !p.active ? 0.6 : 1}>
                  <line x1={xe} x2={xe} y1={padT} y2={padT + plotH} stroke={col} strokeWidth={1} strokeDasharray="4 3" />
                  <text x={xe - 6} y={yo} fill={col} fontSize={10} fontWeight={700} textAnchor="end">{v.end.status === "cancelled" ? "CANCELLED, NO TRADE" : "EXPIRED, NO TRADE"}</text>
                </g>,
              );
            }
            return out;
          })}

          {/* confirmed trades played out from the REMAPPED entry: red = risk down to the stop, green = reward up to the last fixed target */}
          {(entries ?? []).map((e) => {
            const rm = e.remap;
            if (!rm || e.blocked || (plans ?? []).some((p) => p.mapped_t === e.t)) return null; // a live setup draws its own story; a filtered entry is not a trade
            const xa = xOfT(rm.fill_time ?? rm.time);
            const xb = e.exit_time ? xOfT(e.exit_time) : x(len - 1) + step / 2;
            if (xa == null || xb == null || xb < 0 || xa > plotW) return null;
            const far = [...(rm.legs ?? [])].filter((l) => !l.runner && l.price != null).pop();
            const yE = y(rm.entry_level ?? rm.fill_price), yS = y(rm.sl), yT = far ? y(far.price) : null;
            const w = Math.max(6, xb - xa);
            const rc = e.result === "win" ? "#34d399" : e.result === "loss" ? "#fb7185" : "#cbd5e1";
            return (
              <g key={`rm${e.t}`}>
                <rect x={xa} y={Math.min(yE, yS)} width={w} height={Math.abs(yS - yE)} fill="#fb7185" opacity={0.13} />
                {yT != null && <rect x={xa} y={Math.min(yE, yT)} width={w} height={Math.abs(yT - yE)} fill="#34d399" opacity={0.1} />}
                <line x1={xa} x2={xa + w} y1={yE} y2={yE} stroke="#e2e8f0" strokeWidth={1} opacity={0.7} />
                {e.exit_time && e.r != null && <text x={xa + w + 4} y={yE + 3} fill={rc} fontSize={9} fontWeight={700}>{e.r > 0 ? "+" : ""}{e.r}R</text>}
              </g>
            );
          })}

          {/* the tracked-only EARLY READ: where a turn showed up after the signal, with its own stop. Hollow and dashed so it is never confused with the strategy's entries */}
          {showEarly && (entries ?? []).filter((e) => !e.blocked).flatMap((e) => (e.early?.hints ?? []).map((h, n) => {
            const xa = xOfT(h.fill_time ?? h.time + 300);
            const xb = h.exit_time ? xOfT(h.exit_time) : x(len - 1) + step / 2;
            if (xa == null || xb == null || xb < 0 || xa > plotW) return null;
            const sell = e.side === "sell", col = sell ? "#fb7185" : "#34d399";
            const yE = y(h.entry_level ?? h.fill_price ?? h.price), yS = y(h.sl);
            const w = Math.max(6, xb - xa);
            const rc = h.r > 0.05 ? "#34d399" : h.r < -0.05 ? "#fb7185" : "#cbd5e1";
            const ay = sell ? yE - 14 : yE + 14;
            return (
              <g key={`eh${e.t}${n}`} opacity={0.9}>
                <rect x={xa} y={Math.min(yE, yS)} width={w} height={Math.abs(yS - yE)} fill="none" stroke={col} strokeWidth={1} strokeDasharray="3 3" opacity={0.55} />
                <line x1={xa} x2={xa + w} y1={yE} y2={yE} stroke={col} strokeWidth={1} strokeDasharray="3 3" opacity={0.8} />
                <path d={sell ? `M${xa - 5},${ay - 5} L${xa + 5},${ay - 5} L${xa},${ay + 5} Z` : `M${xa - 5},${ay + 5} L${xa + 5},${ay + 5} L${xa},${ay - 5} Z`} fill="none" stroke="#a78bfa" strokeWidth={1.5} strokeDasharray="2 2" />
                <text x={xa} y={sell ? ay - 9 : ay + 17} fill="#a78bfa" fontSize={8} fontWeight={700} textAnchor="middle">EARLY {sell ? "SELL" : "BUY"}</text>
                {h.r != null && <text x={xa + w + 4} y={yE + 3} fill={rc} fontSize={9} fontWeight={700}>{h.r > 0 ? "+" : ""}{h.r}R</text>}
              </g>
            );
          }))}

          {/* mapped strategy entries (analysis view) */}
          {(entries ?? []).map((e) => {
            const k = idxOfCandle(e.i);
            if (k < 0 || k < i0 || k > i1) return null;
            const sell = e.side === "sell", c = all[k], col = sell ? "#fb7185" : "#34d399";
            if (e.blocked && !showFiltered) return null;
            const filt = !!e.blocked; // the strategy filters this entry out (for example against the H4 trend): drawn hollow and grey, never as a trade
            const px = x(k), py = sell ? y(c.h) - 22 : y(c.l) + 22;
            // the confirmation process: a setup is mapped first, and only counts once the M5 candles confirm it
            const dead = e.watch === "cancelled" || e.watch === "expired";
            const state = filt ? "filtered, not traded" : e.watch === "confirmed" ? "confirmed" : dead ? "no trade" : e.watch === "watching" ? "watching" : "";
            const hasPlan = (plans ?? []).some((p) => p.mapped_t === e.t); // a live setup already draws its own story
            // the entry dot sits on the REAL entry (the fill on the candle after the confirmation), the same point the box and the card use
            const ePx = e.remap ? (e.remap.entry_level ?? e.remap.fill_price) : e.confirm_price;
            const cx = !filt && e.watch === "confirmed" && !hasPlan && ePx != null ? xOfT(e.remap ? (e.remap.fill_time ?? e.remap.time) : e.confirm_t) : null;
            return (
              <g key={`m${e.t}`} opacity={filt ? 0.7 : dead ? 0.45 : 1}>
                <path d={sell ? `M${px - 6},${py - 6} L${px + 6},${py - 6} L${px},${py + 6} Z` : `M${px - 6},${py + 6} L${px + 6},${py + 6} L${px},${py - 6} Z`} fill={filt ? "none" : col} stroke={filt ? "#94a3b8" : "none"} strokeWidth={1.5} strokeDasharray={filt ? "3 2" : undefined} />
                <text x={px} y={sell ? py - 10 : py + 19} fill={filt ? "#94a3b8" : col} fontSize={9} fontWeight={700} textAnchor="middle">{sell ? "SELL" : "BUY"}</text>
                {state && <text x={px} y={sell ? py - 20 : py + 29} fill={filt ? "#fbbf24" : "#94a3b8"} fontSize={8} textAnchor="middle">{state}</text>}
                {cx != null && cx > 0 && cx < plotW && (
                  <g>
                    <circle cx={cx} cy={y(ePx)} r={4} fill={col} stroke="#0f172a" strokeWidth={1.5} />
                    <text x={cx + 7} y={y(ePx) + 3} fill={col} fontSize={8} fontWeight={700}>entry {ePx.toFixed(0)}</text>
                  </g>
                )}
              </g>
            );
          })}

          {/* tracked-only internal candidates: hollow dashed arrows, so they are never confused with the strategy's own entries */}
          {(candidates ?? []).map((e) => {
            const k = idxOfCandle(e.i);
            if (k < 0 || k < i0 || k > i1) return null;
            const sell = e.side === "sell", c = all[k], col = sell ? "#fb7185" : "#34d399";
            const px = x(k), py = sell ? y(c.h) - 44 : y(c.l) + 44;
            const st = e.watch === "confirmed" ? "confirmed" : e.watch === "cancelled" || e.watch === "expired" ? "no trade" : e.watch === "watching" ? "watching" : "";
            return (
              <g key={`c${e.t}${e.side}`} opacity={e.watch === "cancelled" || e.watch === "expired" ? 0.55 : 1}>
                <path d={sell ? `M${px - 6},${py - 6} L${px + 6},${py - 6} L${px},${py + 6} Z` : `M${px - 6},${py + 6} L${px + 6},${py + 6} L${px},${py - 6} Z`} fill="none" stroke={col} strokeWidth={1.5} strokeDasharray="3 2" />
                <text x={px} y={sell ? py - 10 : py + 19} fill={col} fontSize={9} fontWeight={700} textAnchor="middle">INT {sell ? "SELL" : "BUY"}</text>
                {st && <text x={px} y={sell ? py - 20 : py + 29} fill="#94a3b8" fontSize={8} textAnchor="middle">{st}</text>}
              </g>
            );
          })}

          {/* entry / exit markers */}
          {filled && fillK >= 0 && (
            <g>
              <path d={long ? `M${x(fillK)} ${y(all[fillK].l) + 6} l-6 10 h12 z` : `M${x(fillK)} ${y(all[fillK].h) - 6} l-6 -10 h12 z`} fill={long ? "#34d399" : "#fb7185"} />
              <text x={x(fillK)} y={long ? y(all[fillK].l) + 30 : y(all[fillK].h) - 20} fill={long ? "#34d399" : "#fb7185"} fontSize={10} fontWeight={700} textAnchor="middle">{long ? "BUY" : "SELL"}</text>
            </g>
          )}
          {exited && exitK >= 0 && (
            <g>
              <circle cx={x(exitK)} cy={y(trade.exitPrice)} r={5} fill="#fbbf24" stroke="#0f172a" strokeWidth={2} />
              <text x={x(exitK) + 9} y={y(trade.exitPrice) + 4} fill="#fbbf24" fontSize={11} fontWeight={700} textAnchor="start">{trade.r > 0 ? "+" : ""}{trade.r}R</text>
            </g>
          )}

          {/* last price */}
          {lastC.forming && <circle cx={x(lastK)} cy={y(lastC.c)} r={3.5} fill="#fbbf24" className="animate-pulse" />}
          {!exited && <line x1={0} x2={plotW} y1={y(lastC.c)} y2={y(lastC.c)} stroke={lastC.c >= lastC.o ? "#26a69a" : "#ef5350"} strokeDasharray="2 3" opacity={0.7} />}
        </g>

        {/* price tags on the axis */}
        {!exited && tag(lastC.c, lastC.c >= lastC.o ? "#26a69a" : "#ef5350", lastC.c.toFixed(2), "last")}
        {trade?.level != null && !filled && tag(trade.level, "#b45309", trade.level.toFixed(1), "lv")}
        {filled && <>
          {tag(trade.entry, "#475569", trade.entry.toFixed(1), "en")}
          {tag(trade.sl, "#e11d48", trade.sl.toFixed(1), "sl")}
          {trade.tp != null && tag(trade.tp, "#059669", trade.tp.toFixed(1), "tp")}
        </>}

        {(() => {
          const lp = shown.filter((p) => p.live && p.active && p.entry).slice(-1)[0];
          return lp && <>
            {tag(lp.entry.price, "#475569", lp.entry.price.toFixed(1), "len")}
            {!lp.entry.pending && tag(lp.entry.sl, "#e11d48", lp.entry.sl.toFixed(1), "lsl")}
            {lp.tps.filter((q) => q.price != null).map((q, i) => tag(q.price, "#059669", q.price.toFixed(1), `ltp${i}`))}
          </>;
        })()}

        {/* crosshair */}
        {hover && hover.x < plotW && hover.y > padT && hover.y < plotH + padT && !dragging && (
          <g pointerEvents="none">
            <line x1={x(hk)} x2={x(hk)} y1={padT} y2={plotH + padT} stroke="#64748b" strokeDasharray="3 3" />
            <line x1={0} x2={plotW} y1={hover.y} y2={hover.y} stroke="#64748b" strokeDasharray="3 3" />
            <rect x={plotW + 1} y={hover.y - 9} width={padR - 2} height={18} rx={3} fill="#334155" />
            <text x={plotW + padR / 2} y={hover.y + 4} fill="#e2e8f0" fontSize={10} textAnchor="middle">{(hi - ((hover.y - padT) / plotH) * (hi - lo)).toFixed(2)}</text>
          </g>
        )}
      </svg>

      {/* OHLC readout */}
      <div className={`absolute top-1.5 left-2 font-mono text-slate-400 pointer-events-none flex flex-wrap ${small ? "text-[10px] gap-x-2" : "text-[11px] gap-x-3"}`}>
        {!small && <span>{mmdd(hc.t)} {hhmm(hc.t)}</span>}
        <span>O <b className="text-slate-200">{hc.o.toFixed(2)}</b></span>
        <span>H <b className="text-slate-200">{hc.h.toFixed(2)}</b></span>
        <span>L <b className="text-slate-200">{hc.l.toFixed(2)}</b></span>
        <span>C <b className={hc.c >= hc.o ? "text-emerald-400" : "text-rose-400"}>{hc.c.toFixed(2)}</b></span>
      </div>

      {/* zoom and navigation */}
      <div className="absolute left-2 bottom-8 flex gap-1.5" onPointerDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
        <button className={btn} onClick={() => zoomAt(0.7, plotW / 2)} aria-label="Zoom in" title="Zoom in"><ZoomIn size={16} /></button>
        <button className={btn} onClick={() => zoomAt(1.4, plotW / 2)} aria-label="Zoom out" title="Zoom out"><ZoomOut size={16} /></button>
        {focus && <button className={`${btn} text-amber-300`} onClick={goFocus} aria-label="Go to signal" title="Go to the signal"><Crosshair size={16} /></button>}
        <button className={`${btn} ${following ? "text-emerald-400" : ""}`} onClick={() => setView((v) => ({ ...v, right: null }))} aria-label="Latest" title="Jump to the latest candle"><ChevronsRight size={16} /></button>
        <button className={btn} onClick={reset} aria-label="Reset view" title="Reset zoom (or double-click)"><Maximize2 size={14} /></button>
      </div>
    </div>
  );
}
