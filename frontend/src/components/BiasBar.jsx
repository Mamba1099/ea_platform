const WORD = { bullish: ["▲ bullish", "text-emerald-400"], bearish: ["▼ bearish", "text-rose-400"] };
const one = (v) => WORD[v] ?? ["– none", "text-slate-500"];

// The bias bar: the bias timeframe (H4) and the chart's own timeframe, each read two ways.
// External = swings of at least 2 ATR (this decides the trend the strategy trades). Internal = the small swings inside it.
export default function BiasBar({ bar }) {
  if (!bar?.length) return null;
  const reads = bar.flatMap((r) => [r.ext, r.int]);
  const verdict = reads.every((x) => x === "bullish")
    ? "All four reads are bullish: buys are with the whole picture."
    : reads.every((x) => x === "bearish")
      ? "All four reads are bearish: sells are with the whole picture."
      : "The reads disagree: a trade that follows the smaller one is going against part of the bigger picture.";
  return (
    <div className="rounded-xl border border-slate-700 bg-slate-800 px-3 py-2.5">
      <div className="flex flex-wrap items-stretch gap-2">
        {bar.map((r) => {
          const [et, ec] = one(r.ext);
          const [it, ic] = one(r.int);
          return (
            <div key={r.tf} className="text-xs border border-slate-600 rounded-md px-2.5 py-1.5 bg-slate-900">
              <span className="font-semibold text-slate-200 mr-2">{r.tf}</span>
              <span className="text-slate-500">external </span><span className={`font-semibold ${ec}`}>{et}</span>
              <span className="text-slate-600 mx-1.5">·</span>
              <span className="text-slate-500">internal </span><span className={`font-semibold ${ic}`}>{it}</span>
            </div>
          );
        })}
      </div>
      <p className="text-[11px] text-slate-400 mt-1.5 leading-relaxed">
        {verdict} The strategy trades the chart timeframe's external trend, only when the H4 external trend agrees.
      </p>
    </div>
  );
}
