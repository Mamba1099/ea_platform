"""Trade simulation: pure Python replay over stored MT5 bars.

How the entry works (this matters because the level is derived from a FUTURES strike):
  * The signal gives an entry level (the close of the structure rejection candle).
  * mode "limit"  (default): a LIMIT order at that level. It waits for the MT5 price to touch it, exactly like the
    bot's pending order. Buy fills when the bid trades down to the level, sell when it trades up to it; a gap
    through the level fills at the bar open. It expires after `fill_window` bars ("No Fill", 0R), and it is
    cancelled early if price runs 1R in the trade's favour without ever touching the level (the move was missed,
    a late fill would be a different trade).
  * mode "market": filled at the open of the first bar after the signal (what a market order sent at the
    candle close would get).
  * `tps` = take-profit levels in R. One order per level, all sharing the entry and stop (the bot's ladder).
  * Stop management (all optional, in R = multiples of the initial stop distance):
      be_r        once price has moved this far in favour, the stop moves to the entry price (breakeven);
      trail_start_r  from this much profit on, the stop follows the best price at a distance of
      trail_r        this many R behind it; it only ever moves toward profit.
    A new stop value applies from the NEXT bar on (the order of highs and lows inside a bar is unknown),
    so management can never make a result look better than it could have been.

Other conservative assumptions:
  * MT5 bars are BID. Buys pay the ask (bid + spread); shorts sell at the bid and exit on the ask.
  * In the bar where the order fills, only the stop can trigger (not the target): the order of
    highs and lows inside a bar is unknown.
  * If SL and TP are both touched in the same later bar, the stop loss is taken first.
  * Stop distance (1R) = the structural stop when the signal has one (beyond the rejection candle),
    otherwise atr_mult * ATR(14) of the bars before the signal.
"""

RUNNER = 50.0  # a take-profit level at or above this means "no target": only the (trailing) stop ends that order


def _atr(prev: list[dict], n: int = 14) -> float:
    trs = []
    for i in range(1, len(prev)):
        b, p = prev[i], prev[i - 1]
        trs.append(
            max(
                b["high"] - b["low"],
                abs(b["high"] - p["close"]),
                abs(b["low"] - p["close"]),
            )
        )
    return sum(trs[-n:]) / n


