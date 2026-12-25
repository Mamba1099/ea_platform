import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { Hourglass, Play, Pause, RotateCcw, SkipForward, StepBack, StepForward, Lock, Loader2, Maximize2, Minimize2, ArrowDown, ArrowUp } from "lucide-react";
import { getAnalyses, getSimCfg, simulate } from "../api";
import { useStore } from "../store";
import { useLive } from "../useLive";
import { metrics, story, clock } from "../simMetrics";
import Terminal from "../components/Terminal";
import CandleChart from "../components/CandleChart";
import StructureCard from "../components/StructureCard.jsx";
import { EntryChips } from "../components/ContextChips";
import SignalStrip from "../components/sim/SignalStrip";
import TradeLadder from "../components/sim/TradeLadder";
import Timeline from "../components/sim/Timeline";
import Journey from "../components/sim/Journey";
import MappedRecords from "../components/MappedRecords";

const TFS = [["M5", 5], ["M15", 15], ["M30", 30], ["H1", 60]];
const SPEEDS = [[1200, "0.5x"], [600, "1x"], [200, "3x"], [60, "10x"]];
const sgn = (v, d = 2) => `${v > 0 ? "+" : ""}${v.toFixed(d)}`;

const Stat = ({ label, value, tone = "text-slate-100", sub }) => (
  <div className="bg-slate-900 border border-slate-800 rounded-xl p-3 min-w-0">
    <p className="text-[11px] text-slate-500">{label}</p>
    <p className={`text-lg font-bold leading-tight ${tone}`}>{value}</p>
    {sub && <p className="text-[11px] text-slate-500">{sub}</p>}
  </div>
);

