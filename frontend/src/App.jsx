import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { useStore } from "./store";

import AppShell from "./components/AppShell";
import Welcome from "./pages/Welcome";
import Login from "./pages/Login";
import DashboardScreen from "./screens/Dashboard";
import AnalysisScreen from "./screens/Analysis";
import SimulateScreen from "./screens/Simulate";
import BotScreen from "./screens/Bot";
import SettingsScreen from "./screens/Settings";

// The URL is the tab state, so a reload on /app/settings stays on Settings.
function Protected({ children }) {
  const token = useStore((s) => s.token);
  return token ? children : <Navigate to="/welcome" replace />;
}

function Public({ children }) {
  const token = useStore((s) => s.token);
  return token ? <Navigate to="/app/dashboard" replace /> : children;
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Navigate to="/app/dashboard" replace />} />
        <Route path="/welcome" element={<Public><Welcome /></Public>} />
        <Route path="/login" element={<Public><Login /></Public>} />
        <Route path="/app" element={<Protected><AppShell /></Protected>}>
          <Route index element={<Navigate to="dashboard" replace />} />
          <Route path="dashboard" element={<DashboardScreen />} />
          <Route path="analysis" element={<AnalysisScreen />} />
          <Route path="simulate" element={<SimulateScreen />} />
          <Route path="bot" element={<BotScreen />} />
          <Route path="history" element={<Navigate to="../settings" replace />} />
          <Route path="settings" element={<SettingsScreen />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
