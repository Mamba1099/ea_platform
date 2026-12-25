import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { LineChart, Play, Plug, Settings as Cog, Square, TerminalSquare } from "lucide-react";
import { downloadRecords, getBot, getBotLog, getForward, getSymbols, saveBotCfg, startBot, stopBot } from "../api";
import { useLive } from "../useLive";
import bg from "../assets/bot-bg.jpg";
import BotMark from "../components/bot/BotMark";
import Mt5Panel from "../components/bot/Mt5Panel";
import WatchCard from "../components/bot/WatchCard";

const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
const LEVEL = {
  info: "text-slate-300",
  signal: "text-red-300",
  order: "text-sky-300",
  warn: "text-amber-300",
  error: "text-rose-400",
  win: "text-emerald-400",
  loss: "text-rose-400",
};
const CHIP = {
  queued: "bg-amber-500/15 text-amber-300",
  sent: "bg-amber-500/15 text-amber-300",
  pending: "bg-sky-500/15 text-sky-300",
  open: "bg-emerald-500/15 text-emerald-300",
  closed: "bg-slate-700 text-slate-200",
  cancelled: "bg-slate-800 text-slate-500",
  cancel_req: "bg-slate-800 text-slate-400",
  failed: "bg-rose-500/15 text-rose-300",
  dry: "bg-violet-500/15 text-violet-300",
};

const VERDICT = {
  collecting: { label: "COLLECTING", box: "border-slate-700 bg-slate-900/60 text-slate-300" },
  undecided: { label: "UNDECIDED", box: "border-amber-700/60 bg-amber-950/30 text-amber-200" },
  pass: { label: "PASSED", box: "border-emerald-700/60 bg-emerald-950/30 text-emerald-200" },
  fail: { label: "FAILED", box: "border-rose-700/60 bg-rose-950/30 text-rose-200" },
};

