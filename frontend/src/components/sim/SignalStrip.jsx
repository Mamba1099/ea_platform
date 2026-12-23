import { ArrowDown, ArrowUp } from "lucide-react";
import { dayTime } from "../../simMetrics";

const OUT = {
  Win: ["text-emerald-400", (a) => `+${a.r}R`],
  Loss: ["text-rose-400", (a) => `${a.r}R`],
  "Break-even": ["text-slate-300", () => "0R"],
  "No Fill": ["text-slate-400", () => "No fill"],
};

// Horizontal, swipeable list of saved signals (newest first)
export default function SignalStrip({ list, value, onPick, off = 0 }) {
  if (!list.length) return null;
  return (
    <div className="-mx-4 md:mx-0 px-4 md:px-0 flex gap-2 overflow-x-auto snap-x pb-1 [scrollbar-width:thin]">
      {list.map((a) => {
        const sell = a.signal === "Reversal Down";
        const [col, label] = a.outcome ? OUT[a.outcome] ?? ["text-slate-300", () => a.outcome] : ["text-amber-300", () => "Not run"];
        const on = a.id === value;
        return (
          <button key={a.id} onClick={() => onPick(a.id)}
            className={`snap-start flex-none w-40 text-left rounded-xl border p-3 transition-colors ${on ? "border-blue-500 bg-blue-500/10" : "border-slate-700 bg-slate-800 hover:border-slate-500"}`}>
            <div className="flex items-center justify-between">
              <span className={`flex items-center gap-1 text-sm font-semibold ${sell ? "text-rose-400" : "text-emerald-400"}`}>
                {sell ? <ArrowDown size={15} /> : <ArrowUp size={15} />}{sell ? "SELL" : "BUY"}
              </span>
              <span className="text-[11px] text-slate-500">{(a.result.symbol || "BTCUSD.m").replace("USD.m", "")} #{a.id}</span>
            </div>
            <p className="text-xs text-slate-300 mt-1">{Number(a.result.level).toFixed(2)}</p>
            <p className="text-[11px] text-slate-500">{a.created_b != null ? dayTime(a.created_b, 0) : dayTime(a.created_at, off)}</p>
            <p className={`text-xs font-semibold mt-1 ${col}`}>{label(a)}</p>
          </button>
        );
      })}
    </div>
  );
}
