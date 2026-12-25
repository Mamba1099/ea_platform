import { ArrowDown, ArrowUp } from "lucide-react";

const KIND = { choch: "structure shift", rejection: "rejection candle", displacement: "displacement candle", engulf: "engulfing candle" };
const num = (v) => (v == null ? "-" : Number(v).toFixed(2));
const GRADE = {
  A: ["Grade A", "bg-emerald-500/20 text-emerald-300", "full size"],
  B: ["Grade B", "bg-amber-500/20 text-amber-300", "about half size"],
};

const Cell = ({ label, value, tone = "text-slate-100" }) => (
  <div className="bg-slate-950/50 rounded-lg px-2.5 py-1.5 min-w-0">
    <p className="text-[10px] text-slate-500">{label}</p>
    <p className={`text-sm font-bold tabular-nums ${tone}`}>{value}</p>
  </div>
);

/** The setups mapped in the last hours, live: still being watched, confirmed (here is the entry, stop and targets), or ended. */
export default function LivePlans({ plans, onShow }) {
  if (!plans?.length) return null;
  const list = [...plans].reverse();
  const act = list.filter((p) => p.active), done = list.filter((p) => !p.active).slice(0, 2);
  return (
    <div className="rounded-xl border border-slate-700 bg-slate-800 p-4 space-y-3">
      <div>
        <p className="text-[11px] uppercase tracking-wide text-slate-500">Live setups · {act.length ? `${act.length} active` : "none active"}</p>
        <p className="text-[11px] text-slate-500">A mapped setup is not an entry. The entry is the confirmation, with these numbers.</p>
      </div>
      {[...act, ...done].map((p, n) => {
        const sell = p.side === "sell";
        const last = p.steps[p.steps.length - 1];
        const sinceConf = p.confirm ? Math.max(0, p.age_min - p.confirm.minutes - 5) : null;
        const tone = p.status === "confirmed" ? (sell ? "border-rose-600" : "border-emerald-600") : p.status === "watching" ? "border-sky-700" : "border-slate-700";
        return (
          <div key={`${p.signal_t}-${n}`} className={`rounded-lg border ${tone} bg-slate-900/60 p-3 ${p.active ? "" : "opacity-70"}`}>
            <div className="flex items-center justify-between gap-2">
              <span className={`flex items-center gap-1 text-sm font-bold ${sell ? "text-rose-400" : "text-emerald-400"}`}>
                {sell ? <ArrowDown size={15} /> : <ArrowUp size={15} />}{sell ? "SELL" : "BUY"}
                <span className="text-[11px] font-normal text-slate-500 ml-1">mapped {p.age_min} min ago</span>
              </span>
              <span className={`text-[11px] font-bold px-2 py-0.5 rounded-full ${p.status === "confirmed" ? "bg-sky-500/20 text-sky-300" : p.status === "watching" ? "bg-sky-500/10 text-sky-300" : "bg-slate-700 text-slate-300"}`}>
                {p.status === "watching" ? `WATCHING · ${p.minutes_left} min left` : p.status === "confirmed" ? (p.result ? "CLOSED" : "CONFIRMED") : p.status.toUpperCase()}
              </span>
            </div>

            {p.status === "watching" && (
              <p className="text-xs text-slate-300 mt-2 leading-relaxed">
                Not an entry yet. Waiting for a candle to close <b>{sell ? "below" : "above"} {last ? num(last.level) : "the last small swing"}</b>
                {last ? ` (${Math.max(last.gap, 0).toFixed(2)} ATR away${last.retested ? "" : ", and price has not retested the zone yet"})` : ""}. There is no stop while it waits: if nothing confirms within {p.minutes} minutes it expires, and when it confirms the stop is set from the new entry.
              </p>
            )}

            {p.status === "confirmed" && p.entry && (
              <div className="mt-2 space-y-2">
                <p className="text-xs text-slate-300">
                  {KIND[p.confirm.kind] ?? p.confirm.kind}, {p.confirm.minutes} min after the signal{sinceConf != null ? `, confirmed ${sinceConf} min ago` : ""}.{" "}
                  {p.result ? `Closed: ${p.result.outcome} ${p.result.r > 0 ? "+" : ""}${Number(p.result.r).toFixed(1)}R.` : p.entry.pending ? "Entry level: no trade and no stop until a candle touches it." : "Touched: the trade and its stop started there."}
                </p>
                {p.confirm.grade && GRADE[p.confirm.grade] && (
                  <p className="text-xs flex flex-wrap items-center gap-2">
                    <span className={`text-[11px] font-bold px-2 py-0.5 rounded-full ${GRADE[p.confirm.grade][1]}`}>{GRADE[p.confirm.grade][0]}</span>
                    <span className="text-slate-400">{p.confirm.room}R of room to the previous extreme · suggested size: {GRADE[p.confirm.grade][2]}</span>
                  </p>
                )}
                {p.size && (
                  <p className="text-xs text-slate-300 bg-slate-950/50 rounded-lg px-2.5 py-1.5">
                    Suggested size: <b className="text-slate-100">{p.size.lot.toFixed(2)} lot</b> per order x {p.size.orders} orders
                    {p.size.min_lot_exceeds
                      ? <span className="text-amber-300"> · the smallest lot already risks about ${Math.round(p.size.risk_usd).toLocaleString()}, more than your ${Math.round(p.size.target_usd).toLocaleString()}</span>
                      : <span className="text-slate-400"> · about ${Math.round(p.size.risk_usd).toLocaleString()} if all stop out (1R = ${Math.round(p.size.per_order_usd).toLocaleString()} per order){p.size.half ? " · grade B, half size" : ""}</span>}
                  </p>
                )}
                <div className="grid grid-cols-3 gap-1.5">
                  <Cell label={`${sell ? "Sell" : "Buy"} ${p.entry.pending ? "level" : "at"}`} value={num(p.entry.price)} />
                  <Cell label="Stop" value={p.entry.pending ? "when touched" : num(p.entry.sl)} tone={p.entry.pending ? "text-slate-400" : "text-rose-400"} />
                  {p.tps.map((t, i) => {
                    const leg = p.mapped.leg;
                    const past = !t.runner && leg != null && t.price != null && (sell ? t.price < leg : t.price > leg);
                    return <Cell key={i} label={t.runner ? "Runner" : `TP${i + 1} · ${t.r}R${past ? " · past extreme" : ""}`} value={t.runner ? "no target" : num(t.price)} tone="text-emerald-400" />;
                  })}
                </div>
                {p.mapped.leg != null && <p className="text-[11px] text-slate-500">Previous extreme: {num(p.mapped.leg)}.</p>}
                <p className="text-[11px] text-slate-500">The stop is set from this new entry, just beyond the pullback extreme. Breakeven at 1R, then trail.</p>
              </div>
            )}

            {(p.status === "cancelled" || p.status === "expired") && p.end && (
              <p className="text-xs text-slate-400 mt-2 leading-relaxed">{(p.end.why ?? "").replace(/^./, (c) => c.toUpperCase())} No trade.</p>
            )}

            <button onClick={() => onShow(p)} className="mt-2 text-[11px] text-sky-400 hover:underline">Show on the chart</button>
          </div>
        );
      })}
    </div>
  );
}
