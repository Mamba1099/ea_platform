"""Clocks, in one place. Pure functions: no database, no I/O.

MT5 stamps every candle with the BROKER's clock. JustMarkets runs on EET/EEST: UTC+2 in winter, UTC+3 from the last Sunday of March
to the last Sunday of October (01:00 UTC both times). The year of Bitcoin candles in the database confirms it: the busiest
half hour of a weekday (the US stock-market open) sits at 16:30 broker time in winter AND in summer, and moves to 15:30 only in
the weeks where the US has changed its clocks and Europe has not. A fixed offset is therefore wrong for seven months of the year.

The setting `broker_offset_h` is "auto" (this rule, the default) or a fixed number of hours (a manual override).

Bitcoin trades 24/7, so the forex sessions (Asian / London / New York) do not describe it. Its activity follows the US stock market:
the busiest hours are the US open, so sessions here are kept in New York time (which has its own daylight-saving dates):
    us_open    08:00-12:00 New York time   (US data releases and the cash open: the most volatile hours)
    us_late    12:00-19:00 New York time   (the rest of the US day, volatility fading)
    overnight  19:00-08:00 New York time   (Asia and Europe: the quietest hours)
and the day and the week start at 00:00 UTC, like the daily candle most Bitcoin charts use.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

H = 3600


def _epoch(y: int, m: int, d: int, hour: int) -> int:
    return int(datetime(y, m, d, hour, tzinfo=timezone.utc).timestamp())


def _last_sunday(y: int, m: int) -> int:
    d = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=timezone.utc) - timedelta(days=1)  # last day of the month
    return (d - timedelta(days=(d.weekday() + 1) % 7)).day


def _nth_sunday(y: int, m: int, n: int) -> int:
    first = datetime(y, m, 1, tzinfo=timezone.utc)
    return 1 + (6 - first.weekday()) % 7 + 7 * (n - 1)


@lru_cache(maxsize=64)
def _eu_window(y: int) -> tuple[int, int]:
    """EU summer time: from the last Sunday of March 01:00 UTC to the last Sunday of October 01:00 UTC."""
    return _epoch(y, 3, _last_sunday(y, 3), 1), _epoch(y, 10, _last_sunday(y, 10), 1)


@lru_cache(maxsize=64)
def _us_window(y: int) -> tuple[int, int]:
    """US daylight time: from the second Sunday of March 07:00 UTC to the first Sunday of November 06:00 UTC."""
    return _epoch(y, 3, _nth_sunday(y, 3, 2), 7), _epoch(y, 11, _nth_sunday(y, 11, 1), 6)


def _year(utc_t: float) -> int:
    # cheap and safe: it can be a day out around New Year, where neither daylight-saving window is anywhere near
    return int(utc_t // 31556952) + 1970


def eu_dst(utc_t: float) -> bool:
    a, b = _eu_window(_year(utc_t))
    return a <= utc_t < b


def us_dst(utc_t: float) -> bool:
    a, b = _us_window(_year(utc_t))
    return a <= utc_t < b


def is_auto(setting) -> bool:
    return str(setting if setting is not None else "").strip().lower() in ("", "auto")


def broker_offset(utc_t: float) -> int:
    """Seconds the broker clock is ahead of UTC at that UTC moment (automatic rule)."""
    return (3 if eu_dst(utc_t) else 2) * H


def offset_s(setting, utc_t: float | None = None) -> int:
    """The broker's offset in seconds at a UTC moment (default now): the automatic rule, or the fixed number of hours."""
    if is_auto(setting):
        return broker_offset(time.time() if utc_t is None else utc_t)
    return int(float(setting) * H)


def to_utc(setting, broker_t: float) -> int:
    """A candle / record time on the broker's clock -> UTC epoch."""
    if not is_auto(setting):
        return int(broker_t - float(setting) * H)
    u = broker_t - 3 * H
    return int(u if eu_dst(u) else broker_t - 2 * H)


def to_broker(setting, utc_t: float) -> int:
    return int(utc_t + offset_s(setting, utc_t))


# ---------------------------------------------------------------- Bitcoin's day, week and sessions (all from UTC)

SESSIONS = ("overnight", "us_open", "us_late")


def ny_hour(utc_t: float) -> int:
    return int(((utc_t - (4 if us_dst(utc_t) else 5) * H) // H) % 24)


def session_utc(utc_t: float) -> str:
    h = ny_hour(utc_t)
    if 8 <= h < 12:
        return "us_open"
    return "us_late" if 12 <= h < 19 else "overnight"


def weekday_utc(utc_t: float) -> int:
    """0 = Monday ... 6 = Sunday."""
    return int((utc_t // 86400 + 3) % 7)


def is_weekend(utc_t: float) -> bool:
    return weekday_utc(utc_t) >= 5


def day_utc(utc_t: float) -> int:
    return int(utc_t // 86400)


def week_utc(utc_t: float) -> int:
    """Weeks start on Monday 00:00 UTC (1970-01-01 was a Thursday)."""
    return int((utc_t // 86400 + 3) // 7)
