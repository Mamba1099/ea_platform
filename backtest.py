"""Backtest the market-structure strategy on the stored MT5 bars, using the SAME simulator the app uses.

    python backtest.py                     # standard comparison, M15, both pairs
    python backtest.py --tf 30 --swing 3

Every number is split into an earlier part (first 60% of trades by time) and a later part (last 40%), so a
setting that only looks good on part of the history shows up. With few trades the confidence band is wide:
read the "+-" column before believing any difference.
"""

import argparse
import math
import sqlite3
from bisect import bisect_left
from datetime import datetime, timezone

from sim import simulate
from structure import ENTRY_RULES, _atr, aggregate, analyze

POINT = 0.01
SYMBOLS = {"XAUUSD.m": False, "BTCUSD.m": True}  # symbol -> is crypto (24/7)
DB = "market_data.db"


def load_m5(symbol: str) -> list[dict]:
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    rows = [
        dict(r)
        for r in c.execute(
            "SELECT time, open, high, low, close, spread FROM bars WHERE symbol=? AND timeframe='5' ORDER BY time",
            (symbol,),
        )
    ]
    c.close()
    return rows


def session(
    t: int,
) -> (
    str
):  # t is broker time; the broker is UTC+2 / +3, close enough for a session label
    h = ((t - 2 * 3600) // 3600) % 24
    return "asian" if h >= 22 or h < 7 else ("london" if h < 12 else "newyork")


def htf_tag(
    side: str, t_close: int, m5: list[dict], times: list[int], crypto: bool, tf: int
) -> str:
    want = "bullish" if side == "buy" else "bearish"
    out = []
    for h in (15, 30, 60):
        if h <= tf:
            continue
        k = bisect_left(times, t_close - 299)
        cs = aggregate(m5[max(0, k - 3000) : k], h)
        out.append(
            analyze(cs, 3 if h < 60 else 2, None, crypto)["bias"]
            if len(cs) >= 26
            else "none"
        )
    if not out:
        return "n/a"
    if out[-1] == "none":
        return "unknown"
    if out[-1] != want:
        return "against"
    return "mixed" if any(b != want for b in out[:-1]) else "with"


# ---- entry variants: (entry price, stop price) from the rejection candle --------------------------------------


def v_candle_close(
    e, b, atr
):  # the live strategy: entry at the candle close, stop beyond the candle
    return e["entry"], e["sl"]


def v_mid_candle(
    e, b, atr
):  # limit at the middle of the rejection candle (better price, same stop)
    return (b["high"] + b["low"]) / 2, e["sl"]


def v_wick_mid(e, b, atr):  # limit at the middle of the rejection wick
    body_top = (
        max(b["open"], b["close"])
        if e["side"] == "sell"
        else min(b["open"], b["close"])
    )
    extreme = b["high"] if e["side"] == "sell" else b["low"]
    return (body_top + extreme) / 2, e["sl"]


def v_protected_stop(
    e, b, atr
):  # stop at the structural invalidation (protected level) instead of the candle
    sl = (
        e["protected"] + 0.2 * atr
        if e["side"] == "sell"
        else e["protected"] - 0.2 * atr
    )
    return e["entry"], sl


def protected_floor(
    mult,
):  # structural stop (protected level) but never tighter than `mult` x ATR
    def f(e, b, atr):
        sl = (
            e["protected"] + 0.2 * atr
            if e["side"] == "sell"
            else e["protected"] - 0.2 * atr
        )
        d = max(abs(e["entry"] - sl), mult * atr)
        return e["entry"], (e["entry"] + d) if e["side"] == "sell" else (e["entry"] - d)

    return f


def floor_stop(
    mult,
):  # never risk less than `mult` x ATR (a tiny rejection candle gives a noise-sized stop)
    def f(e, b, atr):
        d = max(abs(e["entry"] - e["sl"]), mult * atr)
        return e["entry"], (e["entry"] + d) if e["side"] == "sell" else (e["entry"] - d)

    return f


def run(
    symbol: str,
    tf: int,
    n: int,
    rules: dict,
    price_fn,
    mode: str,
    rr: float,
    tps=None,
    fill_window=24,
    filt=None,
    m5=None,
    manage=None,
):
    crypto = SYMBOLS[symbol]
    m5 = m5 or load_m5(symbol)
    times = [b["time"] for b in m5]
    bars = aggregate(m5, tf)
    st = analyze(bars, n, {**rules, "rr": rr}, crypto)
    out, skipped = [], {"no_fill": 0, "open": 0, "gap": 0, "filtered": 0}
    for e in st["entries"]:
        b = bars[e["i"]]
        atr = _atr(bars, e["i"])
        t_close = e["t"] + tf * 60
        if filt and not filt(e, t_close, m5, times, crypto, tf):
            skipped["filtered"] += 1
            continue
        level, sl = price_fn(e, b, atr)
        k = bisect_left(times, t_close)
        before, after = m5[max(0, k - 900) : k], m5[k : k + 700]
        if len(before) < 15 or not after or after[0]["time"] - t_close > 1800:
            skipped["gap"] += 1
            continue
        res = simulate(
            before, after, e["dir"], level, 1.0, rr, POINT, fill_window, sl, mode, tps,
            **(manage or {}),
        )
        if res["status"] == "no_fill":
            skipped["no_fill"] += 1
        elif res["status"] != "closed":
            skipped["open"] += 1
        else:
            r = (
                res["total_r"] / len(tps) if tps else res["r"]
            )  # ladder: average R per trade of the ladder
            out.append((e["t"], r))
    return out, skipped


def stats(trades: list[tuple[int, float]]) -> dict:
    rs = [r for _, r in trades]
    n = len(rs)
    if not n:
        return {"n": 0}
    avg = sum(rs) / n
    sd = math.sqrt(sum((x - avg) ** 2 for x in rs) / (n - 1)) if n > 1 else 0.0
    gw, gl = sum(x for x in rs if x > 0), -sum(x for x in rs if x < 0)
    eq = peak = dd = 0.0
    for x in rs:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "n": n,
        "win": sum(1 for x in rs if x > 0) / n,
        "avg": avg,
        "ci": 1.96 * sd / math.sqrt(n) if n > 1 else 0.0,
        "sum": sum(rs),
        "pf": (gw / gl) if gl else float("inf"),
        "dd": dd,
    }


