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
There is no stop while the setup waits: the mapped stop is only a reference, price going through it cancels nothing. The setup ends
only when it confirms, when it EXPIRES (`window` candles with nothing), or when a confirmation forms with the previous extreme
already behind it (no room left, no trade).
On a confirmation the setup is REMAPPED: the entry is the confirming close and the stop is set from that new entry, just beyond the
extreme the pullback made since the signal (`stop_buffer_atr`, never closer than `stop_floor_atr`). The ladder is measured on that
new risk.

All numbers are frozen here (version WATCH_VERSION). Pure functions only: no database, no clock, so they can be tested against
plain candle lists.
"""

from __future__ import annotations

import html

WATCH_VERSION = "w6"
WATCH_RULES = {
    "forms": ["choch"],  # which confirmations count: choch, rejection, displacement, engulf
    "window": 36,  # M5 candles to wait (3 hours). With no stop while waiting, a longer wait kept finding good entries (the new entry can be far below the mapped zone for a buy, far above it for a sell): over a year 60 min = +0.25R, 120 min = +0.29R, 180 min = +0.30R, 240 min = +0.32R per trade (in-sample)
    "shift_lookback": 24,  # choch: the peak of the retest is searched in the last N candles
    "shift_back": 6,  # choch: the leg that made the peak starts this many candles before it
    "history": 40,  # M5 candles before the signal that evaluate() looks at (callers should pass this many)
    "wick": 0.5,  # rejection: the wick against the trade is at least this share of the candle
    "retest_atr": 0.25,  # rejection: the candle must come back within this many M15 ATR of the entry price
    "disp_atr": 1.0,  # displacement: body of at least this many M5 ATR
    "disp_lookback": 3,  # ... and a close beyond the last N candles
    "stop_buffer_atr": 0.2,  # the NEW stop sits this many M15 ATR beyond the pullback extreme made since the signal was mapped
    "stop_floor_atr": 0.75,  # ... and never closer to the entry than this (the same floor the mapped stop has)
}
WATCH_LATE_S = 600  # an alert for an event older than this is still sent, but says how late it is (the server was down or busy)
GRADE_A_ROOM = 1.2  # a confirmed setup is grade A when the previous extreme is at least this many R (of the NEW risk) away


def grade_of(px: float, sl: float, leg: float | None) -> tuple[str | None, float | None]:
    """Grade a confirmed setup by the room it has left. The mapping checks 1R of room against the MAPPED stop, but the
    trade enters later with its own, new stop, so the room that matters is measured from the real entry and that stop. Grade A = at least
    GRADE_A_ROOM R to the previous extreme (full size); grade B = less (about half size). A label for the trader, not a
    filter: every confirmed setup is still traded."""
    risk = abs(px - sl)
    if not risk or leg is None:
        return None, None
    room = abs(px - leg) / risk
    return ("A" if room >= GRADE_A_ROOM else "B"), round(room, 2)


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


def _probe(hist: list[dict], c: dict, sell: bool, entry: float, atr15: float, R: dict) -> tuple[bool, float, float]:
    """Mirror of _shift that explains itself (it never decides anything): did price retest the entry zone, how far this
    candle's close is from breaking the level (in M15 ATR, positive = not broken yet), and that level."""
    seg = hist[-int(R["shift_lookback"]) :] + [c]
    back = int(R["shift_back"])
    if sell:
        p = max(range(len(seg)), key=lambda j: seg[j]["high"])
        level = min(h["low"] for h in seg[max(0, p - back) : p + 1])
        zone = 1 <= p < len(seg) - 1 and seg[p]["high"] >= entry - R["retest_atr"] * atr15
        gap = (c["close"] - level) / atr15 if atr15 else 0.0
    else:
        p = min(range(len(seg)), key=lambda j: seg[j]["low"])
        level = max(h["high"] for h in seg[max(0, p - back) : p + 1])
        zone = 1 <= p < len(seg) - 1 and seg[p]["low"] <= entry + R["retest_atr"] * atr15
        gap = (level - c["close"]) / atr15 if atr15 else 0.0
    return zone, gap, level