def simulate(
    before: list[dict],
    after: list[dict],
    direction: str,
    level: float,
    atr_mult: float,
    rr: float,
    point: float,
    fill_window: int = 24,
    sl_price: float | None = None,
    mode: str = "limit",
    tps: list[float] | None = None,
    be_r: float | None = None,
    trail_start_r: float | None = None,
    trail_r: float | None = None,
) -> dict:
    """before: bars preceding the signal (ascending). after: bars from signal time on (ascending)."""
    if len(before) < 15:
        raise ValueError("Need at least 15 bars before the signal to compute ATR")
    if not after:
        return {
            "status": "waiting",
            "events": [],
            "bars": [],
            "reason": "No bars after the signal time yet",
        }

    long = direction == "Reversal Up"
    atr = _atr(before[-15:])
    risk = (
        abs(level - sl_price) if sl_price is not None else atr * atr_mult
    )  # structural stop beats the ATR stop
    side = "buy" if long else "sell"
    # every take-profit being tracked. With a ladder (`tps`) each entry is one order; without one `rr` is the only target.
    levels = sorted(set(tps)) if tps else [rr]
    rr = min(levels) if tps else rr  # the target used for progress messages

    ctx = before[
        -900:
    ]  # plenty of history so the chart can be scrolled and zoomed like a real one
    ctx_bars = [dict(b, idx=k - len(ctx)) for k, b in enumerate(ctx)]
    first = after[0]
    ev = [
        {"i": 0, "t": first["time"], "msg": f"Signal generated: {direction} at {level}"}
    ]
    if mode == "market":
        ev.append(
            {
                "i": 0,
                "t": first["time"],
                "msg": f"{side.capitalize()} market order sent at the candle close",
            }
        )
    else:
        ev.append(
            {
                "i": 0,
                "t": first["time"],
                "msg": f"{side.capitalize()} limit placed at {level} (expires after {fill_window} bars). Waiting for price to reach it.",
            }
        )

    # ---- 1. wait for the order to fill
    fill_i: int | None = None
    fill_bid = 0.0
    missed = False
    if mode == "market":
        fill_i, fill_bid = 0, first["open"]
    else:
        cancel_dist = risk * min(
            levels
        )  # price this far in our favour without touching the level = move missed
        for i, b in enumerate(after[:fill_window]):
            if long and b["low"] <= level:
                fill_i, fill_bid = i, min(level, b["open"])
                break
            if not long and b["high"] >= level:
                fill_i, fill_bid = i, max(level, b["open"])
                break
            if (long and b["high"] >= level + cancel_dist) or (
                not long and b["low"] <= level - cancel_dist
            ):
                missed = True
                n = i + 1
                ev.append(
                    {
                        "i": i,
                        "t": b["time"],
                        "msg": f"Price ran {min(levels):g}R away without touching {level}: move missed, order cancelled (0R).",
                    }
                )
                break

    base = {
        "direction": direction,
        "level": level,
        "order_level": level,
        "atr": round(atr, 2),
        "risk": round(risk, 2),
        "mode": mode,
    }

    if fill_i is None:
        if not missed:
            n = min(fill_window, len(after))
        bars = ctx_bars + [dict(b, idx=k) for k, b in enumerate(after[:n])]
        if missed or len(after) >= fill_window:
            if not missed:
                ev.append(
                    {
                        "i": n - 1,
                        "t": after[n - 1]["time"],
                        "msg": f"Order expired: price never reached {level}. No trade taken (0R).",
                    }
                )
            return {
                **base,
                "status": "no_fill",
                "outcome": "No Fill",
                "r": 0.0,
                "bars": bars,
                "events": ev,
                "exit_idx": n - 1,
                "exit_time": after[n - 1]["time"],
                "bars_held": 0,
                "reason": "missed" if missed else "expired",
            }
        ev.append(
            {
                "i": n - 1,
                "t": after[n - 1]["time"],
                "msg": "Out of data - order still pending",
            }
        )
        return {**base, "status": "pending", "bars": bars, "events": ev}

    # ---- 2. filled: manage the trade
    fb = after[fill_i]
    sp = fb["spread"] * point
    entry = fill_bid + sp if long else fill_bid
    if (
        sl_price is not None
    ):  # stop stays where the strategy put it; 1R is measured from the real fill
        sl = sl_price
        risk = max(abs(entry - sl), point)
    else:
        sl = entry - risk if long else entry + risk
    tp_of = {r: (entry + r * risk if long else entry - r * risk) for r in levels}
    tp = tp_of[rr] if rr < RUNNER else None
    gap = mode == "limit" and (
        (long and fb["open"] < level) or (not long and fb["open"] > level)
    )
    ev.append(
        {
            "i": fill_i,
            "t": fb["time"],
            "msg": (
                f"Market order filled at {entry:.2f} ({'Ask' if long else 'Bid'})"
                if mode == "market"
                else f"Price reached {level}: order filled at {entry:.2f} ({'Ask' if long else 'Bid'})"
            )
            + (" - gapped through, filled at open" if gap else "")
            + f", spread {fb['spread']} pts",
        }
    )
    ev.append(
        {
            "i": fill_i,
            "t": fb["time"],
            "msg": f"ATR(14)={atr:.2f}  1R={risk:.2f}  SL {sl:.2f}  TP "
            + " / ".join(
                "runner (no target)" if r >= RUNNER else f"{tp_of[r]:.2f} ({r:g}R)"
                for r in levels
            ),
        }
    )

    sl0 = sl
    sl_path = [{"idx": fill_i, "sl": round(sl, 2)}]
    be_done = False
    best_px = entry  # best price reached since the fill (high for buys, low + spread for sells)
    last_logged_sl = sl
    done: dict[float, dict] = {}  # take-profit level (R) -> how that trade ended
    best_r = 0.0
    milestone = 0.5
    warned = False
    last = len(after) - 1
    for i in range(fill_i, len(after)):
        b = after[i]
        bsp = b["spread"] * point
        if long:
            hit_sl = b["low"] <= sl
            fav, adv = b["high"] - entry, entry - b["low"]
        else:
            hit_sl = b["high"] + bsp >= sl
            fav, adv = entry - (b["low"] + bsp), (b["high"] + bsp) - entry
        hits = (
            []
            if i == fill_i
            else [  # intra-bar order unknown on the fill bar, so no target there
                r
                for r in levels
                if r not in done
                and r < RUNNER
                and ((b["high"] >= tp_of[r]) if long else (b["low"] + bsp <= tp_of[r]))
            ]
        )
        if hit_sl:
            r_sl = ((sl - entry) if long else (entry - sl)) / risk
            kind = "Win" if r_sl > 0.05 else "Loss" if r_sl < -0.05 else "Break-even"
            for r in levels:
                if r not in done:
                    done[r] = {
                        "outcome": kind,
                        "r": round(r_sl, 2),
                        "idx": i,
                        "price": sl,
                    }
            both = (
                " (a target was also touched in the same bar - stop assumed first)"
                if hits
                else ""
            )
            label = (
                "Stop Loss"
                if sl == sl0
                else "Stop"
                + (" (breakeven)" if kind == "Break-even" else " (trailing)")
            )
            ev.append(
                {
                    "i": i,
                    "t": b["time"],
                    "msg": f"{label} hit at {sl:.2f}, {r_sl:+.2f}R{both}",
                }
            )
        else:
            for r in hits:
                done[r] = {"outcome": "Win", "r": float(r), "idx": i, "price": tp_of[r]}
                ev.append(
                    {
                        "i": i,
                        "t": b["time"],
                        "msg": (
                            f"Take Profit hit at {tp_of[r]:.2f}"
                            if r == rr
                            else f"{r:g}R target hit at {tp_of[r]:.2f}"
                        ),
                    }
                )
        if len(done) == len(levels):
            last = i
            break
        if i > fill_i and not hit_sl and (be_r or trail_r):
            best_px = max(best_px, b["high"]) if long else min(best_px, b["low"] + bsp)
            prof = ((best_px - entry) if long else (entry - best_px)) / risk
            new_sl = sl
            if be_r and not be_done and prof >= be_r:
                be_done = True
                new_sl = entry
                ev.append(
                    {
                        "i": i,
                        "t": b["time"],
                        "msg": f"Price moved +{be_r:g}R: stop moved to breakeven at {entry:.2f}",
                    }
                )
                sl_path.append({"idx": i, "sl": round(entry, 2)})
                sl, last_logged_sl = entry, entry
            if trail_r and prof >= (
                trail_start_r if trail_start_r is not None else (be_r or 0)
            ):
                cand = (
                    (best_px - trail_r * risk) if long else (best_px + trail_r * risk)
                )
                if (cand > sl) if long else (cand < sl):
                    sl = cand
                    sl_path.append({"idx": i, "sl": round(sl, 2)})
                    if abs(sl - last_logged_sl) >= 0.25 * risk:
                        last_logged_sl = sl
                        ev.append(
                            {
                                "i": i,
                                "t": b["time"],
                                "msg": f"Trailing stop moved to {sl:.2f} ({((sl - entry) if long else (entry - sl)) / risk:+.2f}R locked)",
                            }
                        )
        if i > fill_i and not hit_sl:
            best_r = max(best_r, fav / risk)
            while best_r >= milestone and milestone < rr:
                ev.append(
                    {
                        "i": i,
                        "t": b["time"],
                        "msg": f"Price moving in favor: +{milestone:g}R reached",
                    }
                )
                milestone += 0.5
            if not warned and adv / risk >= 0.75:
                warned = True
                ev.append(
                    {"i": i, "t": b["time"], "msg": "Price near stop: -0.75R drawdown"}
                )

    bars = ctx_bars + [dict(b, idx=k) for k, b in enumerate(after[: last + 1])]
    res = {
        **base,
        "bars": bars,
        "events": ev,
        "fill_idx": fill_i,
        "fill_time": fb["time"],
        "entry_time": fb["time"],
        "entry": round(entry, 2),
        "fill_bid": round(fill_bid, 2),  # the price level a candle touched, as the chart (bid) shows it; a buy also pays `spread_paid` on top of it
        "spread_paid": round(sp, 2),
        "sl": round(sl0, 2),
        "tp": round(tp, 2) if tp is not None else None,
        "sl_path": sl_path,
        "manage": {"be_r": be_r, "trail_start_r": trail_start_r, "trail_r": trail_r},
    }
    legs = [
        {
            "r_target": r,
            "runner": r >= RUNNER,
            "tp": None if r >= RUNNER else round(tp_of[r], 2),
            **(
                {"outcome": "Open"}
                if r not in done
                else {
                    "outcome": done[r]["outcome"],
                    "r": done[r]["r"],
                    "exit_idx": done[r]["idx"],
                    "exit_price": round(done[r]["price"], 2),
                }
            ),
        }
        for r in (sorted(tps) if tps else [])
    ]
    if tps:
        res["legs"] = legs
        res["total_r"] = round(sum(l.get("r", 0.0) for l in legs), 2)
    if len(done) < len(levels):
        ev.append(
            {
                "i": last,
                "t": after[last]["time"],
                "msg": "Out of data - trade still open",
            }
        )
        return {**res, "status": "open", "sl_now": round(sl, 2)}
    idxs = [done[r]["idx"] for r in levels]
    end = max(idxs)
    if (
        tps
    ):  # headline = average R per order of the ladder (what the bot's orders earned together)
        r_avg = round(res["total_r"] / len(tps), 2)
    else:
        r_avg = done[rr]["r"]
    outcome = "Win" if r_avg > 0.05 else "Loss" if r_avg < -0.05 else "Break-even"
    ev.append(
        {
            "i": end,
            "t": after[end]["time"],
            "msg": f"Trade closed at {r_avg:+.2f}R ({outcome})"
            + (f", {res['total_r']:+.2f}R across {len(tps)} orders" if tps else ""),
        }
    )
    ex = done[rr] if not tps else done[max(levels, key=lambda r: done[r]["idx"])]
    return {
        **res,
        "status": "closed",
        "outcome": outcome,
        "r": r_avg,
        "exit_time": after[end]["time"],
        "exit_price": round(ex["price"], 2),
        "exit_idx": end,
        "bars_held": end - fill_i + 1,
        "sl_now": round(sl, 2),
    }
