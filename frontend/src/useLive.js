import { useEffect, useRef } from "react";

// Re-run `fn` every `ms` while the tab is visible, and again as soon as the user returns to the tab
// (browsers pause timers in background tabs, so without this a page can show stale data).
export function useLive(fn, ms, enabled = true) {
  const ref = useRef(fn);
  useEffect(() => { ref.current = fn; });
  useEffect(() => {
    if (!enabled) return;
    const run = () => { if (document.visibilityState === "visible") ref.current(); };
    const t = setInterval(run, ms);
    document.addEventListener("visibilitychange", run);
    window.addEventListener("focus", run);
    return () => {
      clearInterval(t);
      document.removeEventListener("visibilitychange", run);
      window.removeEventListener("focus", run);
    };
  }, [ms, enabled]);
}
