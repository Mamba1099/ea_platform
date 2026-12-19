"""The confirmation watch: after a setup is mapped, wait for a confirmation before the entry counts.

A mapped entry is a place to look, not a command. The watch follows the next M5 candles and waits for a CONFIRMATION in the
trade direction. The forms it can recognise (rule `forms`):
  choch         a structure shift on M5: price came back to the zone and made a high (for a sell), then a candle CLOSES below
                the low of the move that made that high. The small trend has turned. This is the form that is on by default.
  rejection     a candle that pokes into the zone, leaves a long wick against the trade and closes the other way
  displacement  a strong candle in the trade direction (body >= 1 M5 ATR) that closes beyond the last three candles
  engulf        a candle whose body swallows the previous candle's body, back in the trade direction, after a tap of the zone
Why choch only: on 17 months of signals (188, BTC and gold) the single-candle forms confirmed too many late or weak entries and
missed moves that never printed that candle; choch kept the stronger setups (see the notes in the project memory). Adding the
other forms back is one line in WATCH_RULES["forms"].
If price reaches the stop before a confirmation, the setup is CANCELLED (the "it went the wrong way first" case, no trade). After
`window` candles with nothing, it EXPIRES.

All numbers are frozen here (version WATCH_VERSION). Pure functions only: no database, no clock, so they can be tested against
plain candle lists.
"""

from __future__ import annotations

import html

WATCH_VERSION = "w2"
WATCH_RULES = {
    "forms": ["choch"],  # which confirmations count: choch, rejection, displacement, engulf
    "window": 12,  # M5 candles to wait (60 minutes). 24 kept more winners but the late entries were net losers
    "shift_lookback": 24,  # choch: the peak of the retest is searched in the last N candles
    "shift_back": 6,  # choch: the leg that made the peak starts this many candles before it
    "history": 40,  # M5 candles before the signal that evaluate() looks at (callers should pass this many)
    "wick": 0.5,  # rejection: the wick against the trade is at least this share of the candle
    "retest_atr": 0.25,  # rejection: the candle must come back within this many M15 ATR of the entry price
    "disp_atr": 1.0,  # displacement: body of at least this many M5 ATR
    "disp_lookback": 3,  # ... and a close beyond the last N candles
    "min_risk_atr": 0.2,  # a confirmation this close to the stop is skipped (risk below this many M15 ATR)
}
WATCH_MAX_AGE_S = 600  # an alert for an event older than this is not sent (the server was down, it would only mislead)


def _atr5(before: list[dict]) -> float:
    seg = before[-15:]
    trs = [
        max(
            b["high"] - b["low"],
            abs(b["high"] - p["close"]),
            abs(b["low"] - p["close"]),
        )
        for p, b in zip(seg, seg[1:])
    ]
    return sum(trs) / len(trs) if trs else 0.0


def _shift(hist: list[dict], c: dict, sell: bool, entry: float, atr15: float, R: dict) -> bool:
    """Structure shift on M5. Take the last `shift_lookback` candles plus this one, find the peak of the retest (the highest
    high for a sell, the lowest low for a buy). It must have come back into the zone (within 0.25 M15 ATR of the entry) and must
    not be this candle. The leg that made the peak starts `shift_back` candles before it. This candle CLOSING beyond the far
    end of that leg (below its lowest low for a sell, above its highest high for a buy) is the shift."""
    seg = hist[-int(R["shift_lookback"]) :] + [c]
    back = int(R["shift_back"])
    if sell:
        p = max(range(len(seg)), key=lambda j: seg[j]["high"])
        if 1 <= p < len(seg) - 1 and seg[p]["high"] >= entry - R["retest_atr"] * atr15:
            return c["close"] < min(h["low"] for h in seg[max(0, p - back) : p + 1])
    else:
        p = min(range(len(seg)), key=lambda j: seg[j]["low"])
        if 1 <= p < len(seg) - 1 and seg[p]["low"] <= entry + R["retest_atr"] * atr15:
            return c["close"] > max(h["high"] for h in seg[max(0, p - back) : p + 1])
    return False


