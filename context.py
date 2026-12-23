"""Market context: the things a trader checks before deciding whether a setup is worth taking. Pure Python, no I/O.

  * liquidity : where stops are likely to sit: the previous day's and week's high and low (the day and the week start at
                00:00 UTC, like the daily candle most Bitcoin charts use), the current and previous session's high and low
                (Bitcoin's sessions follow the US stock market, see clock.py), and equal highs / lows (two swings at almost the
                same price).
  * zone      : whether price is in the cheap (discount) or expensive (premium) half of the current leg.
  * regime    : trending or choppy (how straight price has travelled) and whether volatility is expanding or quiet.
  * room      : how far the nearest liquidity level in the trade direction is, in R.

Everything is built from candles that were complete at the time asked about, so it is the same at any past time as
it was then. These are DESCRIPTIONS for the reader and for the records; none of them blocks a signal.
"""

from __future__ import annotations

from bisect import bisect_right

from clock import day_utc, week_utc

# Bitcoin's sessions (New York time, clock.py). The last three are the forex names that records made before 22 Dec 2026 may still carry.
SESSION_NAME = {
    "us_open": "US open",
    "us_late": "US afternoon",
    "overnight": "Overnight (Asia and Europe)",
    "asian": "Asian",
    "london": "London",
    "newyork": "New York",
}
ER_TREND, ER_CHOP = (
    0.35,
    0.20,
)  # efficiency ratio: at or above = trending, at or below = choppy (descriptive, untested)
VOL_HIGH, VOL_LOW = (
    1.3,
    0.75,
)  # ATR(14) against its long average: expanding / quiet (descriptive, untested)


def _lvl(name: str, short: str, price: float, kind: str) -> dict:
    return {"name": name, "short": short, "price": round(price, 4), "kind": kind}


def liquidity_levels(
    m5: list[dict], times: list[int], cut_t: int, to_utc, session_utc
) -> list[dict]:
    """Levels known at `cut_t` (broker clock). `to_utc` turns a broker-clock candle time into a UTC epoch (the day and the week
    start at 00:00 UTC); `session_utc` names the session of a UTC epoch."""
    k = bisect_right(times, cut_t)
    w = m5[max(0, k - 5000) : k]
    if len(w) < 60:
        return []
    utc = [to_utc(b["time"]) for b in w]
    d, wk = day_utc(utc[-1]), week_utc(utc[-1])
    days: dict[int, list] = {}
    weeks: dict[int, list] = {}
    for b, u in zip(w, utc):
        for store, key in ((days, day_utc(u)), (weeks, week_utc(u))):
            r = store.get(key)
            if r is None:
                store[key] = [b["high"], b["low"], 1]
            else:
                r[0] = max(r[0], b["high"])
                r[1] = min(r[1], b["low"])
                r[2] += 1
    out = []
    pd = [x for x in days if x < d]
    if pd:
        r = days[max(pd)]
        out += [
            _lvl("Previous day high", "PDH", r[0], "high"),
            _lvl("Previous day low", "PDL", r[1], "low"),
        ]
    td = days.get(d)
    if td and td[2] >= 24:
        out += [
            _lvl("Day high so far", "DH", td[0], "high"),
            _lvl("Day low so far", "DL", td[1], "low"),
        ]
    pw = [x for x in weeks if x < wk]
    if pw:
        r = weeks[max(pw)]
        out += [
            _lvl("Previous week high", "PWH", r[0], "high"),
            _lvl("Previous week low", "PWL", r[1], "low"),
        ]
    # sessions: runs of consecutive candles in the same session
    runs: list[list] = []
    for b, u in zip(w[-1800:], utc[-1800:]):
        name = session_utc(u)
        if runs and runs[-1][0] == name and b["time"] - runs[-1][3] <= 7200:
            r = runs[-1]
            r[1], r[2], r[3], r[4] = (
                max(r[1], b["high"]),
                min(r[2], b["low"]),
                b["time"],
                r[4] + 1,
            )
        else:
            runs.append([name, b["high"], b["low"], b["time"], 1])
    if runs and runs[-1][4] >= 6:
        c = runs[-1]
        out += [
            _lvl(f"{SESSION_NAME[c[0]]} session high", "SH", c[1], "high"),
            _lvl(f"{SESSION_NAME[c[0]]} session low", "SL", c[2], "low"),
        ]
    prev = [r for r in runs[:-1] if r[4] >= 6]
    if prev:
        p = prev[-1]
        out += [
            _lvl(f"{SESSION_NAME[p[0]]} session high (previous)", "pSH", p[1], "high"),
            _lvl(f"{SESSION_NAME[p[0]]} session low (previous)", "pSL", p[2], "low"),
        ]
    return out