def split(trades):
    t = sorted(trades)
    k = int(len(t) * 0.6)
    return t[:k], t[k:]


def fmt(label: str, trades, skipped=None) -> str:
    s, (a, b) = stats(trades), map(stats, split(trades))
    if not s["n"]:
        return f"{label:<44} no trades"
    sk = f"  no-fill {skipped['no_fill']}" if skipped and skipped["no_fill"] else ""
    return (
        f"{label:<44} n={s['n']:>3}  win {s['win']*100:>3.0f}%  avgR {s['avg']:>+5.2f} +-{s['ci']:.2f}  totR {s['sum']:>+6.1f}"
        f"  PF {min(s['pf'], 99):>4.1f}  maxDD {s['dd']:>4.1f}R | early {a.get('avg', 0):>+5.2f} ({a['n']}) late {b.get('avg', 0):>+5.2f} ({b['n']}){sk}"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", type=int, default=15)
    ap.add_argument("--swing", type=int, default=3)
    ap.add_argument("--only", default="", help="manage = only the stop-management experiments")
    a = ap.parse_args()
    data = {s: load_m5(s) for s in SYMBOLS}
    for s, m in data.items():
        print(
            f"{s}: {len(m)} M5 bars, {datetime.fromtimestamp(m[0]['time'], timezone.utc):%Y-%m-%d} to {datetime.fromtimestamp(m[-1]['time'], timezone.utc):%Y-%m-%d}"
        )
    R = dict(ENTRY_RULES)

    def go(
        label,
        price_fn=v_candle_close,
        mode="limit",
        rr=2.0,
        tps=None,
        rules=None,
        filt=None,
        swing=None,
        manage=None,
    ):
        allt, sk = [], {"no_fill": 0}
        for s in SYMBOLS:
            t, k = run(
                s,
                a.tf,
                swing or a.swing,
                rules or R,
                price_fn,
                mode,
                rr,
                tps,
                24,
                filt,
                data[s],
                manage,
            )
            allt += t
            sk["no_fill"] += k["no_fill"]
        print(fmt(label, allt, sk))

    if a.only == "manage":
        # Market entry, structure stop with a 0.75 ATR floor (the current default), unless stated.
        base = floor_stop(0.75)
        print("\n== STOP MANAGEMENT (market entry, 2R target unless stated; stop changes apply from the next bar) ==")
        go("no management (current)", base, "market")
        for be in (0.75, 1.0, 1.5):
            go(f"breakeven at +{be:g}R", base, "market", manage={"be_r": be})
        for be, ts, tr in ((1.0, 1.0, 1.0), (1.0, 1.5, 1.0), (1.0, 1.0, 0.75), (1.0, 1.5, 0.75), (1.0, 2.0, 1.0), (1.5, 1.5, 1.0)):
            go(f"BE +{be:g}R, trail from +{ts:g}R by {tr:g}R", base, "market", manage={"be_r": be, "trail_start_r": ts, "trail_r": tr})
        print("-- runner (no fixed target: only the stop ends it) --")
        for be, ts, tr in ((1.0, 1.0, 1.0), (1.0, 1.5, 1.0), (1.0, 1.5, 1.5), (1.0, 2.0, 1.5)):
            go(f"runner BE +{be:g}R, trail +{ts:g}R by {tr:g}R", base, "market", rr=50.0, manage={"be_r": be, "trail_start_r": ts, "trail_r": tr})
        print("-- ladder 1/2/3 --")
        go("ladder 1/2/3, no management", base, "market", tps=[1, 2, 3])
        go("ladder 1/2/3 + BE +1R", base, "market", tps=[1, 2, 3], manage={"be_r": 1.0})
        go("ladder 1/2/3 + BE +1R + trail 1.5R by 1R", base, "market", tps=[1, 2, 3], manage={"be_r": 1.0, "trail_start_r": 1.5, "trail_r": 1.0})
        print("-- mixed ladder: two fixed targets + one runner --")
        mg = {"be_r": 1.0, "trail_start_r": 1.5, "trail_r": 1.5}
        go("1R / 2R / runner (BE 1, trail 1.5 by 1.5)", base, "market", rr=2.0, tps=[1, 2, 50], manage=mg)
        go("1R / runner / runner", base, "market", rr=2.0, tps=[1, 50, 50], manage=mg)
        go("2R / runner / runner", base, "market", rr=2.0, tps=[2, 50, 50], manage=mg)
        print("-- wider initial stop via ATR floor, runner with BE +1R, trail +1.5R by 1.5R --")
        for fm in (0.75, 1.0, 1.25, 1.5, 2.0):
            go(f"stop floor {fm:g} ATR, runner", floor_stop(fm), "market", rr=50.0, manage=mg)
        print("-- wider initial stop (structure stop, protected level) --")
        wide = protected_floor(0.75)
        go("protected stop, no management", wide, "market")
        go("protected stop + BE +1R", wide, "market", manage={"be_r": 1.0})
        go("protected stop + BE +1R + trail 1.5R by 1R", wide, "market", manage={"be_r": 1.0, "trail_start_r": 1.5, "trail_r": 1.0})
        go("protected stop + runner BE1 trail 1.5 by 1.5", wide, "market", rr=50.0, manage={"be_r": 1.0, "trail_start_r": 1.5, "trail_r": 1.5})
        return
        return allt

    print(
        f"\n== ENTRY MODEL (M{a.tf}, swing {a.swing}, both pairs, stop-first, spread included) =="
    )
    go("limit at candle close, 2R   [Simulate before]")
    go("market at next open, 2R")
    go("limit at middle of candle, 2R", v_mid_candle)
    go("limit at middle of the wick, 2R", v_wick_mid)
    print("\n== STOP ==")
    go("market, stop beyond candle (live)", mode="market")
    go("market, stop at protected level", v_protected_stop, "market")
    go("market, stop >= 0.75 ATR", floor_stop(0.75), "market")
    go("market, stop >= 1.0 ATR", floor_stop(1.0), "market")
    go("market, protected stop, floor 0.75 ATR", protected_floor(0.75), "market")
    print("\n== TARGET (market entry) ==")
    for r in (1.0, 1.5, 2.0, 3.0):
        go(f"market, single target {r:g}R", mode="market", rr=r)
    go("market, ladder 1R/2R/3R (avg per trade)", mode="market", rr=2.0, tps=[1, 2, 3])
    go("market, ladder 1R/2R (avg per trade)", mode="market", rr=2.0, tps=[1, 2])
    print("\n== FILTERS (market, 2R) ==")
    go("no filter", mode="market")
    go(
        "only with higher timeframe",
        mode="market",
        filt=lambda e, tc, m5, ti, cr, tf: htf_tag(e["side"], tc, m5, ti, cr, tf)
        == "with",
    )
    go(
        "not against higher timeframe",
        mode="market",
        filt=lambda e, tc, m5, ti, cr, tf: htf_tag(e["side"], tc, m5, ti, cr, tf)
        in ("with", "mixed", "n/a", "unknown"),
    )
    go(
        "skip Asian session",
        mode="market",
        filt=lambda e, tc, *_: session(tc) != "asian",
    )
    go("shift entries only", mode="market", filt=lambda e, *_: e["type"] == "shift")
    go(
        "continuation entries only",
        mode="market",
        filt=lambda e, *_: e["type"] == "continuation",
    )
    print(
        "\n== COMBINATIONS (market, 2R): pick on the EARLY part, confirm on the LATE part =="
    )
    shift = lambda e, *_: e["type"] == "shift"  # noqa: E731
    for nm, fn in (
        ("candle stop", v_candle_close),
        ("protected stop", v_protected_stop),
        ("protected+floor .75", protected_floor(0.75)),
        ("candle stop floor .75", floor_stop(0.75)),
    ):
        go(f"{nm}", fn, "market")
        go(f"{nm} + pullback>=0.5", fn, "market", rules={**R, "retrace": 0.5})
        go(f"{nm} + wick>=3", fn, "market", rules={**R, "wick": 3.0})
        go(f"{nm} + shift only", fn, "market", filt=shift)
    print("\n== ENTRY RULES (market, 2R) ==")
    for retrace in (0.3, 0.5, 0.618):
        go(
            f"pullback >= {retrace:g} of the leg",
            mode="market",
            rules={**R, "retrace": retrace},
        )
    for wick in (1.5, 2.0, 3.0):
        go(f"wick >= {wick:g} x body", mode="market", rules={**R, "wick": wick})
    for sw in (2, 3, 4, 5):
        go(f"swing size {sw}", mode="market", swing=sw)


if __name__ == "__main__":
    main()
