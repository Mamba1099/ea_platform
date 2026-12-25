import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { RefreshCw, Loader2, ArrowDown, ArrowUp, Radio, Maximize, Minimize } from "lucide-react";
import { getMarket, getParity, getSymbols, saveSignal } from "../api";
import ReplayReport from "../components/ReplayReport";
import { useStore } from "../store";
import { useLive } from "../useLive";
import CandleChart from "../components/CandleChart";
import LivePlans from "../components/LivePlans";
import { TfStrip, EntryChips } from "../components/ContextChips";
import BiasBar from "../components/BiasBar";
import Candidates from "../components/Candidates";
import EarlyRead, { EarlyStrip } from "../components/EarlyRead";

const fmt = (t) => new Date(t * 1000).toISOString().slice(5, 16).replace("T", " ");
const ago = (s) => (s < 3600 ? `${Math.round(s / 60)} min` : s < 172800 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} days`);

const RESULT = {
  win: "text-emerald-400",
  loss: "text-rose-400",
  open: "text-amber-300",
  unknown: "text-slate-400",
  be: "text-slate-300",
  nofill: "text-slate-400",
};
// The score is the SAME simulation the bot trades under (fill model, spread, take-profit ladder, stop management): R is the average per order
const resultText = (e) => (e.result === "win" ? `Win +${e.r}R` : e.result === "loss" ? `Loss ${e.r}R` : e.result === "be" ? "Break-even" : e.result === "nofill" ? (e.watch === "cancelled" || e.watch === "expired" ? "No trade" : "Not filled") : e.result === "unknown" ? "No data after" : "Open / active");

// What the M5 confirmation watch did with a mapped setup: a setup is a place to look, and only counts once it is confirmed
const watchLine = (e) =>
  e.watch === "confirmed" ? (e.not_touched ? `Confirmed on M5 at ${e.confirm_price?.toFixed(2)}, but no candle touched that entry level in time: no trade, no stop` : `Confirmed on M5 (${e.confirm_kind === "choch" ? "structure shift" : e.confirm_kind}) at ${e.confirm_price?.toFixed(2)}, touched, then traded`)
    : e.watch === "watching" ? "Waiting for the M5 confirmation: not traded yet"
      : e.watch_why ? `No trade: ${e.watch_why.replace(/\s*No entry\.$/, "")}`
        : e.watch ? "No trade" : null;

export default function Analysis() {
  const nav = useNavigate();
  const [atStr, setAtStr] = useState(""); // blank = live
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState(null); // entry t
  const [saving, setSaving] = useState(null);
  const [symbols, setSymbols] = useState([]);
  const [full, setFull] = useState(false);
  const [focus, setFocus] = useState(null);
  const [showLevels, setShowLevels] = useState(true);
  const [showExt, setShowExt] = useState(true);
  const [showEarly, setShowEarly] = useState(true);
  const [showFiltered, setShowFiltered] = useState(true);
  const [showCtx, setShowCtx] = useState(false);
  const [parity, setParity] = useState(null);
  const symbol = useStore((s) => s.symbol);

  const at = atStr ? Math.floor(new Date(atStr).getTime() / 1000) : undefined;

  const load = useCallback((quiet = false) => {
    if (!quiet) setBusy(true);
    setErr("");
    return getMarket({ at, symbol })
      .then(setData)
      .catch((e) => { setErr(e.message); setData(null); })
      .finally(() => setBusy(false));
  }, [at, symbol]);

  useEffect(() => { setSel(null); setFocus(null); load(); }, [load]);
  const loadSyms = () => getSymbols().then(setSymbols).catch(() => {});
  useEffect(() => { loadSyms(); }, []);
  useLive(loadSyms, 15000);
  useLive(() => load(true), 15000, !atStr); // a fixed "as of" time never changes; 15 s so a confirmation shows within a candle

  // completed candles + the live forming one (display only, the analysis never uses it)
  const bars = useMemo(() => (data ? (data.forming ? [...data.bars, data.forming] : data.bars) : []), [data]);
  const last = bars.length ? bars[bars.length - 1].idx : 0;
  const ptf = data?.tf;
  const loadParity = useCallback(() => {
    if (!ptf || ptf < 15) { setParity(null); return; }
    getParity(symbol, ptf).then(setParity).catch(() => setParity(null));
  }, [symbol, ptf]);
  useEffect(() => { loadParity(); }, [loadParity]);
  useLive(loadParity, 60000);
  const entry = useMemo(() => data?.entries?.find((e) => e.t === sel) ?? null, [data, sel]);
  const rep = data?.report;
  const found = rep?.active != null ? data.entries[rep.active] : null;

  const pick = (e) => {
    setSel(e.t);
    setFocus({ idx: e.i, key: Date.now() }); // the chart scrolls to that candle
    window.scrollTo?.({ top: 0 });
  };
  const simulate = async (e) => {
    setSaving(e.t);
    try {
      const r = await saveSignal({ entry_t: e.t, at, tf: data.tf, n: data.n, symbol });
      useStore.getState().setSimId(r.id);
      nav("/app/simulate");
    } catch (x) { setErr(x.message); } finally { setSaving(null); }
  };

  // "Show" draws the trade the strategy really took: the REMAPPED entry after the M5 confirmation (the real fill, the stop, the last fixed
  // target), not the mapped signal. A setup that was never confirmed has no trade: only its mapped level is marked.
  const idxAt = (t) => { let r = null; for (const b of bars) { if (b.time <= t) r = b.idx; else break; } return r; };
  const rm = entry?.remap;
  const farTp = rm?.legs?.filter((l) => !l.runner && l.price != null).at(-1)?.price ?? null;
  const trade = entry && (rm
    ? { direction: entry.dir, entry: rm.entry_level ?? rm.fill_price, sl: rm.sl, tp: farTp, fillIdx: idxAt(rm.fill_time ?? rm.time), exitIdx: entry.exit_i, exitPrice: entry.exit_price ?? null,
        r: entry.r, status: entry.result === "open" ? "open" : "closed" }
    : { direction: entry.dir, level: entry.entry, fillIdx: null, status: "open" });
  const stale = data && !atStr && data.age_s > 1800;

  return (
    <div className="p-4 md:p-8 xl:p-10 space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">Analysis</h1>
          <p className="text-sm text-slate-400">What the market is doing, and where the strategy maps entries.</p>
        </div>
        <button onClick={() => load()} disabled={busy} className="flex items-center gap-2 bg-slate-800 border border-slate-700 text-sm px-3 py-2 rounded-lg disabled:opacity-50">
          {busy ? <Loader2 size={16} className="animate-spin" /> : <RefreshCw size={16} />} Refresh
        </button>
      </header>

      {/* pair switch */}
      <div className="flex gap-2">
        {(symbols.length ? symbols : [{ symbol: "BTCUSD.m", label: "Bitcoin" }]).map((s) => (
          <button key={s.symbol} onClick={() => useStore.getState().setSymbol(s.symbol)}
            className={`flex-1 sm:flex-none sm:min-w-44 flex items-center justify-between gap-4 px-4 py-2.5 rounded-xl border text-sm ${symbol === s.symbol ? "bg-blue-600/20 border-blue-500 text-white" : "bg-slate-900 border-slate-800 text-slate-400 hover:border-slate-600"}`}>
            <span className="font-semibold">{s.label}</span>
            {s.price != null && <span className="font-mono text-xs text-slate-400">{s.price.toLocaleString(undefined, { maximumFractionDigits: 2 })}</span>}
          </button>
        ))}
      </div>

      {/* controls */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 bg-slate-900 border border-slate-800 rounded-xl p-3">
        <span className="text-xs font-semibold text-slate-300">M{data?.tf ?? 15} · the strategy timeframe</span>
        <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer">
          <input type="checkbox" checked={showLevels} onChange={(e) => setShowLevels(e.target.checked)} className="accent-amber-500" /> Liquidity levels
        </label>
        <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer" title="A swing counts as external when price closed at least 3 ATR away from it">
          <input type="checkbox" checked={showExt} onChange={(e) => setShowExt(e.target.checked)} className="accent-amber-500" /> External structure
        </label>
        <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer" title="Entries the strategy filters out (for example a buy against the H4 trend). They are drawn hollow and grey and are never traded">
          <input type="checkbox" checked={showFiltered} onChange={(e) => setShowFiltered(e.target.checked)} className="accent-amber-500" /> Filtered entries
        </label>
        <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer" title="Where a turn showed up after each signal (rejection, displacement or engulfing candle), with its own stop. Tracked only: it never places an order and is not part of the strategy">
          <input type="checkbox" checked={showEarly} onChange={(e) => setShowEarly(e.target.checked)} className="accent-violet-500" /> Early read
        </label>
        <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer" title="Session, premium / discount, room to the next liquidity level and trend or choppy. Descriptive only: none of it blocks an entry">
          <input type="checkbox" checked={showCtx} onChange={(e) => setShowCtx(e.target.checked)} className="accent-amber-500" /> Context chips
        </label>
        <label className="flex items-center gap-2 text-xs text-slate-400">As of
          <input type="datetime-local" value={atStr} onChange={(e) => setAtStr(e.target.value)}
            className="bg-slate-950 border border-slate-700 rounded px-2 py-1 text-slate-200" />
        </label>
        {atStr
          ? <button onClick={() => setAtStr("")} className="flex items-center gap-1 text-xs text-blue-400"><Radio size={14} /> Back to live</button>
          : <span className="flex items-center gap-1 text-xs text-emerald-400"><Radio size={14} /> Live (updates every 30 s)</span>}
      </div>

      {err && <p className="text-sm text-rose-400 bg-rose-500/10 border border-rose-700 rounded-lg p-3">{err}</p>}
      {stale && <p className="text-sm text-amber-300 bg-amber-500/10 border border-amber-700 rounded-lg p-3">The latest MT5 candle is {ago(data.age_s)} old, so this reads past data. Check that the EA and the backend are running.</p>}
      {busy && !data && <p className="text-sm text-slate-500 flex items-center gap-2"><Loader2 size={16} className="animate-spin" /> Reading the market...</p>}

      {data && (
        <div className="grid gap-4 xl:grid-cols-3 2xl:gap-6 xl:items-start">
          {/* chart + entries */}
          <div className="xl:col-span-2 xl:col-start-1 xl:row-start-1 space-y-3 min-w-0">
            <BiasBar bar={data.bias_bar} />
            <div className={full ? "fixed inset-0 z-60 bg-slate-950 flex flex-col pb-safe" : "rounded-xl overflow-hidden border border-slate-800 bg-slate-950"}>
              <div className="flex items-center justify-between gap-2 px-3 py-2 border-b border-slate-800 text-xs text-slate-400">
                <span><b className="text-slate-200">{data.symbol.replace(".m", "")}</b> · {data.tf === 60 ? "H1" : `M${data.tf}`} · {data.bars.length} candles · scroll to zoom, drag to move</span>
                {parity?.checked > 0 && (
                  <span title={parity.n_different ? `${parity.n_different} candles differ from MT5, e.g. ${JSON.stringify(parity.different?.[0])}` : `The last ${parity.checked} ${data.tf === 60 ? "H1" : `M${data.tf}`} candles are identical to the ones MT5 reported`}
                    className={`hidden sm:inline text-[11px] font-semibold px-2 py-0.5 rounded-full ${parity.n_different || parity.missing_on_site ? "bg-amber-500/15 text-amber-300" : "bg-emerald-500/15 text-emerald-400"}`}>
                    {parity.n_different || parity.missing_on_site ? `${parity.n_different + parity.missing_on_site} differ from MT5` : `✓ Matches MT5 (${parity.checked})`}
                  </span>
                )}
                <button onClick={() => setFull((v) => !v)} className="flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-slate-700 text-slate-300 hover:bg-slate-800">
                  {full ? <><Minimize size={14} /> Exit</> : <><Maximize size={14} /> Full screen</>}
                </button>
              </div>
              <div className={full ? "flex-1 min-h-0" : "h-[60dvh] min-h-90 md:h-[64dvh] md:min-h-115"}>
                <CandleChart bars={bars} upto={last} tf={data.tf} trade={trade} structure={data.structure} entries={data.entries} candidates={data.candidates} plans={data.plans} focus={focus} levels={showLevels ? data.context?.levels : null} showExt={showExt} showEarly={showEarly} showFiltered={showFiltered} />
              </div>
            </div>
            <p className="text-[11px] text-slate-500 leading-relaxed">
              <b className="text-emerald-400">HH / HL</b> and <b className="text-rose-400">LH / LL</b> are swings; a grey dot is a swing with no break of structure before it.{" "}
              <b className="text-sky-400">Dashed BOS</b> = close through a swing in the trend direction, <b className="text-fuchsia-400">solid MSS</b> = close through the protected level against the trend.
              Solid arrows are the strategy entries; hollow dashed arrows are internal candidates (tracked only, not traded).
            </p>
            {showEarly && <EarlyStrip summary={data.early} />}
            <Candidates list={data.candidates} onShow={(c) => { setFocus({ idx: c.i, key: Date.now() }); window.scrollTo?.({ top: 0 }); }} />
          </div>

          {/* report */}
          <div className="xl:col-start-3 xl:row-start-1 xl:row-span-2 space-y-3">
            <LivePlans plans={data.plans} onShow={(p) => setFocus({ t: p.mapped_t, key: Date.now() })} />
            <div className="rounded-xl border border-slate-700 bg-slate-800 p-4">
              <p className="text-[11px] uppercase tracking-wide text-slate-500">Market report · {data.symbol} · broker time</p>
              <h2 className={`text-lg font-bold mt-1 ${data.structure.bias === "bullish" ? "text-emerald-400" : data.structure.bias === "bearish" ? "text-rose-400" : "text-slate-200"}`}>{rep.headline}</h2>
              <TfStrip htf={data.htf} />
              <ul className="mt-3 space-y-2 text-sm text-slate-300 list-disc pl-4 marker:text-slate-600">
                {rep.points.map((p, i) => <li key={i}>{p}</li>)}
              </ul>
            </div>
            <div className={`rounded-xl border p-4 ${found ? (found.side === "sell" ? "border-rose-600 bg-rose-500/10" : "border-emerald-600 bg-emerald-500/10") : "border-slate-700 bg-slate-800"}`}>
              <p className="text-[11px] uppercase tracking-wide text-slate-500">Strategy entry</p>
              <p className="text-sm font-semibold mt-1">{rep.entry_status}</p>
              {found && (
                <div className="mt-3 flex flex-wrap gap-2">
                  <button onClick={() => pick(found)} className="text-xs border border-slate-600 rounded-lg px-3 py-2">Show on chart</button>
                  <button disabled={saving === found.t} onClick={() => simulate(found)} className="text-xs bg-blue-600 text-white rounded-lg px-3 py-2 disabled:opacity-50">
                    {saving === found.t ? "Saving..." : "Save signal & simulate"}
                  </button>
                </div>
              )}
            </div>
          </div>

          {/* entries */}
          <div className="xl:col-span-2 xl:col-start-1 xl:row-start-2 space-y-3 min-w-0">
            <ReplayReport profile="main" label="strategy" />
            <h2 className="text-sm font-semibold pt-1">Mapped entries ({data.entries.length})</h2>
            {data.summary?.all?.settled > 0 && (
              <p className="text-[11px] text-slate-400 bg-slate-900 border border-slate-800 rounded-lg px-3 py-2">
                Played out in this window: all {data.summary.all.settled} settled entries {data.summary.all.avg_r > 0 ? "+" : ""}{data.summary.all.avg_r}R on average ({data.summary.all.wins} wins, {data.summary.all.losses} losses
                {data.summary.all.be ? `, ${data.summary.all.be} break-even` : ""}); the {data.summary.passing.settled} that passed the filters (H4 trend agrees, enough room) {data.summary.passing.avg_r > 0 ? "+" : ""}{data.summary.passing.avg_r ?? 0}R. Filtered entries are dimmed below but still played out, so you can see what the filter did.
              </p>
            )}
            {!data.entries.length && <p className="text-sm text-slate-500">The strategy found no entry in this window.</p>}
            <div className="grid gap-2 sm:grid-cols-2">
              {[...data.entries].reverse().map((e) => (
                <div key={e.t} className={`rounded-xl border p-3 text-sm bg-slate-800 ${sel === e.t ? "border-blue-500" : "border-slate-700"} ${e.blocked ? "opacity-70" : ""}`}>
                  <div className="flex items-center justify-between gap-2">
                    <span className={`flex items-center gap-1 font-semibold ${e.side === "sell" ? "text-rose-400" : "text-emerald-400"}`}>
                      {e.side === "sell" ? <ArrowDown size={16} /> : <ArrowUp size={16} />}{e.side.toUpperCase()}
                      <span className="text-[11px] font-normal text-slate-400 ml-1">{e.type === "shift" ? "shift" : "continuation"}</span>
                    </span>
                    <span className={`text-xs font-semibold ${RESULT[e.result]}`}>{resultText(e)}</span>
                  </div>
                  <p className="text-xs text-slate-400 mt-1">{fmt(e.t)} · pullback {Math.round(e.depth * 100)}% of leg</p>
                  {watchLine(e) && <p className={`text-[11px] mt-1 ${e.watch === "confirmed" ? "text-sky-300" : e.watch === "watching" ? "text-amber-300" : "text-slate-400"}`}>{watchLine(e)}</p>}
                  <EntryChips ctx={showCtx ? e.context : null} />
                  <div className="flex flex-wrap gap-1 mt-1.5 text-[11px]">
                    <span className="px-1.5 py-0.5 rounded bg-slate-700 text-slate-200">{e.side === "sell" ? "Lower high validated by an external break" : "Higher low validated by an external break"}</span>
                    {e.htf && <span className={`px-1.5 py-0.5 rounded ${e.htf.agree ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>{({ 15: "M15", 30: "M30", 60: "H1", 240: "H4" })[e.htf.tf]} {e.htf.bias === "none" ? "no trend" : e.htf.bias}</span>}
                    {e.target_r != null && <span className="px-1.5 py-0.5 rounded bg-slate-700 text-slate-200">target {e.target_r}R</span>}
                  </div>
                  {e.blocked && <p className="text-[11px] text-amber-300 mt-1">Filtered: {e.blocked_why}</p>}
                  {showEarly && !e.blocked && <EarlyRead early={e.early} side={e.side} />}
                  {e.remap ? (
                    <div className="mt-2 text-xs rounded-lg border border-sky-900/60 bg-sky-500/5 p-2">
                      <p className="text-[11px] text-slate-400">Mapped at {e.entry.toFixed(2)} and waited (no stop while waiting). Remapped after the M5 confirmation, with the stop set from the new entry just beyond the pullback extreme, and played out from here:</p>
                      <div className="grid grid-cols-3 gap-2 mt-1.5">
                        <div><p className="text-slate-500">Entry (touched)</p><p className="font-semibold">{(e.remap.entry_level ?? e.remap.fill_price).toFixed(2)}</p>{e.side === "buy" && e.remap.spread ? <p className="text-[10px] text-slate-500">+ {e.remap.spread.toFixed(2)} spread</p> : null}</div>
                        <div><p className="text-slate-500">Stop</p><p className="font-semibold">{e.remap.sl.toFixed(2)}</p></div>
                        <div><p className="text-slate-500">Risk (1R)</p><p className="font-semibold">{e.remap.risk.toFixed(2)}</p></div>
                      </div>
                      <ul className="mt-1.5 space-y-0.5 text-[11px] text-slate-400">
                        {e.remap.legs.map((l, i) => (
                          <li key={i}>{l.runner ? "Runner (trailing)" : `${l.r}R target ${l.price?.toFixed(2)}`}{" "}
                            <span className={l.exit_r > 0 ? "text-emerald-400" : l.exit_r < 0 ? "text-rose-400" : "text-slate-300"}>{l.exit_r != null ? `→ ${l.exit_r > 0 ? "+" : ""}${l.exit_r}R` : "→ still open"}</span></li>
                        ))}
                      </ul>
                    </div>
                  ) : (
                    <div className="mt-2">
                      <p className="text-[11px] text-slate-500">{e.watch === "watching" ? "Mapped levels, waiting for the confirmation" : e.watch ? "Mapped levels (never traded)" : "Mapped levels"}</p>
                      <div className="grid grid-cols-3 gap-2 mt-1 text-xs">
                        <div><p className="text-slate-500">Entry zone</p><p className="font-semibold">{e.entry.toFixed(2)}</p></div>
                        <div><p className="text-slate-500">Stop</p><p className="font-semibold text-slate-400">set at entry</p></div>
                        <div><p className="text-slate-500">Previous extreme</p><p className="font-semibold">{e.tp.toFixed(2)}</p></div>
                      </div>
                    </div>
                  )}
                  <div className="flex gap-2 mt-3">
                    <button onClick={() => pick(e)} className="flex-1 text-xs border border-slate-600 rounded-lg py-1.5">Show</button>
                    <button disabled={saving === e.t} onClick={() => simulate(e)} className="flex-1 text-xs bg-blue-600 text-white rounded-lg py-1.5 disabled:opacity-50">
                      {saving === e.t ? "Saving..." : "Simulate"}
                    </button>
                  </div>
                </div>
              ))}
            </div>
            <p className="text-[11px] text-slate-500">The results above are the strategy played out on M5 candles with spread: a mapped setup has no stop while it waits, and only when a candle touches the new entry level (where the confirming M5 candle closed) does the trade, and its stop, start (set from the new entry, checked before the target). A setup that never confirms is "No trade" (0R). "Simulate" saves the signal and replays the same thing step by step; that one is recorded in History.</p>
          </div>
        </div>
      )}
    </div>
  );
}
