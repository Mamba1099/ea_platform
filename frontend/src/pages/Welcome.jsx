import { useNavigate } from "react-router-dom";
import { Activity, Radio, ScanText, Play } from "lucide-react";

const STEPS = [
  [Radio, "Live sync", "MT5 pushes Bitcoin candles to your local database."],
  [ScanText, "Analyse", "Read the market structure and see where the strategy maps entries."],
  [Play, "Simulate", "Replay the signal on real bars with spread and stop-first rules."],
];

export default function Welcome() {
  const nav = useNavigate();
  return (
    <div className="min-h-dvh bg-gradient-to-b from-slate-900 to-slate-950 text-slate-100 flex flex-col items-center justify-center p-4 md:p-6">
      <div className="w-full max-w-md md:max-w-3xl text-center">
        <div className="mx-auto w-12 h-12 md:w-16 md:h-16 rounded-2xl bg-blue-600 flex items-center justify-center mb-3 md:mb-6 shadow-lg shadow-blue-900/50">
          <Activity size={26} className="text-white" />
        </div>
        <h1 className="text-2xl md:text-5xl font-bold tracking-tight">GoldSync</h1>
        <p className="mt-2 text-sm text-slate-400 md:text-lg md:mt-3">
          Test whether your Bitcoin market-structure read actually works, with an unedited forward record.
        </p>

        <div className="mt-5 md:mt-10 grid gap-2 md:gap-3 md:grid-cols-3 text-left">
          {STEPS.map(([Icon, t, d]) => (
            <div key={t} className="bg-slate-800/60 border border-slate-700 rounded-xl p-3 md:p-4 flex md:block items-center gap-3">
              <Icon size={20} className="text-blue-400 md:mb-2 flex-none" />
              <div>
                <h3 className="font-semibold text-sm md:text-base">{t}</h3>
                <p className="text-xs text-slate-400 md:mt-1">{d}</p>
              </div>
            </div>
          ))}
        </div>

        <button
          onClick={() => nav("/login")}
          className="mt-5 md:mt-10 w-full md:w-64 bg-blue-600 hover:bg-blue-500 text-white font-semibold py-3 rounded-xl transition-colors"
        >
          Get Started
        </button>
      </div>
    </div>
  );
}
