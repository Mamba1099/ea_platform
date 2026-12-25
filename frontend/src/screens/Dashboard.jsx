import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Radio, ScanText, Play } from "lucide-react";
import { getDashboard, getStatus } from "../api";
import { useLive } from "../useLive";
import ReviewCard from "../components/ReviewCard";

const Card = ({ children, className = "" }) => (
  <div className={`bg-slate-800 rounded-xl p-4 border border-slate-700 ${className}`}>{children}</div>
);

function Stat({ label, value, tone = "text-slate-100" }) {
  return (
    <Card>
      <p className="text-xs text-slate-400">{label}</p>
      <p className={`text-2xl font-bold mt-1 ${tone}`}>{value}</p>
    </Card>
  );
}

function Curve({ points }) {
  if (points.length < 2) return <p className="text-xs text-slate-500">Needs 2+ closed trades.</p>;
  const all = [0, ...points];
  const lo = Math.min(...all), hi = Math.max(...all), W = 300, H = 80;
  const xy = all.map((v, i) => `${(i / (all.length - 1)) * W},${H - ((v - lo) / (hi - lo || 1)) * (H - 8) - 4}`).join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-20">
      <polyline points={xy} fill="none" stroke="#3b82f6" strokeWidth="2" />
    </svg>
  );
}

