"""Market-structure detector: pure Python, no I/O.

Definitions (all breaks are decided on candle CLOSES, never wicks):
  * Swing high / low : a pivot bar whose high (low) is beyond the `n` bars on each side.
                       It is only *confirmed* n bars later, so nothing here looks ahead:
                       feed it bars up to the signal time and it sees what you could have seen.
  * BOS (break of structure): a close beyond the latest swing in the direction of the trend.
  * Protected level  : in a downtrend, the high that launched the leg which made the last
                       bearish BOS (in an uptrend, the low that launched the last bullish BOS).
  * Valid LH / HL    : a retracement swing (lower high / higher low) is valid only if a BOS in
                       the trend direction happened between the previous swing of that type
                       and this one. A lower high with no prior BOS is just a bounce -> invalid.
  * MSS (market structure shift): a close beyond the PROTECTED level against the trend
                       (down -> close above the protected high). The sequence
                       LH, LL, LH, HH, HL is exactly: MSS up, then a valid HL confirms the shift.
                       A close back through the shift's origin low before an HL forms fails it.

ENTRY RULE (the strategy, evaluated candle by candle with no look-ahead):
  * Downtrend (last close-break was bearish): after the break, price pulls back up. A SELL is mapped on
    the first candle of that pullback that (a) retraced at least `retrace` of the last leg, (b) stayed
    below the protected high, and (c) is a rejection candle: long upper wick (>= `wick` x body and at
    least half the range) closing in its lower half. That candle is the valid lower high.
  * Uptrend: the mirror image BUY on a higher low. Right after an MSS this is the confirming HL/LH
    of the LH, LL, LH, HH, HL sequence ("shift" entry), later ones are "continuation" entries.
  * Entry = close of the rejection candle. Stop = beyond that candle's extreme + `buffer` x ATR(14).
    Target = `rr` x risk. One entry per pullback; a new one needs a new leg extreme or a new break.
  * Each mapped entry is also scored on the following candles (stop checked before target).
"""

from __future__ import annotations

ENTRY_RULES = {"retrace": 0.3, "wick": 2.0, "buffer": 0.2, "rr": 2.0, "floor": 0.0}

# A hole in the candle history longer than this (weekend closures excepted) is MISSING DATA, not a market
# move. Structure must restart after it: swings, breaks and trends cannot be carried across missing candles.
MAX_GAP_S = 6 * 3600


def is_gap(t0: int, t1: int, crypto: bool = False) -> bool:
    d = t1 - t0
    if d <= MAX_GAP_S:
        return False
    if crypto:  # 24/7 market: any hole is missing data
        return True
    from datetime import datetime, timezone

    a, b = datetime.fromtimestamp(t0, timezone.utc), datetime.fromtimestamp(
        t1, timezone.utc
    )
    weekend = (
        a.weekday() == 4 and b.weekday() in (6, 0) and d <= 75 * 3600
    )  # Fri close -> Sun/Mon open
    return not weekend


def aggregate(bars: list[dict], tf_min: int, keep_tail: bool = False) -> list[dict]:
    """Build `tf_min` candles from M5 bars, like MT5 builds them. A partial FIRST candle (history starts mid-candle)
    is dropped because its open/high/low would not match MT5; the trailing bucket is dropped when incomplete
    unless keep_tail (the live, still-forming candle)."""
    if tf_min <= 5:
        return [dict(b) for b in bars]
    span = tf_min * 60
    out: list[dict] = []
    for b in bars:
        k = b["time"] - b["time"] % span
        if out and out[-1]["time"] == k:
            o = out[-1]
            o["high"] = max(o["high"], b["high"])
            o["low"] = min(o["low"], b["low"])
            o["close"] = b["close"]
            o["_last"] = b["time"]
        else:
            out.append(
                {
                    **{x: b[x] for x in ("open", "high", "low", "close")},
                    "time": k,
                    "_first": b["time"],
                    "_last": b["time"],
                }
            )
    if out and out[0]["_first"] > out[0]["time"]:
        out.pop(0)
    if out and not keep_tail and out[-1]["_last"] < out[-1]["time"] + span - 300:
        out.pop()
    for o in out:
        o.pop("_last", None)
        o.pop("_first", None)
    return out


