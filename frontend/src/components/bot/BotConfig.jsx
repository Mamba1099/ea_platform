import { useEffect, useState } from "react";
import { getBot, saveBotCfg } from "../../api";

const input = "w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-200 focus:outline-none focus:border-red-500";
const LABEL = { "BTCUSD.m": "Bitcoin (BTCUSD)" };

export default function BotConfig() {
  const [c, setC] = useState(null);
  const [msg, setMsg] = useState("");

  useEffect(() => {
    getBot().then((b) => setC({ ...b.config, one_campaign: b.config.one_campaign !== false })).catch((e) => setMsg(e.message));
  }, []);
  if (!c) return <p className="text-xs text-slate-500">{msg || "Loading..."}</p>;

  const symbols = Object.keys(c.lots);
  const save = async (next = c) => {
    try {
      const b = await saveBotCfg({
        live: next.live, confirm_live: next.live, symbols: next.symbols,
        lots: Object.fromEntries(symbols.map((s) => [s, Number(next.lots[s])])),
        one_campaign: next.one_campaign,
        risk_usd: next.risk_usd === "" || next.risk_usd == null ? 0 : Number(next.risk_usd),
        contracts: Object.fromEntries(symbols.map((s) => [s, Number(next.contracts?.[s] ?? 1)])),
      });
      setC({ ...b.config, one_campaign: b.config.one_campaign !== false });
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

      <p className="text-xs text-slate-500 leading-relaxed bg-slate-900 rounded-lg p-3 border border-slate-700">
        <span className="font-semibold text-slate-300">What the bot trades.</span> A setup is not an entry. When its M5 structure shift confirms, the bot sends
        three orders with the new stop (just beyond the pullback extreme; the EA skips them if price has already run away from the entry level): 1R, the previous extreme, and a runner. This is fixed by the strategy (Settings shows the rules).
        At most {c.max_trades} orders are active at any time.
      </p>

      <div className="grid grid-cols-2 gap-2">
        {symbols.map((s) => (
          <label key={s} className="text-[11px] text-slate-500">{LABEL[s]} lot per trade
            <input type="number" step="0.01" min="0.01" value={c.lots[s]} onChange={(e) => setC({ ...c, lots: { ...c.lots, [s]: e.target.value } })} className={`${input} mt-1`} />
          </label>
        ))}
      </div>

      <div className="rounded-lg bg-slate-900 border border-slate-700 p-3 space-y-2">
        <p className="text-sm font-semibold">Suggested lot size</p>
        <p className="text-xs text-slate-500 leading-relaxed">
          Say how many dollars you want to risk on one trade (the loss if all {c.max_trades} orders hit the stop). Every confirmed setup, on the chart and in Telegram,
          then shows the lot for each order, and a grade B setup shows half. It only suggests: the bot still trades the fixed lot above. Leave it empty to hide it.
        </p>
        <div className="grid grid-cols-2 gap-2">
          <label className="text-[11px] text-slate-500">Risk per trade ($)
            <input type="number" step="1" min="1" placeholder="for example 200" value={c.risk_usd ?? ""} onChange={(e) => setC({ ...c, risk_usd: e.target.value })} className={`${input} mt-1`} />
          </label>
          {symbols.map((s) => (
            <label key={s} className="text-[11px] text-slate-500">{LABEL[s]}: units in 1.00 lot
              <input type="number" step="any" min="0.0001" value={c.contracts?.[s] ?? 1} onChange={(e) => setC({ ...c, contracts: { ...c.contracts, [s]: e.target.value } })} className={`${input} mt-1`} />
            </label>
          ))}
        </div>
        <p className="text-[11px] text-slate-500">Check the units in MT5: Market Watch, right-click BTCUSD.m, Specification, Contract size. Bitcoin is usually 1.</p>
      </div>

      <label className="flex items-start gap-3 bg-slate-900 rounded-lg p-3 border border-slate-700 text-sm">
        <input type="checkbox" checked={c.one_campaign} onChange={(e) => setC({ ...c, one_campaign: e.target.checked })} className="mt-1 accent-red-500" />
        <span><span className="font-semibold">One open campaign per side</span>
          <span className="block text-xs text-slate-500">While a buy (or sell) is still active, a new signal on the same side is skipped, so correlated signals do not stack.</span></span>
      </label>
      <button onClick={() => save()} className="w-full bg-red-600 text-white font-semibold py-2 rounded-lg text-sm hover:brightness-110">Save bot settings</button>
      {msg && <p className="text-xs text-slate-400">{msg}</p>}
    </div>
  );
}
