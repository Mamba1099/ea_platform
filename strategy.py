"""THE strategy, in one place. Analysis, Simulate, the saved records, the forward test and the bot's orders all come from here.

    1. The engine (structure.py) maps a setup: a validated lower high / higher low inside the external trend, with the H1
       trend agreeing and at least 1R of room. That gives the entry zone, the stop and the previous extreme.
    2. The setup is NOT an entry. The next M5 candles are watched (watch.py) for a structure shift back in the trade
       direction. Price reaching the stop first cancels the setup; 60 minutes with nothing expires it.
    3. On confirmation the trade is a market order on the next candle: the same stop, three orders (1R, the previous
       extreme, a runner), stop to breakeven at 1R, then trailing.

The numbers are fixed here and are not settings. To change the strategy, change this file and bump STRATEGY_VERSION in main.py,
so every record says which rules produced it. Pure functions: no database, no clock.
"""

from __future__ import annotations

from bisect import bisect_left

import watch as watchmod
from sim import simulate

RUNNER_R = 50.0  # the simulator's name for "no take-profit"

# Every rule of the strategy that used to be a setting. main.sim_cfg() applies these over anything stored in the database.
STRATEGY_CFG = {
    "struct_tf": "15",  # the structure timeframe
    "struct_swing": "3",  # a swing is a pivot standing out from 3 candles on each side
    "entry_retrace": "0.3",  # the pullback must be at least 30% of the leg
    "entry_buffer": "0.2",  # the stop sits beyond the swing by this many ATR
    "entry_floor": "0.75",  # ... and is never closer than this many ATR
    "entry_mode": "market",  # the confirmed entry is a market order
    "sim_fill_bars": "24",
    "sim_rr": "2.0",
    "sim_atr_mult": "1.0",
    "manage_be_r": "1.0",  # stop to breakeven after 1R in profit
    "manage_trail_start_r": "1.5",  # start trailing at 1.5R
    "manage_trail_r": "1.5",  # keep the stop 1.5R behind the best price
}


def confirm_trade(
    m5: list[dict],
    m5_times: list[int],
    side: str,
    entry: float,
    sl: float,
    leg: float,
    atr15: float,
    signal_t: int,
    now_b: int,
    point: float,
    fill_bars: int,
    rr: float,
    manage: dict,
) -> dict:
    """Play one mapped setup through the strategy on closed M5 candles (`m5`, ascending, `m5_times` = their times).
    `signal_t` is the broker time the signal candle closed; `now_b` is broker 'now' (a candle that has not closed by then is
    not used). Returns {"ev": the watch result, "k": index of the first candle after the signal, "kc": index of the first
    candle after a confirmation (None if none), "res": the simulator result of the confirmed trade or None, "wafter": the
    candles the watch looked at}."""
    W = watchmod.WATCH_RULES
    k = bisect_left(m5_times, signal_t)
    before = m5[max(0, k - int(W["history"])) : k]
    wafter = m5[k : k + int(W["window"]) + 10]
    ev = watchmod.evaluate(before, wafter, side, entry, sl, leg, atr15, now_b, signal_t)
    out = {"ev": ev, "k": k, "kc": None, "res": None, "wafter": wafter}
    if ev["status"] != "confirmed":
        return out
    kc = k + ev["i"] + 1  # the candle after the confirmation candle
    out["kc"] = kc
    prev = m5[max(0, kc - 900) : kc]
    rest = [b for b in m5[kc : kc + 2000] if b["time"] + 300 <= now_b]
    if len(prev) >= 15:
        tps = [RUNNER_R if x == 0 else x for x in ev["ladder"]]
        out["res"] = simulate(
            prev, rest, "Reversal Down" if side == "sell" else "Reversal Up", ev["price"], 1.0,
            rr, point, fill_bars, sl, "market", tps, **manage,
        )  # fmt: skip
    return out