def _swing_at(bars: list[dict], p: int, n: int):
    """Return 'H', 'L' or None for pivot candidate p (needs bars up to p+n)."""
    hi, lo = bars[p]["high"], bars[p]["low"]
    left = range(p - n, p)
    right = range(p + 1, p + n + 1)
    is_h = all(hi > bars[k]["high"] for k in left) and all(
        hi >= bars[k]["high"] for k in right
    )
    is_l = all(lo < bars[k]["low"] for k in left) and all(
        lo <= bars[k]["low"] for k in right
    )
    return ("H" if is_h else None), ("L" if is_l else None)


def _atr(bars: list[dict], j: int, n: int = 14) -> float:
    """Average true range of the n candles BEFORE candle j."""
    trs = []
    for k in range(max(1, j - n), j):
        b, p = bars[k], bars[k - 1]
        trs.append(
            max(
                b["high"] - b["low"],
                abs(b["high"] - p["close"]),
                abs(b["low"] - p["close"]),
            )
        )
    return sum(trs) / len(trs) if trs else 0.0


def analyze(
    bars: list[dict], n: int = 3, rules: dict | None = None, crypto: bool = False
) -> dict:
    R = {**ENTRY_RULES, **(rules or {})}
    entries: list[dict] = []
    used: set = set()
    swings: list[dict] = []
    events: list[dict] = []
    trend: str | None = None  # 'up' | 'down' | None
    protected: dict | None = None
    last_h: dict | None = None  # latest confirmed swing high
    last_l: dict | None = None
    shift: dict | None = None  # latest MSS and whether an HL/LH confirmed it
    brk = [False] + [
        is_gap(bars[k - 1]["time"], bars[k]["time"], crypto)
        for k in range(1, len(bars))
    ]
    gaps: list[dict] = []
    base_i = 0  # first candle after the latest data gap; nothing before it is trusted

    def event(kind, direction, j, level, origin_i=None, level_t=None):
        e = {
            "kind": kind,
            "dir": direction,
            "i": j,
            "t": bars[j]["time"],
            "level": level,
            "level_t": level_t,
        }
        if origin_i is not None:
            e["origin_i"] = origin_i
            e["origin_t"] = bars[origin_i]["time"]
        events.append(e)
        return e

    def window(lo_i: int, hi_i: int, key: str, fn):
        idx = range(max(lo_i, 0), hi_i + 1)
        k = fn(idx, key=lambda x: bars[x][key])
        return k, bars[k][key]

    def check_entry(j: int) -> None:
        """Is candle j a valid rejection entry? Uses only state known at the close of candle j-1."""
        if trend is None or protected is None or j - base_i < 15:
            return
        b = bars[j]
        rng = b["high"] - b["low"]
        if rng <= 0:
            return
        body = abs(b["close"] - b["open"])
        P = protected["price"]
        down = trend == "down"
        seg = range(max(protected["i"], 0), j)
        if not seg:
            return
        leg_i = (
            min(seg, key=lambda k: bars[k]["low"])
            if down
            else max(seg, key=lambda k: bars[k]["high"])
        )
        leg = bars[leg_i]["low"] if down else bars[leg_i]["high"]
        span = (P - leg) if down else (leg - P)
        if span <= 0:
            return
        if down:
            depth = (b["high"] - leg) / span
            wick = b["high"] - max(b["open"], b["close"])
            ok = b["high"] < P and b["close"] <= b["low"] + 0.5 * rng
        else:
            depth = (leg - b["low"]) / span
            wick = min(b["open"], b["close"]) - b["low"]
            ok = b["low"] > P and b["close"] >= b["low"] + 0.5 * rng
        if not (
            ok
            and depth >= R["retrace"]
            and wick >= 0.5 * rng
            and wick >= R["wick"] * body
        ):
            return
        key = (protected["i"], leg_i)
        if key in used:
            return
        used.add(key)
        atr = _atr(bars, j)
        entry = b["close"]
        sl = b["high"] + R["buffer"] * atr if down else b["low"] - R["buffer"] * atr
        if R.get(
            "floor"
        ):  # never risk less than floor x ATR: a tiny rejection candle gives a noise-sized stop
            d = max(abs(sl - entry), R["floor"] * atr)
            sl = entry + d if down else entry - d
        risk = abs(sl - entry)
        if risk <= 0:
            return
        shift_entry = bool(
            shift
            and shift["dir"] == ("down" if down else "up")
            and not shift["confirmed"]
            and not shift["failed"]
        )
        entries.append(
            {
                "i": j,
                "t": b["time"],
                "dir": "Reversal Down" if down else "Reversal Up",
                "side": "sell" if down else "buy",
                "type": "shift" if shift_entry else "continuation",
                "entry": entry,
                "sl": sl,
                "tp": entry - R["rr"] * risk if down else entry + R["rr"] * risk,
                "risk": risk,
                "rr": R["rr"],
                "leg_extreme": leg,
                "protected": P,
                "depth": round(depth, 2),
                "result": "open",
                "exit_i": None,
                "r": None,
            }
        )

    for j in range(len(bars)):
        if brk[j]:  # missing data: restart the structure from here
            gaps.append({"i": j, "t": bars[j]["time"], "from_t": bars[j - 1]["time"]})
            trend = protected = last_h = last_l = shift = None
            base_i = j
        check_entry(j)
        p = j - n
        if p >= n and not any(
            brk[p - n + 1 : p + n + 1]
        ):  # a pivot whose window spans a gap is not real
            h, l = _swing_at(bars, p, n)
            if h:
                prev = next(
                    (
                        s
                        for s in reversed(swings)
                        if s["kind"] == "H" and s["i"] >= base_i
                    ),
                    None,
                )
                label = (
                    "H"
                    if prev is None
                    else ("HH" if bars[p]["high"] > prev["price"] else "LH")
                )
                # valid LH: a bearish BOS/MSS happened after the previous swing high and before this one
                since = prev["i"] if prev else base_i - 1
                broke = any(
                    e["dir"] == "down"
                    and since < e["i"] < p
                    and e["kind"] in ("BOS", "MSS")
                    for e in events
                )
                bull_broke = any(
                    e["dir"] == "up"
                    and since < e["i"] <= p
                    and e["kind"] in ("BOS", "MSS")
                    for e in events
                )
                s = {
                    "kind": "H",
                    "label": label,
                    "price": bars[p]["high"],
                    "i": p,
                    "t": bars[p]["time"],
                    "confirmed_i": j,
                    "valid": (
                        (broke if label == "LH" else bull_broke)
                        if label != "H"
                        else None
                    ),
                }
                swings.append(s)
                last_h = s
                if (
                    label == "LH"
                    and s["valid"]
                    and shift
                    and shift["dir"] == "down"
                    and not shift["confirmed"]
                ):
                    shift["confirmed"] = True  # MSS down followed by a valid lower high
                    shift["confirmed_t"] = s["t"]
            if l:
                prev = next(
                    (
                        s
                        for s in reversed(swings)
                        if s["kind"] == "L" and s["i"] >= base_i
                    ),
                    None,
                )
                label = (
                    "L"
                    if prev is None
                    else ("LL" if bars[p]["low"] < prev["price"] else "HL")
                )
                since = prev["i"] if prev else base_i - 1
                bull_broke = any(
                    e["dir"] == "up"
                    and since < e["i"] < p
                    and e["kind"] in ("BOS", "MSS")
                    for e in events
                )
                bear_broke = any(
                    e["dir"] == "down"
                    and since < e["i"] <= p
                    and e["kind"] in ("BOS", "MSS")
                    for e in events
                )
                s = {
                    "kind": "L",
                    "label": label,
                    "price": bars[p]["low"],
                    "i": p,
                    "t": bars[p]["time"],
                    "confirmed_i": j,
                    "valid": (
                        (bull_broke if label == "HL" else bear_broke)
                        if label != "L"
                        else None
                    ),
                }
                swings.append(s)
                last_l = s
                if (
                    label == "HL"
                    and s["valid"]
                    and shift
                    and shift["dir"] == "up"
                    and not shift["confirmed"]
                ):
                    shift["confirmed"] = True  # MSS up followed by a valid higher low
                    shift["confirmed_t"] = s["t"]

        c = bars[j]["close"]

        if trend == "down" and protected and c > protected["price"]:
            # MSS up: close above the protected high. Origin of the move = lowest low since that high.
            oi, olow = window(protected["i"], j, "low", min)
            event("MSS", "up", j, protected["price"], oi, protected["t"])
            trend = "up"
            protected = {"price": olow, "i": oi, "t": bars[oi]["time"]}
            shift = {
                "dir": "up",
                "t": bars[j]["time"],
                "level": events[-1]["level"],
                "origin": olow,
                "confirmed": False,
                "failed": False,
            }
            if last_h:
                last_h = {**last_h, "crossed": True}
            continue
        if trend == "up" and protected and c < protected["price"]:
            oi, ohigh = window(protected["i"], j, "high", max)
            event("MSS", "down", j, protected["price"], oi, protected["t"])
            trend = "down"
            protected = {"price": ohigh, "i": oi, "t": bars[oi]["time"]}
            shift = {
                "dir": "down",
                "t": bars[j]["time"],
                "level": events[-1]["level"],
                "origin": ohigh,
                "confirmed": False,
                "failed": False,
            }
            if last_l:
                last_l = {**last_l, "crossed": True}
            continue

        # continuation BOS (or the first break that defines a trend)
        if (
            trend in ("down", None)
            and last_l
            and not last_l.get("crossed")
            and c < last_l["price"]
        ):
            oi, ohigh = window(last_l["i"], j, "high", max)
            event("BOS", "down", j, last_l["price"], oi, last_l["t"])
            last_l["crossed"] = True
            trend = "down"
            protected = {"price": ohigh, "i": oi, "t": bars[oi]["time"]}
        elif (
            trend in ("up", None)
            and last_h
            and not last_h.get("crossed")
            and c > last_h["price"]
        ):
            oi, olow = window(last_h["i"], j, "low", min)
            event("BOS", "up", j, last_h["price"], oi, last_h["t"])
            last_h["crossed"] = True
            trend = "up"
            protected = {"price": olow, "i": oi, "t": bars[oi]["time"]}

    if shift and not shift["confirmed"]:
        # a pending shift fails if price closes back through its origin before an HL/LH forms
        if bars:
            c = bars[-1]["close"]
            if (shift["dir"] == "up" and c < shift["origin"]) or (
                shift["dir"] == "down" and c > shift["origin"]
            ):
                shift["failed"] = True

    for (
        e
    ) in (
        entries
    ):  # score each entry on the candles after it (stop checked before target)
        sell = e["side"] == "sell"
        for k in range(e["i"] + 1, len(bars)):
            if brk[k]:  # candles are missing here: the outcome cannot be known
                e["result"] = "unknown"
                break
            hit_sl = bars[k]["high"] >= e["sl"] if sell else bars[k]["low"] <= e["sl"]
            hit_tp = bars[k]["low"] <= e["tp"] if sell else bars[k]["high"] >= e["tp"]
            if hit_sl or hit_tp:
                e["result"], e["exit_i"] = ("loss", k) if hit_sl else ("win", k)
                e["r"] = -1.0 if hit_sl else e["rr"]
                break

    leg_info = None
    if trend and protected and bars:
        seg = range(max(protected["i"], 0), len(bars))
        down_ = trend == "down"
        li = (
            min(seg, key=lambda k: bars[k]["low"])
            if down_
            else max(seg, key=lambda k: bars[k]["high"])
        )
        ext = bars[li]["low"] if down_ else bars[li]["high"]
        sp = (protected["price"] - ext) if down_ else (ext - protected["price"])
        c_ = bars[-1]["close"]
        cur = None if sp <= 0 else ((c_ - ext) / sp if down_ else (ext - c_) / sp)
        leg_info = {
            "extreme": ext,
            "extreme_t": bars[li]["time"],
            "span": sp,
            "retrace": round(cur, 2) if cur is not None else None,
        }

    state = {"up": "bullish", "down": "bearish"}.get(trend or "", "none")
    if (
        shift
        and shift["dir"] == ("up" if trend == "up" else "down")
        and not shift["failed"]
    ):
        phase = "shift_confirmed" if shift["confirmed"] else "shift_pending"
    else:
        phase = "trend" if trend else "none"
    return {
        "bias": state,
        "phase": phase,
        "protected": protected,
        "shift": shift,
        "swings": swings[-12:],
        "events": events[-8:],
        "entries": entries,
        "leg": leg_info,
        "gaps": gaps[-5:],
        "base_i": base_i,
        "last_close": bars[-1]["close"] if bars else None,
        "bars": len(bars),
    }


