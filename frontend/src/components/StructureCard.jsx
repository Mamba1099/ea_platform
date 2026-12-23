const PHASE = {
  trend: "Trending",
  shift_pending: "Shift just happened (waiting for confirming HL / LH)",
  shift_confirmed: "Shift confirmed",
  none: "No structure yet",
};
const TF = { 5: "M5", 15: "M15", 30: "M30", 60: "H1", 240: "H4" };

export default function StructureCard({ st }) {
  if (!st) return null;
  const ev = st.events?.[st.events.length - 1];
  const seq = (st.swings ?? []).filter((s) => s.label.length === 2).slice(-6);
  return (
    <div className="rounded-xl border border-slate-700 bg-slate-800 p-3 text-sm">
      <div className="flex items-center justify-between gap-2">
        <p className={`font-semibold capitalize ${st.bias === "bullish" ? "text-emerald-400" : st.bias === "bearish" ? "text-rose-400" : ""}`}>Structure at signal: {st.bias}</p>
        <span className="text-[11px] uppercase tracking-wide text-slate-400">{TF[st.tf] ?? st.tf}</span>
      </div>
      <p className="text-xs mt-1 text-slate-400">{PHASE[st.phase] ?? st.phase}</p>
      {seq.length > 0 && (
        <p className="text-xs mt-2 text-slate-300 break-words">
          {seq.map((s, i) => (
            <span key={i} className={s.valid === false ? "text-slate-500" : s.valid_by === "internal" ? "text-slate-400" : ""}>
              {i > 0 && " → "}{s.label}{s.valid === false ? "?" : s.valid_by === "internal" ? "·i" : ""}
            </span>
          ))}
        </p>
      )}
      <div className="flex flex-wrap gap-x-4 gap-y-1 mt-2 text-xs text-slate-400">
        {st.protected && <span>Protected {st.bias === "bearish" ? "high" : "low"}: <b className="text-slate-200">{st.protected.price.toFixed(2)}</b></span>}
        {ev && <span>Last: <b className="text-slate-200">{ev.kind} {ev.dir}</b> @ {ev.level.toFixed(2)}</span>}
      </div>
    </div>
  );
}
