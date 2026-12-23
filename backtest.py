"""Backtest the structure engine on the stored MT5 bars, using the SAME simulator the app uses.

    python backtest.py                 # M15, both pairs, the tracked profile's rules
    python backtest.py --tf 30         # another structure timeframe
    python backtest.py --market        # market entries instead of limit entries

Every number is split into an earlier part (first 60% of trades by time) and a later part (last 40%), so a rule that
only looks good on part of the history shows up. With few trades the confidence band is wide: read the "+-" column
before believing any difference. Entries the H4 external structure disagreed with are reported separately.
"""

import argparse
import math
import sqlite3
from bisect import bisect_left
from datetime import datetime, timezone

import strategy
from sim import simulate
from structure import ENTRY_RULES, aggregate, analyze

POINT = 0.01
RUNNER = 50.0  # the simulator's "no target" level
SYMBOLS = {"BTCUSD.m": True}  # symbol -> is crypto (24/7)
DB = "market_data.db"
FLOOR = 0.75  # the app's default minimum stop distance in ATR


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


def run(
    symbol: str,
    m5: list[dict],
    tf: int,
    n: int,
    mode: str,
    manage: dict,
    fill_window: int = 24,
):
    """Map every entry on the whole history and play each one out. Returns (passing, filtered, skipped)."""
    crypto = SYMBOLS[symbol]
    times = [b["time"] for b in m5]
    bars = aggregate(m5, tf)
    rules = {**ENTRY_RULES, "floor": FLOOR}
    h4 = strategy.htf_series(strategy.htf_candles(m5, "auto"), crypto)  # the strategy's bias timeframe (H4, UTC-aligned)
    st = analyze(bars, n, rules, crypto, tf=tf, htf_minutes=strategy.HTF_MINUTES, htf_pre=h4)
    passing, filtered = [], []
    skipped = {"no_fill": 0, "open": 0, "gap": 0}
    for e in st["entries"]:
        t_close = e["t"] + tf * 60
        k = bisect_left(times, t_close)
        before, after = m5[max(0, k - 900) : k], m5[k : k + 2500]
        if len(before) < 15 or not after or after[0]["time"] - t_close > 1800:
            skipped["gap"] += 1
            continue
        tps = [RUNNER if x == 0 else x for x in e["ladder"]]
        res = simulate(
            before,
            after,
            e["dir"],
            e["entry"],
            1.0,
            2.0,
            POINT,
            fill_window,
            e["sl"],
            mode,
            tps,
            **manage,
        )
        if res["status"] == "no_fill":
            skipped["no_fill"] += 1
        elif res["status"] != "closed":
            skipped["open"] += 1
        else:
            (filtered if e["blocked"] else passing).append(
                (e["t"], res["total_r"] / len(tps))
            )  # average R per order
    return passing, filtered, skipped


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
        return f"{label:<40} no trades"
    sk = f"  no-fill {skipped['no_fill']}" if skipped and skipped["no_fill"] else ""
    return (
        f"{label:<40} n={s['n']:>3}  win {s['win']*100:>3.0f}%  avgR {s['avg']:>+5.2f} +-{s['ci']:.2f}  totR {s['sum']:>+6.1f}"
        f"  PF {min(s['pf'], 99):>4.1f}  maxDD {s['dd']:>4.1f}R | early {a.get('avg', 0):>+5.2f} ({a['n']}) late {b.get('avg', 0):>+5.2f} ({b['n']}){sk}"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--tf",
        type=int,
        default=15,
        help="structure timeframe in minutes (15, 30 or 60)",
    )
    ap.add_argument(
        "--swing", type=int, default=3, help="bars each side of an internal pivot"
    )
    ap.add_argument(
        "--market",
        action="store_true",
        help="market entries (default: limit at the entry price)",
    )
    a = ap.parse_args()
    mode = "market" if a.market else "limit"
    manage = {
        "be_r": 1.0,
        "trail_start_r": 1.5,
        "trail_r": 1.5,
    }  # the profile's breakeven and trailing
    data = {s: load_m5(s) for s in SYMBOLS}
    for s, m in data.items():
        if m:
            print(
                f"{s}: {len(m)} M5 bars, {datetime.fromtimestamp(m[0]['time'], timezone.utc):%Y-%m-%d} to "
                f"{datetime.fromtimestamp(m[-1]['time'], timezone.utc):%Y-%m-%d}"
            )
    print(
        f"\nM{a.tf}, {mode} entries, ladder per signal (1R, previous external extreme, runner), BE 1R, trail 1.5R by 1.5R\n"
    )
    allp, allf = [], []
    for s in SYMBOLS:
        if not data[s]:
            continue
        p, f, sk = run(s, data[s], a.tf, a.swing, mode, manage)
        print(fmt(f"{s} (H4 agrees, room ok)", p, sk))
        print(fmt(f"{s} (filtered out)", f))
        allp += p
        allf += f
    print()
    print(fmt("BOTH pairs (H4 agrees, room ok)", allp))
    print(fmt("BOTH pairs (filtered out)", allf))
    print(
        "\nAvg R is the average per order of the ladder. These are the same candles the rules were built on, so this shows how"
    )
    print(
        "the rules behaved, not how they will behave: only the forward test can say that."
    )


if __name__ == "__main__":
    main()
