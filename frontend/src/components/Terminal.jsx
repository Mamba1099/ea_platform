import { useEffect, useRef } from "react";

const fmt = (t) => new Date(t).toLocaleTimeString([], { hour12: false });

// lines: [{ t: ms|string, msg }]. Auto-scrolls like a log terminal.
export default function Terminal({ lines, className = "", empty = "Waiting for activity…" }) {
  const end = useRef();
  useEffect(() => {
    end.current?.parentElement.scrollTo({ top: end.current.offsetTop, behavior: "smooth" });
  }, [lines.length]);

  return (
    <div className={`bg-black/70 border border-slate-800 rounded-xl p-3 font-mono text-xs overflow-y-auto ${className}`}>
      {lines.length === 0 && <p className="text-slate-600">{empty}</p>}
      {lines.map((l, i) => {
        const bad = /Stop Loss|WARNING|error|Loss|failed/i.test(l.msg);
        const good = /Take Profit|Win|passed|\+\d/i.test(l.msg);
        return (
          <p key={i} className={`break-words ${bad ? "text-rose-400" : good ? "text-emerald-400" : "text-slate-300"}`}>
            <span className="text-slate-600">[{typeof l.t === "number" ? fmt(l.t) : l.t}]</span> {l.msg}
          </p>
        );
      })}
      <span ref={end} />
    </div>
  );
}
