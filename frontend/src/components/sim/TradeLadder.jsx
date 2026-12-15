// SL <-> entry <-> TP bar with the live price marker. Left = stop, right = target, for buys and sells alike.
export default function TradeLadder({ res, m }) {
  if (!m?.filled) return null;
  const win = m.r >= 0;
  const at = (p) => ((Math.max(-0.04, Math.min(1.04, p)) + 0.04) / 1.08) * 100; // padded track so the marker never clips
  const e = at(m.entryPos);
  return (
    <div>
      <div className="relative h-7">
        <div className="absolute inset-x-0 top-2 h-3 rounded-full overflow-hidden bg-slate-900 border border-slate-700">
          <div className="absolute inset-y-0 left-0 bg-rose-500/40" style={{ width: `${e}%` }} />
          <div className="absolute inset-y-0 right-0 bg-emerald-500/40" style={{ width: `${100 - e}%` }} />
          <div className="absolute inset-y-0 w-px bg-slate-300/70" style={{ left: `${e}%` }} />
        </div>
        <div className={`absolute top-0 w-3 h-7 -ml-1.5 rounded-sm border-2 border-slate-950 shadow transition-all duration-300 ${win ? "bg-emerald-400" : "bg-rose-400"}`}
          style={{ left: `${at(m.pos)}%` }} />
      </div>
      <div className="flex justify-between text-[11px] mt-1">
        <span className="text-rose-400">SL {res.sl}</span>
        <span className="text-slate-400">Entry {res.entry}</span>
        <span className="text-emerald-400">{res.tp != null ? `TP ${res.tp}` : "runner"}</span>
      </div>
    </div>
  );
}
