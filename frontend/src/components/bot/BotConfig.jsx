import { useEffect, useState } from "react";
import { getBot, saveBotCfg } from "../../api";

const input = "w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-200 focus:outline-none focus:border-red-500";
const LABEL = { "XAUUSD.m": "Gold (XAUUSD)", "BTCUSD.m": "Bitcoin (BTCUSD)" };

export default function BotConfig() {
  const [c, setC] = useState(null);
  const [tps, setTps] = useState(["1", "2", "3"]);
  const [msg, setMsg] = useState("");
  const [profileInfo, setProfileInfo] = useState({});

  useEffect(() => {
    getBot().then((b) => {
      setC({ ...b.config, one_campaign: b.config.one_campaign !== false, shadow_tfs: b.config.shadow_tfs ?? [], profiles: b.config.profiles ?? [] });
      setProfileInfo(b.profiles ?? {});
      setTps([0, 1, 2].map((i) => (b.config.tps[i] != null ? (b.config.tps[i] === 0 ? "run" : String(b.config.tps[i])) : "")));
    }).catch((e) => setMsg(e.message));
  }, []);
  if (!c) return <p className="text-xs text-slate-500">{msg || "Loading..."}</p>;

  const symbols = Object.keys(c.lots);
  // "run" = a runner: no take-profit, only the stop (breakeven, then trailing) ends it; empty = no trade in that slot
  const parse = (v) => { const t = String(v).trim().toLowerCase(); if (!t) return null; if (t.startsWith("r")) return 0; const n = Number(t); return n > 0 ? n : null; };
  const levels = tps.map(parse).filter((n) => n !== null);
  const save = async (next = c) => {
    try {
      const b = await saveBotCfg({
        live: next.live, confirm_live: next.live, tps: levels, symbols: next.symbols,
        lots: Object.fromEntries(symbols.map((s) => [s, Number(next.lots[s])])),
        one_campaign: next.one_campaign, shadow_tfs: next.shadow_tfs, profiles: next.profiles,
      });
      setC({ ...b.config, one_campaign: b.config.one_campaign !== false, shadow_tfs: b.config.shadow_tfs ?? [], profiles: b.config.profiles ?? [] });
      setMsg("Saved. New signals use these settings.");
    } catch (e) { setMsg(e.message); }
  };
  const toggleLive = () => {
    const live = !c.live;
    if (live && !window.confirm("Turn on LIVE trading?\n\nWhile the bot is running, every signal will send real orders (up to 3) to the MT5 account the EA is attached to. Test on a demo account first.")) return;
    const next = { ...c, live };
    setC(next);
    save(next);
  };
  const toggleSym = (s) => {
    const on = c.symbols.includes(s);
    setC({ ...c, symbols: on ? c.symbols.filter((x) => x !== s) : [...c.symbols, s] });
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 bg-slate-900 rounded-lg p-3 border border-slate-700">
        <div className="min-w-0">
          <p className="text-sm font-semibold">{c.live ? "Live trading" : "Dry run"}</p>
          <p className="text-xs text-slate-500">{c.live ? "Signals send REAL orders to MT5." : "Signals are recorded and logged only. Nothing is sent to MT5."}</p>
        </div>
        <button onClick={toggleLive} role="switch" aria-checked={c.live}
          className={`relative w-14 h-8 rounded-full flex-none transition-colors ${c.live ? "bg-rose-500" : "bg-slate-700"}`}>
          <span className={`absolute top-1 w-6 h-6 rounded-full bg-white transition-all ${c.live ? "left-7" : "left-1"}`} />
        </button>
      </div>

      <div>
        <p className="text-xs text-slate-400 mb-1.5">Pairs the bot trades</p>
        <div className="flex gap-2">
          {symbols.map((s) => (
            <button key={s} onClick={() => toggleSym(s)}
              className={`flex-1 py-2 rounded-lg text-sm border ${c.symbols.includes(s) ? "bg-red-500/15 border-red-500/60 text-red-300" : "bg-slate-900 border-slate-700 text-slate-500"}`}>{LABEL[s]}</button>
          ))}
        </div>
      </div>

      <div>
        <p className="text-xs text-slate-400 mb-1.5">Take-profit for each trade of a signal (R multiple), or <b>run</b> for a runner with no target that is closed only by its stop. Leave one empty for 2 trades. Maximum 3.</p>
        <div className="grid grid-cols-3 gap-2">
          {tps.map((v, i) => (
            <label key={i} className="text-[11px] text-slate-500">Trade {i + 1}
              <input type="text" inputMode="decimal" value={v} placeholder="off" onChange={(e) => setTps(tps.map((x, k) => (k === i ? e.target.value : x)))} className={`${input} mt-1`} />
            </label>
          ))}
        </div>
        <p className="text-[11px] text-slate-500 mt-1.5">All trades share the same entry and stop. Each signal opens {levels.length || 0} trade{levels.length === 1 ? "" : "s"}; no more than {c.max_trades} are active at any time, and a signal that would go over is skipped.</p>
      </div>

      <div className="grid grid-cols-2 gap-2">
        {symbols.map((s) => (
          <label key={s} className="text-[11px] text-slate-500">{LABEL[s]} lot per trade
            <input type="number" step="0.01" min="0.01" value={c.lots[s]} onChange={(e) => setC({ ...c, lots: { ...c.lots, [s]: e.target.value } })} className={`${input} mt-1`} />
          </label>
        ))}
      </div>

      <label className="flex items-start gap-3 bg-slate-900 rounded-lg p-3 border border-slate-700 text-sm">
        <input type="checkbox" checked={c.one_campaign} onChange={(e) => setC({ ...c, one_campaign: e.target.checked })} className="mt-1 accent-red-500" />
        <span><span className="font-semibold">One open campaign per pair and side</span>
          <span className="block text-xs text-slate-500">While a buy (or sell) on a pair is still active, a new signal on the same side is skipped, so correlated signals do not stack.</span></span>
      </label>

      <div className="bg-slate-900 rounded-lg p-3 border border-slate-700">
        <p className="text-sm font-semibold">Tracked profile (frozen rules)</p>
        <p className="text-xs text-slate-500 mb-2">The same engine with its rules pinned, so these records stay comparable while you change your own settings. Every signal is recorded, simulated on the real candles and locked into your records, and no order is ever sent. It follows the H1 external trend.</p>
        <div className="space-y-2">
          {Object.entries(profileInfo).map(([k, p]) => {
            const on = c.profiles.includes(k);
            return (
              <button key={k} onClick={() => setC({ ...c, profiles: on ? c.profiles.filter((x) => x !== k) : [...c.profiles, k] })}
                className={`w-full text-left rounded-lg px-3 py-2 border ${on ? "bg-red-500/15 border-red-500/60" : "bg-slate-900 border-slate-700"}`}>
                <span className={`text-sm font-semibold ${on ? "text-red-300" : "text-slate-400"}`}>{p.label}{on ? " (tracking)" : ""}</span>
                <span className="block text-[11px] text-slate-500">{p.about}</span>
              </button>
            );
          })}
        </div>
      </div>

      <div className="bg-slate-900 rounded-lg p-3 border border-slate-700">
        <p className="text-sm font-semibold">Track another timeframe in parallel</p>
        <p className="text-xs text-slate-500 mb-2">The same engine and settings on another timeframe. Its signals are recorded and simulated for the forward test, but never traded. Compare it with the trading timeframe on the Bot page.</p>
        <div className="flex gap-2">
          {[["30", "M30"], ["60", "H1"]].map(([t, l]) => {
            const on = c.shadow_tfs.includes(t);
            return (
              <button key={t} onClick={() => setC({ ...c, shadow_tfs: on ? c.shadow_tfs.filter((x) => x !== t) : [...c.shadow_tfs, t] })}
                className={`flex-1 py-2 rounded-lg text-sm border ${on ? "bg-red-500/15 border-red-500/60 text-red-300" : "bg-slate-900 border-slate-700 text-slate-500"}`}>{l}{on ? " (tracking)" : ""}</button>
            );
          })}
        </div>
      </div>

      <button onClick={() => save()} className="w-full bg-red-600 text-white font-semibold py-2 rounded-lg text-sm hover:brightness-110">Save bot settings</button>
      {msg && <p className="text-xs text-slate-400">{msg}</p>}
    </div>
  );
}
