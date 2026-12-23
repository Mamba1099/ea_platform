"""Market structure, one engine. Pure Python, no I/O, no look-ahead: everything at candle j uses only candles up to
and including j. All breaks are decided on candle CLOSES, never wicks.

Two tiers of structure are read together:

  EXTERNAL (decides the trend). A causal ATR zig-zag: a candidate high (low) becomes an external swing only when a
      candle CLOSES at least EXT_K x ATR(14) away from it, against it, so it adapts to Bitcoin and every timeframe.
        * external BOS : a close beyond the latest confirmed external swing in the trend's direction.
        * external MSS : a close beyond the PROTECTED external level (the high that launched the leg that made the last
                         bearish BOS, or the low that launched the last bullish BOS). It flips the trend.
  INTERNAL (finds the entry). n-bar pivots (a swing is confirmed n candles later) with the HH / HL / LH / LL labels, the
      internal BOS / MSS and the valid LH / HL flag: a retracement swing is valid only if a break in the trend direction
      happened since the previous swing of that type. Each internal break is tagged "external" when its close was also
      beyond the latest external swing, otherwise "internal" (a minor swing inside the range; it never flips the trend).

ENTRY (sell; a buy is the mirror image), evaluated on the close of the candle that CONFIRMS an internal lower high:
  1. the external trend is down and the protected external high is intact (the close is still below it);
  2. the confirmed swing is a VALID lower high: it formed after the protected high, below it, with an internal bearish
     break since the previous internal high;
  3. it pulled back at least `retrace` of its own LOCAL leg (the previous internal high down to the lowest low before
     the swing). Measuring against the whole external leg would discard almost every pullback inside a long trend;
  4. the higher timeframe (H4, see strategy.py) EXTERNAL structure agrees with the trade (the entry is kept but
     flagged "blocked" when it does not);
  5. there is room: the previous external low is at least MIN_ROOM_R R away (flagged "blocked" when it is not).
  Entry = close of the confirming candle. Stop = beyond the swing + `buffer` x ATR, never closer than `floor` x ATR.
  Targets (a ladder of three orders): 1R, the previous external extreme (the lowest low of the external leg), and a
  runner. Breakeven and trailing come from the profile or the bot's settings. One entry per confirmed swing.

A hole in the candle history longer than MAX_GAP_S (weekends excepted) is MISSING DATA, not a market move: the
structure restarts after it and needs WARMUP candles before it is trusted again.
"""

from __future__ import annotations

from bisect import bisect_right

ENTRY_RULES = {
    "retrace": 0.3,  # the confirmed swing must pull back at least this share of its own local leg
    "buffer": 0.2,  # stop = beyond the swing by this many ATR
    "floor": 0.0,  # never risk less than this many ATR (0 = off)
    "valid_by": "external",  # a lower high / higher low must be confirmed by an EXTERNAL break ("any" = an internal break is enough)
}

# A hole in the candle history longer than this (weekend closures excepted) is MISSING DATA, not a market
# move. Structure must restart after it: swings, breaks and trends cannot be carried across missing candles.
MAX_GAP_S = 6 * 3600


def is_gap(t0: int, t1: int, crypto: bool = False, limit: int = MAX_GAP_S) -> bool:
    """Is the hole between two candle times missing DATA (not a normal closure)? `limit` is how long a hole may be."""
    d = t1 - t0
    if d <= limit:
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


# ---------------------------------------------------------------- internal tier