def evaluate(
    before: list[dict],
    after: list[dict],
    side: str,
    entry: float,
    sl: float,
    leg: float,
    atr15: float,
    now_b: int,
    signal_t: int,
    rules: dict | None = None,
) -> dict:
    """Walk the closed M5 candles after the signal. `before` = candles before the signal candle closed (pass about
    `history` of them), `after` = from then on (ascending, broker time). Returns
    {"status": watching|confirmed|cancelled|expired, ...}; a confirmation also says which form formed (`kind`)."""
    R = {**WATCH_RULES, **(rules or {})}
    forms = set(R["forms"])
    sell = side == "sell"
    W = int(R["window"])
    a5 = _atr5(before)
    hist = list(before[-int(R["history"]) :])
    for i, c in enumerate(after[:W]):
        if c["time"] + 300 > now_b:  # this candle is still forming: wait for it to close
            return {"status": "watching", "checked": i}
        if (c["high"] >= sl) if sell else (c["low"] <= sl):
            return {
                "status": "cancelled",
                "checked": i + 1,
                "why": f"price reached the stop ({sl:.2f}) before any confirmation formed. No entry.",
            }
        kind = None
        rng = c["high"] - c["low"]
        if "choch" in forms and _shift(hist, c, sell, entry, atr15, R):
            kind = "choch"
        if kind is None and rng > 0 and forms & {"rejection", "displacement", "engulf"}:
            pos = (c["close"] - c["low"]) / rng
            prev = hist[-1] if hist else c
            if sell:
                wick = c["high"] - max(c["open"], c["close"])
                body = c["open"] - c["close"]
                rej = (wick >= R["wick"] * rng and pos <= 0.5 and c["close"] < c["open"]
                       and c["high"] >= entry - R["retest_atr"] * atr15)  # fmt: skip
                disp = body >= R["disp_atr"] * a5 and c["close"] < min(h["low"] for h in hist[-R["disp_lookback"] :])
                tap = max(h["high"] for h in hist[-12:] + [c]) >= entry - R["retest_atr"] * atr15
                eng = (tap and c["close"] < c["open"] and prev["close"] > prev["open"]
                       and c["close"] < prev["open"] and c["open"] >= prev["close"])  # fmt: skip
            else:
                wick = min(c["open"], c["close"]) - c["low"]
                body = c["close"] - c["open"]
                rej = (wick >= R["wick"] * rng and pos >= 0.5 and c["close"] > c["open"]
                       and c["low"] <= entry + R["retest_atr"] * atr15)  # fmt: skip
                disp = body >= R["disp_atr"] * a5 and c["close"] > max(h["high"] for h in hist[-R["disp_lookback"] :])
                tap = min(h["low"] for h in hist[-12:] + [c]) <= entry + R["retest_atr"] * atr15
                eng = (tap and c["close"] > c["open"] and prev["close"] < prev["open"]
                       and c["close"] > prev["open"] and c["open"] <= prev["close"])  # fmt: skip
            if "displacement" in forms and disp:
                kind = "displacement"
            elif "rejection" in forms and rej:
                kind = "rejection"
            elif "engulf" in forms and eng:
                kind = "engulf"
        hist.append(c)
        if kind:
            px = c["close"]
            risk = abs(px - sl)
            if risk < R["min_risk_atr"] * atr15:
                return {
                    "status": "cancelled",
                    "checked": i + 1,
                    "why": "a confirmation formed, but it closed too close to the stop to trade. No entry.",
                }
            if (sell and leg >= px) or ((not sell) and leg <= px):
                return {
                    "status": "cancelled",
                    "checked": i + 1,
                    "why": "a confirmation formed, but price is already past the previous extreme. No entry.",
                }
            r1 = abs(px - leg) / risk
            return {
                "status": "confirmed",
                "checked": i + 1,
                "i": i,
                "kind": kind,
                "time": c["time"],
                "price": px,
                "risk": risk,
                "r1": r1,
                "ladder": [1.0, round(max(min(r1, 10.0), 1.2), 2), 0.0],
            }
    if len(after) >= W:
        return {"status": "expired", "checked": W, "why": f"no confirmation within {W * 5} minutes. No entry."}
    if now_b - signal_t > (W + 8) * 300:
        return {"status": "expired", "checked": len(after), "why": "M5 candles are missing, the watch ended without a result."}
    return {"status": "watching", "checked": len(after)}


# ---------------------------------------------------------------- plain-language alerts


def _e(x: object) -> str:
    return html.escape(str(x), quote=False)


