const BIAS = { bullish: ["▲", "text-emerald-400"], bearish: ["▼", "text-rose-400"], none: ["–", "text-slate-500"] };
const TAG = {
  with: ["With higher TF", "text-emerald-400 border-emerald-700"],
  mixed: ["Mixed TFs", "text-amber-300 border-amber-700"],
  against: ["Against higher TF", "text-rose-400 border-rose-700"],
  unknown: ["Higher TF unknown", "text-slate-400 border-slate-600"],
  "n/a": ["Top timeframe", "text-slate-400 border-slate-600"],
};
const SESSION = { asian: "Asian", london: "London", newyork: "New York", unknown: "Unknown" };

// M15 / M30 / H1 bias strip (the live read, in the report card)
export function TfStrip({ htf }) {
  if (!htf) return null;
  return (
    <div className="flex flex-wrap gap-2 mt-3">
      {Object.entries(htf).map(([k, v]) => {
        const [sym, col] = BIAS[v?.bias ?? "none"];
        return (
          <span key={k} className="text-xs border border-slate-600 rounded-md px-2 py-1 bg-slate-900">
            <span className="text-slate-400">{k}</span> <span className={`font-semibold ${col}`}>{sym} {v ? v.bias : "no data"}</span>
          </span>
        );
      })}
    </div>
  );
}

// tag + session chips for one entry
export function EntryChips({ ctx }) {
  if (!ctx) return null;
  const [label, cls] = TAG[ctx.htf_tag] ?? TAG.unknown;
  return (
    <div className="flex flex-wrap gap-1.5 mt-2">
      <span className={`text-[11px] border rounded px-1.5 py-0.5 ${cls}`}>{label}</span>
      <span className="text-[11px] border border-slate-600 text-slate-300 rounded px-1.5 py-0.5">{SESSION[ctx.session] ?? ctx.session}</span>
    </div>
  );
}
