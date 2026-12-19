import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { getAnalyses } from "../api";
import { useStore } from "../store";
import { useLive } from "../useLive";
import { profileTag } from "../profiles";

/** Compact record of every saved signal: when, pair, side, entry, result. Tap one to audit its replay. */
export default function HistoryList() {
  const nav = useNavigate();
  const [items, setItems] = useState([]);
  const [all, setAll] = useState(false);
  const [err, setErr] = useState("");
  const load = () => getAnalyses().then((a) => { setItems(a.filter((x) => x.signal)); setErr(""); }).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);
  useLive(load, 20000);

  const open = (a) => { useStore.getState().setSimId(a.id); nav("/app/simulate"); };
  const shown = all ? items : items.slice(0, 6);
  if (err) return <p className="text-xs text-rose-400">{err}</p>;
  if (!items.length) return <p className="text-xs text-slate-500">No signals recorded yet.</p>;
  return (
    <div className="space-y-1.5">
      {shown.map((a) => {
        const sell = a.signal === "Reversal Down", sym = (a.result.symbol || "XAUUSD.m").replace("USD.m", "");
        return (
          <button key={a.id} onClick={() => open(a)} className="w-full flex items-center gap-2 text-left text-xs bg-slate-900 hover:bg-slate-950 border border-slate-700 rounded-lg px-3 py-2">
            <span className="text-slate-500 w-20 flex-none">{new Date(a.created_at * 1000).toLocaleDateString([], { month: "short", day: "numeric" })} {new Date(a.created_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false })}</span>
            <span className="font-semibold text-slate-300 w-8 flex-none">{sym}</span>
            <span className={`font-bold w-9 flex-none ${sell ? "text-rose-400" : "text-emerald-400"}`}>{sell ? "SELL" : "BUY"}</span>
            {a.result.profile && <span className="text-[10px] font-bold text-red-300 flex-none">{profileTag(a.result.profile)}</span>}
            <span className="text-slate-400 flex-1 truncate">{a.result.level}</span>
            <span className={`font-semibold text-right ${a.outcome === "Win" ? "text-emerald-400" : a.outcome === "Loss" ? "text-rose-400" : "text-slate-500"}`}>
              {a.outcome ? (a.outcome === "No Fill" ? "No fill" : `${a.r > 0 ? "+" : ""}${a.r}R`) : "open"}
            </span>
          </button>
        );
      })}
      {items.length > 6 && <button onClick={() => setAll((v) => !v)} className="w-full text-xs text-slate-400 hover:text-slate-200 py-1">{all ? "Show fewer" : `Show all ${items.length}`}</button>}
    </div>
  );
}