export default function SimulateScreen() {
  const simId = useStore((s) => s.simId);
  const setSimId = useStore((s) => s.setSimId);
  const [list, setList] = useState([]);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [upto, setUpto] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(600);
  const [tf, setTf] = useState(5);
  const [fs, setFs] = useState(false);
  const [showSt, setShowSt] = useState(true);
  const [tab, setTab] = useState("timeline");
  const [off, setOff] = useState(0);

  const loadList = () => getAnalyses().then((a) => setList(a.filter((x) => x.signal))).catch((e) => setErr(e.message));
  useEffect(() => { loadList(); getSimCfg().then((c) => setOff(Number(c.broker_offset_now_h ?? c.broker_offset_h) || 0)).catch(() => {}); }, []);
  useLive(loadList, 15000); // new signals and closed trades show up without leaving the page

  useEffect(() => {
    if (!simId) return;
    let alive = true;
    setBusy(true); setErr(""); setRes(null); setPlaying(false);
    simulate(simId)
      .then((r) => { if (!alive) return; setRes(r); setUpto(r.plan?.signal_idx ?? (r.bars?.some((b) => b.idx < 0) ? -1 : (r.bars?.[0]?.idx ?? 0))); setPlaying(r.status !== "waiting"); })
      .catch((e) => alive && setErr(e.message))
      .finally(() => alive && setBusy(false));
    return () => { alive = false; };
  }, [simId]);

  // A trade that is still running keeps itself current: new closed candles are pulled in every 10 s, and when you
  // are watching the latest candle the view follows it, like a live chart. A closed trade never changes.
  const running = !!res && !res.locked && res.status !== "closed" && res.status !== "no_fill";
  const refresh = () => {
    if (!simId || !running) return;
    simulate(simId).then((r) => {
      setRes((old) => {
        const oldLast = old?.bars?.length ? old.bars[old.bars.length - 1].idx : 0;
        setUpto((u) => (u >= oldLast ? (r.bars?.length ? r.bars[r.bars.length - 1].idx : u) : u));
        return r;
      });
    }).catch(() => {});
  };
  useLive(refresh, 10000, running);

  const last = res?.bars?.length ? res.bars[res.bars.length - 1].idx : 0;
  const plan = res?.plan;
  const first = res?.bars?.length ? (plan?.signal_idx != null ? Math.max(res.bars[0].idx, plan.signal_idx - 10) : res.bars[0].idx) : 0;
  const done = !!res && upto >= last;

  useEffect(() => {
    if (!playing) return;
    if (upto >= last) { setPlaying(false); return; }
    const t = setTimeout(() => setUpto((u) => u + 1), speed);
    return () => clearTimeout(t);
  }, [playing, upto, last, speed]);

  // keyboard: space = play/pause, arrows = step, Esc = leave full screen
  useEffect(() => {
    const onKey = (e) => {
      if (/INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
      if (e.key === "Escape") setFs(false);
      else if (!res?.bars?.length) return;
      else if (e.key === " ") { e.preventDefault(); setPlaying((p) => !p); }
      else if (e.key === "ArrowRight") { setPlaying(false); setUpto((u) => Math.min(last, u + 1)); }
      else if (e.key === "ArrowLeft") { setPlaying(false); setUpto((u) => Math.max(first, u - 1)); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [res, first, last]);

  const m = useMemo(() => metrics(res, upto), [res, upto]);
  const stepNow = useMemo(() => plan?.steps?.filter((s) => s.idx <= upto).at(-1), [plan, upto]);
  // the forming candle is drawn only when the replay is at the head (display only, it never decides the trade)
  const chartBars = useMemo(() => (res?.forming ? [...res.bars, res.forming] : res?.bars), [res]);
  const chartUpto = res?.forming && upto >= last ? res.forming.idx : upto;
  const events = useMemo(() => (res?.events ?? []).filter((e) => e.i <= upto), [res, upto]);
  const lines = useMemo(() => events.map((e) => ({ t: clock(e.t).slice(6), msg: e.msg })), [events]);
  const t0 = res?.events?.[0]?.t;
  // the stop the trade has at the replay position: it moves to breakeven and then trails behind price
  const slNow = useMemo(() => {
    const path = res?.sl_path;
    if (!path?.length) return res?.sl;
    let v = path[0].sl;
    for (const p of path) if (p.idx <= upto) v = p.sl;
    return v;
  }, [res, upto]);
  const trade = useMemo(() => res && {
    direction: res.direction, level: plan ? null : res.level, tps: plan?.tps, entry: res.fill_bid ?? res.entry, sl: slNow ?? res.sl, sl0: res.sl, tp: res.tp,
    fillIdx: res.fill_idx, exitIdx: res.exit_idx, exitPrice: res.exit_price, r: res.r, status: res.status,
  }, [res, slNow, plan]);

  const sell = res?.direction === "Reversal Down";
  const win = res?.outcome === "Win";
  const flat = res?.outcome === "Break-even";

  // ---- hero: what the trade is, and what it is doing right now
  let big = "Waiting", bigTone = "text-amber-300", label = "Order", sub = "";
  if (res && m) {
    if (done && res.status === "closed") { big = `${sgn(res.r, 1)}R`; bigTone = win ? "text-emerald-400" : flat ? "text-slate-300" : "text-rose-400"; label = `Final · ${res.outcome}`; sub = `Held ${res.bars_held * 5} min`; }
    else if (done && res.status === "no_fill") { big = "No fill"; bigTone = "text-slate-300"; label = "Final"; sub = "0R, not counted"; }
    else if (m.filled) { big = `${sgn(m.r)}R`; bigTone = m.r >= 0 ? "text-emerald-400" : "text-rose-400"; label = done ? "Open at end of data" : "Live"; sub = `${m.minutes} min in trade`; }
    else { big = "Waiting"; label = "Order"; sub = m.gap != null ? `Limit ${res.level} · ${m.gap.toFixed(2)} away` : `Limit ${res.level}`; }
  }
  const heroTone = done && res?.status === "closed" ? (win ? "border-emerald-600 bg-emerald-500/10" : flat ? "border-slate-600 bg-slate-700/30" : "border-rose-600 bg-rose-500/10") : m?.filled ? "border-blue-600/60 bg-blue-500/5" : "border-slate-700 bg-slate-800";

  const marks = res && last > first ? [res.fill_idx != null && ["Fill", res.fill_idx, "bg-blue-400"], res.exit_idx != null && res.status === "closed" && ["Exit", res.exit_idx, win ? "bg-emerald-400" : flat ? "bg-slate-400" : "bg-rose-400"], plan?.signal_idx != null ? ["Mapped", plan.signal_idx, "bg-amber-400"] : ["Signal", 0, "bg-slate-400"], plan?.confirm && ["Confirmed", plan.confirm.idx, "bg-sky-400"]].filter(Boolean) : [];

  const controls = res?.bars?.length > 0 && (
    <div className="bg-slate-900 border-t border-slate-800 px-3 pt-3 pb-2.5 space-y-2">
      <div className="flex items-center gap-2">
        <button onClick={() => { setPlaying(false); setUpto((u) => Math.max(first, u - 1)); }} title="Step back (←)" className="p-2 text-slate-400 hover:text-white"><StepBack size={18} /></button>
        <button onClick={() => (done ? (setUpto(first), setPlaying(true)) : setPlaying(!playing))} title="Play / pause (space)"
          className="w-11 h-11 rounded-full bg-blue-600 hover:bg-blue-500 flex items-center justify-center flex-none shadow-lg shadow-blue-900/40">
          {done ? <RotateCcw size={18} /> : playing ? <Pause size={18} /> : <Play size={18} className="ml-0.5" />}
        </button>
        <button onClick={() => { setPlaying(false); setUpto((u) => Math.min(last, u + 1)); }} title="Step forward (→)" className="p-2 text-slate-400 hover:text-white"><StepForward size={18} /></button>
        <div className="flex-1 min-w-0 relative pt-1 pb-3">
          <input type="range" min={first} max={last} value={upto} onChange={(e) => { setPlaying(false); setUpto(Number(e.target.value)); }} className="w-full block" />
          <div className="absolute inset-x-0 bottom-0 h-2 pointer-events-none">
            {marks.map(([name, idx, c]) => (
              <span key={name} title={name} className={`absolute top-0 w-1.5 h-2 -ml-[3px] rounded-sm ${c}`} style={{ left: `${((idx - first) / (last - first)) * 100}%` }} />
            ))}
          </div>
        </div>
        <button onClick={() => { setPlaying(false); setUpto(last); }} title="Skip to end" className="p-2 text-slate-400 hover:text-white"><SkipForward size={18} /></button>
      </div>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] text-slate-500 truncate">{m?.cur ? `Candle ${clock(m.cur.time)} · O ${m.cur.open} H ${m.cur.high} L ${m.cur.low} C ${m.cur.close}` : "Before the signal"}</span>
        <div className="flex rounded-lg border border-slate-700 overflow-hidden flex-none">
          {SPEEDS.map(([v, l]) => (
            <button key={v} onClick={() => setSpeed(v)} className={`px-2.5 py-1 text-xs ${speed === v ? "bg-slate-700 text-white" : "text-slate-400 hover:bg-slate-800"}`}>{l}</button>
          ))}
        </div>
      </div>
    </div>
  );

  const chartCard = res?.bars?.length > 0 && (
    <div className={fs ? "fixed inset-0 z-[100] bg-slate-950 flex flex-col pb-safe" : "rounded-2xl overflow-hidden border border-slate-800 bg-slate-950 flex flex-col"}>
      <div className="flex items-center justify-between gap-2 px-3 py-2 border-b border-slate-800">
        <div className="flex items-center gap-1">
          {TFS.map(([l, v]) => (
            <button key={l} onClick={() => setTf(v)} className={`px-2.5 py-1 rounded text-xs font-semibold ${tf === v ? "bg-blue-600 text-white" : "text-slate-400 hover:bg-slate-800"}`}>{l}</button>
          ))}
        </div>
        {m?.filled
          ? <span className={`text-xs font-bold px-2 py-1 rounded-md ${m.r >= 0 ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"}`}>{sell ? "SELL" : "BUY"} {sgn(m.r)}R</span>
          : <span className="hidden sm:block text-xs text-slate-500 truncate">{res.symbol} · scroll to zoom, drag to move · broker time · {res.entry_model === "confirmed" ? `${sell ? "SELL" : "BUY"} entry level, no trade or stop until a candle touches it` : `${sell ? "SELL" : "BUY"} limit ${res.level}`}</span>}
        <div className="flex items-center gap-1">
          {running && <span title="Following MT5: new candles are pulled in every 10 seconds" className="flex items-center gap-1 text-[11px] font-bold text-emerald-400 px-1.5"><span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />LIVE</span>}
          {res.structure && (
            <button onClick={() => setShowSt(!showSt)} title="Show market structure (swings, BOS, MSS)"
              className={`px-2.5 py-1 rounded text-xs font-semibold ${showSt ? "bg-fuchsia-600 text-white" : "text-slate-400 hover:bg-slate-800"}`}>Structure</button>
          )}
          <button onClick={() => setFs(!fs)} title={fs ? "Exit full screen (Esc)" : "Full screen"} className="text-slate-300 p-1.5 rounded hover:bg-slate-800">
            {fs ? <Minimize2 size={18} /> : <Maximize2 size={18} />}
          </button>
        </div>
      </div>
      <div className={fs ? "flex-1 min-h-0" : "h-[58dvh] min-h-[360px] md:h-[68dvh] md:min-h-[480px]"}>
        <CandleChart bars={chartBars} upto={chartUpto} tf={tf} trade={trade} structure={showSt ? res.structure : null} plan={plan} focus={{ idx: plan?.signal_idx ?? 0, key: `${simId}-${res.analysis_id}` }} trackHead />
      </div>
      {controls}
      {fs && <Terminal lines={lines} className="h-28 !rounded-none !border-0 !border-t" />}
    </div>
  );

  const TABS = [["timeline", "Timeline"], ["terminal", "Terminal"], ["setup", "Setup"]];

  return (
    <div className="p-4 md:p-8 xl:p-10 space-y-5">
      <header>
        <h1 className="text-2xl font-bold">Simulate</h1>
        <p className="text-sm text-slate-400">Replay a saved signal on real MT5 bars, from the order to the exit. Times are broker time, like the chart.</p>
      </header>

      <SignalStrip list={list} value={simId} onPick={setSimId} off={off} />

      {!simId && (
        <div className="text-center bg-slate-800 border border-slate-700 rounded-2xl p-8">
          <p className="text-slate-300">{list.length ? "Pick a signal above to replay it." : "No signals saved yet."}</p>
          {!list.length && <Link to="/app/analysis" className="inline-block mt-3 text-sm bg-blue-600 text-white rounded-lg px-4 py-2">Open Analysis to map entries</Link>}
        </div>
      )}
      {busy && <p className="flex items-center gap-2 text-sm text-slate-300"><Loader2 className="animate-spin" size={16} /> Replaying bars…</p>}
      {err && <p className="text-sm text-rose-400 bg-rose-500/10 rounded-lg p-3">{err}</p>}
      {res?.status === "waiting" && <p className="text-sm text-amber-300 bg-amber-500/10 rounded-lg p-3">{res.reason}. {res.watch ? "This page updates by itself." : "Once the EA syncs candles after that time, reopen this tab."}</p>}

      {res?.bars?.length > 0 && m && (
        <>
          {/* trade banner */}
          <div className={`rounded-2xl border p-3 md:p-4 ${heroTone}`}>
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className={`inline-flex items-center gap-1 text-sm font-bold px-2 py-0.5 rounded-md ${sell ? "bg-rose-500/15 text-rose-400" : "bg-emerald-500/15 text-emerald-400"}`}>
                    {sell ? <ArrowDown size={14} /> : <ArrowUp size={14} />}{sell ? "SELL" : "BUY"}
                  </span>
                  <span className="text-xs text-slate-400">#{simId} · {res.symbol}{t0 ? ` · signal ${clock(t0).slice(0, 11)}` : ""}</span>
                  {res.locked && <span className="inline-flex items-center gap-1 text-[11px] text-slate-400"><Lock size={11} /> locked in record</span>}
                </div>
                <h2 className="text-base md:text-lg font-bold mt-1.5 leading-snug">{res.setup ?? (sell ? "Sell setup" : "Buy setup")}</h2>
                <EntryChips ctx={res.context} />
              </div>
              <div className="text-right flex-none">
                <p className="text-[11px] uppercase tracking-wide text-slate-500">{label}</p>
                <p className={`text-3xl md:text-4xl font-bold leading-none mt-1 tabular-nums ${bigTone}`}>{big}</p>
                <p className="text-xs text-slate-400 mt-1">{sub}</p>
              </div>
            </div>
            <p className="text-[13px] md:text-sm text-slate-300 mt-3 border-t border-white/5 pt-2.5 md:pt-3">
              {done ? story(res) : m.filled ? `${sell ? "Sell" : "Buy"} entry touched at ${res.fill_bid ?? res.entry}: the trade and its stop start here. Press play to watch it run, or drag the slider.` : res.watch ? `${sell ? "Sell" : "Buy"} confirmed. Waiting for a candle to touch the entry level: no trade and no stop until it does.` : `${sell ? "Sell" : "Buy"} limit placed at ${res.level}. Watching for price to come back to it.`}
            </p>
            {res.watch && (
              <div className="mt-2 text-[12px] text-slate-400 flex flex-wrap items-center gap-x-3 gap-y-1">
                <span className="inline-flex items-center gap-1 font-semibold text-sky-300"><Hourglass size={12} /> Confirmation entry</span>
                <span>mapped {res.watch.mapped_entry?.toFixed(2)}</span>
                {res.watch.kind && <span>{{ choch: "structure shift", rejection: "rejection candle", displacement: "displacement candle", engulf: "engulfing candle" }[res.watch.kind] ?? res.watch.kind} at {res.watch.conf_price?.toFixed(2)}, {res.watch.wait_min} min after the signal</span>}
                {!res.watch.kind && <span className="capitalize">{res.watch.status}</span>}
              </div>
            )}
          </div>

          <div className="grid gap-4 lg:grid-cols-3 2xl:grid-cols-4 2xl:gap-6 lg:items-start">
            <div className="min-w-0 lg:col-span-2 2xl:col-span-3 lg:col-start-1 lg:row-start-1">
              {/* chart card: normal, or full-screen overlay (portal so no ancestor can clip it) */}
              {fs ? createPortal(chartCard, document.body) : chartCard}
            </div>

            {/* live trade panel */}
            <div className="min-w-0 space-y-3 lg:col-start-3 2xl:col-start-4 lg:row-start-1 lg:row-span-2">
              {res.filtered && (
                <div className="rounded-2xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
                  <p className="font-semibold">The strategy filters this entry out</p>
                  <p className="mt-0.5 text-amber-200/80">{res.filtered.replace(/^./, (c) => c.toUpperCase())}. The bot would not trade it: this replay only shows what would have happened.</p>
                </div>
              )}
              <Journey res={res} upto={upto} onJump={(i) => { setPlaying(false); setUpto(i); }} />
              <div className="rounded-2xl border border-slate-800 bg-slate-800/60 p-4">
                <h3 className="text-sm font-semibold mb-3">{m.filled ? "Live trade" : plan ? "Waiting for the entry" : "Order"}</h3>
                {m.filled ? (
                  <>
                    <TradeLadder res={res} m={m} />
                    <div className="grid grid-cols-2 gap-2 mt-4">
                      <Stat label="Price now" value={m.price?.toFixed(2)} sub={`${sgn(m.sell ? res.entry - m.price : m.price - res.entry)} pts`} />
                      <Stat label={done ? "Result" : "Floating"} value={`${sgn(m.r)}R`} tone={m.r >= 0 ? "text-emerald-400" : "text-rose-400"} />
                      <Stat label="Best so far" value={`+${m.mfe.toFixed(2)}R`} tone="text-emerald-400" sub="max profit" />
                      <Stat label="Worst so far" value={`-${m.mae.toFixed(2)}R`} tone={m.mae >= 0.75 ? "text-rose-400" : "text-amber-300"} sub="max drawdown" />
                    </div>
                    {res.legs?.length > 1 && (
                      <div className="mt-3 rounded-lg border border-slate-700 p-2.5">
                        <p className="text-[11px] uppercase tracking-wide text-slate-500 mb-1.5">Orders per signal (as the bot sends them)</p>
                        <ul className="space-y-1">
                          {res.legs.map((l, i) => {
                            const hit = l.exit_idx != null && l.exit_idx <= upto;
                            return (
                              <li key={i} className="flex justify-between text-xs">
                                <span className="text-slate-300">{l.runner ? "Runner (no target)" : `TP ${l.r_target}R · ${l.tp}`}</span>
                                <span className={hit ? (l.outcome === "Win" ? "text-emerald-400" : "text-rose-400") : "text-slate-500"}>{hit ? `${l.outcome} ${sgn(l.r, 1)}R` : "open"}</span>
                              </li>
                            );
                          })}
                        </ul>
                        {done && res.total_r != null && <p className="text-xs text-slate-400 mt-2">All orders together: <b className={res.total_r >= 0 ? "text-emerald-400" : "text-rose-400"}>{sgn(res.total_r, 1)}R</b></p>}
                      </div>
                    )}
                  </>
                ) : plan ? (
                  <div className="space-y-2 text-sm">
                    <div className="grid grid-cols-2 gap-2">
                      <Stat label="Mapped entry" value={plan.mapped.entry} sub="no stop until the entry" />
                      <Stat label={`Close ${sell ? "below" : "above"}`} value={stepNow ? stepNow.level : "-"} tone="text-sky-300" sub={stepNow ? `${Math.max(stepNow.gap, 0).toFixed(2)} ATR away` : "after the first candle"} />
                    </div>
                    <p className="text-xs text-slate-400">
                      {upto < plan.signal_idx ? "Before the signal." : plan.end && upto >= plan.end.idx ? `${plan.end.status === "cancelled" ? "Cancelled" : "Expired"}: no trade. Step on to see why.` : "Watching the next candles for the confirmation. Nothing is traded until it forms."}
                    </p>
                  </div>
                ) : (
                  <div className="space-y-2 text-sm">
                    <div className="grid grid-cols-2 gap-2">
                      <Stat label={`${sell ? "Sell" : "Buy"} limit`} value={res.level} />
                      <Stat label="Price now" value={m.price?.toFixed(2) ?? "-"} sub={m.gap != null ? `${m.gap.toFixed(2)} pts away` : ""} />
                    </div>
                    <p className="text-xs text-slate-400">Waiting {m.waited} candle{m.waited === 1 ? "" : "s"} for price to return. {sell ? "Sells" : "Buys"} {sell ? "fill at the bid" : "pay the ask (bid + spread)"}.</p>
                  </div>
                )}
              </div>

              {m.filled && (
                <div className="grid grid-cols-3 gap-2">
                  <Stat label="Entry" value={res.entry} />
                  <Stat label="Stop" value={res.sl} tone="text-rose-400" sub={`${m.risk.toFixed(2)} pts`} />
                  <Stat label="Target" value={res.tp ?? "Runner"} tone="text-emerald-400" sub={res.tp != null ? `1 : ${(m.reward / m.risk).toFixed(1)}` : "stop-managed"} />
                </div>
              )}
            </div>

            {/* details */}
            <div className="min-w-0 lg:col-span-2 2xl:col-span-3 lg:col-start-1 lg:row-start-2">
              <div className="flex gap-1 mb-2 border-b border-slate-800">
                {TABS.map(([k, l]) => (
                  <button key={k} onClick={() => setTab(k)}
                    className={`px-4 py-2 text-sm -mb-px border-b-2 ${tab === k ? "border-blue-500 text-white font-semibold" : "border-transparent text-slate-400 hover:text-slate-200"}`}>
                    {l}{k === "timeline" && events.length ? <span className="ml-1.5 text-[11px] text-slate-500">{events.length}</span> : null}
                  </button>
                ))}
              </div>
              {tab === "timeline" && <Timeline events={events} t0={t0} className="h-64 lg:h-80" />}
              {tab === "terminal" && <Terminal lines={lines} className="h-64 lg:h-80" />}
              {tab === "setup" && (
                <div className="space-y-3">
                  {res.params && (
                    <p className="text-xs text-slate-300 bg-slate-900 border border-slate-800 rounded-lg px-3 py-2 leading-relaxed">
                      The strategy: {res.params.tps?.length} orders at {res.params.tps?.map((x) => (x === 0 ? "runner" : `${Number(x).toFixed(2).replace(/\.?0+$/, "")}R`)).join(", ")}.
                      Stop to breakeven at {res.params.be_r}R, then trailing {res.params.trail_r}R behind from {res.params.trail_start_r}R. The stop is checked before the target on every candle.
                    </p>
                  )}
                  {res.structure ? <StructureCard st={res.structure} /> : <p className="text-sm text-slate-500">This older signal has no structure snapshot.</p>}
                  <p className="text-xs text-slate-500 leading-relaxed">
                    {res.entry_model === "confirmed" ? "The new entry is the price where the confirming M5 candle closed. Nothing exists until a candle touches that price (up to 60 minutes): no trade and no stop. If nothing touches it, or price runs a full R away first, there is no fill (0R)." : "The order is a limit and fills when the MT5 price returns to it; it is cancelled if price runs away without touching it."} The stop never moves.
                    Buys pay the ask, so the spread is included. If stop and target are touched in the same candle, the stop counts first.
                    Shortcuts: space plays or pauses, the arrow keys step one candle.
                  </p>
                </div>
              )}
            </div>
          </div>
        </>
      )}

      <MappedRecords off={off} onOpen={(id) => { loadList(); setSimId(id); window.scrollTo({ top: 0, behavior: "smooth" }); }} />
    </div>
  );
}
