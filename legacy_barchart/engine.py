"""Rule engine: pure Python, no I/O. All thresholds live in RULES so they are easy to tune.

ASSUMPTIONS (confirm against your written strategy):
  * The pivot strike is the call-side strike with the highest gamma (ties -> closest to futures price).
  * "IV low"       = pivot IV <= chain median IV.
  * "Vega lowest"  = pivot vega is in the lowest `vega_percentile` share of the chain.
  * "Delta > 0.5"  = pivot call delta above `min_delta`.
  * "Skew negative"= pivot IV skew < 0.
  * Level = pivot strike - basis, where basis = futures - spot (translates a futures strike to spot).
  * Direction: spot below level -> level acts as resistance -> "Reversal Down"; above -> "Reversal Up".
"""

from statistics import median

RULES = {
    "gamma_tolerance": 0.95,
    "min_delta": 0.5,
    "vega_percentile": 0.34,
}


def evaluate(rows: list[dict], spot: float, futures: float) -> dict:
    calls = [r for r in rows if r.get("call")]
    if len(calls) < 3:
        raise ValueError("Need at least 3 strikes with call data")

    max_gamma = max(r["call"]["gamma"] for r in calls)
    pivot = min(
        (r for r in calls if r["call"]["gamma"] == max_gamma),
        key=lambda r: abs(r["strike"] - futures),
    )
    c = pivot["call"]

    vegas = sorted(r["call"]["vega"] for r in calls)
    vega_rank = vegas.index(c["vega"]) / max(len(vegas) - 1, 1)

    checks = {
        "gamma_high": c["gamma"] >= RULES["gamma_tolerance"] * max_gamma,
        "iv_low": c["iv"] <= median(r["call"]["iv"] for r in calls),
        "delta_gt_0.5": c["delta"] > RULES["min_delta"],
        "vega_lowest": vega_rank <= RULES["vega_percentile"],
        "skew_negative": c["iv_skew"] < 0,
    }

    basis = round(futures - spot, 2)
    level = round(pivot["strike"] - basis, 2)
    passed = all(checks.values())
    signal = None
    if passed:
        signal = "Reversal Down" if spot < level else "Reversal Up"

    return {
        "pivot_strike": pivot["strike"],
        "checks": checks,
        "passed": passed,
        "basis": basis,
        "level": level,
        "signal": signal,
    }
