const KIND = { rejection: "rejection candle", displacement: "displacement candle", engulf: "engulfing candle" };
const hm = (t) => new Date(t * 1000).toISOString().slice(5, 16).replace("T", " ");
const num = (v) => (v == null ? "-" : Number(v).toFixed(2));
const R = (v) => (v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(2)}R`);
const tone = (v) => (v > 0.05 ? "text-emerald-400" : v < -0.05 ? "text-rose-400" : "text-slate-300");

/** One setup's early read: the hints in order, each with its new entry, stop and result, and whether price went the other way. */
export default function EarlyRead({ early, side }) {
  if (!early) return null;
  const hs = early.hints ?? [];
  return (
    <div className="mt-2 rounded-lg border border-dashed border-violet-700/60 bg-violet-500/5 p-2 text-xs">
      <p className="text-[11px] font-semibold text-violet-300">
        Early read <span className="font-normal text-slate-500">· tracked only, no orders</span>
      </p>
      {early.wrong && (
        <p className="text-[11px] text-amber-300 mt-1">
          Price closed beyond the far side of the setup at {hm(early.wrong.time)} ({Number(early.wrong.price).toFixed(0)}): the {side === "sell" ? "sell" : "buy"} went the other way for a while.
        </p>
      )}
      {hs.length === 0 && (
        <p className="text-[11px] text-slate-400 mt-1">{early.end === "watching" ? "No sign of a turn yet." : "No turn candle formed in the window."}</p>
      )}
      <ul className="mt-1 space-y-1">
        {hs.map((h, i) => (
          <li key={i} className="text-[11px] text-slate-400">
            <span className="text-slate-200">{hm(h.time)}</span> {KIND[h.kind] ?? h.kind}: new {side} at {num(h.entry_level ?? h.fill_price ?? h.price)}, stop {num(h.sl)} (risk {num(h.risk)}){" "}
            {h.r != null ? <span className={`font-semibold ${tone(h.r)}`}>→ {R(h.r)}</span> : h.status === "no_fill" ? <span className="text-slate-500">→ never touched, no trade</span> : <span className="text-slate-500">→ still running</span>}
          </li>
        ))}
      </ul>
      {early.n > 1 && <p className="text-[11px] text-slate-500 mt-1">All its hints together: <span className={tone(early.net_r)}>{R(early.net_r)}</span></p>}
    </div>
  );
}

/** The running scoreboard of the early read next to the strategy's own trades on the same entries. */
export function EarlyStrip({ summary }) {
  const s = summary;
  if (!s || !s.setups) return null;
  const win = s.hints ? Math.round((s.wins / s.hints) * 100) : null;
  return (
    <div className="rounded-lg border border-dashed border-violet-700/60 bg-violet-500/5 p-2.5 text-[11px] text-slate-400 space-y-0.5">
      <p className="font-semibold text-violet-300">
        Early read so far <span className="font-normal text-slate-500">· tracked only: it never trades and is not part of the strategy</span>
      </p>
      <p>
        {s.hints} hints on {s.with_hint} of {s.setups} setups{win != null ? `, ${win}% won` : ""}, average{" "}
        <span className={`font-semibold ${tone(s.avg_r)}`}>{R(s.avg_r)}</span> per hint, total <span className={`font-semibold ${tone(s.total_r)}`}>{R(s.total_r)}</span>.
        {s.went_other_way ? ` Price went the other way on ${s.went_other_way} setups.` : ""}
      </p>
      <p>
        The strategy on the same setups: {s.strategy.trades} trades, average <span className={`font-semibold ${tone(s.strategy.avg_r)}`}>{R(s.strategy.avg_r)}</span>, total{" "}
        <span className={`font-semibold ${tone(s.strategy.total_r)}`}>{R(s.strategy.total_r)}</span>.
      </p>
      <p className="text-slate-500">
        On a year of history the hints averaged about +0.03R each (confirmed trades +0.30R): treat a hint as a place to look, not as a signal.
        {s.hints < 100 ? " This window is a small sample." : ""}
      </p>
    </div>
  );
}
