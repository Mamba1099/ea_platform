import { EarlyStrip } from "./EarlyRead";
import { useState } from "react";
import { Loader2 } from "lucide-react";
import { downloadReplay, getMappedReport } from "../api";

const SESSION = { us_open: "US open", us_late: "US afternoon", overnight: "Overnight", asian: "Asian", london: "London", newyork: "New York" };
const r2 = (v) => (v == null ? "-" : `${v > 0 ? "+" : ""}${v}R`);

function Row({ name, b }) {
  if (!b || !b.settled) return <tr className="text-slate-600"><td className="py-1 pr-2">{name}</td><td colSpan={4}>no settled entries</td></tr>;
  return (
    <tr>
      <td className="py-1 pr-2 text-slate-300">{name}</td>
      <td className="pr-2 tabular-nums">{b.settled}</td>
      <td className="pr-2 tabular-nums">{Math.round((b.wins / b.settled) * 100)}%</td>
      <td className={`pr-2 tabular-nums font-semibold ${b.avg_r > 0 ? "text-emerald-400" : b.avg_r < 0 ? "text-rose-400" : "text-slate-300"}`}>{r2(b.avg_r)}{b.ci != null ? <span className="font-normal text-slate-500"> ±{b.ci}</span> : null}</td>
      <td className="tabular-nums text-slate-400">{r2(b.sum_r)}</td>
    </tr>
  );
}

const Head = () => (
  <thead><tr className="text-left text-slate-500"><th className="font-normal pr-2">Group</th><th className="font-normal pr-2">Trades</th><th className="font-normal pr-2">Wins</th><th className="font-normal pr-2">Avg R</th><th className="font-normal">Total</th></tr></thead>
);

/** Plays out every entry a profile would have mapped over the last few days, on the real candles, and totals the result. */
export default function ReplayReport({ profile, label }) {
  const [days, setDays] = useState(14);
  const [rep, setRep] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const run = async () => {
    setBusy(true); setErr("");
    try { setRep(await getMappedReport(profile, days)); } catch (e) { setErr(e.message); }
    setBusy(false);
  };
  const t = rep?.total;

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900 p-3 md:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold">Replay: every {label} entry, played out</h3>
          <p className="text-[11px] text-slate-500">Maps every entry over the last days on Bitcoin and plays each one out on real M5 candles with spread, the stop first, and the strategy's own ladder, breakeven and trailing. It is a look back, not a forecast.</p>
        </div>
        <div className="flex items-center gap-2 flex-none">
          <select value={days} onChange={(e) => { setDays(Number(e.target.value)); setRep(null); }} className="bg-slate-950 border border-slate-700 rounded px-2 py-1.5 text-xs text-slate-200">
            {[7, 14, 30].map((d) => <option key={d} value={d}>{d} days</option>)}
          </select>
          <button onClick={run} disabled={busy} className="flex items-center gap-1.5 bg-blue-600 text-white text-xs font-semibold rounded-lg px-3 py-1.5 disabled:opacity-60">
            {busy && <Loader2 size={13} className="animate-spin" />}{busy ? "Replaying..." : rep ? "Run again" : "Run replay"}
          </button>
        </div>
      </div>
      {err && <p className="text-xs text-rose-400 mt-2">{err}</p>}
      {rep && t && (
        <div className="mt-3 space-y-3 text-xs">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[320px]">
              <Head />
              <tbody>
                <Row name={`All mapped (${t.all.mapped})`} b={t.all} />
                <Row name={`Passed the filters (${t.passing.mapped})`} b={t.passing} />
                {Object.entries(rep.by_symbol).map(([k, v]) => <Row key={k} name={`${v.label}, passed`} b={v.passing} />)}
                {Object.entries(t.by_session).map(([k, v]) => <Row key={k} name={`${SESSION[k] ?? k}, with bias`} b={v} />)}
                {["by_zone", "by_regime", "by_room"].flatMap((g) => Object.entries(t[g] ?? {}).map(([k, v]) => <Row key={`${g}-${k}`} name={k.charAt(0).toUpperCase() + k.slice(1)} b={v} />))}
              </tbody>
            </table>
          </div>
          <EarlyStrip summary={rep.early} />
          <p className="text-[11px] text-slate-500">Avg R is the average per order; the number after ± is the margin of error. Entries that were never filled or are still open are not counted as trades. {t.passing.mapped < 100 ? "This sample is small, so a few trades can swing every line. " : ""}The rows by session, location, regime and room are descriptions of the same trades, split different ways: with this few trades a gap between two rows is usually luck, so none of them is a reason to filter anything yet. These are the same candles the rules were built on, so this tells you how the rules behaved, not how they will behave.</p>
          <button onClick={() => downloadReplay(profile, days).catch((e) => setErr(e.message))} className="text-[11px] text-blue-400 hover:underline">Download every entry as CSV</button>
        </div>
      )}
    </section>
  );
}
