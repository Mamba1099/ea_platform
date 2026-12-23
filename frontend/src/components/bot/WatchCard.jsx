import { useCallback, useEffect, useState } from "react";
import { BellRing, Hourglass, Send } from "lucide-react";
import { backfillWatch, getWatch, setTelegram, testTelegram } from "../../api";
import { useLive } from "../../useLive";

const sign = (v) => (v > 0 ? "+" : "");
const STATUS = {
  watching: ["Watching", "text-sky-300"],
  confirmed: ["Confirmed", "text-emerald-300"],
  cancelled: ["Cancelled", "text-rose-300"],
  expired: ["Expired", "text-slate-400"],
};

export default function WatchCard() {
  const [d, setD] = useState(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [rmsg, setRmsg] = useState("");
  const load = useCallback(() => { getWatch().then(setD).catch(() => {}); }, []);
  useEffect(load, [load]);
  useLive(load, 15000);

  const tg = d?.telegram;
  const cmp = d?.compare;
  const test = async () => {
    setBusy(true); setMsg("");
    try { const r = await testTelegram(); setMsg(r.ok ? "Test message sent. Check Telegram." : `Not sent: ${r.detail}`); }
    catch (e) { setMsg(e.message); }
    setBusy(false); load();
  };
  const replay = async () => {
    setBusy(true); setRmsg("");
    try { const r = await backfillWatch(); setRmsg(`Replayed on the mapped history: ${r.added} signals added (${r.confirmed} confirmed, ${r.cancelled} cancelled, ${r.expired} expired).`); }
    catch (e) { setRmsg(e.message); }
    setBusy(false); load();
  };
  const toggle = async () => { await setTelegram(!tg.enabled).catch(() => {}); load(); };

  return (
    <section className="rounded-2xl border border-red-900/60 bg-black/50 p-3 md:p-4 space-y-3">
      <div className="flex items-center gap-2"><BellRing size={16} className="text-red-400" /><h3 className="text-sm font-semibold">Alerts and confirmation watch</h3></div>
      <p className="text-[11px] text-slate-500 leading-relaxed">
        A mapped setup is a place to look, not an entry. When the trading line maps one you get a Telegram message, then the next {d?.rules?.window ? d.rules.window * 5 : 60} minutes of M5 candles are
        watched for a structure shift back in the trade direction (an M5 close back through the move that made the retest). There is no stop while it waits: if nothing confirms in that time the setup simply expires. A confirmed setup <b className="text-slate-300">is the entry</b>, remapped, with its stop set from the new entry just beyond the pullback extreme: the bot places its orders on the next candle (when it is running), and Simulate and every record use the same entry and stop.
      </p>

      {tg && (
        <div className="rounded-lg bg-slate-950/60 border border-slate-800 p-2.5 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs">
              <span className="font-semibold text-slate-200">Telegram</span>{" "}
              {tg.configured
                ? <span className="text-emerald-400">set up</span>
                : <span className="text-amber-300">not set up</span>}
              {tg.configured && <span className={tg.enabled ? "text-slate-400" : "text-amber-300"}> · alerts {tg.enabled ? "on" : "off"}</span>}
            </p>
            <div className="flex gap-2">
              {tg.configured && <button onClick={toggle} className="rounded-md border border-slate-600 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800">{tg.enabled ? "Turn off" : "Turn on"}</button>}
              <button onClick={test} disabled={busy || !tg.configured} className="flex items-center gap-1 rounded-md bg-red-600 px-2.5 py-1 text-[11px] font-semibold text-white disabled:opacity-40"><Send size={12} />Send test</button>
            </div>
          </div>
          {!tg.configured && (
            <p className="text-[11px] text-amber-200/90 leading-relaxed">
              {tg.problem ?? "Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to the .env file on the PC. No restart is needed: the file is read each time."}
            </p>
          )}
          {msg && <p className="text-[11px] text-slate-300">{msg}</p>}
          {tg.last && <p className="text-[11px] text-slate-500">Last alert: {tg.last.kind} for setup #{tg.last.mapped_id}, {tg.last.ok ? "sent" : `failed (${tg.last.detail})`}.</p>}
        </div>
      )}

      <div>
        <p className="text-xs font-semibold text-slate-300 mb-1 flex items-center gap-1.5"><Hourglass size={13} />Watching now ({d?.active?.length ?? 0})</p>
        {!d?.active?.length && <p className="text-[11px] text-slate-600">Nothing is being watched. A new mapped setup starts a watch by itself.</p>}
        <div className="space-y-1">
          {(d?.active ?? []).map((w) => (
            <div key={w.id} className="flex items-center justify-between gap-2 rounded-md bg-slate-950/60 px-2.5 py-1.5 text-xs">
              <span className="text-slate-200">{w.label} <span className={w.side === "sell" ? "text-rose-300" : "text-emerald-300"}>{w.side.toUpperCase()}</span> <span className="text-slate-500">zone {w.entry.toFixed(2)}, no stop yet</span></span>
              <span className="text-sky-300 flex-none">{w.minutes_left} min left</span>
            </div>
          ))}
        </div>
      </div>

      {cmp?.paired > 0 && (
        <div className="rounded-lg bg-slate-950/60 border border-slate-800 p-2.5 text-xs space-y-1">
          <p className="font-semibold text-slate-200">{cmp.paired} setups finished: {cmp.confirmed.n} confirmed and traded</p>
          <p className="text-slate-400">The strategy: <b className="text-slate-200">{sign(cmp.confirmed.sum_r)}{cmp.confirmed.sum_r}R</b>{cmp.confirmed.avg_r != null && ` (${sign(cmp.confirmed.avg_r)}${cmp.confirmed.avg_r}R each ±${cmp.confirmed.ci ?? "?"})`}</p>
          <p className="text-slate-500">Expired {cmp.expired.n} · no room left {cmp.cancelled.n} (no trade, no stop: a setup only has a stop once its entry confirms).
            {" "}By form: {["choch", "displacement", "rejection", "engulf"].filter((k) => cmp.by_kind?.[k]?.n).map((k) => `${{ choch: "structure shift", displacement: "displacement", rejection: "rejection", engulf: "engulfing" }[k]} ${cmp.by_kind[k].n} trades, ${sign(cmp.by_kind[k].avg_r)}${cmp.by_kind[k].avg_r}R`).join(" · ") || "none yet"}.</p>
          {cmp.by_grade && (cmp.by_grade.A.n > 0 || cmp.by_grade.B.n > 0) && (
            <div className="border-t border-slate-800 pt-1.5 space-y-0.5">
              <p className="text-slate-300 font-semibold">Labels recorded for the forward test (nothing is filtered by them)</p>
              {[["A", "Grade A: 1.2R or more of room left at the entry (full size)"], ["B", "Grade B: less room (about half size)"]].map(([g, t]) => cmp.by_grade[g].n > 0 && (
                <p key={g} className="text-slate-400">{t}: {cmp.by_grade[g].n} trades, <b className="text-slate-200">{sign(cmp.by_grade[g].sum_r)}{cmp.by_grade[g].sum_r}R</b> ({sign(cmp.by_grade[g].avg_r)}{cmp.by_grade[g].avg_r}R each)</p>
              ))}
              {[["d1", "D1 trend"], ["h4", "H4 trend"]].map(([k, name]) => {
                const w = cmp.by_tag?.[`${k}_with`], a = cmp.by_tag?.[`${k}_against`];
                return (w?.n > 0 || a?.n > 0) && (
                  <p key={k} className="text-slate-400">{name}: with it {w.n} trades{w.avg_r != null && ` (${sign(w.avg_r)}${w.avg_r}R each)`} · against it {a.n} trades{a.avg_r != null && ` (${sign(a.avg_r)}${a.avg_r}R each)`}</p>
                );
              })}
              {["us_open", "us_late", "overnight"].some((k) => cmp.by_tag?.[k]?.n > 0) && (
                <p className="text-slate-400">Session: {[["us_open", "US open"], ["us_late", "US afternoon"], ["overnight", "overnight"]].map(([k, name]) => { const b = cmp.by_tag?.[k]; return b ? `${name} ${b.n} trades${b.avg_r != null ? ` (${sign(b.avg_r)}${b.avg_r}R each)` : ""}` : null; }).filter(Boolean).join(" · ")}</p>
              )}
              {(cmp.by_tag?.weekend?.n > 0 || cmp.by_tag?.weekday?.n > 0) && (
                <p className="text-slate-400">Weekdays: {cmp.by_tag.weekday.n} trades{cmp.by_tag.weekday.avg_r != null && ` (${sign(cmp.by_tag.weekday.avg_r)}${cmp.by_tag.weekday.avg_r}R each)`} · weekend: {cmp.by_tag.weekend.n} trades{cmp.by_tag.weekend.avg_r != null && ` (${sign(cmp.by_tag.weekend.avg_r)}${cmp.by_tag.weekend.avg_r}R each)`}</p>
              )}
              <p className="text-[11px] text-slate-600">These splits were found on the history, so the history cannot confirm them. Judge them on live trades only, after about 40.</p>
            </div>
          )}
          <p className="text-[11px] text-slate-600">Under about 100 signals these differences are inside the margin of error. Do not switch the bot on one good week.</p>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button onClick={replay} disabled={busy} className="rounded-md border border-slate-600 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800 disabled:opacity-40">Replay the watch on mapped history</button>
        {rmsg && <span className="text-[11px] text-slate-400">{rmsg}</span>}
        <span className="text-[11px] text-slate-600">Adds past signals to the comparison above. Nothing is sent to Telegram.</span>
      </div>

      {(d?.recent?.length ?? 0) > 0 && (
        <details className="rounded-lg border border-slate-800 bg-slate-950/40">
          <summary className="cursor-pointer px-2.5 py-2 text-xs font-semibold text-slate-300">Recent watches ({d.recent.length})</summary>
          <div className="px-2.5 pb-2 divide-y divide-slate-900">
            {d.recent.map((w) => {
              const [label, cls] = STATUS[w.status] ?? [w.status, "text-slate-300"];
              return (
                <div key={w.id} className="py-1.5 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-slate-300">#{w.id} {w.label} {w.side} · <span className={cls}>{label}{w.kind ? ` (${w.kind})` : ""}</span>{w.grade && <span className={`ml-1.5 text-[10px] font-bold px-1.5 py-0.5 rounded-full ${w.grade === "A" ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`}>{w.grade}</span>}</span>
                    <span className="text-slate-400 flex-none">{w.status === "confirmed" ? (w.final ? `${sign(w.r)}${w.r?.toFixed(2)}R` : "running") : "no trade"}</span>
                  </div>
                  {w.why && <p className="text-[11px] text-slate-500">{w.why}</p>}
                </div>
              );
            })}
          </div>
        </details>
      )}
    </section>
  );
}
