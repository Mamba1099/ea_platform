import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, ClipboardCheck, OctagonX, Pause } from "lucide-react";
import { getReview } from "../api";
import { useLive } from "../useLive";

const PERIODS = [[7, "7 days"], [30, "30 days"], [0, "All time"]];
const TONE = {
  keep: { box: "border-sky-700/60 bg-sky-950/40 text-sky-100", icon: Pause, iconCls: "text-sky-300" },
  stop: { box: "border-rose-700/60 bg-rose-950/40 text-rose-100", icon: OctagonX, iconCls: "text-rose-300" },
  live_small: { box: "border-emerald-700/60 bg-emerald-950/40 text-emerald-100", icon: CheckCircle2, iconCls: "text-emerald-300" },
};
const sign = (v) => (v > 0 ? "+" : "");
const when = (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

function Num({ label, value, sub, tone = "text-slate-100" }) {
  return (
    <div className="rounded-lg bg-slate-900/60 border border-slate-700 px-3 py-2">
      <p className="text-[11px] text-slate-400">{label}</p>
      <p className={`text-lg font-bold leading-tight ${tone}`}>{value}</p>
      {sub && <p className="text-[11px] text-slate-500">{sub}</p>}
    </div>
  );
}

export default function ReviewCard() {
  const [days, setDays] = useState(7);
  const [r, setR] = useState(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { getReview(days).then((x) => { setR(x); setErr(""); }).catch((e) => setErr(e.message)); }, [days]);
  useEffect(load, [load]);
  useLive(load, 60000);

  const w = r?.window;
  const T = TONE[r?.decision?.state] ?? TONE.keep;
  const Icon = T.icon;
  const h = r?.health;
  return (
    <section className="bg-slate-800 rounded-xl p-4 border border-slate-700 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2"><ClipboardCheck size={18} className="text-blue-400" /><h2 className="font-semibold">Review</h2></div>
        <div className="flex rounded-lg border border-slate-600 overflow-hidden text-xs">
          {PERIODS.map(([d, label]) => (
            <button key={d} onClick={() => setDays(d)} className={`px-3 py-1.5 ${days === d ? "bg-blue-600 text-white" : "bg-slate-900 text-slate-300 hover:bg-slate-700"}`}>{label}</button>
          ))}
        </div>
      </div>
      {err && <p className="text-xs text-rose-300">{err}</p>}
      {!r && !err && <p className="text-xs text-slate-500">Loading...</p>}
      {r && (
        <>
          <div className={`rounded-lg border px-3 py-2.5 flex gap-2.5 ${T.box}`}>
            <Icon size={20} className={`flex-none mt-0.5 ${T.iconCls}`} />
            <div className="min-w-0">
              <p className="font-semibold text-sm">{r.decision.title}</p>
              <p className="text-xs opacity-90 mt-0.5 leading-relaxed">{r.decision.text}</p>
            </div>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            <Num label={`Finished (${r.period})`} value={w.n} sub={`${r.all_time.n} all time`} />
            <Num label="Win rate" value={w.n ? `${Math.round(w.win * 100)}%` : "-"} />
            <Num label="Average R" value={w.n ? `${sign(w.avg_r)}${w.avg_r}` : "-"} sub={w.ci != null ? `margin ±${w.ci}` : "needs 2+ trades"} tone={w.avg_r > 0 ? "text-emerald-400" : w.avg_r < 0 ? "text-rose-400" : "text-slate-100"} />
            <Num label="Total R" value={w.n ? `${sign(w.sum_r)}${w.sum_r}` : "-"} tone={w.sum_r > 0 ? "text-emerald-400" : w.sum_r < 0 ? "text-rose-400" : "text-slate-100"} />
          </div>

          <ul className="space-y-1.5 text-xs text-slate-300 leading-relaxed list-disc pl-4">
            {r.points.map((p, i) => <li key={i}>{p}</li>)}
          </ul>

          <div className="flex flex-wrap gap-1.5 text-[11px]">
            <span className={`px-2 py-0.5 rounded-full ${h.ea_connected ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>MT5 {h.ea_connected ? `connected (EA ${h.ea_version ?? "?"})` : "not connected"}</span>
            <span className={`px-2 py-0.5 rounded-full ${h.bot_running ? "bg-emerald-500/15 text-emerald-300" : "bg-amber-500/15 text-amber-300"}`}>Bot {h.bot_running ? (h.live_orders ? "running, live orders" : "running, dry run") : "stopped"}</span>
            <span className="px-2 py-0.5 rounded-full bg-slate-700 text-slate-300">{h.open_orders} open orders</span>
            <span className="px-2 py-0.5 rounded-full bg-slate-700 text-slate-300">{h.unfinished_signals} signals unfinished</span>
            <span className="px-2 py-0.5 rounded-full bg-slate-700 text-slate-300">rules {r.rules.version}</span>
          </div>

          {r.lines.length > 0 && (
            <details className="rounded-lg border border-slate-700 bg-slate-900/40">
              <summary className="cursor-pointer px-3 py-2 text-xs font-semibold text-slate-300">Each line against the forward-test thresholds ({r.lines.length})</summary>
              <div className="px-3 pb-3 space-y-1.5">
                {r.lines.map((ln, i) => (
                  <div key={i} className="text-xs bg-slate-900/60 rounded-md px-2.5 py-2">
                    <p className="font-semibold text-slate-200">{ln.label} <span className="font-normal text-slate-500">· M{ln.tf} · {ln.kind}</span></p>
                    <p className="text-slate-400">{r.period}: {ln.window.n} trades{ln.window.n ? `, ${sign(ln.window.avg_r)}${ln.window.avg_r}R avg` : ""} · all time: {ln.all.n} trades{ln.all.n ? `, ${sign(ln.all.avg_r)}${ln.all.avg_r}R ±${ln.all.ci ?? "?"}` : ""}</p>
                    <p className="text-slate-500">{ln.verdict.text}</p>
                  </div>
                ))}
              </div>
            </details>
          )}

          {r.recent.length > 0 && (
            <details className="rounded-lg border border-slate-700 bg-slate-900/40">
              <summary className="cursor-pointer px-3 py-2 text-xs font-semibold text-slate-300">Latest finished trades ({r.recent.length})</summary>
              <div className="px-3 pb-3 divide-y divide-slate-800">
                {r.recent.map((t) => (
                  <div key={t.id} className="flex items-center justify-between gap-2 py-1.5 text-xs">
                    <span className="text-slate-300 min-w-0 truncate">{when(t.t)} · {t.symbol.split(".")[0]} {t.side} <span className="text-slate-500">· {t.line} · {t.kind}</span></span>
                    <span className={`font-semibold flex-none ${t.r > 0 ? "text-emerald-400" : t.r < 0 ? "text-rose-400" : "text-slate-300"}`}>{sign(t.r)}{t.r}R</span>
                  </div>
                ))}
              </div>
            </details>
          )}
          <p className="text-[11px] text-slate-500">The decision uses fixed thresholds (30 trades before any reading, 150 to stop a clearly negative line, 200 to pass). It never changes with the week, so one good or bad week cannot move it.</p>
        </>
      )}
    </section>
  );
}