export default function DashboardScreen() {
  const [st, setSt] = useState(null);
  const [d, setD] = useState(null);

  const load = () => {
    getStatus().then(setSt).catch(() => setSt({ offline: true }));
    getDashboard().then(setD).catch(() => {});
  };
  useEffect(load, []);
  useLive(load, 10000);

  const live = st?.live;
  const winRate = d?.trades ? `${Math.round((d.wins / d.trades) * 100)}%` : "-";
  const pipeline = [
    [Radio, "1. Sync", st?.offline ? "Backend offline" : live ? "Live: candles arriving from MT5" : "No recent candles (market closed or EA/server stopped)", live ? "text-emerald-400" : "text-amber-400", "dashboard"],
    [ScanText, "2. Analyse", `${d?.signals ?? 0} entries saved from the market structure`, "text-slate-300", "../analysis"],
    [Play, "3. Simulate", `${d?.trades ?? 0} trades closed, ${d?.pending ?? 0} signals not yet simulated`, "text-slate-300", "../simulate"],
  ];

  return (
    <div className="p-4 md:p-8 xl:p-10 space-y-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <h1 className="text-2xl font-bold">Dashboard</h1>
        <p className="text-sm text-slate-400">What the system is doing right now</p>
      </header>

      {/* Pipeline explainer */}
      <div className="grid gap-3 md:grid-cols-3">
        {pipeline.map(([Icon, t, desc, tone, to]) => (
          <Link key={t} to={to} className="block">
            <Card className="h-full hover:border-slate-500 transition-colors">
              <div className="flex items-center gap-2 mb-1"><Icon size={16} className="text-blue-400" /><h2 className="font-semibold text-sm">{t}</h2></div>
              <p className={`text-xs ${tone}`}>{desc}</p>
            </Card>
          </Link>
        ))}
      </div>

      <ReviewCard />

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <Stat label="Analyses" value={d?.analyses ?? "-"} />
        <Stat label="Closed trades" value={d?.trades ?? "-"} />
        <Stat label="Win rate" value={winRate} tone="text-emerald-400" />
        <Stat label="Avg R / Total R" value={d?.avg_r != null ? `${d.avg_r} / ${d.total_r}` : "-"} tone={d?.total_r < 0 ? "text-rose-400" : "text-slate-100"} />
      </div>

      {d?.by_type && Object.keys(d.by_type).length > 0 && (
        <Card>
          <h2 className="text-sm font-semibold mb-1">Results by entry type</h2>
          <p className="text-xs text-slate-400 mb-3">Closed simulated trades. Shift = first pullback after a structure shift, continuation = pullback inside a trend.</p>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-sm">
            {["shift", "continuation", "legacy"].filter((k) => d.by_type[k]).map((k) => {
              const a = d.by_type[k];
              return (
                <div key={k} className="bg-slate-800 border border-slate-700 rounded-xl p-3">
                  <p className="text-xs text-slate-400 capitalize">{k === "legacy" ? "older (Barchart) trades" : k}</p>
                  <p className="font-semibold mt-0.5">{a.trades} {a.trades === 1 ? "trade" : "trades"} · {Math.round((a.wins / a.trades) * 100)}% win</p>
                  <p className={`text-xs mt-0.5 ${a.avg_r < 0 ? "text-rose-400" : "text-emerald-400"}`}>avg {a.avg_r}R</p>
                </div>
              );
            })}
          </div>
          {d.trades < 30 && <p className="text-[11px] text-slate-500 mt-2">Under 30 trades this is noise, not evidence.</p>}
        </Card>
      )}

      {[["by_htf", "Results by higher timeframe", "With = the H4 (and the lower timeframes) bias agreed with the trade direction when it formed.", ["with", "mixed", "against", "unknown"], { with: "With", mixed: "Mixed", against: "Against", unknown: "Unknown" }],
        ["by_session", "Results by session", "Bitcoin follows the US stock market (New York time): US open 08-12, US afternoon 12-19, overnight 19-08 (Asia and Europe).", ["us_open", "us_late", "overnight", "asian", "london", "newyork"], { us_open: "US open", us_late: "US afternoon", overnight: "Overnight", asian: "Asian", london: "London", newyork: "New York" }]].map(([key, title, note, order, names]) =>
        d?.[key] && Object.keys(d[key]).length > 0 && (
          <Card key={key}>
            <h2 className="text-sm font-semibold mb-1">{title}</h2>
            <p className="text-xs text-slate-400 mb-3">{note}</p>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-sm">
              {order.filter((k) => d[key][k]).map((k) => {
                const a = d[key][k];
                return (
                  <div key={k} className="bg-slate-800 border border-slate-700 rounded-xl p-3">
                    <p className="text-xs text-slate-400">{names[k]}</p>
                    <p className="font-semibold mt-0.5">{a.wins}W / {a.trades - a.wins}L</p>
                    <p className={`text-xs mt-0.5 ${a.avg_r < 0 ? "text-rose-400" : "text-emerald-400"}`}>avg {a.avg_r}R</p>
                  </div>
                );
              })}
            </div>
          </Card>
        ))}

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        <Card className="xl:col-span-1">
          <h2 className="text-sm font-semibold mb-2">Equity curve (R)</h2>
          <Curve points={d?.curve ?? []} />
          {d?.trades < 30 && <p className="text-[11px] text-slate-500 mt-2">Under 30 trades: treat results as noise, not proof.</p>}
        </Card>

        <Card>
          <h2 className="text-sm font-semibold mb-2">Latest signal</h2>
          {d?.last ? (
            <div className="text-sm space-y-1">
              <p>{d.last.setup ?? d.last.signal ?? "No signal"}</p>
              {d.last.level != null && <p className="text-xs text-slate-400">Entry level {Number(d.last.level).toFixed(2)}</p>}
              <p className="text-xs text-slate-500">{new Date(d.last.created_at * 1000).toLocaleString()}</p>
            </div>
          ) : <p className="text-xs text-slate-500">Nothing yet. Open Analysis and simulate an entry the strategy found.</p>}
        </Card>

        <Card className="p-0 divide-y divide-slate-700">
          <h2 className="text-sm font-semibold p-4">Data feeds</h2>
          {st?.feeds?.length ? st.feeds.map((f) => (
            <div key={f.symbol + f.timeframe} className="px-4 py-3 text-sm">
              <div className="flex justify-between">
                <span>{f.symbol} M{f.timeframe}</span>
                <span className="text-xs text-slate-400">{f.bars} bars · {f.age_s < 5400 ? `${Math.max(0, Math.round(f.age_s / 60))}m` : `${(f.age_s / 3600).toFixed(1)}h`} ago</span>
              </div>
              {f.holes?.length > 0 && (
                <p className="text-[11px] text-amber-300 mt-1 leading-relaxed">
                  Missing candles in the last 3 days: {f.holes.map((h) => `${h.from} to ${h.to} (${h.missing})`).join(", ")}. The EA asks MT5 for them every few minutes and
                  fills them in; one that stays is a stretch MT5 has no data for.
                </p>
              )}
            </div>
          )) : <p className="px-4 py-3 text-xs text-slate-500">No bars received yet.</p>}
        </Card>
      </div>
    </div>
  );
}