def trace(before: list[dict], after: list[dict], side: str, entry: float, atr15: float, n: int, rules: dict | None = None) -> list[dict]:
    """What the watch saw on each of the first `n` candles, for the chart. Explains, never decides: for each candle, did
    price have a retest of the entry zone, and where is the level a close must get beyond (gap = how far this candle's
    close is from it, in M15 ATR, positive = not broken yet)."""
    R = {**WATCH_RULES, **(rules or {})}
    sell = side == "sell"
    hist = list(before[-int(R["history"]) :])
    out = []
    for c in after[:n]:
        zone, gap, level = _probe(hist, c, sell, entry, atr15, R)
        out.append({"time": c["time"], "retested": bool(zone), "gap": round(gap, 3), "level": round(level, 2)})
        hist.append(c)
    return out


def _why_missed(retested: bool, gap: float | None, level: float | None) -> str:
    """The plain-language half of a failed watch: which of the two conditions was not met."""
    if not retested:
        return "Price never came back to the entry zone, so there was no retest to confirm."
    if gap is None or level is None:
        return "Price came back to the entry zone but the structure shift never formed."
    return (
        f"Price came back to the entry zone, but no candle closed beyond {level:.2f}: the closest close was "
        f"{max(gap, 0):.2f} of an M15 ATR short of it."
    )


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
    retested, best_gap, best_level = False, None, None  # for the reason when nothing confirms (explains, never decides)
    for i, c in enumerate(after[:W]):
        if c["time"] + 300 > now_b:  # this candle is still forming: wait for it to close
            return {"status": "watching", "checked": i}
        kind = None
        rng = c["high"] - c["low"]
        if "choch" in forms:
            zone_ok, gap, level = _probe(hist, c, sell, entry, atr15, R)
            if zone_ok:
                retested = True
                if best_gap is None or gap < best_gap:
                    best_gap, best_level = gap, level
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
            if (sell and leg >= px) or ((not sell) and leg <= px):
                return {
                    "status": "cancelled",
                    "checked": i + 1,
                    "why": "a confirmation formed, but price is already past the previous extreme. No entry.",
                }
            # The setup is remapped at the confirmation. There is NO stop before this point (the mapped stop is only a reference:
            # price going through it does not cancel anything). The stop belongs to the new entry: just beyond the extreme the
            # pullback made since the signal (the high for a sell, the low for a buy), never closer than the floor.
            ext = max(b["high"] for b in after[: i + 1]) if sell else min(b["low"] for b in after[: i + 1])
            risk = max(abs(px - ext) + R["stop_buffer_atr"] * atr15, R["stop_floor_atr"] * atr15)
            new_sl = px + risk if sell else px - risk
            r1 = abs(px - leg) / risk
            return {
                "status": "confirmed",
                "checked": i + 1,
                "i": i,
                "kind": kind,
                "time": c["time"],
                "price": px,
                "sl": new_sl,
                "mapped_sl": sl,
                "extreme": ext,
                "risk": risk,
                "r1": r1,
                "room": round(r1, 2),
                "grade": "A" if r1 >= GRADE_A_ROOM else "B",
                "ladder": [1.0, round(max(min(r1, 10.0), 1.2), 2), 0.0],
            }
    if len(after) >= W:
        return {
            "status": "expired",
            "checked": W,
            "why": f"no confirmation within {W * 5} minutes. " + _why_missed(retested, best_gap, best_level) + " No entry.",
        }
    if now_b - signal_t > (W + 8) * 300:
        return {"status": "expired", "checked": len(after), "why": "M5 candles are missing, the watch ended without a result."}
    return {"status": "watching", "checked": len(after)}


# ---------------------------------------------------------------- plain-language alerts


def _e(x: object) -> str:
    return html.escape(str(x), quote=False)


def _px(side: str, entry: float, risk: float, r: float) -> float:
    return entry - r * risk if side == "sell" else entry + r * risk


def _target_lines(
    side: str, entry: float, risk: float, ladder: list[float], leg: float | None
) -> list[str]:
    """One line per take-profit, drawn as a small tree. Every price is where the order really sits (entry +/- R x risk);
    the line says so when an order is exactly at the previous extreme, or already past it (the extreme was closer than the
    order's R). Prices are in <code> so Telegram shows them in monospace."""
    r_leg = abs(entry - leg) / risk if (leg is not None and risk) else None
    names = []
    for r in ladder:
        if r == 0:
            names.append("Runner (trailing, no fixed target)")
            continue
        line = f"{r:g}R  <code>{_px(side, entry, risk, r):.2f}</code>"
        if r_leg is not None:
            if abs(r - r_leg) <= 0.02:
                line += "  (previous extreme)"
            elif r > r_leg:
                line += f"  (past the previous extreme, <code>{leg:.2f}</code>)"
        names.append(line)
    return [
        ("\u2514 " if k == len(names) - 1 else "\u251c ") + n
        for k, n in enumerate(names)
    ]


