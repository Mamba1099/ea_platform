"""The EARLY READ: a tracked-only second opinion on every mapped setup. It never trades, never sends a Telegram message and never
touches the strategy (strategy.py / watch.py decide the real entries).

The strategy waits for an M5 structure shift, which only forms AFTER the move has started, so its entry is often far from the
turning point. The early read watches the same M5 candles after the signal and marks where a trader would have seen the turn
coming. It looks for the three things that happen after a signal:

    1. Straight away: price goes with the signal at once, no pushback. A displacement candle (a big body closing beyond the
       last candles) shows it.
    2. Pushback, then rejection: price pushes against the signal (up for a sell), fails at the top and a rejection, displacement
       or engulfing candle marks the turn.
    3. Wrong way: price closes beyond the mapped stop level and keeps going. Nothing forms, so no entry is marked; the setup
       is labelled "went the other way".

A hint is a NEW entry: the close of the candle that showed the turn, with its own stop just beyond the top of the push made
since the signal (the high for a sell, the low for a buy), and its own ladder. Exactly like a confirmed entry, the mapped stop
plays no part. If a hint is stopped out, the next sign of a turn can mark another one (up to `max_hints`), because the first
rejection of a rally is often not the top.

The candle forms are the same definitions watch.py has for its switched-off forms. Pure functions: no database, no clock.
"""

from __future__ import annotations

import watch as watchmod

EARLY_VERSION = "e2"
EARLY_RULES = {
    "window": watchmod.WATCH_RULES["window"],  # M5 candles after the signal that are watched (same 3 hours as the strategy)
    "history": watchmod.WATCH_RULES["history"],
    "max_hints": 3,  # hints per setup: a stopped-out hint lets the next sign of a turn mark another
    "wick": 0.5,  # rejection: the wick against the trade is at least this share of the candle
    "retest_atr": 0.25,  # rejection / engulf: price must have come within this many M15 ATR of the mapped entry
    "disp_atr": 1.0,  # displacement: body of at least this many M5 ATR ...
    "disp_lookback": 3,  # ... closing beyond the last N candles
    "stop_buffer_atr": 0.2,  # the stop sits this many M15 ATR beyond the top of the push made since the signal
    "stop_floor_atr": 0.75,  # ... and never closer to the entry than this
    "wrong_atr": 0.5,  # "went the other way": a close this many M15 ATR beyond the mapped stop level
    "stop_when_wrong": False,  # a label only: tested both ways on a year, no better, and it would have hidden the rejection at the top that came after a deeper pullback
}


def _form(hist: list[dict], c: dict, sell: bool, entry: float, atr15: float, a5: float, R: dict) -> str | None:
    """Which turn candle is `c`, if any (displacement, rejection, engulf), judged against the candles before it."""
    rng = c["high"] - c["low"]
    if rng <= 0 or not hist:
        return None
    pos = (c["close"] - c["low"]) / rng
    prev = hist[-1]
    n = int(R["disp_lookback"])
    if sell:
        wick = c["high"] - max(c["open"], c["close"])
        body = c["open"] - c["close"]
        rej = wick >= R["wick"] * rng and pos <= 0.5 and c["close"] < c["open"] and c["high"] >= entry - R["retest_atr"] * atr15
        disp = body >= R["disp_atr"] * a5 and c["close"] < min(h["low"] for h in hist[-n:])
        tap = max(h["high"] for h in hist[-12:] + [c]) >= entry - R["retest_atr"] * atr15
        eng = (tap and c["close"] < c["open"] and prev["close"] > prev["open"] and c["close"] < prev["open"] and c["open"] >= prev["close"])  # fmt: skip
    else:
        wick = min(c["open"], c["close"]) - c["low"]
        body = c["close"] - c["open"]
        rej = wick >= R["wick"] * rng and pos >= 0.5 and c["close"] > c["open"] and c["low"] <= entry + R["retest_atr"] * atr15
        disp = body >= R["disp_atr"] * a5 and c["close"] > max(h["high"] for h in hist[-n:])
        tap = min(h["low"] for h in hist[-12:] + [c]) <= entry + R["retest_atr"] * atr15
        eng = (tap and c["close"] > c["open"] and prev["close"] < prev["open"] and c["close"] > prev["open"] and c["open"] <= prev["close"])  # fmt: skip
    if disp:
        return "displacement"
    if rej:
        return "rejection"
    if eng:
        return "engulf"
    return None


def next_hint(before: list[dict], after: list[dict], start: int, side: str, entry: float, leg: float, atr15: float, now_b: int, rules: dict | None = None, wrong_from: int | None = None) -> dict:
    """The first turn candle at or after after[start]. `before` = candles before the signal closed (about `history`), `after` =
    the candles from then on (ascending, broker time). Returns {"status": "hint", "i", "kind", "time", "price", "top", "sl",
    "risk", "r1", "ladder"} or {"status": "watching"} (the window is not over) or {"status": "none"} (it is). From the candle
    time `wrong_from` on (price went the other way) nothing is armed any more: {"status": "wrong_way"}."""
    R = {**EARLY_RULES, **(rules or {})}
    sell = side == "sell"
    W = int(R["window"])
    a5 = watchmod._atr5(before)
    hist = list(before[-int(R["history"]) :]) + list(after[:start])
    for i in range(start, min(W, len(after))):
        c = after[i]
        if c["time"] + 300 > now_b:  # still forming
            return {"status": "watching", "checked": i}
        if wrong_from is not None and c["time"] >= wrong_from:
            return {"status": "wrong_way"}
        kind = _form(hist, c, sell, entry, atr15, a5, R)
        hist.append(c)
        if not kind:
            continue
        px = c["close"]
        if (sell and leg >= px) or ((not sell) and leg <= px):
            continue  # price is already past the previous extreme: no room left for this one
        top = max(b["high"] for b in after[: i + 1]) if sell else min(b["low"] for b in after[: i + 1])
        risk = max(abs(px - top) + R["stop_buffer_atr"] * atr15, R["stop_floor_atr"] * atr15)
        r1 = abs(px - leg) / risk
        return {
            "status": "hint", "i": i, "kind": kind, "time": c["time"], "price": px, "top": top,
            "sl": px + risk if sell else px - risk, "risk": risk, "r1": r1,
            "ladder": [1.0, round(max(min(r1, 10.0), 1.2), 2), 0.0],
        }  # fmt: skip
    return {"status": "none"} if len(after) >= W else {"status": "watching", "checked": len(after)}


def wrong_way(after: list[dict], side: str, mapped_sl: float, atr15: float, now_b: int, rules: dict | None = None) -> dict | None:
    """The first candle that closed beyond the mapped stop level by `wrong_atr` ATR: price is going the other way."""
    R = {**EARLY_RULES, **(rules or {})}
    sell = side == "sell"
    for c in after[: int(R["window"])]:
        if c["time"] + 300 > now_b:
            break
        if (sell and c["close"] > mapped_sl + R["wrong_atr"] * atr15) or ((not sell) and c["close"] < mapped_sl - R["wrong_atr"] * atr15):
            return {"time": c["time"], "price": c["close"]}
    return None