def _internal(bars: list[dict], n: int = 3, crypto: bool = False) -> dict:
    """The internal tier: n-bar pivots, the BOS / MSS state machine, HH/HL/LH/LL labels and the valid LH/HL flag."""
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

    def prot_of(price: float, oi: int, j: int) -> dict:
        """The protected level: its price and the candle it formed on."""
        return {"price": price, "i": oi, "t": bars[oi]["time"]}

    def window(lo_i: int, hi_i: int, key: str, fn):
        idx = range(max(lo_i, 0), hi_i + 1)
        k = fn(idx, key=lambda x: bars[x][key])
        return k, bars[k][key]

    for j in range(len(bars)):
        if brk[j]:  # missing data: restart the structure from here
            gaps.append({"i": j, "t": bars[j]["time"], "from_t": bars[j - 1]["time"]})
            trend = protected = last_h = last_l = shift = None
            base_i = j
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
                broke_ix = [
                    x
                    for x, e in enumerate(events)
                    if e["dir"] == "down"
                    and since < e["i"] < p
                    and e["kind"] in ("BOS", "MSS")
                ]
                bull_ix = [
                    x
                    for x, e in enumerate(events)
                    if e["dir"] == "up"
                    and since < e["i"] <= p
                    and e["kind"] in ("BOS", "MSS")
                ]
                broke, bull_broke = bool(broke_ix), bool(bull_ix)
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
                    "via": (
                        (broke_ix if label == "LH" else bull_ix)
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
                bull_ix = [
                    x
                    for x, e in enumerate(events)
                    if e["dir"] == "up"
                    and since < e["i"] < p
                    and e["kind"] in ("BOS", "MSS")
                ]
                bear_ix = [
                    x
                    for x, e in enumerate(events)
                    if e["dir"] == "down"
                    and since < e["i"] <= p
                    and e["kind"] in ("BOS", "MSS")
                ]
                bull_broke, bear_broke = bool(bull_ix), bool(bear_ix)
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
                    "via": (
                        (bull_ix if label == "HL" else bear_ix)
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
            protected = prot_of(olow, oi, j)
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
            protected = prot_of(ohigh, oi, j)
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
            protected = prot_of(ohigh, oi, j)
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
            protected = prot_of(olow, oi, j)

    if shift and not shift["confirmed"]:
        # a pending shift fails if price closes back through its origin before an HL/LH forms
        if bars:
            c = bars[-1]["close"]
            if (shift["dir"] == "up" and c < shift["origin"]) or (
                shift["dir"] == "down" and c > shift["origin"]
            ):
                shift["failed"] = True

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
        "swings_all": swings,  # every swing and break, so a chart can draw the structure behind older entries too
        "events_all": events,
        "leg": leg_info,
        "gaps": gaps[-5:],
        "base_i": base_i,
        "last_close": bars[-1]["close"] if bars else None,
        "bars": len(bars),
    }


# ---------------------------------------------------------------- external tier and the entry


EXT_K = 2.0  # external swing = a close this many ATR away from the extreme, against it (3.0 was too coarse for Bitcoin on M15: the trend did not flip during a 3,000-point fall)
MIN_ROOM_R = (
    1.0  # the previous external extreme must be at least this many R from the entry
)
WARMUP = 15  # candles after a data gap before any structure is trusted


def ext_structure(bars: list[dict], crypto: bool = False, k: float = EXT_K) -> dict:
    """Causal ATR zig-zag plus the external BOS / MSS state machine.

    Returns {swings, events, trend_at, prot_at, last_hi_at, last_lo_at}: the *_at lists have one value per candle and
    describe the state AFTER that candle closed (trend: 'up' | 'down' | None; prot: protected price or None).
    """
    n = len(bars)
    brk = [False] + [
        is_gap(bars[i - 1]["time"], bars[i]["time"], crypto) for i in range(1, n)
    ]
    swings: list[dict] = []
    events: list[dict] = []
    trend_at: list = [None] * n
    prot_at: list = [None] * n
    prot_i_at: list = [None] * n
    last_hi_at: list = [
        None
    ] * n  # latest confirmed external high BEFORE candle j was processed
    last_lo_at: list = [None] * n

    direction = 0  # +1 an up leg is running, -1 a down leg, 0 not decided yet
    cand = None  # index of the running extreme
    base = 0
    trend = None
    prot = None  # {"price", "i"}
    last_h = last_l = (
        None  # latest confirmed external swings (dicts, with a "crossed" flag)
    )
    hi_i = lo_i = 0

    def hi_idx(a: int, b: int) -> int:
        return max(range(a, b + 1), key=lambda x: bars[x]["high"])

    def lo_idx(a: int, b: int) -> int:
        return min(range(a, b + 1), key=lambda x: bars[x]["low"])

    for j in range(n):
        if brk[
            j
        ]:  # missing candles: the structure restarts, nothing is carried across the hole
            direction, cand, trend, prot, last_h, last_l, base = (
                0,
                None,
                None,
                None,
                None,
                None,
                j,
            )
            hi_i = lo_i = j
        last_hi_at[j] = last_h["price"] if last_h else None
        last_lo_at[j] = last_l["price"] if last_l else None
        c = bars[j]["close"]
        a = _atr(bars, j)

        # 1) breaks, judged against swings confirmed BEFORE this candle
        if j - base >= WARMUP and a > 0:
            if trend == "down" and prot and c > prot["price"]:
                oi = lo_idx(prot["i"], j)
                events.append(
                    {
                        "kind": "MSS",
                        "dir": "up",
                        "i": j,
                        "t": bars[j]["time"],
                        "level": prot["price"],
                        "level_t": bars[prot["i"]]["time"],
                        "origin_i": oi,
                        "tier": "external",
                    }
                )
                trend, prot = "up", {"price": bars[oi]["low"], "i": oi}
                if last_h:
                    last_h["crossed"] = True
            elif trend == "up" and prot and c < prot["price"]:
                oi = hi_idx(prot["i"], j)
                events.append(
                    {
                        "kind": "MSS",
                        "dir": "down",
                        "i": j,
                        "t": bars[j]["time"],
                        "level": prot["price"],
                        "level_t": bars[prot["i"]]["time"],
                        "origin_i": oi,
                        "tier": "external",
                    }
                )
                trend, prot = "down", {"price": bars[oi]["high"], "i": oi}
                if last_l:
                    last_l["crossed"] = True
            elif (
                trend in ("down", None)
                and last_l
                and not last_l["crossed"]
                and c < last_l["price"]
            ):
                oi = hi_idx(last_l["i"], j)
                events.append(
                    {
                        "kind": "BOS",
                        "dir": "down",
                        "i": j,
                        "t": bars[j]["time"],
                        "level": last_l["price"],
                        "level_t": last_l["t"],
                        "origin_i": oi,
                        "tier": "external",
                    }
                )
                last_l["crossed"] = True
                trend, prot = "down", {"price": bars[oi]["high"], "i": oi}
            elif (
                trend in ("up", None)
                and last_h
                and not last_h["crossed"]
                and c > last_h["price"]
            ):
                oi = lo_idx(last_h["i"], j)
                events.append(
                    {
                        "kind": "BOS",
                        "dir": "up",
                        "i": j,
                        "t": bars[j]["time"],
                        "level": last_h["price"],
                        "level_t": last_h["t"],
                        "origin_i": oi,
                        "tier": "external",
                    }
                )
                last_h["crossed"] = True
                trend, prot = "up", {"price": bars[oi]["low"], "i": oi}

        # 2) the zig-zag: confirm an external swing when a close reverses k x ATR from the running extreme
        if a > 0 and j - base >= 1:
            if direction == 0:
                if bars[j]["high"] > bars[hi_i]["high"]:
                    hi_i = j
                if bars[j]["low"] < bars[lo_i]["low"]:
                    lo_i = j
                if j - base >= 3:
                    down_ok = c <= bars[hi_i]["high"] - k * a
                    up_ok = c >= bars[lo_i]["low"] + k * a
                    if down_ok and (not up_ok or hi_i < lo_i):
                        swings.append(
                            {
                                "kind": "H",
                                "price": bars[hi_i]["high"],
                                "i": hi_i,
                                "t": bars[hi_i]["time"],
                                "confirmed_i": j,
                                "crossed": False,
                            }
                        )
                        last_h, direction, cand = swings[-1], -1, lo_idx(hi_i, j)
                    elif up_ok:
                        swings.append(
                            {
                                "kind": "L",
                                "price": bars[lo_i]["low"],
                                "i": lo_i,
                                "t": bars[lo_i]["time"],
                                "confirmed_i": j,
                                "crossed": False,
                            }
                        )
                        last_l, direction, cand = swings[-1], 1, hi_idx(lo_i, j)
            elif direction == 1:
                if bars[j]["high"] > bars[cand]["high"]:
                    cand = j
                elif c <= bars[cand]["high"] - k * a:
                    swings.append(
                        {
                            "kind": "H",
                            "price": bars[cand]["high"],
                            "i": cand,
                            "t": bars[cand]["time"],
                            "confirmed_i": j,
                            "crossed": False,
                        }
                    )
                    last_h = swings[-1]
                    direction, cand = -1, lo_idx(cand, j)
            else:
                if bars[j]["low"] < bars[cand]["low"]:
                    cand = j
                elif c >= bars[cand]["low"] + k * a:
                    swings.append(
                        {
                            "kind": "L",
                            "price": bars[cand]["low"],
                            "i": cand,
                            "t": bars[cand]["time"],
                            "confirmed_i": j,
                            "crossed": False,
                        }
                    )
                    last_l = swings[-1]
                    direction, cand = 1, hi_idx(cand, j)

        trend_at[j] = trend
        prot_at[j] = prot["price"] if prot else None
        prot_i_at[j] = prot["i"] if prot else None

    return {
        "swings": swings,
        "events": events,
        "trend_at": trend_at,
        "prot_at": prot_at,
        "prot_i_at": prot_i_at,
        "last_hi_at": last_hi_at,
        "last_lo_at": last_lo_at,
        "brk": brk,
    }


def _tier_internal_events(events: list[dict], bars: list[dict], ext: dict) -> None:
    """Tag each classic (internal-engine) break "external" if its close was beyond the latest external swing."""
    for e in events:
        j = e["i"]
        c = bars[j]["close"]
        hi, lo = ext["last_hi_at"][j], ext["last_lo_at"][j]
        if e["dir"] == "up":
            e["tier"] = "external" if hi is not None and c > hi else "internal"
        else:
            e["tier"] = "external" if lo is not None and c < lo else "internal"


def _tag_validity(swings: list[dict], events: list[dict]) -> None:
    """Say HOW each labelled swing was validated. A lower high is valid when a break happened since the previous high;
    here that break is classified: "external" (it took out the latest external swing, a real break of structure) or
    "internal" (only a small swing inside a pullback). Needs the events already tagged with their tier.
    """
    for s in swings:
        via = s.pop("via", None)
        s["valid_by"] = s["via_t"] = s["via_level"] = s["via_kind"] = None
        if not via:
            continue
        ext_ix = [x for x in via if events[x].get("tier") == "external"]
        e = events[
            (ext_ix or via)[-1]
        ]  # the closest external break if there is one, else the closest internal one
        s["valid_by"] = "external" if ext_ix else "internal"
        s["via_t"], s["via_level"], s["via_kind"] = e["t"], e["level"], e["kind"]


def htf_trend_series(
    htf_bars: list[dict], crypto: bool = False, k: float = EXT_K
) -> dict:
    """External trend after each higher-timeframe candle, for looking up 'what did the higher timeframe say when this candle closed'."""
    ext = ext_structure(htf_bars, crypto, k)
    return {
        "trend_at": ext["trend_at"],
        "ends": [b["time"] for b in htf_bars],
        "ext": ext,
    }


def event_trend_series(bars: list[dict], events: list[dict], crypto: bool = False) -> tuple[list, list, list, list]:
    """The INTERNAL tier's trend after each candle, rebuilt from its break events: (trend 'up'/'down'/None, protected
    price, protected candle index, first trusted candle after the latest data gap). Same rules as `_internal`: a break
    sets the trend, the protected level is the extreme that launched the move, a data gap resets everything."""
    nb = len(bars)
    brk = [False] + [is_gap(bars[k - 1]["time"], bars[k]["time"], crypto) for k in range(1, nb)]
    tr: list = [None] * nb
    pp: list = [None] * nb
    pi_: list = [None] * nb
    base: list = [0] * nb
    ev = sorted(events, key=lambda e: e["i"])
    ei, cur, p, pi, b0 = 0, None, None, None, 0
    for j in range(nb):
        if brk[j]:
            cur = p = pi = None
            b0 = j
        while ei < len(ev) and ev[ei]["i"] <= j:
            e = ev[ei]
            ei += 1
            if e["i"] < j:
                continue
            cur, pi = e["dir"], e["origin_i"]
            p = bars[pi]["high"] if cur == "down" else bars[pi]["low"]
        tr[j], pp[j], pi_[j], base[j] = cur, p, pi, b0
    return tr, pp, pi_, base


def internal_candidates(
    bars: list[dict],
    st: dict,
    rules: dict | None = None,
    crypto: bool = False,
    htf: dict | None = None,
    htf_minutes: int = 240,
    tf: int = 15,
    skip: set | frozenset = frozenset(),
) -> list[dict]:
    """TRACKED-ONLY setups from the INTERNAL tier, for the trader to judge (the bot never trades them, they are never
    stored as strategy records). Same shape and the same entry / stop / ladder maths as an engine entry, but the trend and
    the protected level are the internal tier's own: a valid lower high (higher low) inside an internal downtrend (uptrend),
    below (above) the internal protected level, with the usual pullback depth and at least MIN_ROOM_R of room to the
    leg's extreme. `st` is the result of `analyze` (it needs swings_all and events_all). `htf` = strategy.htf_series(...)
    ("ends", "trend_at" = external trend, "int" = internal trend after each bias-timeframe candle); the candidate only
    reports whether each agrees. `skip` = {(swing_t, side)} already mapped by the strategy."""
    R = {**ENTRY_RULES, **(rules or {})}
    nb, sw = len(bars), st["swings_all"]
    itr, iP, iPI, ibase = event_trend_series(bars, st["events_all"], crypto)
    done = [t + htf_minutes * 60 for t in htf["ends"]] if htf else []
    out: list[dict] = []
    for si, s in enumerate(sw):
        j = s["confirmed_i"]
        if s["label"] not in ("LH", "HL") or not s["valid"] or j >= nb:
            continue
        down = s["kind"] == "H"
        side = "sell" if down else "buy"
        if (s["t"], side) in skip or j - ibase[j] < WARMUP:
            continue
        P, pi = iP[j], iPI[j]
        if itr[j] != ("down" if down else "up") or P is None:
            continue
        if s["i"] <= pi or (s["price"] >= P if down else s["price"] <= P):
            continue
        c = bars[j]["close"]
        if (c >= P) if down else (c <= P):
            continue
        seg = range(pi, j + 1)
        leg_i = min(seg, key=lambda x: bars[x]["low"]) if down else max(seg, key=lambda x: bars[x]["high"])
        leg = bars[leg_i]["low"] if down else bars[leg_i]["high"]
        if ((P - leg) if down else (leg - P)) <= 0:
            continue
        prev = next((x for x in reversed(sw[:si]) if x["kind"] == s["kind"]), None)
        if prev is None or prev["i"] < ibase[j]:
            continue
        lseg = range(prev["i"], s["i"] + 1)
        lext = min(bars[x]["low"] for x in lseg) if down else max(bars[x]["high"] for x in lseg)
        lspan = (prev["price"] - lext) if down else (lext - prev["price"])
        if lspan <= 0:
            continue
        depth = ((s["price"] - lext) / lspan) if down else ((lext - s["price"]) / lspan)
        if depth < R["retrace"]:
            continue
        atr = _atr(bars, j)
        entry = c
        sl = s["price"] + R["buffer"] * atr if down else s["price"] - R["buffer"] * atr
        if R.get("floor"):
            d = max(abs(sl - entry), R["floor"] * atr)
            sl = entry + d if down else entry - d
        risk = abs(sl - entry)
        if risk <= 0:
            continue
        r1 = abs(entry - leg) / risk
        if r1 < MIN_ROOM_R:
            continue
        h4 = None
        if htf:
            kk = bisect_right(done, bars[j]["time"] + tf * 60) - 1
            want = "down" if down else "up"
            xe = htf["trend_at"][kk] if kk >= 30 else None
            xi = htf["int"][kk] if kk >= 30 else None
            h4 = {"ext": xe == want, "int": xi == want}
        out.append(
            {
                "i": j, "t": bars[j]["time"], "dir": "Reversal Down" if down else "Reversal Up", "side": side,
                "type": "internal", "entry": entry, "sl": sl, "tp": entry - r1 * risk if down else entry + r1 * risk,
                "risk": risk, "rr": round(r1, 2), "trigger": "int", "tracked": True, "fvg": None, "leg_extreme": leg,
                "protected": P, "depth": round(depth, 2), "result": "open", "exit_i": None, "r": None,
                "swing": s["price"], "swing_t": s["t"], "valid_by": s["valid_by"],
                "ladder": [1.0, round(max(min(r1, 10.0), 1.2), 2), 0.0], "target": leg, "target_r": round(r1, 2),
                "blocked": False, "blocked_why": None, "h4": h4,
            }
        )  # fmt: skip
    return out


def analyze(
    bars: list[dict],
    n: int = 3,
    rules: dict | None = None,
    crypto: bool = False,
    htf_bars: list[dict] | None = None,
    tf: int = 15,
    htf_minutes: int = 60,
    k: float = EXT_K,
    htf_pre: dict | None = None,
) -> dict:
    """Classic engine for the internal tier, the external tier on top, and the V2 entries. Same result shape as
    structure.analyze, so the rest of the system (report, chart, simulator, records) works unchanged.
    """
    R = {**ENTRY_RULES, **(rules or {})}
    st = _internal(
        bars, n, crypto
    )  # the internal tier: swings, labels, valid LH / HL, internal breaks
    ext = ext_structure(bars, crypto, k)
    _tier_internal_events(st["events_all"], bars, ext)
    _tier_internal_events(st["events"], bars, ext)
    _tag_validity(st["swings_all"], st["events_all"])
    htf = htf_pre or (htf_trend_series(htf_bars, crypto, k) if htf_bars else None)  # htf_pre: a series built once and cached
    htf_done = (
        [t + htf_minutes * 60 for t in htf["ends"]] if htf else []
    )  # when each higher-timeframe candle completed
    nb = len(bars)
    base_i = st["base_i"]

    entries: list[dict] = []
    sw_all = st["swings_all"]
    for si, s in enumerate(sw_all):
        j = s["confirmed_i"]
        if s["label"] not in ("LH", "HL") or not s["valid"] or j >= nb:
            continue
        down = s["kind"] == "H"
        trend, P, pi = ext["trend_at"][j], ext["prot_at"][j], ext["prot_i_at"][j]
        if trend != ("down" if down else "up") or P is None or j - base_i < WARMUP:
            continue
        if s["i"] <= pi or (s["price"] >= P if down else s["price"] <= P):
            continue
        c = bars[j]["close"]
        if (c >= P) if down else (c <= P):
            continue
        seg = range(
            pi, j + 1
        )  # the external leg: its extreme is the previous external low/high, the target
        leg_i = (
            min(seg, key=lambda x: bars[x]["low"])
            if down
            else max(seg, key=lambda x: bars[x]["high"])
        )
        leg = bars[leg_i]["low"] if down else bars[leg_i]["high"]
        if ((P - leg) if down else (leg - P)) <= 0:
            continue
        prev = next(
            (x for x in reversed(sw_all[:si]) if x["kind"] == s["kind"]), None
        )  # the internal swing before it
        if prev is None or prev["i"] < base_i:
            continue
        lseg = range(
            prev["i"], s["i"] + 1
        )  # the LOCAL leg: previous internal high to the lowest low before this swing
        lext = (
            min(bars[x]["low"] for x in lseg)
            if down
            else max(bars[x]["high"] for x in lseg)
        )
        lspan = (prev["price"] - lext) if down else (lext - prev["price"])
        if lspan <= 0:
            continue
        depth = ((s["price"] - lext) / lspan) if down else ((lext - s["price"]) / lspan)
        if depth < R["retrace"]:
            continue
        atr = _atr(bars, j)
        entry = c
        sl = s["price"] + R["buffer"] * atr if down else s["price"] - R["buffer"] * atr
        if R.get("floor"):
            d = max(abs(sl - entry), R["floor"] * atr)
            sl = entry + d if down else entry - d
        risk = abs(sl - entry)
        if risk <= 0:
            continue

        # targets: 1R (the partial that pays for the stop), the previous external extreme, then a runner
        r1 = abs(entry - leg) / risk
        ladder = [1.0, round(max(min(r1, 10.0), 1.2), 2), 0.0]
        last_ev = next((e for e in reversed(ext["events"]) if e["i"] <= j), None)
        blocked, why = False, []
        if R["valid_by"] == "external" and s["valid_by"] != "external":
            blocked = True
            why.append(
                f"the break that confirms this {'lower high' if down else 'higher low'} was only an internal one "
                f"(a small swing), not an external break of structure"
            )
        if r1 < MIN_ROOM_R:
            blocked = True
            why.append(
                f"the previous external {'low' if down else 'high'} is only {r1:.1f}R away (needs {MIN_ROOM_R:g}R)"
            )
        ht = None
        if htf:
            kk = (
                bisect_right(htf_done, bars[j]["time"] + tf * 60) - 1
            )  # the last higher-timeframe candle complete by this close
            ht = htf["trend_at"][kk] if kk >= 30 else "unknown"
            want = "down" if down else "up"
            if ht != want:
                blocked = True
                label = {
                    "up": "bullish",
                    "down": "bearish",
                    None: "not trending",
                    "unknown": "not enough data",
                }[ht]
                why.append(
                    f"{TFNAME.get(htf_minutes, f'{htf_minutes}m')} external structure is {label}, the entry is a {'sell' if down else 'buy'}"
                )
        entries.append(
            {
                "i": j,
                "t": bars[j]["time"],
                "dir": "Reversal Down" if down else "Reversal Up",
                "side": "sell" if down else "buy",
                "type": (
                    "shift"
                    if last_ev
                    and last_ev["kind"] == "MSS"
                    and last_ev["dir"] == ("down" if down else "up")
                    else "continuation"
                ),
                "entry": entry,
                "sl": sl,
                "tp": entry - r1 * risk if down else entry + r1 * risk,
                "risk": risk,
                "rr": round(r1, 2),
                "trigger": "ext",
                "fvg": None,
                "leg_extreme": leg,
                "protected": P,
                "depth": round(depth, 2),
                "result": "open",
                "exit_i": None,
                "r": None,
                "swing": s["price"],
                "swing_t": s["t"],
                "valid_by": s["valid_by"],
                "valid_break_t": s["via_t"],
                "valid_break_level": s["via_level"],
                "ladder": ladder,
                "target": leg,
                "target_r": round(r1, 2),
                "blocked": blocked,
                "blocked_why": "; ".join(why) or None,
                "htf": (
                    {
                        "tf": htf_minutes,
                        "bias": {"up": "bullish", "down": "bearish"}.get(ht, "none"),
                        "phase": "trend",
                        "agree": ht == ("down" if down else "up"),
                    }
                    if htf
                    else None
                ),
            }
        )

    # the engine's own plain score (the first target, stop first), used only as a fallback; the simulator scores for real
    for e in entries:
        sell = e["side"] == "sell"
        for kx in range(e["i"] + 1, nb):
            if ext["brk"][kx]:
                e["result"] = "unknown"
                break
            hit_sl = bars[kx]["high"] >= e["sl"] if sell else bars[kx]["low"] <= e["sl"]
            hit_tp = bars[kx]["low"] <= e["tp"] if sell else bars[kx]["high"] >= e["tp"]
            if hit_sl or hit_tp:
                e["result"], e["exit_i"] = ("loss", kx) if hit_sl else ("win", kx)
                e["r"] = -1.0 if hit_sl else e["rr"]
                break

    # the report and the chart describe the EXTERNAL structure
    et = ext["trend_at"][-1] if nb else None
    ep = ext["prot_at"][-1] if nb else None
    epi = ext["prot_i_at"][-1] if nb else None
    leg_info = None
    if et and ep is not None and nb:
        seg = range(max(epi, 0), nb)
        down_ = et == "down"
        li = (
            min(seg, key=lambda x: bars[x]["low"])
            if down_
            else max(seg, key=lambda x: bars[x]["high"])
        )
        extp = bars[li]["low"] if down_ else bars[li]["high"]
        sp = (ep - extp) if down_ else (extp - ep)
        cl = bars[-1]["close"]
        leg_info = {
            "extreme": extp,
            "extreme_t": bars[li]["time"],
            "span": sp,
            "retrace": (
                None
                if sp <= 0
                else round(((cl - extp) / sp) if down_ else ((extp - cl) / sp), 2)
            ),
        }
    last_x = ext["events"][-1] if ext["events"] else None
    phase = "trend" if et else "none"
    if (
        last_x
        and last_x["kind"] == "MSS"
        and last_x["dir"] == ("up" if et == "up" else "down")
    ):
        confirmed = any(
            s["label"] == ("HL" if et == "up" else "LH")
            and s["valid"]
            and (R["valid_by"] != "external" or s["valid_by"] == "external")
            and s["i"] > last_x["i"]
            for s in st["swings_all"]
        )
        phase = "shift_confirmed" if confirmed else "shift_pending"
    st.update(
        bias={"up": "bullish", "down": "bearish"}.get(et or "", "none"),
        phase=phase,
        protected=(
            {"price": ep, "i": epi, "t": bars[epi]["time"]}
            if ep is not None and epi is not None
            else None
        ),
        leg=leg_info,
        shift=None,
        entries=entries,
        ext_swings=[
            {x: s[x] for x in ("kind", "price", "i", "t", "confirmed_i")}
            for s in ext["swings"]
        ],
        ext_events=ext["events"],
        engine="ext",
    )
    return st


# ---------------------------------------------------------------- the plain-language report

EXT_NOTE = (
    f"The trend, the protected level and the breaks below are EXTERNAL structure (swings of at least {EXT_K:g} ATR). "
    "Minor swings inside the range are internal and never change the trend. A lower high or higher low counts as VALID only "
    "when an external break happened since the previous one; a break of a small internal swing alone is not enough."
)

TFNAME = {5: "M5", 15: "M15", 30: "M30", 60: "H1", 240: "H4"}


def _hm(t: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(t, timezone.utc).strftime("%b %d %H:%M")


def report(st: dict, tf: int, htf: dict | None = None) -> dict:
    """Plain-language read of what the market is doing, plus the entry status. Times are broker time."""
    bias, phase = st["bias"], st["phase"]
    name = TFNAME.get(tf, f"{tf}m")
    bull = bias == "bullish"
    pts: list[str] = [EXT_NOTE]
    if bias == "none":
        return {
            "headline": f"No clear structure on {name} yet",
            "points": [
                EXT_NOTE,
                "Price has not yet closed beyond a confirmed swing high or low.",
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
        shead = f"{name} is in a {word} external trend"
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
                + (
                    " (unconfirmed)"
                    if x["valid"] is False
                    else (
                        " (internal break only)"
                        if x.get("valid_by") == "internal"
                        else ""
                    )
                )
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
            f"The last leg {'high' if bull else 'low'} is {lg['extreme']:.2f}. Price has pulled back {max(lg['retrace'], 0) * 100:.0f}% of that leg."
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
            f"({'shift entry' if e['type'] == 'shift' else 'trend continuation'}, confirmed swing {_hm(e['t'])})."
        )
        if e.get("valid_break_t"):
            status += (
                f" The {'lower high' if e['side'] == 'sell' else 'higher low'} is validated by an external break at "
                f"{e['valid_break_level']:.2f} ({_hm(e['valid_break_t'])})."
            )
        tag = (e.get("context") or {}).get("htf_tag")
        if tag in ("against", "mixed"):
            status += f" Caution: {'against' if tag == 'against' else 'only partly with'} the higher timeframe."
        elif tag == "with":
            status += " With the higher timeframe."
    else:
        status = (
            f"No entry right now. Waiting for a confirmed, valid {'higher low' if bull else 'lower high'} (validated by an "
            f"external break) after a pullback that holds {'above' if bull else 'below'} the protected external "
            f"{'low' if bull else 'high'}."
        )
        if es:
            e = es[-1]
            pts.append(
                f"Last mapped entry: {e['side']} at {e['entry']:.2f} on {_hm(e['t'])} "
                f"({ {'be': 'break-even', 'nofill': 'not filled'}.get(e['result'], e['result']) })."
            )
    return {"headline": shead, "points": pts, "entry_status": status, "active": active}
