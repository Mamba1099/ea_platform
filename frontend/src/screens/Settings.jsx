import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Key, Database, SlidersHorizontal, LogOut, Plug, Bot, History, Eraser } from "lucide-react";
import { getBot, getSimCfg, getSymbols, saveSimCfg } from "../api";
import { useLive } from "../useLive";
import Mt5Panel from "../components/bot/Mt5Panel";
import BotConfig from "../components/bot/BotConfig";
import HistoryList from "../components/HistoryList";
import MaintenanceCard from "../components/MaintenanceCard";
import { useStore } from "../store";

const Card = ({ icon: Icon, tone, title, children }) => (
  <div className="bg-slate-800 rounded-xl p-4 border border-slate-700">
    <div className="flex items-center gap-3 mb-3"><Icon size={20} className={tone} /><h2 className="font-semibold">{title}</h2></div>
    {children}
  </div>
);
const input = "w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-200 focus:outline-none focus:border-blue-500";

export default function SettingsScreen() {
  const nav = useNavigate();
  const [sim, setSim] = useState(null);
  const [msg, setMsg] = useState("");
  const [link, setLink] = useState(null);
  const [symbols, setSymbols] = useState([]);

  useEffect(() => {
    getSimCfg().then(setSim).catch(() => {});
    getSymbols().then(setSymbols).catch(() => {});
  }, []);
  const loadLink = () => getBot().then((b) => setLink(b.link)).catch(() => {});
  useEffect(() => { loadLink(); }, []);
  useLive(loadLink, 5000);

  const saveSim = async () => {
    try {
      await saveSimCfg({
        sim_rr: Number(sim.sim_rr), broker_offset_h: Number(sim.broker_offset_h), sim_fill_bars: Math.round(Number(sim.sim_fill_bars)),
        struct_tf: Number(sim.struct_tf), struct_swing: Math.round(Number(sim.struct_swing)),
        entry_retrace: Number(sim.entry_retrace), entry_buffer: Number(sim.entry_buffer),
        entry_floor: Number(sim.entry_floor), entry_mode: sim.entry_mode,
        manage_be_r: Number(sim.manage_be_r), manage_trail_start_r: Number(sim.manage_trail_start_r), manage_trail_r: Number(sim.manage_trail_r),
        sim_entry: sim.sim_entry ?? "confirmed",
      });
      setMsg("Saved. Applies to trades not yet closed.");
    } catch (e) { setMsg(e.message); }
  };
  const logout = () => { useStore.getState().logout(); nav("/welcome", { replace: true }); };

  return (
    <div className="p-4 md:p-8 space-y-4">
      <header>
        <h1 className="text-2xl font-bold">Settings</h1>
        <p className="text-sm text-slate-400">Configuration</p>
      </header>

      <div className="grid gap-3 md:grid-cols-2 md:items-start">
        <Card icon={Plug} tone="text-red-400" title="MT5 account">
          <Mt5Panel link={link} symbols={symbols} />
          <p className="text-[11px] text-slate-500 mt-3">The EA links the account: it reports the login and sends the orders. No MT5 password is ever stored here.</p>
        </Card>

        <Card icon={Bot} tone="text-red-400" title="Bot">
          <BotConfig />
        </Card>

        <Card icon={History} tone="text-sky-400" title="Signal history">
          <HistoryList />
        </Card>

        <Card icon={Key} tone="text-blue-400" title="MT5 Sync API Key">
          <p className="text-xs text-slate-400">The EA authenticates with <code>EA_API_KEY</code> from the <code>.env</code> file next to <code>main.py</code>. Paste it into the EA's <code>API_Key</code> input. It is never shown here.</p>
        </Card>

        <Card icon={SlidersHorizontal} tone="text-amber-400" title="Strategy & simulation">
          {sim && (
            <div className="space-y-3">
              <label className="block text-xs text-slate-400">Market structure timeframe
                <select value={sim.struct_tf} onChange={(e) => setSim({ ...sim, struct_tf: e.target.value })} className={`${input} mt-1`}>
                  {[["5", "M5"], ["15", "M15"], ["30", "M30"], ["60", "H1"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <p className="text-[11px] text-slate-500 leading-relaxed">
                Entry rule: a confirmed lower high (or higher low) inside the external trend, validated by an external break of structure (a break of a
                small internal swing is not enough), with the H1 external trend in agreement and at least 1R of room to the previous external extreme.
                The stop sits beyond that swing.
              </p>
              <label className="block text-xs text-slate-400">Entry model (Simulate and the bot)
                <select value={sim.entry_mode} onChange={(e) => setSim({ ...sim, entry_mode: e.target.value })} className={`${input} mt-1`}>
                  <option value="market">Market: enter at the next candle open</option>
                  <option value="limit">Limit: wait for price to return to the entry</option>
                </select>
              </label>
              <label className="block text-xs text-slate-400">Simulated entry (Simulate and the saved simulations)
                <select value={sim.sim_entry ?? "confirmed"} onChange={(e) => setSim({ ...sim, sim_entry: e.target.value })} className={`${input} mt-1`}>
                  <option value="confirmed">After a confirmation: wait for a structure shift on M5</option>
                  <option value="immediate">Immediately at the mapped entry (what the bot trades)</option>
                </select>
              </label>
              <p className="text-[11px] text-slate-500 leading-relaxed">
                Confirmed: after a setup is mapped, the next 60 minutes of M5 candles are watched. The simulated trade starts on the candle after a structure
                shift (price returns to the zone, then an M5 candle closes back through the move that made the retest), with the same stop. If price reaches the stop first, or nothing forms, there is no trade (0R, not counted). New and saved
                simulations follow this setting, and the result from entering at once is kept next to each one. Real bot orders are not affected.
              </p>
              <div className="rounded-lg border border-slate-700 p-3 space-y-3">
                <p className="text-xs font-semibold text-slate-300">Trade management</p>
                {[
                  ["manage_be_r", "Move the stop to breakeven after this much profit (R, 0 = off)"],
                  ["manage_trail_start_r", "Start trailing the stop after this much profit (R)"],
                  ["manage_trail_r", "Trail the stop this far behind the best price (R, 0 = off)"],
                ].map(([k, l]) => (
                  <label key={k} className="block text-xs text-slate-400">{l}
                    <input type="number" step="0.1" value={sim[k]} onChange={(e) => setSim({ ...sim, [k]: e.target.value })} className={`${input} mt-1`} />
                  </label>
                ))}
              </div>

              <details className="rounded-lg border border-slate-700 p-3 group">
                <summary className="text-xs font-semibold text-slate-300 cursor-pointer select-none">Advanced rules</summary>
                <p className="text-[11px] text-slate-500 mt-2">These change which entries the main trading line takes, so its earlier results stop matching. Change one at a time and leave it running.</p>
                <div className="space-y-3 mt-3">
                  {[
                    ["entry_buffer", "Stop buffer beyond the confirmed swing (x ATR14)"],
                    ["entry_floor", "Minimum stop distance (x ATR14, 0 = off). Stops tighter than this are widened"],
                    ["entry_retrace", "Min pullback of the swing's own leg before an entry (0 to 1)"],
                    ["sim_fill_bars", "Limit order expires after (M5 bars)"],
                    ["struct_swing", "Swing size (bars each side of a pivot, 1-10)"],
                    ["broker_offset_h", "Broker clock offset from UTC (hours)"],
                  ].map(([k, l]) => (
                    <label key={k} className="block text-xs text-slate-400">{l}
                      <input type="number" step={k === "struct_swing" || k === "sim_fill_bars" ? 1 : 0.1} value={sim[k]} onChange={(e) => setSim({ ...sim, [k]: e.target.value })} className={`${input} mt-1`} />
                    </label>
                  ))}
                </div>
              </details>

              <button onClick={saveSim} className="w-full bg-slate-700 text-white py-2 rounded-lg text-sm">Save</button>
              {msg && <p className="text-xs text-slate-400">{msg}</p>}
            </div>
          )}
        </Card>

        <div className="space-y-3">
          <Card icon={Database} tone="text-emerald-400" title="Database">
            <p className="text-xs text-emerald-400">Local SQLite (market_data.db)</p>
          </Card>
          <Card icon={Eraser} tone="text-amber-400" title="Clear junk and cache">
            <MaintenanceCard />
          </Card>
          <button onClick={logout} className="w-full flex items-center justify-center gap-2 bg-slate-800 border border-slate-700 text-rose-400 py-3 rounded-xl text-sm font-medium">
            <LogOut size={16} /> Sign out
          </button>
        </div>
      </div>
    </div>
  );
}