TFNAME = {5: "M5", 15: "M15", 30: "M30", 60: "H1"}


def _hm(t: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(t, timezone.utc).strftime("%b %d %H:%M")


def report(st: dict, tf: int, htf: dict | None = None) -> dict:
    """Plain-language read of what the market is doing, plus the entry status. Times are broker time."""
    bias, phase = st["bias"], st["phase"]
    name = TFNAME.get(tf, f"{tf}m")
    bull = bias == "bullish"
    pts: list[str] = []
    if bias == "none":
        return {
            "headline": f"No clear structure on {name} yet",
            "points": [
                "Price has not yet closed beyond a confirmed swing high or low."
            ],
            "entry_status": "No entry: there is no structure to trade.",
            "active": None,
        }
    word = "bullish" if bull else "bearish"
    if phase == "shift_pending":
        shead = f"{name} structure has just shifted {word}"
        pts.append(
            f"Market structure shift: price closed {'above the protected high' if bull else 'below the protected low'}, "
            f"ending the {'down' if bull else 'up'}trend. Waiting for a valid {'higher low' if bull else 'lower high'} to confirm it."
        )
    elif phase == "shift_confirmed":
        shead = f"{name} shift to {word} structure is confirmed"
        pts.append(
            f"The market shifted {word} and has since printed a valid {'higher low' if bull else 'lower high'}."
        )
    else:
        shead = f"{name} is in a {word} trend"
        pts.append(
            f"Price is making {'higher highs and higher lows' if bull else 'lower highs and lower lows'}."
        )
    ev = st["events"][-1] if st["events"] else None
    if ev:
        pts.append(
            f"Last close-break: {ev['kind']} {ev['dir']} through {ev['level']:.2f} at {_hm(ev['t'])}."
        )
    seq = [x for x in st["swings"] if len(x["label"]) == 2][-4:]
    if seq:
        pts.append(
            "Recent swings: "
            + " → ".join(
                f"{x['label']} {x['price']:.2f}"
                + ("" if x["valid"] is not False else " (unconfirmed)")
                for x in seq
            )
            + "."
        )
    pr = st["protected"]
    if pr:
        pts.append(
            f"Protected {'low' if bull else 'high'}: {pr['price']:.2f}. A close {'below' if bull else 'above'} it would be a "
            f"structure shift back to {'bearish' if bull else 'bullish'}."
        )
    lg = st["leg"]
    if lg and lg["retrace"] is not None:
        pts.append(
            f"The last leg {'high' if bull else 'low'} is {lg['extreme']:.2f}. Price has pulled back {max(lg['retrace'], 0) * 100:.0f}% of that leg "
            f"(an entry needs at least {ENTRY_RULES['retrace'] * 100:.0f}%)."
        )
    if htf:
        words = {
            "trend": "trend",
            "shift_pending": "just shifted",
            "shift_confirmed": "shift confirmed",
            "none": "",
        }
        bits = [
            f"{k} {v['bias']}"
            + (f" ({words.get(v['phase'], '')})" if words.get(v["phase"]) else "")
            for k, v in htf.items()
            if v and v["bias"] != "none"
        ]
        if bits:
            pts.append("Timeframes: " + ", ".join(bits) + ".")
        biases = {v["bias"] for v in htf.values() if v and v["bias"] != "none"}
        if len(biases) > 1:
            pts.append(
                "The timeframes disagree, so a trade on one of them is fighting another. Prefer entries that agree with the highest timeframe."
            )
    if st.get("gaps"):
        g = st["gaps"][-1]
        pts.append(
            f"MT5 data is missing between {_hm(g['from_t'])} and {_hm(g['t'])}. Structure is built only from the candles after that gap."
        )
    es = st["entries"]
    active = None
    n_bars = st["bars"]
    if es and es[-1]["i"] >= n_bars - 2 and es[-1]["result"] == "open":
        active = len(es) - 1
        e = es[-1]
        status = (
            f"ENTRY FOUND: {e['side'].upper()} at {e['entry']:.2f}, stop {e['sl']:.2f}, target {e['tp']:.2f} "
            f"({'shift entry' if e['type'] == 'shift' else 'trend continuation'}, rejection candle {_hm(e['t'])})."
        )
        tag = (e.get("context") or {}).get("htf_tag")
        if tag in ("against", "mixed"):
            status += f" Caution: {'against' if tag == 'against' else 'only partly with'} the higher timeframe."
        elif tag == "with":
            status += " With the higher timeframe."
    else:
        status = (
            f"No entry right now. Waiting for a {'bullish' if bull else 'bearish'} rejection candle on a "
            f"pullback that holds {'above' if bull else 'below'} the protected {'low' if bull else 'high'}."
        )
        if es:
            e = es[-1]
            pts.append(
                f"Last mapped entry: {e['side']} at {e['entry']:.2f} on {_hm(e['t'])} ({e['result']})."
            )
    return {"headline": shead, "points": pts, "entry_status": status, "active": active}
