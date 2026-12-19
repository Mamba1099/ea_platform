// Everything the Simulate screen shows about a trade at the current replay position, derived from the
// replay result (bars, entry, sl, tp, events). Nothing here talks to the server.

export const clock = (t) => new Date(t * 1000).toISOString().replace("T", " ").slice(5, 19);
// all Simulate times are broker time, the same clock as the chart (UTC epoch + broker offset, formatted as UTC)
export const dayTime = (t, off = 0) => new Date((t + off * 3600) * 1000).toLocaleString([], { timeZone: "UTC", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });

export function metrics(res, upto) {
  if (!res?.bars?.length) return null;
  const sell = res.direction === "Reversal Down";
  const seen = res.bars.filter((b) => b.idx >= 0 && b.idx <= upto);
  const cur = seen[seen.length - 1] ?? null;
  const filled = res.fill_idx != null && upto >= res.fill_idx;
  const exited = res.exit_idx != null && res.status === "closed" && upto >= res.exit_idx;
  const m = { sell, filled, exited, cur, price: cur?.close ?? null, waited: Math.max(0, upto + 1) };
  if (!filled) {
    m.gap = cur ? Math.abs(cur.close - res.level) : null;
    return m;
  }
  const risk = Math.abs(res.entry - res.sl);
  const end = exited ? res.exit_idx : upto;
  const seg = res.bars.filter((b) => b.idx >= res.fill_idx && b.idx <= end);
  const fav = Math.max(0, ...seg.map((b) => (sell ? res.entry - b.low : b.high - res.entry)));
  const adv = Math.max(0, ...seg.map((b) => (sell ? b.high - res.entry : res.entry - b.low)));
  const price = exited ? res.exit_price : cur.close;
  m.risk = risk;
  const tpRef = res.tp ?? (sell ? res.entry - 3 * risk : res.entry + 3 * risk); // a runner has no target: scale the bar to 3R
  m.reward = Math.abs(tpRef - res.entry);
  m.price = price;
  m.r = exited ? res.r : ((sell ? res.entry - price : price - res.entry) / risk);
  m.mfe = Math.min(fav / risk, exited ? Math.max(res.r, m.reward / risk) : 99); // the exit candle's wick can run past the target
  m.mae = Math.min(adv / risk, exited ? 1 : 99); // ...or past the stop; a closed trade never lost more than 1R
  m.minutes = (end - res.fill_idx + 1) * 5;
  // 0 = stop, 1 = target (so progress always moves right when winning, for buys and sells alike)
  const pos = (p) => (sell ? (res.sl - p) / (res.sl - tpRef) : (p - res.sl) / (tpRef - res.sl));
  m.pos = Math.max(-0.04, Math.min(1.04, pos(price)));
  m.entryPos = pos(res.entry);
  return m;
}

export function story(res) {
  if (!res) return "";
  const sell = res.direction === "Reversal Down";
  const side = sell ? "Sell" : "Buy";
  if (res.status === "no_fill" && res.watch) return `The setup was ${res.watch.status}: ${res.watch.why} Entering at once would have given ${res.immediate?.outcome === "No Fill" || res.immediate?.r == null ? "no trade" : `${res.immediate.r > 0 ? "+" : ""}${res.immediate.r}R`}.`;
  if (res.status === "no_fill") return `Price never came back to ${res.level} within the order window, so no trade was taken.`;
  if (res.status === "pending") return `The ${side.toLowerCase()} limit at ${res.level} is still waiting and the data has run out.`;
  if (res.fill_idx == null) return "";
  const risk = Math.abs(res.entry - res.sl);
  const seg = res.bars.filter((b) => b.idx >= res.fill_idx && (res.exit_idx == null || b.idx <= res.exit_idx));
  const fav = Math.max(0, ...seg.map((b) => (sell ? res.entry - b.low : b.high - res.entry))) / risk;
  const adv = Math.max(0, ...seg.map((b) => (sell ? b.high - res.entry : res.entry - b.low))) / risk;
  const when = res.fill_idx === 0 ? "on the first candle" : `after ${res.fill_idx * 5} min`;
  const head = `${side} filled at ${res.entry} ${when}.`;
  if (res.status === "open") return `${head} It is still open when the data ends, currently ${fav.toFixed(1)}R at best and ${adv.toFixed(1)}R at worst.`;
  const held = res.bars_held * 5;
  if (res.legs?.length > 1 || res.manage?.be_r || res.manage?.trail_r) {
    const parts = (res.legs ?? []).map((l) => `${l.runner ? "runner" : `${l.r_target}R target`} ${l.r > 0 ? "+" : ""}${l.r}R`).join(", ");
    const be = res.sl_path?.length > 1 ? " The stop was moved after the trade went in profit." : " The stop never had to move.";
    return `${head} Best price was ${fav.toFixed(1)}R in favour, worst ${adv.toFixed(1)}R against.${be} Orders ended: ${parts}. Together ${res.total_r > 0 ? "+" : ""}${res.total_r}R.`;
  }
  if (res.outcome === "Break-even") return `${head} The stop was moved to breakeven and price came back to it: closed at 0R.`;
  if (res.outcome === "Win")
    return `${head} Price went as far as ${adv.toFixed(1)}R against the trade, then reached the target ${res.tp} after ${held} min for +${res.r}R.`;
  return `${head} Price got ${fav.toFixed(1)}R in favour at best, then hit the stop ${res.sl} after ${held} min for ${res.r}R.`;
}

// classify a simulator log line for the timeline
export function kind(msg) {
  if (/^CONFIRMED/.test(msg)) return ["Confirmed", "bg-emerald-500", "text-emerald-300"];
  if (/^CANCELLED/.test(msg)) return ["Cancelled", "bg-rose-500", "text-rose-300"];
  if (/^Setup mapped/.test(msg)) return ["Mapped", "bg-sky-500", "text-sky-300"];
  if (/Take Profit/i.test(msg)) return ["Target hit", "bg-emerald-500", "text-emerald-400"];
  if (/Stop Loss/i.test(msg)) return ["Stop hit", "bg-rose-500", "text-rose-400"];
  if (/closed at/i.test(msg)) return ["Closed", "bg-slate-300", "text-slate-100"];
  if (/expired/i.test(msg)) return ["Expired", "bg-slate-500", "text-slate-300"];
  if (/WARNING|Out of data/i.test(msg)) return ["Warning", "bg-amber-400", "text-amber-300"];
  if (/near stop/i.test(msg)) return ["Danger", "bg-amber-400", "text-amber-300"];
  if (/in favor/i.test(msg)) return ["Progress", "bg-emerald-500", "text-emerald-300"];
  if (/filled/i.test(msg)) return ["Filled", "bg-blue-500", "text-blue-300"];
  if (/limit placed/i.test(msg)) return ["Order", "bg-amber-400", "text-amber-200"];
  if (/ATR|1R/i.test(msg)) return ["Risk", "bg-slate-500", "text-slate-300"];
  return ["Signal", "bg-blue-500", "text-blue-300"];
}
