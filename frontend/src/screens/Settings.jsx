import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Key, Database, SlidersHorizontal, LogOut, Plug, Bot, History, Eraser } from "lucide-react";
import { getBot, getSimCfg, getStatus, getSymbols, saveSimCfg } from "../api";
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
  const [clock, setClock] = useState(null);

  useEffect(() => {
    getSimCfg().then(setSim).catch(() => {});
    getSymbols().then(setSymbols).catch(() => {});
    getStatus().then((s) => setClock(s.clock ?? null)).catch(() => {});
  }, []);
  const loadLink = () => getBot().then((b) => setLink(b.link)).catch(() => {});
  useEffect(() => { loadLink(); }, []);
  useLive(loadLink, 5000);

  const saveSim = async () => {
    try {
      await saveSimCfg({ broker_offset_h: sim.broker_offset_h === "auto" ? "auto" : String(Number(sim.broker_offset_h)) });
      setMsg("Saved.");
    } catch (e) { setMsg(e.message); }
  };
  const logout = () => { useStore.getState().logout(); nav("/welcome", { replace: true }); };

  return (
    <div className="p-4 md:p-8 xl:p-10 space-y-5">
      <header>
        <h1 className="text-2xl font-bold">Settings</h1>
        <p className="text-sm text-slate-400">Configuration</p>
      </header>

      <div className="grid gap-4 md:grid-cols-2 xl:gap-5 md:items-start">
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

        <Card icon={SlidersHorizontal} tone="text-amber-400" title="Strategy (fixed)">
          {sim && (
            <div className="space-y-3">
              <p className="text-[11px] text-slate-500 leading-relaxed">
                One strategy runs everywhere: Analysis, Simulate, the saved records, the forward test and the bot. Its rules are fixed in the code so the
                evidence stays comparable. Version <span className="text-slate-300">{sim.strategy_version}</span>.
              </p>
              <ol className="space-y-2 text-xs text-slate-300 list-decimal pl-4 leading-relaxed">
                <li><b>Setup.</b> On M15, a confirmed lower high (or higher low) inside the external trend (swings of at least 2 ATR), validated by an external break of structure,
                  with the H4 external trend in agreement and at least 1R of room to the previous extreme. A mapped setup has no stop: the stop is only set from the new entry, once a candle touches it.</li>
                <li><b>Confirmation.</b> A setup is not an entry. For up to {sim.watch?.window * 5} minutes the M5 candles are watched for a structure shift:
                  price returns to the zone, then a candle closes back through the move that made the retest. If nothing forms in that time, there is no trade. There is no stop while it waits.</li>
                <li><b>Entry.</b> The setup is remapped at the confirmation. The new entry is a price LEVEL, where the confirming candle closed: there is no trade and no stop until a candle touches it (up to 60 minutes; otherwise no fill). Then the stop is set from that new entry, just beyond the pullback extreme made since the signal,
                  and three orders measured on that new risk: 1R, the previous extreme, and a runner. The stop moves to breakeven
                  at {sim.manage_be_r}R, then trails {sim.manage_trail_r}R behind the best price from {sim.manage_trail_start_r}R.</li>
                <li><b>Grade.</b> Every confirmed setup is traded, and labelled by the room left at the real entry: grade A has 1.2R or more to the previous
                  extreme (suggested size: full), grade B has less (about half). It is a label, not a filter. The H4 and D1 trend and the broker hour are
                  recorded with each signal too, with the session (US open, US afternoon or overnight, in New York time, because Bitcoin follows the US stock market)
                  and a weekend flag, so the forward test can be split later. H4 and D1 candles run on UTC, like most Bitcoin charts.</li>
              </ol>
              <p className="text-[11px] text-slate-500 leading-relaxed">
                To change any of this, the code is changed and the version number goes up, so every record says which rules produced it.
              </p>
              <label className="block text-xs text-slate-400">Broker clock (the time MT5 stamps on every candle)
                <select value={sim.broker_offset_h === "auto" ? "auto" : "fixed"}
                  onChange={(e) => setSim({ ...sim, broker_offset_h: e.target.value === "auto" ? "auto" : String(sim.broker_offset_now_h ?? 2) })} className={`${input} mt-1`}>
                  <option value="auto">Automatic (recommended)</option>
                  <option value="fixed">A fixed number of hours</option>
                </select>
              </label>
              {sim.broker_offset_h !== "auto" && (
                <label className="block text-xs text-slate-400">Hours ahead of UTC
                  <input type="number" step="1" value={sim.broker_offset_h} onChange={(e) => setSim({ ...sim, broker_offset_h: e.target.value })} className={`${input} mt-1`} />
                </label>
              )}
              <p className="text-[11px] text-slate-500">
                JustMarkets runs UTC+2 in winter and UTC+3 in summer (it changes on the last Sunday of March and of October). Automatic follows that by itself, so
                nothing needs changing twice a year. Right now the clock is UTC+{sim.broker_offset_now_h ?? "?"}. A fixed value would be an hour wrong for seven months.
              </p>
              {clock && clock.feed_offset_h != null && (
                <p className={`text-[11px] ${clock.ok ? "text-emerald-400" : "text-rose-300"}`}>
                  {clock.ok ? "The live candle feed agrees with this clock." : `The live candle feed says the broker clock is UTC${clock.feed_offset_h >= 0 ? "+" : ""}${clock.feed_offset_h}, not UTC+${clock.offset_h}. Set it here.`}
                </p>
              )}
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
