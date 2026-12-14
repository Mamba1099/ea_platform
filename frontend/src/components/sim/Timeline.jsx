import { useEffect, useRef } from "react";
import { kind, clock } from "../../simMetrics";

// Vertical event timeline: dot per event, newest at the bottom (auto-scrolls)
export default function Timeline({ events, t0, className = "" }) {
  const end = useRef();
  useEffect(() => {
    end.current?.parentElement.scrollTo({ top: end.current.offsetTop, behavior: "smooth" });
  }, [events.length]);
  return (
    <div className={`bg-slate-900 border border-slate-800 rounded-xl p-3 overflow-y-auto ${className}`}>
      {!events.length && <p className="text-xs text-slate-600">Nothing has happened yet.</p>}
      <ol className="relative">
        {events.map((e, i) => {
          const [label, dot, txt] = kind(e.msg);
          const mins = t0 != null ? Math.round((e.t - t0) / 60) : null;
          const lastOne = i === events.length - 1;
          return (
            <li key={i} className="flex gap-3 pb-3 last:pb-0">
              <div className="flex flex-col items-center">
                <span className={`w-2.5 h-2.5 rounded-full mt-1 ${dot} ${lastOne ? "ring-4 ring-white/10" : ""}`} />
                {!lastOne && <span className="flex-1 w-px bg-slate-700 mt-1" />}
              </div>
              <div className="min-w-0">
                <p className="text-[11px] text-slate-500">
                  <span className={`font-semibold uppercase tracking-wide ${txt}`}>{label}</span> · {clock(e.t).slice(6)}{mins != null && mins > 0 ? ` · +${mins} min` : ""}
                </p>
                <p className="text-sm text-slate-200 break-words">{e.msg}</p>
              </div>
            </li>
          );
        })}
      </ol>
      <span ref={end} />
    </div>
  );
}
