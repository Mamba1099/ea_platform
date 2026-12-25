import { Check } from "lucide-react";
import EarlyRead from "../EarlyRead";

const KIND = { choch: "structure shift", rejection: "rejection candle", displacement: "displacement candle", engulf: "engulfing candle" };
const num = (v) => (v == null ? "-" : Number(v).toFixed(2));

/** The whole story of one setup in five steps: mapped, watching, confirmed (or cancelled / expired), the new entry with its
 *  stop and targets, and the result. The replay position decides which steps are done; tap a step to jump to it. */
export default function Journey({ res, upto, onJump }) {
  const p = res?.plan;
  if (!p || p.signal_idx == null) return null;
  const sell = p.side === "sell";
  const closed = res.status === "closed";
  const seen = p.steps.filter((s) => s.idx <= upto);
  const lastSeen = seen[seen.length - 1];
  const win = res.outcome === "Win";

  const rows = [
    { key: "mapped", idx: p.signal_idx, title: "Mapped", tone: "bg-amber-400",
      text: `${sell ? "Sell" : "Buy"} zone at ${num(p.mapped.entry)}${p.mapped.leg != null ? `, previous extreme ${num(p.mapped.leg)}` : ""}. Not an entry yet, and no stop yet: the stop is set from the new entry.` },
    { key: "watch", idx: p.first_idx ?? p.signal_idx, title: "Watching", tone: "bg-sky-400",
      text: lastSeen
        ? `${seen.length} of ${p.minutes / 5} candles checked. ${lastSeen.retested ? "Price is back at the entry zone" : "Price has not retested the zone yet"}; a close ${sell ? "below" : "above"} ${num(lastSeen.level)} would confirm (${Math.max(lastSeen.gap, 0).toFixed(2)} ATR away).`
        : `Up to ${p.minutes} minutes for a close ${sell ? "below" : "above"} the last small swing, after a retest of the entry zone.` },
  ];
  rows[1].text += " There is no stop while it waits.";
  if (p.confirm) {
    rows.push({ key: "confirm", idx: p.confirm.idx, title: "Confirmed", tone: "bg-sky-400",
      text: `${KIND[p.confirm.kind] ?? p.confirm.kind} closed at ${num(p.confirm.price)}, ${p.confirm.minutes} min after the signal.${p.confirm.grade ? ` Grade ${p.confirm.grade}: ${p.confirm.room}R of room to the previous extreme (${p.confirm.grade === "A" ? "full size" : "about half size"}).` : ""} This price is the new entry LEVEL: there is no trade and no stop until a candle touches it.` });
  } else if (p.end) {
    rows.push({ key: "end", idx: p.end.idx, title: p.end.status === "cancelled" ? "Cancelled" : "Expired", tone: p.end.status === "cancelled" ? "bg-rose-400" : "bg-slate-400",
      text: `${(p.end.why ?? "").replace(/^./, (c) => c.toUpperCase())} No trade.` });
  }
  if (p.entry) {
    const leg = p.mapped.leg;
    const past = (t) => leg != null && t.price != null && (sell ? t.price < leg : t.price > leg) ? " (past the previous extreme)" : "";
    const lad = p.tps.map((t) => (t.runner ? "runner" : `${t.r}R ${num(t.price)}${past(t)}`)).join(" · ");
    rows.push({ key: "entry", idx: p.entry.idx, title: p.entry.pending ? "Entry level" : "Touched: trade starts", tone: "bg-blue-400",
      hint: "Starts when a candle touches the entry level. The stop is set from that entry and is not shown before it.",
      text: p.entry.pending
        ? `Waiting for a candle to touch ${num(p.entry.price)}. There is no trade and no stop until it does.`
        : `A candle touched ${num(p.entry.level ?? p.entry.price)} and the trade starts there${!sell && p.entry.spread ? ` (a buy also pays the spread, ${num(p.entry.spread)})` : ""}. The stop starts here, not before: ${num(p.entry.sl)}, just beyond the pullback extreme. Targets: ${lad}.` });
    if (closed) {
      rows.push({ key: "result", idx: res.exit_idx, title: "Result", tone: win ? "bg-emerald-400" : res.outcome === "Break-even" ? "bg-slate-400" : "bg-rose-400",
        text: `${res.outcome} ${res.total_r != null ? `${res.total_r > 0 ? "+" : ""}${Number(res.total_r).toFixed(1)}R` : ""} for all orders together.` });
    }
  }

  if (!p.entry && p.order) {
    rows.push({ key: "untouched", idx: res.exit_idx ?? p.last_idx ?? p.signal_idx, title: "Not touched", tone: "bg-slate-400",
      text: `No candle touched ${num(p.order.price)} within ${p.order.minutes} minutes, or price ran a full R away first. No fill, no stop, no trade: 0R.` });
  }

  return (
    <div className="rounded-2xl border border-slate-800 bg-slate-800/60 p-4">
      <h3 className="text-sm font-semibold mb-3">The journey</h3>
      <ol>
        {rows.map((r, i) => {
          const done = upto >= r.idx;
          const current = done && !(rows[i + 1] && upto >= rows[i + 1].idx);
          return (
            <li key={r.key}>
              <button onClick={() => onJump(r.idx)} className="w-full flex gap-3 text-left group">
                <div className="flex flex-col items-center">
                  <span className={`w-5 h-5 rounded-full grid place-items-center flex-none ${done ? r.tone : "bg-slate-700"} ${current ? "ring-4 ring-white/10" : ""}`}>
                    {done && <Check size={12} className="text-slate-950" strokeWidth={3} />}
                  </span>
                  {i < rows.length - 1 && <span className={`flex-1 w-px mt-1 ${done ? "bg-slate-500" : "bg-slate-700"}`} />}
                </div>
                <div className="min-w-0 pb-3.5">
                  <p className={`text-xs font-semibold uppercase tracking-wide ${done ? "text-slate-100" : "text-slate-500"} group-hover:text-white`}>{r.title}</p>
                  <p className={`text-xs leading-relaxed ${done ? "text-slate-300" : "text-slate-600"}`}>{done ? r.text : (r.hint ?? r.text)}</p>
                </div>
              </button>
            </li>
          );
        })}
      </ol>
      <p className="text-[11px] text-slate-500">Tap a step to jump the replay to it.</p>
      <EarlyRead early={res.early} side={p.side} />
    </div>
  );
}