def _px(side: str, entry: float, risk: float, r: float) -> float:
    return entry - r * risk if side == "sell" else entry + r * risk


def _target_lines(
    side: str, entry: float, risk: float, ladder: list[float], leg: float
) -> list[str]:
    """One line per take-profit, drawn as a small tree. Prices are in <code> so Telegram shows them in monospace."""
    names = []
    for k, r in enumerate(ladder):
        if r == 0:
            names.append("Runner (trailing, no fixed target)")
        elif k == 1 and len(ladder) > 2:
            names.append(f"Previous extreme  <code>{leg:.2f}</code>")
        else:
            names.append(f"{r:g}R  <code>{_px(side, entry, risk, r):.2f}</code>")
    return [
        ("\u2514 " if k == len(names) - 1 else "\u251c ") + n
        for k, n in enumerate(names)
    ]


def _dot(side: str) -> str:
    return "\U0001f534" if side == "sell" else "\U0001f7e2"


def _head(icon: str, title: str, sym: str, tf: int | None, label: str) -> str:
    name = _e(label or sym.split(".")[0])
    return f"{icon} <b>{title}</b>  \u00b7  <b>{name}</b>" + (
        f"  \u00b7  M{tf}" if tf else ""
    )


def mapped_text(
    label: str,
    sym: str,
    side: str,
    tf: int,
    kind: str,
    entry: float,
    sl: float,
    ladder: list[float],
    leg: float,
    h1: str | None,
    mapped_id: int,
    window: int,
) -> str:
    risk = abs(entry - sl)
    how = "Lower high" if side == "sell" else "Higher low"
    way = "market shift" if kind == "shift" else "trend continuation"
    lines = [
        _head(_dot(side), f"{side.upper()} SETUP", sym, tf, label),
        f"<i>{how} validated by an external break \u00b7 {way}</i>",
        "",
        f"<b>Entry zone</b>   <code>{entry:.2f}</code>",
        f"<b>Stop</b>             <code>{sl:.2f}</code>   (risk {risk:.2f})",
        "",
        "<b>Targets</b>",
        *_target_lines(side, entry, risk, ladder, leg),
    ]
    if h1:
        lines += ["", f"\U0001f4c8 H1 trend: {_e(h1)}"]
    lines += [
        "",
        f"\u23f3 <b>Not an entry yet.</b> Watching M5 candles for up to {window * 5} min for a structure shift back in the trade "
        "direction. You get another message when it forms or the setup is cancelled.",
        f"<i>Setup #{mapped_id}</i>",
    ]
    return "\n".join(lines)


_CANDLE = {
    "choch": "Structure shift: an M5 candle closed back through the low (high for a buy) of the move that made the retest. The small trend has turned your way.",
    "engulf": "Engulfing candle: its body swallowed the previous candle's body, back in the trade direction.",
    "rejection": "Rejection candle: price pushed against the trade, then closed back in its favour.",
    "displacement": "Displacement candle: a strong, full-bodied move in the trade direction.",
}


def confirmed_text(
    label: str,
    sym: str,
    side: str,
    kind: str,
    px: float,
    sl: float,
    ladder: list[float],
    leg: float,
    mapped_id: int,
) -> str:
    risk = abs(px - sl)
    return "\n".join(
        [
            _head("\u2705", f"CONFIRMED {side.upper()}", sym, None, label),
            f"<i>{_e(_CANDLE.get(kind, f'A {kind} candle closed in the trade direction.'))}</i>",
            "",
            f"<b>Entry about</b>  <code>{px:.2f}</code>",
            f"<b>Stop</b>             <code>{sl:.2f}</code>   (risk {risk:.2f})",
            "",
            "<b>Targets</b>",
            *_target_lines(side, px, risk, ladder, leg),
            "",
            "\U0001f4dd Tracked only for now: the bot still trades the immediate entry.",
            f"<i>Setup #{mapped_id}</i>",
        ]
    )


def ended_text(
    status: str, label: str, sym: str, side: str, why: str, mapped_id: int
) -> str:
    icon = "\u274c" if status == "cancelled" else "\u231b"
    return "\n".join(
        [
            _head(icon, f"{status.upper()} {side.upper()}", sym, None, label),
            _e(why[0].upper() + why[1:]),
            f"<i>Setup #{mapped_id}</i>",
        ]
    )
