import { useCallback, useEffect, useState } from "react";
import { ArrowDown, ArrowUp, Loader2, Play } from "lucide-react";
import { backfillMapped, downloadMapped, getMappedRecords, saveSignal } from "../api";
import { useLive } from "../useLive";
import { dayTime } from "../simMetrics";
import { profileTag } from "../profiles";

const r2 = (v) => (v == null ? "-" : `${v > 0 ? "+" : ""}${v}R`);
const OUT = { win: "text-emerald-400", loss: "text-rose-400", be: "text-slate-300", nofill: "text-slate-500", open: "text-amber-300", unknown: "text-slate-500" };
const OUT_NAME = { win: "Win", loss: "Loss", be: "Break-even", nofill: "No fill", open: "Open", unknown: "No data" };
const lineKey = (l) => `${l.profile}|${l.tf}`;

const Box = ({ label, value, tone = "text-slate-100", sub }) => (
  <div className="rounded-lg bg-slate-950 border border-slate-800 p-2 min-w-0">
    <p className="text-[11px] text-slate-500">{label}</p>
    <p className={`text-base font-bold leading-tight ${tone}`}>{value}</p>
    {sub && <p className="text-[10px] text-slate-500">{sub}</p>}
  </div>
);

/** Every entry the analyzer mapped, simulated automatically and kept: compare outcomes, find where the losses come from,
 *  and replay any one of them in the simulator. */
