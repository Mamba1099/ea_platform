import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { authState, login, register } from "../api";
import { useStore } from "../store";

export default function Login() {
  const nav = useNavigate();
  const setToken = useStore((s) => s.setToken);
  const [hasUser, setHasUser] = useState(null);
  const [username, setU] = useState("");
  const [password, setP] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    authState().then((s) => setHasUser(s.has_user)).catch((e) => setErr(e.message));
  }, []);

  async function submit(e) {
    e.preventDefault();
    setBusy(true); setErr("");
    try {
      const { token } = await (hasUser ? login : register)(username, password);
      setToken(token);
      nav("/app/dashboard", { replace: true });
    } catch (e2) {
      setErr(e2.message);
    }
    setBusy(false);
  }

  const field = "w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-3 text-slate-100 focus:outline-none focus:border-blue-500";
  return (
    <div className="min-h-dvh bg-slate-950 flex items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm bg-slate-900 border border-slate-800 rounded-2xl p-6 space-y-4">
        <button type="button" onClick={() => nav("/welcome")} className="flex items-center gap-1 text-sm text-slate-400 hover:text-slate-200 -mt-1">
          <ArrowLeft size={16} /> Back
        </button>
        <div>
          <h1 className="text-2xl font-bold text-slate-100">{hasUser === false ? "Create your account" : "Welcome back"}</h1>
          <p className="text-sm text-slate-400">
            {hasUser === false ? "First run: this account owns the platform." : "Sign in to continue."}
          </p>
        </div>
        <input className={field} placeholder="Username" autoCapitalize="none" autoCorrect="off" value={username} onChange={(e) => setU(e.target.value)} autoComplete="username" />
        <input className={field} type="password" placeholder="Password (6+ characters)" value={password} onChange={(e) => setP(e.target.value)} autoComplete={hasUser ? "current-password" : "new-password"} />
        {err && <p className="text-sm text-rose-400">{err}</p>}
        <button disabled={busy || !username || !password} className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white font-semibold py-3 rounded-lg">
          {busy ? "Please wait..." : hasUser === false ? "Create account" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
