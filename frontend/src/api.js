import { useStore } from "./store";

// Development (Vite on :5173): the backend is on the same host, port 8000.
// Production (built site served by the backend itself): the same origin, so the page and the API share one address.
const BASE = import.meta.env.DEV ? `http://${window.location.hostname}:8000` : "";

async function req(path, opts = {}) {
  const token = useStore.getState().token;
  const headers = { ...(opts.headers || {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) };
  let r;
  try {
    const { timeout, ...init } = opts;
    r = await fetch(BASE + path, { ...init, headers, signal: AbortSignal.timeout(timeout ?? 20000) });
  } catch {
    throw new Error(`Cannot reach the backend at ${BASE}. Check uvicorn is running with --host 0.0.0.0 and the firewall allows port 8000.`);
  }
  if (r.status === 401 && !path.startsWith("/api/auth")) useStore.getState().logout();
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    throw new Error(e.detail || `Request failed (${r.status})`);
  }
  return r.json();
}

const post = (body) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const authState = () => req("/api/auth/state");
export const login = (username, password) => req("/api/auth/login", post({ username, password }));
export const register = (username, password) => req("/api/auth/register", post({ username, password }));

export const getStatus = () => req("/api/status");
export const getDashboard = () => req("/api/dashboard");
export const getMarket = ({ tf, n, at, symbol, profile } = {}) => {
  const q = new URLSearchParams();
  if (profile) q.set("profile", profile);
  if (symbol) q.set("symbol", symbol);
  if (tf) q.set("tf", tf);
  if (n) q.set("n", n);
  if (at) q.set("at", at);
  return req(`/api/market?${q}`);
};
export const saveSignal = (body) => req("/api/signals/save", post(body));
// History replay of a profile: every mapped entry over the last N days played out on real candles (slow: up to a minute)
export const getMappedReport = (profile, days) => req(`/api/report/mapped?profile=${profile}&days=${days}`, { timeout: 180000 });
export async function downloadReplay(profile, days) {
  const token = useStore.getState().token;
  const r = await fetch(`${BASE}/api/report/mapped?profile=${profile}&days=${days}&fmt=csv`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!r.ok) throw new Error(`Download failed (${r.status})`);
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = `goldsync_${profile}_replay.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
// Every mapped entry the system recorded and simulated on its own, so results can be compared over time
export const getMappedRecords = (q = {}) => {
  const p = new URLSearchParams();
  Object.entries(q).forEach(([k, v]) => v !== undefined && v !== null && v !== "" && p.set(k, v));
  return req(`/api/records/mapped?${p}`, { timeout: 60000 });
};
export const backfillMapped = (profile, days) => req("/api/records/mapped/backfill", { ...post({ profile, days }), timeout: 240000 });
export async function downloadMapped(q = {}) {
  const token = useStore.getState().token;
  const p = new URLSearchParams();
  Object.entries(q).forEach(([k, v]) => v !== undefined && v !== null && v !== "" && p.set(k, v));
  const r = await fetch(`${BASE}/api/records/mapped/export?${p}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!r.ok) throw new Error(`Download failed (${r.status})`);
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = "goldsync_mapped_records.csv";
  a.click();
  URL.revokeObjectURL(url);
}
export const getSimCfg = () => req("/api/settings/sim");
export const saveSimCfg = (c) => req("/api/settings/sim", post(c));
export const getParity = (symbol, tf) => req(`/api/parity?symbol=${encodeURIComponent(symbol)}&tf=${tf}`);
export const getSymbols = () => req("/api/symbols");
export const getBot = () => req("/api/bot/status");
export const getForward = () => req("/api/stats/forward");
export const getWatch = () => req("/api/watch");
export const setTelegram = (enabled) => req("/api/watch/telegram", post({ enabled }));
export const testTelegram = () => req("/api/watch/telegram/test", { method: "POST" });
export const backfillWatch = (days = 400) => req(`/api/watch/backfill?days=${days}`, { method: "POST" });
export const reconfirmSaved = () => req("/api/records/simulations/reconfirm", { method: "POST" });
export const getReview = (days = 7) => req(`/api/stats/review?days=${days}`);
// every recorded signal and outcome as a CSV file (the download needs the login header, so it goes through fetch)
export async function downloadRecords() {
  const token = useStore.getState().token;
  const r = await fetch(BASE + "/api/records/export", { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!r.ok) throw new Error(`Download failed (${r.status})`);
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = "goldsync_records.csv";
  a.click();
  URL.revokeObjectURL(url);
}
export const getBotLog = (after = 0) => req(`/api/bot/log?after=${after}`);
export const startBot = () => req("/api/bot/start", { method: "POST" });
export const stopBot = () => req("/api/bot/stop", { method: "POST" });
export const saveBotCfg = (c) => req("/api/bot/config", post(c));
export const getMaintenance = () => req("/api/maintenance");
export const runClean = (body) => req("/api/maintenance/clean", post(body));
export const getAnalyses = () => req("/api/analyses");
export const simulate = (id) => req(`/api/simulate/${id}`, { method: "POST" });

