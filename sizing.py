"""Lot-size helper: how big a position is for the dollars you want to risk. Pure functions, no database, no clock.

It only SUGGESTS a size (in the app and in the Telegram alert). It never changes an order: the bot still trades the fixed lot you set,
and you decide the risk. The strategy opens one campaign of several orders (three: 1R, the previous extreme, a runner) that all share
one stop, so "risk per trade" here means the loss if ALL of them are stopped out:

    lot per order = risk $ / (orders x stop distance in dollars x contract size)

Contract size = units of the asset in one lot (for Bitcoin usually 1 BTC per 1.00 lot; confirm it in MT5: Market Watch, right-click the
symbol, Specification). A grade B setup (less room to the previous extreme) is sized at half, as the alert already says.
"""

from __future__ import annotations

import math

LOT_MIN = 0.01
LOT_STEP = 0.01


def suggest_lot(
    risk_usd: float | None,
    stop_dist: float,
    contract: float,
    orders: int = 3,
    grade: str | None = None,
    lot_min: float = LOT_MIN,
    lot_step: float = LOT_STEP,
) -> dict | None:
    """The lot to put on EACH order. None when there is nothing to size (no risk set, no stop distance, bad contract)."""
    if not risk_usd or risk_usd <= 0 or not stop_dist or stop_dist <= 0 or not contract or contract <= 0 or orders < 1:
        return None
    target = risk_usd * (0.5 if grade == "B" else 1.0)
    per_lot = orders * stop_dist * contract  # dollars lost if all orders stop out, for 1.00 lot per order
    raw = target / per_lot
    lot = math.floor(raw / lot_step + 1e-9) * lot_step
    too_big = lot < lot_min  # even the smallest lot risks more than asked
    lot = round(max(lot, lot_min), 2)
    return {
        "lot": lot,
        "orders": orders,
        "risk_usd": round(lot * per_lot, 2),  # what the suggested lot really risks if all orders stop out
        "per_order_usd": round(lot * stop_dist * contract, 2),  # what 1R is worth on one order
        "target_usd": round(target, 2),  # what you asked for (halved for grade B)
        "half": grade == "B",
        "min_lot_exceeds": too_big,
        "stop_dist": round(stop_dist, 2),
    }