export default function MappedRecords({ off = 0, onOpen }) {
  const [data, setData] = useState(null);
  const [line, setLine] = useState("");
  const [symbol, setSymbol] = useState("");
  const [bias, setBias] = useState("all");
  const [days, setDays] = useState(30);
  const [only, setOnly] = useState("all");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");

  const q = useCallback(() => {
    const [profile, tf] = line ? line.split("|") : [undefined, undefined];
    return { profile, tf, symbol, bias, days };
  }, [line, symbol, bias, days]);

  const load = useCallback(() => getMappedRecords(q()).then((d) => { setData(d); setErr(""); }).catch((e) => setErr(e.message)), [q]);
  useEffect(() => { load(); }, [load]);
  useLive(load, 30000);

  const record = async () => {
    setBusy("record"); setMsg(""); setErr("");
    try {
      const [profile] = (line || "ext|15").split("|");
      const r = await backfillMapped(profile === "" ? "main" : profile, 30);
      setMsg(`Recorded ${r.added} new entries from the last ${r.days} days.`);
      await load();
    } catch (e) { setErr(e.message); }
    setBusy("");
  };

  const open = async (row) => {
    setBusy(`row${row.id}`); setErr("");
    try {
      const s = await saveSignal({ entry_t: row.entry_t, at: row.save_at, tf: row.tf, symbol: row.symbol, profile: row.profile || undefined, trigger: row.profile ? undefined : row.trigger });
      onOpen(s.id);
    } catch (e) { setErr(e.message); }
    setBusy("");
  };

  const sm = data?.summary, a = sm?.passing, d = data?.diagnosis;
  const all = sm?.all;
  const rows = (data?.rows ?? []).filter((r) => only === "all" || (only === "losers" ? r.result === "loss" : r.result === "win"));
  const sel = "bg-slate-950 border border-slate-700 rounded px-2 py-1.5 text-xs text-slate-200 min-w-0";

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900 p-3 md:p-4 space-y-3">
      <div>
        <h3 className="text-sm font-semibold">Mapped entries, simulated and recorded</h3>
        <p className="text-[11px] text-slate-500">Every entry the analyzer maps is played out on real M5 candles automatically (spread, stop first, the ladder, breakeven and trailing) and kept here. A settled outcome never changes. Open any one to replay it in the simulator.{data?.recording_since ? ` Recording since ${dayTime(data.recording_since, 0)} UTC.` : ""}</p>
      </div>

      <div className="grid grid-cols-2 md:flex md:flex-wrap gap-2">
        <select value={line} onChange={(e) => setLine(e.target.value)} className={sel}>
          <option value="">All lines</option>
          {(data?.lines ?? []).map((l) => <option key={lineKey(l)} value={lineKey(l)}>{l.label} ({l.n})</option>)}
        </select>
        <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className={sel}>
          <option value="">Both pairs</option><option value="XAUUSD.m">Gold</option><option value="BTCUSD.m">Bitcoin</option>
        </select>
        <select value={bias} onChange={(e) => setBias(e.target.value)} className={sel}>
          <option value="all">All entries</option><option value="passing">Passed the filters</option><option value="filtered">Filtered out</option>
        </select>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} className={sel}>
          {[7, 30, 90, 365].map((x) => <option key={x} value={x}>{x === 365 ? "Everything" : `Last ${x} days`}</option>)}
        </select>
      </div>

      {err && <p className="text-xs text-rose-400 bg-rose-500/10 rounded-lg p-2">{err}</p>}
      {msg && <p className="text-xs text-emerald-300 bg-emerald-500/10 rounded-lg p-2">{msg}</p>}
      {!data && !err && <p className="flex items-center gap-2 text-xs text-slate-400"><Loader2 size={14} className="animate-spin" /> Loading records…</p>}

      {data && !data.matching && (
        <p className="text-xs text-slate-400">Nothing recorded for this selection yet. Entries are recorded as new candles arrive (even while the bot is stopped). To fill in the recent past now, press "Record the last 30 days".</p>
      )}

      {a && data.matching > 0 && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            <Box label="Recorded" value={data.matching} sub={`${all.settled} settled, ${all.open} open`} />
            <Box label="Win rate" value={a.settled ? `${Math.round((a.wins / a.settled) * 100)}%` : "-"} sub={`${a.wins}W ${a.losses}L ${a.be}BE (passed bias)`} />
            <Box label="Average R" value={r2(a.avg_r)} tone={a.avg_r > 0 ? "text-emerald-400" : a.avg_r < 0 ? "text-rose-400" : "text-slate-100"} sub={a.ci != null ? `±${a.ci} margin` : "per order"} />
            <Box label="Total" value={r2(a.sum_r)} tone={a.sum_r > 0 ? "text-emerald-400" : a.sum_r < 0 ? "text-rose-400" : "text-slate-100"} sub="passed the bias" />
          </div>

          {d?.notes?.length > 0 && (
            <div className="rounded-lg border border-slate-800 bg-slate-950 p-2.5 space-y-1">
              <p className="text-[11px] font-semibold text-slate-300">Where the results come from</p>
              {d.notes.map((n, i) => <p key={i} className="text-[11px] text-slate-400">{n}</p>)}
              <p className="text-[10px] text-slate-600">Counts, not causes. Excursions come from M5 candles, so they are approximate{a.settled < 100 ? ", and this sample is small" : ""}.</p>
            </div>
          )}

          <div className="flex gap-1.5 text-xs">
            {[["all", "All"], ["losers", "Losers"], ["winners", "Winners"]].map(([k, n]) => (
              <button key={k} onClick={() => setOnly(k)} className={`px-3 py-1 rounded-full border ${only === k ? "border-blue-500 bg-blue-500/15 text-blue-200" : "border-slate-700 text-slate-400"}`}>{n}</button>
            ))}
            <span className="ml-auto text-[11px] text-slate-500 self-center">{rows.length} shown{data.matching > data.shown ? ` of ${data.matching}` : ""}</span>
          </div>

          <ul className="divide-y divide-slate-800 max-h-[420px] overflow-y-auto rounded-lg border border-slate-800">
            {rows.map((r) => {
              const sell = r.side === "sell";
              return (
                <li key={r.id} className="flex items-center gap-2 p-2.5 text-xs">
                  <span className={`flex items-center gap-0.5 w-12 flex-none font-semibold ${sell ? "text-rose-400" : "text-emerald-400"}`}>
                    {sell ? <ArrowDown size={13} /> : <ArrowUp size={13} />}{sell ? "SELL" : "BUY"}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="text-slate-200 truncate">{r.label} {Number(r.entry).toFixed(2)} <span className="text-slate-500">· M{r.tf}{r.trigger && r.trigger !== "rejection" ? ` ${r.trigger}` : ""}{r.profile ? ` · ${profileTag(r.profile)}` : ""}</span></p>
                    <p className="text-[11px] text-slate-500 truncate">
                      {dayTime(r.time, off)}
                      {r.blocked ? <span className="text-amber-400"> · filtered out</span> : ""}
                      {r.mfe_r != null ? ` · ran ${r.mfe_r}R, drew ${r.mae_r}R against` : ""}
                      {r.source !== "live" ? ` · ${r.source}` : ""}
                    </p>
                  </div>
                  <span className={`w-20 flex-none text-right font-semibold tabular-nums ${OUT[r.result] ?? "text-slate-300"}`}>
                    {OUT_NAME[r.result] ?? r.result}{r.r != null && r.result !== "nofill" ? <><br /><span className="font-normal">{r2(r.r)}</span></> : null}
                  </span>
                  <button onClick={() => open(r)} disabled={!!busy} aria-label="Replay in the simulator" className="flex-none w-9 h-9 grid place-items-center rounded-lg bg-blue-600/90 text-white disabled:opacity-50">
                    {busy === `row${r.id}` ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />}
                  </button>
                </li>
              );
            })}
          </ul>
        </>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <button onClick={record} disabled={!!busy} className="flex items-center gap-1.5 bg-slate-800 border border-slate-700 text-slate-100 text-xs font-semibold rounded-lg px-3 py-1.5 disabled:opacity-60">
          {busy === "record" && <Loader2 size={13} className="animate-spin" />}{busy === "record" ? "Recording (up to a minute)…" : "Record the last 30 days"}
        </button>
        <button onClick={() => downloadMapped(q()).catch((e) => setErr(e.message))} className="text-[11px] text-blue-400 hover:underline">Download as CSV</button>
      </div>
    </section>
  );
}