export default function BotScreen() {
  const [bot, setBot] = useState(null);
  const [symbols, setSymbols] = useState([]);
  const [lines, setLines] = useState([]);
  const [showMt5, setShowMt5] = useState(false);
  const [showTerm, setShowTerm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [fwd, setFwd] = useState(null);
  const lastId = useRef(0);
  const termBox = useRef();

  const loadStatus = useCallback(() => {
    getBot().then((b) => { setBot(b); setErr(""); if (b.config.running) setShowTerm(true); }).catch((e) => setErr(e.message));
  }, []);
  const loadLog = useCallback(() => {
    getBotLog(lastId.current).then((all) => {
      const rows = all.filter((r) => r.id > lastId.current); // never show a line twice
      if (!rows.length) return;
      lastId.current = rows[rows.length - 1].id;
      setLines((l) => [...l, ...rows].slice(-400));
    }).catch(() => {});
  }, []);
  useEffect(() => { loadStatus(); loadLog(); getSymbols().then(setSymbols).catch(() => {}); }, [loadStatus, loadLog]);
  const loadFwd = useCallback(() => { getForward().then(setFwd).catch(() => {}); }, []);
  useEffect(() => { loadFwd(); }, [loadFwd]);
  useLive(loadFwd, 30000);
  useLive(loadStatus, 3000);
  useLive(loadLog, 2000);
  // keep the newest line in view by scrolling the terminal itself, never the page
  useEffect(() => { const el = termBox.current; if (el) el.scrollTop = el.scrollHeight; }, [lines]);

  const running = !!bot?.config.running;
  const live = !!bot?.config.live;
  const link = bot?.link;
  const max = bot?.config.max_trades ?? 3;
  const active = bot?.active ?? 0;
  const watched = (bot?.config.symbols ?? []).map((s) => symbols.find((x) => x.symbol === s)?.label ?? s);

  const toggle = async () => {
    if (!running && live && !window.confirm("LIVE mode: when a signal appears the bot will send real orders to your MT5 account. Start it?")) return;
    setBusy(true);
    try {
      const b = await (running ? stopBot() : startBot());
      setBot(b);
      setShowTerm(true);
      loadLog();
    } catch (e) { setErr(e.message); }
    setBusy(false);
  };

  const [showSym, setShowSym] = useState(false);
  const toggleSymbol = async (sym) => {
    const c = bot.config;
    const next = c.symbols.includes(sym) ? c.symbols.filter((x) => x !== sym) : [...c.symbols, sym];
    if (!next.length) { setErr("Keep at least one pair enabled"); return; }
    try { setBot(await saveBotCfg({ live: c.live, symbols: next, lots: c.lots, one_campaign: c.one_campaign ?? true })); setErr(""); } catch (e) { setErr(e.message); }
  };
  const glowText = { textShadow: "0 0 6px rgba(255,255,255,0.9), 0 0 20px rgba(239,68,68,0.85)" };
  const redGlow = running ? "shadow-[0_0_34px_rgba(239,68,68,0.65)]" : "shadow-[0_0_14px_rgba(239,68,68,0.25)]";

  return (
    <div className="relative isolate min-h-full bg-black/40">
      {/* photo: robot with red eyes (Pexels, free licence), darkened and faded out so the controls stay readable */}
      <div aria-hidden className="absolute inset-x-0 top-0 h-[78vh] -z-10 pointer-events-none [mask-image:linear-gradient(to_bottom,black_40%,transparent)]">
        <img src={bg} alt="" className="w-full h-full object-cover object-top opacity-55" />
        <div className="absolute inset-0 bg-gradient-to-b from-red-950/60 via-black/55 to-black" />
      </div>
    <div className="px-4 pt-6 pb-8 md:px-8 xl:px-10 space-y-5 max-w-screen-2xl mx-auto">
      {err && <p className="text-sm text-rose-300 bg-rose-950/60 border border-rose-800 rounded-lg p-3">{err}</p>}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1.1fr)_minmax(340px,0.9fr)] xl:items-center">
        {/* hero: avatar, title, status */}
        <section className="flex flex-col items-center text-center">
        <div className={`rounded-full ${redGlow} transition-shadow`}><BotMark on={running} size={190} /></div>
        <p className="mt-5 text-sm text-slate-400">Your trading with</p>
        <h1 className="mt-1 text-3xl md:text-4xl font-black uppercase tracking-[0.18em] text-white leading-tight" style={glowText}>GoldSync Bot</h1>
        <span className="mt-4 inline-flex items-center gap-2 rounded-full border-2 border-red-600/80 bg-black/60 px-5 py-2 text-xs font-bold shadow-[0_0_14px_rgba(239,68,68,0.35)]">
          <span className="text-white">Powered by</span><span className="text-red-500">Market Structure</span>
        </span>
        <p className="mt-3 flex items-center gap-2 text-xs">
          <span className={`w-2.5 h-2.5 rounded-full ${running ? "bg-emerald-400 shadow-[0_0_10px_#34d399] animate-pulse" : "bg-slate-600"}`} />
          <span className={running ? "text-emerald-400 font-semibold" : "text-slate-400"}>{running ? "Running" : "Stopped"}</span>
          <span className={`font-bold px-1.5 py-0.5 rounded ${live ? "bg-red-500/25 text-red-300" : "bg-violet-500/20 text-violet-300"}`}>{live ? "LIVE" : "DRY RUN"}</span>
        </p>
        </section>

        {/* round controls: MT5 · START/STOP · SYMBOLS */}
        <section className="flex items-center justify-center gap-5 md:gap-8">
        <button onClick={() => { setShowMt5((v) => !v); setShowSym(false); }} aria-label="MT5 connection"
          className={`relative w-[84px] h-[84px] md:w-24 md:h-24 rounded-full border-2 bg-gradient-to-b from-red-950/80 to-black flex flex-col items-center justify-center gap-1 text-red-400 active:scale-95 transition ${showMt5 ? "border-red-400 shadow-[0_0_22px_rgba(239,68,68,0.7)]" : "border-red-600/80 shadow-[0_0_14px_rgba(239,68,68,0.35)]"}`}>
          <Plug size={26} />
          <span className="text-[10px] font-black tracking-widest">MT5</span>
          <span className={`absolute top-2.5 right-3 w-2.5 h-2.5 rounded-full ${link?.connected ? "bg-emerald-400 shadow-[0_0_8px_#34d399]" : "bg-slate-600"}`} />
        </button>

        <div className="rounded-full p-2 border border-red-700/40 bg-black/30">
          <button disabled={busy || !bot} onClick={toggle} aria-label={running ? "Stop bot" : "Start bot"}
            className={`w-[104px] h-[104px] md:w-28 md:h-28 rounded-full border-[3px] border-red-500 bg-gradient-to-b from-red-900/90 to-black flex flex-col items-center justify-center gap-1 text-red-300 active:scale-95 transition disabled:opacity-50 ${running ? "shadow-[0_0_34px_rgba(239,68,68,0.85)]" : "shadow-[0_0_20px_rgba(239,68,68,0.5)]"}`}>
            {running ? <Square size={32} fill="currentColor" /> : <Play size={36} fill="currentColor" className="ml-1" />}
            <span className="text-[11px] font-black tracking-[0.25em]">{running ? "STOP" : "START"}</span>
          </button>
        </div>

        <button onClick={() => { setShowSym((v) => !v); setShowMt5(false); }} aria-label="Pairs"
          className={`w-[84px] h-[84px] md:w-24 md:h-24 rounded-full border-2 bg-gradient-to-b from-red-950/80 to-black flex flex-col items-center justify-center gap-1 text-red-400 active:scale-95 transition ${showSym ? "border-red-400 shadow-[0_0_22px_rgba(239,68,68,0.7)]" : "border-red-600/80 shadow-[0_0_14px_rgba(239,68,68,0.35)]"}`}>
          <LineChart size={26} />
          <span className="text-[10px] font-black tracking-widest">PAIRS</span>
        </button>
        </section>
      </div>

      {/* wide bot bar */}
      <div className="rounded-full bg-gradient-to-r from-red-700 via-red-600 to-red-700 py-3.5 px-5 text-center shadow-[0_0_22px_rgba(239,68,68,0.45)]">
        <p className="text-xs md:text-sm font-black uppercase tracking-[0.22em] text-white truncate">
          {watched.length ? watched.join(" + ") : "no pair"} · {running ? "running" : "stopped"}
        </p>
      </div>

      {/* trade slots: at most 3 at any time */}
      <div className="flex items-center gap-3">
        <span className="text-xs text-slate-400 w-24">Trades {active}/{max}</span>
        <div className="flex gap-2 flex-1">
          {Array.from({ length: max }, (_, i) => (
            <span key={i} className={`h-2 flex-1 rounded-full ${i < active ? "bg-red-500 shadow-[0_0_8px_rgba(239,68,68,0.8)]" : "bg-red-950"}`} />
          ))}
        </div>
        <Link to="../settings" className="text-slate-500 hover:text-slate-200" aria-label="Bot settings"><Cog size={16} /></Link>
      </div>

      <div className="grid gap-5 xl:grid-cols-2 xl:items-start">
      {showMt5 && (
        <section className="rounded-2xl border border-red-900/60 bg-black/50 p-4">
          <Mt5Panel link={link} symbols={symbols} />
        </section>
      )}
      {showSym && (
        <section className="rounded-2xl border border-red-900/60 bg-black/50 p-4 space-y-2">
          <p className="text-xs text-slate-400">Pairs the bot watches and trades</p>
          {symbols.map((s) => {
            const on = bot?.config.symbols.includes(s.symbol);
            return (
              <button key={s.symbol} onClick={() => toggleSymbol(s.symbol)}
                className={`w-full flex items-center justify-between rounded-xl border px-4 py-3 text-sm ${on ? "border-red-500/70 bg-red-500/10 text-white" : "border-slate-800 text-slate-500"}`}>
                <span className="font-semibold">{s.label}</span>
                <span className="font-mono text-xs text-slate-400">{s.price?.toLocaleString(undefined, { maximumFractionDigits: 2 })}</span>
                <span className={`text-[11px] font-bold ${on ? "text-red-400" : "text-slate-600"}`}>{on ? "ON" : "OFF"}</span>
              </button>
            );
          })}
        </section>
      )}

      {/* terminal: logs and the analyzer's signals */}
      {showTerm && (
        <section className="rounded-2xl border border-red-900/60 bg-black overflow-hidden xl:col-span-2">
          <div className="flex items-center justify-between px-3 py-2 bg-slate-950 border-b border-slate-800">
            <span className="flex items-center gap-2 text-xs font-semibold text-slate-300"><TerminalSquare size={14} className="text-red-500" /> Bot terminal</span>
            <span className={`text-[10px] font-bold ${running ? "text-emerald-400" : "text-slate-500"}`}>{running ? "LIVE FEED" : "STOPPED"}</span>
          </div>
          <div ref={termBox} className={`h-72 md:h-80 overflow-y-auto p-3 font-mono text-[12px] leading-relaxed space-y-0.5 ${running ? "" : "opacity-70"}`}>
            {!lines.length && <p className="text-slate-600">Waiting for the analyzer...</p>}
            {lines.map((l) => (
              <p key={l.id} className="break-words">
                <span className="text-slate-600">[{clock(l.ts)}]</span>{" "}
                <span className={LEVEL[l.level] ?? LEVEL.info}>{l.level === "signal" ? "▶ " : ""}{l.msg}</span>
              </p>
            ))}
            {running && <p className="text-red-400 animate-pulse">_</p>}
          </div>
        </section>
      )}

      {/* mapped setups: Telegram alerts and the confirmation watch */}
      <WatchCard />

      {/* forward test: what the strategy really did, per timeframe */}
      <section className="rounded-2xl border border-red-900/60 bg-black/50 p-3 md:p-4 xl:col-span-2">
        <h3 className="text-sm font-semibold">Forward test</h3>
        <div className="flex items-start justify-between gap-2 mb-2">
        <p className="text-[11px] text-slate-500">Every recorded signal with a finished outcome, scored by the simulator under the bot's rules. R is the average per order. A result is only meaningful once it has about {fwd?.need ?? 800} trades. The verdict follows fixed rules (30 trades before any reading, a fail from 150, a pass from 200 only if positive in both halves and on both pairs). It never changes any setting by itself.</p>
        <button onClick={() => downloadRecords().catch((e) => setErr(e.message))} className="flex-none rounded-lg border border-red-600/70 px-3 py-1.5 text-[11px] font-semibold text-red-300 hover:bg-red-950/50">Download records (CSV)</button>
        </div>
        {!fwd?.groups?.length && <p className="text-xs text-slate-500">No finished signals yet. They appear here after the signal's trade closes.</p>}
        <div className="space-y-1.5">
          {(fwd?.groups ?? []).map((g) => (
            <div key={`${g.tf}-${g.kind}`} className="bg-slate-950/60 rounded-lg px-3 py-2 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-200">M{g.tf} strategy <span className="font-normal text-slate-500">· {g.kind === "traded" ? "traded by the bot" : "followed, not traded"}</span></span>
                <span className={`font-semibold ${g.avg_r > 0 ? "text-emerald-400" : g.avg_r < 0 ? "text-rose-400" : "text-slate-300"}`}>{g.avg_r > 0 ? "+" : ""}{g.avg_r}R{g.ci != null ? ` ±${g.ci}` : ""}</span>
              </div>
              <p className="text-slate-500 mt-0.5">{g.n} trades · {Math.round(g.win * 100)}% wins · total {g.sum_r > 0 ? "+" : ""}{g.sum_r}R · {Math.min(100, Math.round((g.n / (fwd?.need || 800)) * 100))}% of the sample needed</p>
              {g.verdict && (
                <div className={`mt-1.5 rounded-md border px-2 py-1.5 ${VERDICT[g.verdict.state]?.box ?? ""}`}>
                  <p><span className="font-semibold">{VERDICT[g.verdict.state]?.label ?? g.verdict.state}</span> <span className="opacity-90">{g.verdict.text}</span></p>
                  {g.verdict.checks?.length > 0 && (
                    <ul className="mt-1 space-y-0.5 text-[11px] opacity-90">
                      {g.verdict.checks.map((c) => (
                        <li key={c.name}>{c.ok ? "✓" : "✗"} {c.name} <span className="opacity-70">({c.detail})</span></li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
        {bot?.slippage?.n > 0 && (
          <p className="text-[11px] text-slate-500 mt-2">Fills so far ({bot.slippage.n}): average {bot.slippage.avg_r > 0 ? "+" : ""}{bot.slippage.avg_r}R against the signal price (worst {bot.slippage.worst_r > 0 ? "+" : ""}{bot.slippage.worst_r}R)
            {bot.slippage.sim_avg_r != null ? `; the simulator assumed ${bot.slippage.sim_avg_r > 0 ? "+" : ""}${bot.slippage.sim_avg_r}R` : ""}. Positive means worse than the signal.</p>
        )}
      </section>

      {/* the bot's orders */}
      <section className="rounded-2xl border border-red-900/60 bg-black/50 p-3 md:p-4">
        <h3 className="text-sm font-semibold mb-2">Orders</h3>
        {!bot?.orders?.length && <p className="text-xs text-slate-500">Nothing yet. Orders appear here when the analyzer finds an entry while the bot is running.</p>}
        <div className="space-y-2">
          {(bot?.orders ?? []).slice(0, 12).map((o) => (
            <div key={o.id} className="flex items-center gap-3 text-xs bg-slate-950/60 rounded-lg px-3 py-2">
              <span className={`font-bold w-9 ${o.side === "buy" ? "text-emerald-400" : "text-rose-400"}`}>{o.side.toUpperCase()}</span>
              <div className="min-w-0 flex-1">
                <p className="text-slate-200 truncate">{o.symbol.replace(".m", "")} · {o.volume} lot · {o.entry.toFixed(2)}</p>
                <p className="text-slate-500 truncate">SL {o.sl.toFixed(2)} · TP {o.tp.toFixed(2)} ({o.tp_r}R)</p>
              </div>
              <div className="text-right">
                <span className={`inline-block px-2 py-0.5 rounded-full text-[10px] font-semibold ${CHIP[o.status] ?? CHIP.cancelled}`}>{o.status.replace("_", " ")}</span>
                {o.status === "closed" && <p className={`mt-0.5 font-semibold ${o.r > 0 ? "text-emerald-400" : "text-rose-400"}`}>{o.r > 0 ? "+" : ""}{o.r}R</p>}
                {o.status === "open" && o.profit != null && <p className={`mt-0.5 ${o.profit >= 0 ? "text-emerald-400" : "text-rose-400"}`}>{o.profit >= 0 ? "+" : ""}{o.profit.toFixed(2)}</p>}
              </div>
            </div>
          ))}
        </div>
      </section>
      </div>
    </div>
    </div>
  );
}
