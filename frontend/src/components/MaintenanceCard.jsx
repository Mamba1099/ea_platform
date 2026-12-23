import { useEffect, useState } from "react";
import { getMaintenance, runClean } from "../api";
import { useStore } from "../store";

const mb = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(0, Math.round(b / 1024))} KB`);

// Clears things the app can rebuild or never needs again. It never touches signals, trades, users, settings or MT5 bars.
export default function MaintenanceCard() {
  const [p, setP] = useState(null);
  const [pick, setPick] = useState({ caches: true, log: true, orders: true, pycache: true, vacuum: true, backups: false });
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  const load = () => getMaintenance().then(setP).catch((e) => setMsg(e.message));
  useEffect(() => { load(); }, []);

  const rows = p && [
    ["caches", "Server memory caches", `${p.caches} entries`, "rebuilt automatically"],
    ["log", "Bot terminal log", `${p.log_rows} lines`, "the Bot page terminal starts empty"],
    ["orders", "Bot orders that never traded", `${p.junk_orders} records`, "dry-run, skipped, cancelled and failed. Open and pending orders are never removed"],
    ["pycache", "Python cache files", mb(p.pycache.bytes), "recreated on the next start"],
    ["vacuum", "Shrink the database file", p.reclaimable_bytes ? `${mb(p.reclaimable_bytes)} free inside` : "compact", "rewrites market_data.db to give back unused space"],
    ["backups", "Database backups (.bak)", p.backups.length ? `${p.backups.length} files, ${mb(p.backups.reduce((a, b) => a + b.bytes, 0))}` : "none", "kept by default; deleting them cannot be undone"],
  ];

  const clean = async () => {
    if (pick.backups && !window.confirm("Delete the database backup files? This cannot be undone.")) return;
    setBusy(true); setMsg("");
    try {
      const r = await runClean(pick);
      const bits = [];
      if (r.caches != null) bits.push(`${r.caches} cache entries`);
      if (r.log_rows != null) bits.push(`${r.log_rows} log lines`);
      if (r.orders != null) bits.push(`${r.orders} orders`);
      if (r.pycache != null) bits.push(`${r.pycache} cache folders`);
      if (r.backups != null) bits.push(`${r.backups} backups`);
      setMsg(`Cleared: ${bits.join(", ") || "nothing selected"}${r.freed_bytes ? `. Database shrank by ${mb(r.freed_bytes)}` : ""}${typeof r.vacuum === "string" && r.vacuum !== "ok" ? `. Shrink ${r.vacuum}` : ""}.`);
      load();
    } catch (e) { setMsg(e.message); } finally { setBusy(false); }
  };

  // this device: forget the saved page state (selected signal, symbol) but stay signed in
  const clearDevice = () => {
    const t = useStore.getState().token;
    sessionStorage.clear();
    useStore.setState({ symbol: "BTCUSD.m", simId: null, token: t });
    setMsg("This device's saved view was reset. You are still signed in.");
  };

  return (
    <div className="space-y-3">
      <p className="text-xs text-slate-400">Clears junk and caches. Your signals, trades, results, logins, settings and MT5 candles are never touched.</p>
      {p ? (
        <ul className="space-y-1.5">
          {rows.map(([k, label, size, hint]) => (
            <li key={k}>
              <label className="flex items-start gap-2.5 text-sm cursor-pointer">
                <input type="checkbox" checked={!!pick[k]} onChange={(e) => setPick({ ...pick, [k]: e.target.checked })} className="mt-1 accent-blue-500" />
                <span className="min-w-0">
                  <span className="text-slate-200">{label}</span> <span className="text-slate-500">· {size}</span>
                  <span className="block text-[11px] text-slate-500">{hint}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      ) : <p className="text-xs text-slate-500">Loading...</p>}
      <div className="flex gap-2">
        <button onClick={clean} disabled={busy || !p} className="flex-1 bg-slate-700 hover:bg-slate-600 disabled:opacity-50 text-white py-2 rounded-lg text-sm">{busy ? "Cleaning..." : "Clean selected"}</button>
        <button onClick={clearDevice} className="flex-1 border border-slate-600 text-slate-300 py-2 rounded-lg text-sm">Reset this device</button>
      </div>
      {msg && <p className="text-xs text-slate-400">{msg}</p>}
      {p && <p className="text-[11px] text-slate-600">Database {mb(p.db_bytes)}</p>}
    </div>
  );
}
