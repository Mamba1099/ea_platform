import { create } from "zustand";
import { persist } from "zustand/middleware";

// Everything here survives a page reload (localStorage).
export const useStore = create(
  persist(
    (set) => ({
      token: null,
      setToken: (token) => set({ token }),
      logout: () => set({ token: null }),

      symbol: "XAUUSD.m",
      setSymbol: (symbol) => set({ symbol }),

      simId: null,
      setSimId: (simId) => set({ simId }),
    }),
    { name: "ea-platform" },
  ),
);
