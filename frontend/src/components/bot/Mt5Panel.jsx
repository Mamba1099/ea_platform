import { CheckCircle2, Circle, ShieldAlert, XCircle } from "lucide-react";

const Row = ({ k, children }) => (
  <div className="flex justify-between gap-3 py-1.5 border-b border-slate-800 last:border-0 text-xs">
    <span className="text-slate-500">{k}</span>
    <span className="text-slate-200 text-right min-w-0 truncate">{children}</span>
  </div>
);

const Flag = ({ ok, yes, no }) => (
  <span className={`inline-flex items-center gap-1 ${ok ? "text-emerald-400" : "text-amber-400"}`}>
    {ok ? <CheckCircle2 size={13} /> : <XCircle size={13} />} {ok ? yes : no}
  </span>
);

/** The MT5 link as the EA reports it: account, server, whether it may trade, which charts are alive. */
export default function Mt5Panel({ link, symbols = [] }) {
  const acc = link?.account ?? {};
  const on = !!link?.connected;
  const real = acc.mode === "real";
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <span className={`w-2.5 h-2.5 rounded-full ${on ? "bg-emerald-400 shadow-[0_0_10px_#34d399] animate-pulse" : "bg-slate-600"}`} />
        <span className={`font-semibold text-sm ${on ? "text-emerald-400" : "text-slate-400"}`}>
          {on ? "MT5 connected" : link?.last_seen ? `MT5 offline (last seen ${Math.round(link.age_s / 60)} min ago)` : "MT5 not connected"}
        </span>
      </div>

      {on ? (
        <div className="bg-slate-950/60 rounded-lg px-3 py-1">
          <Row k="Account">{acc.login} {acc.name ? `· ${acc.name}` : ""}</Row>
          <Row k="Server">{acc.server}</Row>
          <Row k="Type">
            <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold uppercase ${real ? "bg-amber-500/20 text-amber-300" : "bg-sky-500/20 text-sky-300"}`}>{acc.mode ?? "?"}</span>
            {real && <span className="text-amber-300 ml-1.5">real money</span>}
          </Row>
          <Row k="Balance / equity">{acc.balance?.toLocaleString()} / {acc.equity?.toLocaleString()} {acc.currency}</Row>
          <Row k="Leverage">1:{acc.leverage}</Row>
          <Row k="EA version">{link.version || "?"}</Row>
          <Row k="AutoTrading"><Flag ok={link.algo} yes="on" no="off, click AutoTrading in MT5" /></Row>
          <Row k="EA live orders"><Flag ok={link.orders_enabled} yes="allowed" no="blocked in the EA inputs" /></Row>
        </div>
      ) : (
        <ol className="text-xs text-slate-400 space-y-1.5 list-decimal pl-4">
          <li>Open MT5 and attach <b className="text-slate-200">GoldSync</b> v1.04 to the XAUUSD.m and BTCUSD.m charts.</li>
          <li>Allow WebRequest for <code className="text-slate-300">http://127.0.0.1:8000</code> (Tools, Options, Expert Advisors).</li>
          <li>Press F7 in MetaEditor to compile the new EA, then re-attach it.</li>
          <li>The account appears here within 10 seconds of the EA starting.</li>
        </ol>
      )}

      <div className="flex flex-wrap gap-2">
        {symbols.map((s) => {
          const age = link?.sym_age?.[s.symbol], ok = age != null && age < 45;
          return (
            <span key={s.symbol} className={`inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-full border ${ok ? "border-emerald-500/40 text-emerald-300 bg-emerald-500/10" : "border-slate-700 text-slate-500"}`}>
              {ok ? <CheckCircle2 size={12} /> : <Circle size={12} />} {s.label} chart
            </span>
          );
        })}
      </div>

      {on && !link.orders_enabled && (
        <p className="flex gap-2 text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-lg p-2.5">
          <ShieldAlert size={15} className="flex-none mt-0.5" />
          The EA is set to <b>Allow_Live_Orders = false</b>, so it will refuse every order. Set it to true in the EA inputs when you are ready to trade.
        </p>
      )}
      {on && real && !link.orders_enabled && (
        <p className="text-xs text-slate-500">This is a real-money account: the EA also needs <b>Allow_Real_Account = true</b>.</p>
      )}
    </div>
  );
}
