import { useStore } from "./store";

// Development (Vite on :5173): the backend is on the same host, port 8000.
// Production (built site served by the backend itself): the same origin, so the page and the API share one address.
const BASE = import.meta.env.DEV ? `http://${window.location.hostname}:8000` : "";

async function req(path, opts = {}) {
  const token = useStore.getState().token;
  const headers = { ...(opts.headers || {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) };
  let r;
  try {
    r = await fetch(BASE + path, { ...opts, headers, signal: AbortSignal.timeout(20000) });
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
export const getMarket = ({ tf, n, at, symbol } = {}) => {
  const q = new URLSearchParams();
  if (symbol) q.set("symbol", symbol);
  if (tf) q.set("tf", tf);
  if (n) q.set("n", n);
  if (at) q.set("at", at);
  return req(`/api/market?${q}`);
};
export const saveSignal = (body) => req("/api/signals/save", post(body));
export const getSimCfg = () => req("/api/settings/sim");
export const saveSimCfg = (c) => req("/api/settings/sim", post(c));
export const getParity = (symbol, tf) => req(`/api/parity?symbol=${encodeURIComponent(symbol)}&tf=${tf}`);
export const getSymbols = () => req("/api/symbols");
export const getBot = () => req("/api/bot/status");
export const getBotLog = (after = 0) => req(`/api/bot/log?after=${after}`);
export const startBot = () => req("/api/bot/start", { method: "POST" });
export const stopBot = () => req("/api/bot/stop", { method: "POST" });
export const saveBotCfg = (c) => req("/api/bot/config", post(c));
export const getMaintenance = () => req("/api/maintenance");
export const runClean = (body) => req("/api/maintenance/clean", post(body));
export const getAnalyses = () => req("/api/analyses");
export const simulate = (id) => req(`/api/simulate/${id}`, { method: "POST" });

