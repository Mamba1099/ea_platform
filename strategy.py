"""THE strategy, in one place. Analysis, Simulate, the saved records, the forward test and the bot's orders all come from here.

    1. The engine (structure.py) maps a setup on M15: a validated lower high / higher low inside the external trend (swings
       of STRUCT_K = 2 ATR), with the H4 external trend agreeing and at least 1R of room. That gives the entry zone, the
       stop and the previous extreme.
    2. The setup is NOT an entry. The next M5 candles are watched (watch.py) for a structure shift back in the trade
       direction. There is no stop while it waits (the mapped stop is only a reference); 3 hours with nothing expires it.
    3. On confirmation the setup is remapped. The NEW ENTRY is a price level: where the confirming candle closed. Nothing exists
       until a candle touches it: no trade and no stop. It is waited for up to ENTRY_WAIT_BARS M5 candles; if nothing touches it
       in that time, or price runs 1R away without touching it, it is cancelled: no fill, no stop, 0R. When it is touched the
       trade starts there (a buy also pays the spread) with the stop set from that new entry (just beyond the pullback extreme
       made since the signal), three orders (1R of that new risk, the previous extreme, a runner), stop to breakeven at 1R,
       then trailing.

The numbers are fixed here and are not settings. To change the strategy, change this file and bump STRATEGY_VERSION in main.py,
so every record says which rules produced it. Pure functions: no database, no clock.
"""

from __future__ import annotations

from bisect import bisect_left

import clock as clockmod
import early as earlymod
import watch as watchmod
from sim import simulate
from structure import EXT_K, _internal, aggregate, event_trend_series, htf_trend_series

RUNNER_R = 50.0  # the simulator's name for "no take-profit"
ENTRY_WAIT_BARS = 12  # M5 candles (60 minutes) a candle has to touch the new entry level in, or there is no fill

STRUCT_K = EXT_K  # external swing size, in ATR (the one number lives in structure.py so every default agrees)
HTF_MINUTES = 240  # the bias timeframe: H4 (M15 structure against H4 bias, a 16x step; H1 was only 4x)


def htf_candles(m5: list[dict], setting) -> list[dict]:
    """The bias timeframe's candles from broker-clock M5 candles. They are UTC-aligned (an H4 candle starts at 00, 04, 08 ...
    UTC, like the ones on most Bitcoin charts); each candle's time is then put back on the broker clock so it can be compared
    with M15 candle times. `setting` = the broker-clock setting ("auto" or a fixed number of hours)."""
    shifted = [dict(b, time=clockmod.to_utc(setting, b["time"])) for b in m5]
    out = aggregate(shifted, HTF_MINUTES)
    for c in out:
        c["time"] = clockmod.to_broker(setting, c["time"])
    return out


def htf_series(candles: list[dict], crypto: bool = True) -> dict | None:
    """Everything the strategy and the chart need from the bias timeframe, built once: `ends` (candle open times, broker
    clock), `trend_at` / `ext` (external trend after each candle, the shape `structure.analyze(htf_pre=...)` takes), `int`
    (the internal tier's trend after each candle), `events` (external breaks) and `ev_i` (their candle indexes)."""
    if len(candles) < 40:
        return None
    s = htf_trend_series(candles, crypto)
    s["int"] = event_trend_series(candles, _internal(candles, 3, crypto)["events_all"], crypto)[0]
    s["events"] = s["ext"]["events"]
    s["ev_i"] = [e["i"] for e in s["events"]]
    s["done"] = [t + HTF_MINUTES * 60 for t in s["ends"]]  # when each candle completed (broker clock)
    return s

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
            rr, point, ENTRY_WAIT_BARS, ev["sl"], "limit", tps, **manage,
        )  # fmt: skip  (a level order: no stop until a candle touches the new entry)
    return out


def early_trades(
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
    """The EARLY READ of one mapped setup (early.py): tracked only, never an order. Each hint is played out on the closed M5
    candles exactly like a confirmed entry (market order on the next candle, its own stop beyond the top of the push, the same
    ladder, breakeven and trailing). A stopped-out hint lets the next sign of a turn mark another, up to `max_hints`.
    Returns {"hints": [{...hint, "kc", "res"}], "end": watching|none|None, "wrong": {...}|None}."""
    R = earlymod.EARLY_RULES
    k = bisect_left(m5_times, signal_t)
    before = m5[max(0, k - int(R["history"])) : k]
    after = m5[k : k + int(R["window"]) + 10]
    out: dict = {"hints": [], "end": None, "wrong": earlymod.wrong_way(after, side, sl, atr15, now_b)}
    a_times = [b["time"] for b in after]
    start = 0
    for _ in range(int(R["max_hints"])):
        h = earlymod.next_hint(
            before, after, start, side, entry, leg, atr15, now_b, wrong_from=out["wrong"]["time"] if out["wrong"] and R.get("stop_when_wrong", True) else None
        )  # fmt: skip
        if h["status"] != "hint":
            out["end"] = h["status"]
            break
        kc = k + h["i"] + 1  # the candle after the turn candle
        prev = m5[max(0, kc - 900) : kc]
        rest = [b for b in m5[kc : kc + 2000] if b["time"] + 300 <= now_b]
        if len(prev) < 15:
            break
        tps = [RUNNER_R if x == 0 else x for x in h["ladder"]]
        res = simulate(
            prev, rest, "Reversal Down" if side == "sell" else "Reversal Up", h["price"], 1.0,
            rr, point, ENTRY_WAIT_BARS, h["sl"], "limit", tps, **manage,
        )  # fmt: skip  (the same rule as a confirmed entry: the hint is a level, no stop until a candle touches it)
        out["hints"].append({**h, "kc": kc, "res": res})
        if res.get("status") not in ("closed", "no_fill"):
            break  # still running (or nothing to follow yet)
        start = max(h["i"] + 1, bisect_left(a_times, res["exit_time"]) + 1)  # the next hint arms only after this one ended
    return out
