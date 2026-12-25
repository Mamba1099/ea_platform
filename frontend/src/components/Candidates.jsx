import { ArrowDown, ArrowUp } from "lucide-react";

const fmt = (t) => new Date(t * 1000).toISOString().slice(5, 16).replace("T", " ");

const STATE = {
  watching: ["Watching for the M5 confirmation", "text-amber-300"],
  confirmed: ["Confirmed", "text-sky-300"],
  cancelled: ["Cancelled: no trade", "text-slate-400"],
  expired: ["Expired: no confirmation", "text-slate-400"],
};
const outcome = (c) => (c.watch !== "confirmed" ? null : c.result === "win" ? `played out +${c.r}R` : c.result === "loss" ? `played out ${c.r}R` : c.result === "be" ? "played out break-even" : "running");

// Tracked-only setups from the INTERNAL structure: drawn so the trader can judge them. The bot never trades them and they are not saved as records.
export default function Candidates({ list, onShow }) {
  if (!list) return null;
  const rows = [...list].reverse().slice(0, 8);
  return (
    <div className="rounded-xl border border-dashed border-slate-600 bg-slate-900/60 p-3 space-y-2">
      <div>
        <h2 className="text-sm font-semibold">Internal candidates <span className="text-[11px] font-normal text-amber-300 ml-1">tracked only, not traded</span></h2>
        <p className="text-[11px] text-slate-500 leading-relaxed mt-0.5">
          Lower highs and higher lows from the small swings inside the trend, with the same stop rule, targets and M5 confirmation as the strategy. The bot does not
          trade them and they are not saved as records. Tested over a year they were about break-even on their own, so this is your call.
        </p>
      </div>
      {!rows.length && <p className="text-xs text-slate-500">None in this window.</p>}
      <div className="grid gap-2 sm:grid-cols-2">
        {rows.map((c) => {
          const [st, sc] = STATE[c.watch] ?? ["Open", "text-slate-300"];
          const o = outcome(c);
          const rm = c.remap; // after the M5 confirmation the candidate is remapped: the real entry and the last fixed target
          const far = rm ? [...(rm.legs ?? [])].filter((l) => !l.runner && l.price != null).pop() : null;
          const en = rm ? (rm.entry_level ?? rm.fill_price) : c.entry, sl = rm ? rm.sl : c.sl, tp = rm ? (far?.price ?? c.tp) : c.tp;
          return (
            <div key={`${c.t}${c.side}`} className="rounded-lg border border-slate-700 bg-slate-800 p-2.5 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className={`flex items-center gap-1 font-semibold ${c.side === "sell" ? "text-rose-400" : "text-emerald-400"}`}>
                  {c.side === "sell" ? <ArrowDown size={14} /> : <ArrowUp size={14} />}{c.side.toUpperCase()}
                  <span className="text-[11px] font-normal text-slate-400 ml-1">{fmt(c.t)}</span>
                </span>
                <span className={`font-semibold ${sc}`}>{st}</span>
              </div>
              <div className="flex flex-wrap gap-1 mt-1.5 text-[11px]">
                {c.h4 && <span className={`px-1.5 py-0.5 rounded ${c.h4.ext ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>H4 external {c.h4.ext ? "agrees" : "against"}</span>}
                {c.h4 && <span className={`px-1.5 py-0.5 rounded ${c.h4.int ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>H4 internal {c.h4.int ? "agrees" : "against"}</span>}
                <span className="px-1.5 py-0.5 rounded bg-slate-700 text-slate-200">{c.rr}R of room</span>
                <span className="px-1.5 py-0.5 rounded bg-slate-700 text-slate-200">validated by {c.valid_by === "external" ? "an external" : "an internal"} break</span>
              </div>
              <div className="grid grid-cols-3 gap-2 mt-2">
                <div><p className="text-slate-500">{rm ? "Entry (remapped)" : "Entry (mapped)"}</p><p className="font-semibold">{en.toFixed(2)}</p></div>
                <div><p className="text-slate-500">Stop</p><p className="font-semibold">{rm ? sl.toFixed(2) : <span className="text-slate-400">set at entry</span>}</p></div>
                <div><p className="text-slate-500">Target</p><p className="font-semibold">{tp.toFixed(2)}</p></div>
              </div>
              {o && <p className="mt-1.5 text-slate-400">{o}</p>}
              <button onClick={() => onShow?.(c)} className="mt-2 w-full border border-slate-600 rounded-md py-1 text-slate-300">Show on chart</button>
            </div>
          );
        })}
      </div>
    </div>
  );
}