def _size_line(size: dict | None) -> str | None:
    """The suggested lot, from the dollars the trader chose to risk (a suggestion only: the trader decides)."""
    if not size:
        return None
    if size["min_lot_exceeds"]:
        return (
            f"<b>Size</b>  the smallest lot ({size['lot']:.2f}) already risks about ${size['risk_usd']:,.0f} if all "
            f"{size['orders']} orders stop out, more than your ${size['target_usd']:,.0f}."
        )
    return (
        f"<b>Size</b>  {size['lot']:.2f} lot per order x {size['orders']} orders: about ${size['risk_usd']:,.0f} if all stop out "
        f"(1R = ${size['per_order_usd']:,.0f} per order)" + (", grade B so half size" if size["half"] else "")
    )


def _grade_line(grade: str | None, room: float | None) -> str | None:
    if not grade or room is None:
        return None
    if grade == "A":
        return f"<b>Grade A</b>  \u00b7  {room:g}R of room to the previous extreme  \u00b7  suggested size: full"
    return (
        f"<b>Grade B</b>  \u00b7  only {room:g}R of room to the previous extreme  \u00b7  suggested size: about half"
    )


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
    how = "Lower high" if side == "sell" else "Higher low"
    way = "market shift" if kind == "shift" else "trend continuation"
    lines = [
        _head(_dot(side), f"{side.upper()} SETUP", sym, tf, label),
        f"<i>{how} validated by an external break \u00b7 {way}</i>",
        "",
        f"<b>Entry zone</b>   <code>{entry:.2f}</code>",
        f"<b>Previous extreme</b>   <code>{leg:.2f}</code>   (the first target area)",
        "<i>No stop yet: the stop and the exact targets are set from the new entry when it confirms.</i>",
    ]
    if h1:
        lines += ["", f"\U0001f4c8 H4 trend: {_e(h1)}"]
    lines += [
        "",
        f"\u23f3 <b>Not an entry yet.</b> Watching M5 candles for up to {window * 5} min for a structure shift back in the trade "
        "direction. You get another message when it confirms or the watch ends.",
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
    grade: str | None = None,
    room: float | None = None,
    size: dict | None = None,
    mapped_sl: float | None = None,
) -> str:
    risk = abs(px - sl)
    if grade is None:
        grade, room = grade_of(px, sl, leg)
    gl = _grade_line(grade, room)
    sz = _size_line(size)
    return "\n".join(
        [
            _head("\u2705", f"CONFIRMED {side.upper()}", sym, None, label),
            f"<i>{_e(_CANDLE.get(kind, f'A {kind} candle closed in the trade direction.'))}</i>",
            "",
            f"<b>Entry about</b>  <code>{px:.2f}</code>",
            f"<b>Stop</b>             <code>{sl:.2f}</code>   (risk {risk:.2f})"
            + (f"\n<i>set from the new entry, just beyond the pullback extreme (the mapped stop {mapped_sl:.2f} is no longer used)</i>" if mapped_sl is not None and abs(mapped_sl - sl) > 0.005 else ""),
            *([gl] if gl else []),
            *([sz] if sz else []),
            "",
            "<b>Targets</b>",
            *_target_lines(side, px, risk, ladder, leg),
            "",
            "\U0001f4cc This is the entry LEVEL. It only becomes a trade when price touches it (up to 60 minutes); until then there is no trade and no stop. If the bot is running it sends the orders now, and the EA skips them if price has already run away from this level.",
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


def result_text(
    label: str, sym: str, side: str, result: str, r: float, fill: float | None, mapped_id: int, grade: str | None = None
) -> str:
    """The last message of a setup: the confirmed trade has closed. `r` is the average result per order, in R."""
    icon, word = {"win": ("\u2705", "WIN"), "loss": ("\u274c", "LOSS")}.get(result, ("\u2796", "BREAKEVEN"))
    lines = [
        _head(icon, f"TRADE CLOSED {side.upper()}  \u00b7  {word}", sym, None, label),
        f"Result: <b>{r:+.2f}R</b> per order" + (f"  \u00b7  grade {grade}" if grade else ""),
    ]
    if fill:
        lines.append(f"Filled at <code>{fill:.2f}</code>")
    lines.append(f"<i>Setup #{mapped_id}</i>")
    return "\n".join(lines)