def equal_levels(swings: list[dict], atr: float) -> list[dict]:
    """The most recent pair of swing highs (and of swing lows) within 0.15 ATR of each other: stops pile up there."""
    out = []
    for kind, short, name, hi in (
        ("H", "EQH", "Equal highs", True),
        ("L", "EQL", "Equal lows", False),
    ):
        pts = [s["price"] for s in swings if s["kind"] == kind][-8:]
        for i in range(len(pts) - 1, 0, -1):
            hit = next(
                (
                    pts[j]
                    for j in range(i - 1, -1, -1)
                    if abs(pts[j] - pts[i]) <= 0.15 * atr
                ),
                None,
            )
            if hit is not None:
                out.append(
                    _lvl(
                        name,
                        short,
                        max(hit, pts[i]) if hi else min(hit, pts[i]),
                        "high" if hi else "low",
                    )
                )
                break
    return out


def atr14(bars: list[dict]) -> float:
    tr = []
    for i in range(max(1, len(bars) - 14), len(bars)):
        b, p = bars[i], bars[i - 1]
        tr.append(
            max(
                b["high"] - b["low"],
                abs(b["high"] - p["close"]),
                abs(b["low"] - p["close"]),
            )
        )
    return sum(tr) / len(tr) if tr else 0.0


def nearest(levels: list[dict], price: float) -> dict:
    above = [l for l in levels if l["price"] > price]
    below = [l for l in levels if l["price"] < price]
    return {
        "above": min(above, key=lambda l: l["price"] - price) if above else None,
        "below": min(below, key=lambda l: price - l["price"]) if below else None,
    }


def regime(bars: list[dict], n: int = 32) -> dict | None:
    """How straight price has travelled over the last n candles, and how volatile the market is now."""
    if len(bars) < n + 20:
        return None
    c = [b["close"] for b in bars[-(n + 1) :]]
    path = sum(abs(c[i] - c[i - 1]) for i in range(1, len(c)))
    er = abs(c[-1] - c[0]) / path if path else 0.0
    tr = []
    for i in range(max(1, len(bars) - 200), len(bars)):
        b, p = bars[i], bars[i - 1]
        tr.append(
            max(
                b["high"] - b["low"],
                abs(b["high"] - p["close"]),
                abs(b["low"] - p["close"]),
            )
        )
    a14 = sum(tr[-14:]) / len(tr[-14:])
    along = sum(tr) / len(tr)
    ratio = a14 / along if along else 1.0
    return {
        "trend": (
            "trending" if er >= ER_TREND else "choppy" if er <= ER_CHOP else "mixed"
        ),
        "efficiency": round(er, 2),
        "volatility": (
            "expanding"
            if ratio >= VOL_HIGH
            else "quiet" if ratio <= VOL_LOW else "normal"
        ),
        "atr_ratio": round(ratio, 2),
    }


def zone_of(side: str, depth: float | None) -> dict | None:
    """depth = how much of the last leg price has given back (0 at the extreme, 1 at the protected level). A buy wants
    the cheap half (depth >= 0.5), a sell wants the expensive half (also depth >= 0.5, closer to the protected high).
    """
    if depth is None:
        return None
    ok = depth >= 0.5
    name = (
        ("discount" if ok else "premium")
        if side == "buy"
        else ("premium" if ok else "discount")
    )
    return {"zone": name, "zone_ok": ok, "depth_pct": round(depth * 100)}


def entry_context(levels: list[dict], e: dict) -> dict:
    """What lies between this entry and the next liquidity in the trade direction."""
    buy = e["side"] == "buy"
    px = e["entry"]
    risk = abs(px - e["sl"]) or 1e-9
    ahead = [l for l in levels if (l["price"] > px if buy else l["price"] < px)]
    nxt = min(ahead, key=lambda l: abs(l["price"] - px)) if ahead else None
    return {
        "next_liq": (
            {"short": nxt["short"], "name": nxt["name"], "price": nxt["price"]}
            if nxt
            else None
        ),
        "room_r": round(abs(nxt["price"] - px) / risk, 2) if nxt else None,
    }


def describe(ctx: dict, price: float, atr: float, label: str) -> list[str]:
    """The context as plain sentences for the Analysis report."""
    pts = []
    if ctx.get("zone"):
        z = ctx["zone"]
        pts.append(
            f"Location: price has pulled back {z['depth_pct']}% of the last leg, so it is in the {z['zone']} half. "
            "A buyer wants the discount half and a seller the premium half."
        )
    nr = ctx.get("nearest") or {}
    bits = []
    for key, word in (("above", "above"), ("below", "below")):
        l = nr.get(key)
        if l:
            d = abs(l["price"] - price)
            bits.append(
                f"{l['name'].lower()} {l['price']:.2f} ({d / atr:.1f} ATR {word})"
                if atr
                else f"{l['name'].lower()} {l['price']:.2f}"
            )
    if bits:
        pts.append("Nearest liquidity: " + "; ".join(bits) + ".")
    r = ctx.get("regime")
    if r:
        pts.append(
            f"Regime: {r['trend']} (efficiency {r['efficiency']}), volatility {r['volatility']}. "
            + (
                "Structure rules work best when price travels in straight legs, so treat entries here with care."
                if r["trend"] == "choppy"
                else ""
            )
        )
    if ctx.get("session"):
        pts.append(f"Session: {SESSION_NAME.get(ctx['session'], ctx['session'])}.")
    return pts
