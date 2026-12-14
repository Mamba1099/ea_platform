import { NavLink, Outlet } from "react-router-dom";
import { LayoutDashboard, LineChart, Settings, Play, Activity, Bot } from "lucide-react";

const TABS = [
  { to: "dashboard", label: "Home", icon: LayoutDashboard },
  { to: "analysis", label: "Analysis", icon: LineChart },
  { to: "bot", label: "Bot", icon: Bot, big: true },
  { to: "simulate", label: "Simulate", icon: Play },
  { to: "settings", label: "Settings", icon: Settings },
];

export default function AppShell() {
  return (
    <div className="flex h-dvh w-full bg-slate-900 text-slate-100">
      {/* Desktop: sidebar */}
      <aside className="hidden md:flex w-60 flex-none flex-col bg-slate-950 border-r border-slate-800 p-4">
        <div className="flex items-center gap-2 px-2 mb-8">
          <Activity className="text-blue-500" />
          <span className="font-bold tracking-tight">GoldSync</span>
        </div>
        <nav className="space-y-1">
          {TABS.map(({ to, label, icon: Icon, big }) => (
            <NavLink
              key={to} to={to}
              className={({ isActive }) =>
                big
                  ? `flex items-center gap-3 px-3 py-3 my-2 rounded-xl font-semibold text-white transition-all bg-gradient-to-r from-red-700 to-red-500 !text-white shadow-lg shadow-red-900/50 hover:brightness-110 ${isActive ? "ring-2 ring-red-300/70" : ""}`
                  : `flex items-center gap-3 px-3 py-2.5 rounded-lg transition-colors ${
                      isActive ? "bg-blue-600/20 text-blue-400" : "text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                    }`
              }
            >
              <Icon size={big ? 24 : 22} /> {label}
            </NavLink>
          ))}
        </nav>
      </aside>

      <div className="flex-1 flex flex-col min-w-0">
        <main className="flex-1 overflow-y-auto">
          <div className="w-full max-w-6xl mx-auto pb-10 md:pb-0">
            <Outlet />
          </div>
        </main>

        {/* Mobile: bottom tab bar with a raised centre "Bot" button */}
        <nav className="md:hidden flex-none bg-slate-950 border-t border-slate-800 pb-safe px-2">
          <div className="flex justify-around items-end h-20 relative">
            {TABS.map(({ to, label, icon: Icon, big }) => (
              <NavLink key={to} to={to} className="flex-1 flex justify-center">
                {({ isActive }) =>
                  big ? (
                    <div className="flex flex-col items-center -mt-11">
                      <span className="relative w-24 h-24 rounded-full bg-slate-950 border-t border-slate-800 flex items-center justify-center">
                        {isActive && <span className="absolute inset-1 rounded-full bg-red-500/40 blur-md" />}
                        <span className={`relative w-18 h-18 rounded-full flex items-center justify-center bg-linear-to-br from-red-900 to-black border-2 border-red-500 shadow-[0_0_22px_rgba(239,68,68,0.6)] transition-transform active:scale-95 ${isActive ? "ring-2 ring-red-300/70 scale-105" : ""}`}>
                          <Icon size={34} className="text-red-400" />
                        </span>
                      </span>
                      <span className={`text-xs font-semibold -mt-1 ${isActive ? "text-red-400" : "text-slate-400"}`}>{label}</span>
                    </div>
                  ) : (
                    <div className={`flex flex-col items-center justify-center gap-1.5 h-18 ${isActive ? "text-blue-500" : "text-slate-500"}`}>
                      <Icon size={28} />
                      <span className="text-xs font-medium">{label}</span>
                    </div>
                  )
                }
              </NavLink>
            ))}
          </div>
        </nav>
      </div>
    </div>
  );
}
