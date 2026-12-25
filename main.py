import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from bisect import bisect_left, bisect_right

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel

import clock as clockmod
import config
import early as earlymod
import migrations
import notify
import sizing
import strategy
import watch as watchmod
from sim import simulate
from structure import (
    _atr as struct_atr,
    aggregate as agg_bars,
    analyze as struct_analyze,
    event_trend_series,
    ext_structure,
    internal_candidates,
    is_gap,
    report as struct_report,
)

import context as mkt

# Bump this whenever a strategy rule changes (strategy.py, structure.py, watch.py), so every saved signal says which rules produced it.
STRATEGY_VERSION = "2026.12.24-m15-h4-touch"  # ONE strategy: M15 external-validated LH/HL (2 ATR swings) + H4 external bias + M5 structure-shift confirmation (up to 3 h) + the new entry is a LEVEL that a candle must touch (60 min) before there is any trade or stop; then a stop beyond the pullback extreme

# The API explorer (/docs) is off unless ENABLE_DOCS=1 in .env
_docs = config.flag("ENABLE_DOCS")
app = FastAPI(
    docs_url="/docs" if _docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _docs else None,
)
# Browsers may call the API from this PC only. ALLOW_LAN=1 also allows private LAN addresses (phone testing);
# EXTRA_ORIGINS="https://a.example,https://b.example" adds specific origins.
_LAN = (
    r"|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+"
    if config.flag("ALLOW_LAN")
    else ""
)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=rf"^http://(localhost|127\.0\.0\.1{_LAN})(:\d+)?$",
    allow_origins=[
        o.strip() for o in config.get("EXTRA_ORIGINS").split(",") if o.strip()
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

_DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend", "dist")
_INDEX = os.path.join(_DIST, "index.html")

SECRET_KEY = config.secret("SECRET_KEY", 48, 32)
# The MT5 EA sends this; set the same value in the EA's API_Key input. Any length of 32 or more is accepted.
API_KEY = config.secret("EA_API_KEY", 24, 32)


_EA_WARNED = [0.0]


def ea_authorized(authorization: str | None) -> bool:
    """Constant-time check of the EA's `Authorization: Bearer <key>` header. A rejected key is explained in the
    server console (length and where it first differs, never the characters), at most once every 30 seconds.
    """
    got = authorization or ""
    ok = hmac.compare_digest(got.encode(), f"Bearer {API_KEY}".encode())
    if not ok and time.time() - _EA_WARNED[0] > 30:
        _EA_WARNED[0] = time.time()
        key = got[7:] if got.startswith("Bearer ") else ""
        if not got:
            why = "no Authorization header was sent"
        elif not got.startswith("Bearer "):
            why = "the header is not in the form 'Bearer <key>'"
        elif len(key) != len(API_KEY):
            why = f"the EA sent {len(key)} characters but EA_API_KEY in .env has {len(API_KEY)}"
        else:
            pos = next((i for i, (a, b) in enumerate(zip(key, API_KEY)) if a != b), 0)
            why = f"same length ({len(key)}) but the characters differ, first at position {pos + 1}"
        print(f"[auth] EA request rejected: {why}")
    return ok


DB_FILE = "market_data.db"


def db_connect() -> sqlite3.Connection:
    """Every database connection comes from here. WAL mode (set once in init_db) lets readers and the single writer
    work at the same time; the 30 s wait lets a writer queue behind another writer instead of failing at once.
    """
    conn = sqlite3.connect(DB_FILE, timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute(
        "PRAGMA synchronous = NORMAL"
    )  # safe with WAL, and much fewer disk syncs per write
    return conn


def init_db():
    conn = db_connect()
    conn.execute("PRAGMA journal_mode = WAL")  # persistent: stored in the database file
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS bars (
            symbol TEXT,
            timeframe TEXT,
            time INTEGER,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume INTEGER,
            spread INTEGER,
            PRIMARY KEY (symbol, timeframe, time)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)
    """)
    # Append-only record of every analysis (no UPDATE/DELETE endpoints exist).
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS analyses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at INTEGER NOT NULL,
            result_json TEXT,
            signal TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY, salt TEXT, pw_hash TEXT
        )
    """)
    # Closed trades are immutable: one row per analysis, never updated.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            analysis_id INTEGER UNIQUE NOT NULL,
            closed_at INTEGER, outcome TEXT, r REAL, result_json TEXT
        )
    """)
    cursor.execute("""CREATE TABLE IF NOT EXISTS bot_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER, symbol TEXT, side TEXT,
            volume REAL, entry REAL, sl REAL, tp REAL, tp_r REAL, status TEXT, ticket INTEGER,
            open_price REAL, close_price REAL, profit REAL, r REAL,
            created_at INTEGER, updated_at INTEGER, note TEXT)""")
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS bot_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, level TEXT, msg TEXT)"
    )
    # The confirmation watch: one row per mapped entry of the trading line (key = mapped.id), see watch.py.
    cursor.execute("""CREATE TABLE IF NOT EXISTS watch (
            mapped_id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, side TEXT NOT NULL, tf INTEGER NOT NULL,
            signal_t INTEGER NOT NULL, entry REAL, sl REAL, leg REAL, atr15 REAL, setup TEXT, h1 TEXT,
            rules_version TEXT, status TEXT NOT NULL DEFAULT 'watching',
            conf_kind TEXT, conf_t INTEGER, conf_price REAL, ladder TEXT, why TEXT,
            result TEXT, r REAL, final INTEGER NOT NULL DEFAULT 0, fill_price REAL, exit_time INTEGER,
            created_at INTEGER, updated_at INTEGER)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, mapped_id INTEGER, kind TEXT, text TEXT,
            created INTEGER, ts INTEGER, ok INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, detail TEXT,
            UNIQUE (mapped_id, kind))""")
    conn.commit()
    conn.close()
    # Tables above are created complete for a fresh database; changes to existing ones live in migrations.py.
    for n in migrations.run(DB_FILE):
        print(f"[db] applied migration {n}")


init_db()


def get_setting(key: str):
    conn = db_connect()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row[0] if row else None


SYMBOLS = {
    "BTCUSD.m": {"label": "Bitcoin", "short": "BTC", "point": 0.01, "crypto": True},
}
DEFAULT_SYMBOL = "BTCUSD.m"


def pick_symbol(symbol: str | None) -> str:
    symbol = symbol or DEFAULT_SYMBOL
    if symbol not in SYMBOLS:
        raise HTTPException(
            422, f"Unknown symbol {symbol}. Use one of: {', '.join(SYMBOLS)}"
        )
    return symbol


def set_setting(key: str, value: str):
    conn = db_connect()
    conn.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- auth


def _secret() -> bytes:
    """Signing key for login tokens: SECRET_KEY from .env (never stored in the database)."""
    return SECRET_KEY.encode()


def _hash(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", pw.encode(), bytes.fromhex(salt), 200_000
    ).hex()


def _sign(msg: str) -> str:
    return hmac.new(_secret(), msg.encode(), hashlib.sha256).hexdigest()


def make_token(user: str) -> str:
    exp = int(time.time()) + 30 * 86400
    return f"{user}.{exp}.{_sign(f'{user}.{exp}')}"


def require_auth(authorization: str = Header(None)):
    try:
        scheme, token = (authorization or "").split(" ", 1)
        user, exp, sig = token.rsplit(".", 2)
        if (
            scheme != "Bearer"
            or not hmac.compare_digest(sig, _sign(f"{user}.{exp}"))
            or int(exp) < time.time()
        ):
            raise ValueError
    except ValueError:
        raise HTTPException(401, "Not signed in")
    return user


class Creds(BaseModel):
    username: str
    password: str


@app.get("/api/auth/state")
def auth_state():
    conn = db_connect()
    n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    conn.close()
    return {"has_user": n > 0}


@app.post("/api/auth/register")
def register(c: Creds):
    conn = db_connect()
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        conn.close()
        raise HTTPException(403, "An account already exists - sign in instead")
    if len(c.password) < MIN_PASSWORD or not c.username.strip():
        conn.close()
        raise HTTPException(
            422, f"Username required and password must be {MIN_PASSWORD}+ characters"
        )
    salt = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO users VALUES (?,?,?)",
        (c.username.strip(), salt, _hash(c.password, salt)),
    )
    conn.commit()
    conn.close()
    return {"token": make_token(c.username.strip())}


MIN_PASSWORD = 8
_FAILS: dict[str, list[float]] = {}  # "ip|username" -> times of recent failed logins
_DUMMY_SALT = secrets.token_hex(16)


def _throttle(key: str, record: bool = False):
    """At most 5 failed logins per 5 minutes for the same address + username (slows password guessing)."""
    now = time.time()
    hits = [t for t in _FAILS.get(key, []) if now - t < 300]
    if record:
        hits.append(now)
    _FAILS[key] = hits
    if len(hits) >= 5:
        raise HTTPException(
            429, "Too many failed sign-ins. Wait 5 minutes and try again."
        )


@app.post("/api/auth/login")
def login(c: Creds, request: Request):
    user = c.username.strip()
    key = f"{request.client.host if request.client else '?'}|{user.lower()}"
    _throttle(key)
    conn = db_connect()
    row = conn.execute(
        "SELECT salt, pw_hash FROM users WHERE username=?", (user,)
    ).fetchone()
    conn.close()
    # hash even for an unknown user so the response time does not reveal which usernames exist
    pw_hash = _hash(c.password, row[0] if row else _DUMMY_SALT)
    if not row or not hmac.compare_digest(row[1], pw_hash):
        _throttle(key, record=True)
        raise HTTPException(401, "Wrong username or password")
    _FAILS.pop(key, None)
    return {"token": make_token(user)}


class BarData(BaseModel):
    symbol: str
    timeframe: str
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int
    spread: int


@app.get("/")
def read_root():
    if os.path.exists(_INDEX):
        return FileResponse(_INDEX)
    return {"status": "Backend is running and waiting for MT5 data."}


@app.post("/api/ingest")
def ingest_bar(bar: BarData, authorization: str = Header(None)):
    if not ea_authorized(authorization):
        raise HTTPException(status_code=401, detail="Invalid API Key")
    if bar.symbol not in SYMBOLS:  # only Bitcoin is stored; a chart of another symbol is ignored, not an error
        return {"status": "ignored", "message": "Symbol not tracked"}
    conn = db_connect()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO bars (symbol, timeframe, time, open, high, low, close, volume, spread)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, timeframe, time) DO UPDATE SET
                open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,
                volume=excluded.volume, spread=excluded.spread
        """,  # upsert: the EA re-sends the forming candle until it closes, then its final values
            (
                bar.symbol,
                bar.timeframe,
                bar.time,
                bar.open,
                bar.high,
                bar.low,
                bar.close,
                bar.volume,
                bar.spread,
            ),
        )

        conn.commit()
    finally:
        conn.close()

    return {"status": "success", "message": "Bar saved"}


class BulkBars(BaseModel):
    bars: list[BarData]
    source: str = ""  # "gapfill": the EA is repairing a hole it found, which is logged


@app.post("/api/ingest/bulk")
def ingest_bulk(body: BulkBars, authorization: str = Header(None)):
    """History backfill: many bars per request instead of one HTTP call per bar."""
    if not ea_authorized(authorization):
        raise HTTPException(status_code=401, detail="Invalid API Key")
    if len(body.bars) > 2000:
        raise HTTPException(422, "At most 2000 bars per request")
    body.bars = [b for b in body.bars if b.symbol in SYMBOLS]  # only Bitcoin is stored
    if not body.bars:
        return {"status": "ignored", "inserted": 0}
    conn = db_connect()
    try:
        before = conn.total_changes
        conn.executemany(
            # History from MT5 is authoritative: it also REPAIRS a stored candle whose final values never arrived
            # (the live-candle snapshot stays in the database if the closing upload fails)
            """INSERT INTO bars (symbol, timeframe, time, open, high, low, close, volume, spread) VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(symbol, timeframe, time) DO UPDATE SET
                   open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,
                   volume=excluded.volume, spread=excluded.spread
               WHERE bars.open IS NOT excluded.open OR bars.high IS NOT excluded.high
                  OR bars.low IS NOT excluded.low OR bars.close IS NOT excluded.close""",
            [
                (
                    b.symbol,
                    b.timeframe,
                    b.time,
                    b.open,
                    b.high,
                    b.low,
                    b.close,
                    b.volume,
                    b.spread,
                )
                for b in body.bars
            ],
        )
        conn.commit()
        inserted = conn.total_changes - before
    finally:
        conn.close()
    if (
        body.source == "gapfill" and inserted and body.bars
    ):  # logged after the connection closes (a second writer would lock)
        ts = [b.time for b in body.bars]
        blog(
            f"Gap fill: the EA recovered {inserted} missing M5 candle(s) of {body.bars[0].symbol}, "
            f"{time.strftime('%b %d %H:%M', time.gmtime(min(ts)))} to {time.strftime('%b %d %H:%M', time.gmtime(max(ts)))} (broker time)"
        )
    return {
        "status": "success",
        "received": len(body.bars),
        "inserted": inserted,
    }  # new + repaired candles


def m5_holes(conn, sym: str, days: int = 3) -> tuple[int | None, list[tuple[int, int]]]:
    """(newest M5 time, stretches where M5 candles are missing) over the last `days` days. Each stretch is
    (last candle present, next candle present). Market closures show up here too: only the EA can tell them from data
    it never sent, by asking MT5 for the candles in between."""
    last = conn.execute(
        "SELECT MAX(time) FROM bars WHERE symbol=? AND timeframe='5'", (sym,)
    ).fetchone()[0]
    if last is None:
        return None, []
    ts = [
        r[0]
        for r in conn.execute(
            "SELECT time FROM bars WHERE symbol=? AND timeframe='5' AND time>=? ORDER BY time",
            (sym, last - days * 86400),
        )
    ]
    return last, [(a, b) for a, b in zip(ts, ts[1:]) if b - a > 300]


@app.get("/api/bars/gaps", response_class=PlainTextResponse)
def bar_gaps(symbol: str, days: int = 3, authorization: str = Header(None)):
    """For the EA, so it can repair what it missed while the PC, the internet or this server was down.
    First line `L;<newest M5 time>` (0 = none yet), then `H;<last present>;<next present>` per missing stretch.
    """
    if not ea_authorized(authorization):
        raise HTTPException(401, "Invalid API Key")
    conn = db_connect()
    try:
        last, holes = m5_holes(conn, symbol, max(1, min(int(days), 14)))
    finally:
        conn.close()
    return "\n".join([f"L;{last or 0}"] + [f"H;{a};{b}" for a, b in holes[-60:]])


# ---------------------------------------------------------------- status


@app.get("/api/status", dependencies=[Depends(require_auth)])
def status():
    conn = db_connect()
    rows = conn.execute(
        "SELECT symbol, timeframe, MAX(time), COUNT(*) FROM bars GROUP BY symbol, timeframe"
    ).fetchall()
    n = conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
    holes: dict = {}
    for sym in {
        r[0] for r in rows
    }:  # unrecovered M5 holes of the last 3 days (normal closures are not counted)
        crypto = SYMBOLS.get(sym, {}).get("crypto", False)
        _, hs = m5_holes(conn, sym, 3)
        holes[sym] = [
            {
                "from": time.strftime("%b %d %H:%M", time.gmtime(a)),
                "to": time.strftime("%b %d %H:%M", time.gmtime(b)),
                "missing": (b - a) // 300 - 1,
            }
            for a, b in hs
            if is_gap(a, b, crypto, 30 * 60 if crypto else 2 * 3600)
        ]
    conn.close()
    now = int(time.time()) + boff()  # candle times are on the broker's clock
    feeds = [
        {
            "symbol": s,
            "timeframe": tf,
            "last_bar": t,
            "age_s": now - t,
            "bars": c,
            "holes": holes.get(s, [])[-5:] if str(tf) == "5" else [],
        }
        for s, tf, t, c in rows
    ]
    # Live if any M5 feed has a bar newer than 15 min (Bitcoin trades 24/7).
    live = any(f["age_s"] < 900 for f in feeds)
    return {"live": live, "feeds": feeds, "analyses": n, "clock": clock_state([f["last_bar"] for f in feeds if str(f["timeframe"]) == "5"], feed_live_now())}


# ---------------------------------------------------------------- EA signal feed


@app.get("/api/signals/active", response_class=PlainTextResponse)
def active_signals(authorization: str = Header(None)):
    """Plain-text feed for the MT5 EA (same API key as /api/ingest).
    One line per CONFIRMED signal whose simulation is still running: id;direction;level;created_utc;symbol;kind
    `level` is the confirmed entry price. kind is "tracked" for a confirmed signal the bot did not trade, else "".
    A setup that is only being watched is not drawn: it is not an entry yet (Telegram tells you about it).
    """
    if not ea_authorized(authorization):
        raise HTTPException(401, "Invalid API Key")
    cutoff = int(time.time()) - 2 * 86400
    bs = broker_setting()
    conn = db_connect()
    conf = {
        (w[0], w[1], w[2]): w[3]
        for w in conn.execute("SELECT symbol, signal_t, side, conf_price FROM watch WHERE status='confirmed' AND created_at>=?", (cutoff,))
    }  # fmt: skip
    rows = conn.execute(
        """SELECT a.id, a.signal, a.result_json, a.created_at,
                  (SELECT COUNT(*) FROM bot_orders o WHERE o.signal_id = a.id AND o.status IN ('queued','sent','pending','open','closed'))
           FROM analyses a
           LEFT JOIN trades t ON t.analysis_id = a.id
           WHERE a.signal IS NOT NULL AND t.id IS NULL AND a.created_at >= ?
           ORDER BY a.id""",
        (cutoff,),
    ).fetchall()
    conn.close()
    out = []
    for i, sig, rj, t, n_traded in rows:
        j = json.loads(rj)
        sym = j.get("symbol") or DEFAULT_SYMBOL
        price = conf.get((sym, t + clockmod.offset_s(bs, t), "buy" if sig == "Reversal Up" else "sell"))
        if price is None:
            continue
        out.append(f"{i};{sig};{price};{t};{sym};{'' if n_traded else 'tracked'}")
    return "\n".join(out)


# ---------------------------------------------------------------- market structure


HTF_NAMES = {15: "M15", 30: "M30", 60: "H1", 240: "H4"}
HTF_CHIPS = (15, 30, 60, strategy.HTF_MINUTES)  # the higher timeframes shown above the chart's own


def broker_setting() -> str:
    """The stored broker-clock setting: "auto" (the default) or a fixed number of hours."""
    return get_setting("broker_offset_h") or "auto"


def boff(cfg: dict | None = None, utc_t: float | None = None) -> int:
    """Seconds the broker's clock is ahead of UTC (at a UTC moment, default now). Candle times are on that clock."""
    return clockmod.offset_s(cfg["broker_offset_h"] if cfg else broker_setting(), utc_t)


_CLOCK_WARNED = 0.0


def feed_live_now() -> bool:
    """Is the EA reporting a chart right now (so the newest candle is the one forming)?"""
    return any(a < 120 for a in (link_info().get("sym_age") or {}).values())


def clock_state(m5_last_times: list[int], feed_live: bool) -> dict:
    """Is the broker-clock rule right? While the EA is feeding candles, the newest M5 candle opened 0-5 minutes ago on the broker's
    clock, so (its time + 2.5 min - now in UTC) rounds to the offset in whole hours. Compared with the rule in use; a disagreement
    is logged (at most once an hour) because a wrong clock silently shifts the analysis and the watch. Only judged while the EA is
    live: a feed that stalled for about a whole number of hours would otherwise look like a different clock."""
    global _CLOCK_WARNED
    bs, now = broker_setting(), time.time()
    cur = boff(None, now) / 3600
    est = None
    for t in m5_last_times if feed_live else []:
        d = t + 150 - now
        k = round(d / 3600)
        if abs(d - k * 3600) <= 600 and -14 <= k <= 14:
            est = k
    ok = est is None or est == cur
    if not ok and now - _CLOCK_WARNED > 3600:
        _CLOCK_WARNED = now
        blog(f"The candle feed says the broker clock is UTC{est:+d} but the app uses UTC{cur:+g}. Set the clock in Settings.", "warn")
    return {"mode": "auto" if clockmod.is_auto(bs) else "fixed", "offset_h": cur, "feed_offset_h": est, "ok": ok}


def session_of(broker_t: float, setting) -> str:
    """Bitcoin's session at a broker-clock time: us_open, us_late or overnight (New York time, see clock.py)."""
    return clockmod.session_utc(clockmod.to_utc(setting, broker_t))


_H4: dict = {}  # (symbol, clock setting) -> (stamp, the bias timeframe's series): rebuilt when a new candle completes or older M5 candles arrive


def h4_series(conn, symbol: str, bs) -> dict | None:
    """The strategy's bias timeframe (H4, UTC-aligned) built ONCE from the whole M5 history and cached: its candles, the
    external and internal trend after each candle and the external breaks (strategy.htf_series). It is causal, so a view
    in the past just looks up the candle that had completed by then; it never sees a later one."""
    row = conn.execute("SELECT MAX(time) FROM bars WHERE symbol=? AND timeframe='5'", (symbol,)).fetchone()
    if not row or not row[0]:
        return None
    span = strategy.HTF_MINUTES * 60
    edge = row[0] // span * span  # the newest candle is still forming: only what is before it counts
    n_before = conn.execute(
        "SELECT COUNT(*) FROM bars WHERE symbol=? AND timeframe='5' AND time<?", (symbol, edge)
    ).fetchone()[0]
    key, stamp = (symbol, str(bs)), (edge, n_before)
    hit = _H4.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    rows = conn.execute(
        "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' ORDER BY time", (symbol,)
    ).fetchall()
    m5 = [dict(zip(("time", "open", "high", "low", "close"), r)) for r in rows]
    ser = strategy.htf_series(strategy.htf_candles(m5, bs), SYMBOLS[symbol]["crypto"])
    _H4[key] = (stamp, ser)
    return ser


def h4_bias(h4: dict | None, upto_t: int) -> dict | None:
    """The bias timeframe's EXTERNAL structure read from the candles complete by broker time `upto_t`."""
    if not h4:
        return None
    kk = bisect_right(h4["done"], upto_t) - 1
    if kk < 30:
        return None
    pos = bisect_right(h4["ev_i"], kk) - 1
    last = h4["events"][pos] if pos >= 0 else None
    return {
        "bias": {"up": "bullish", "down": "bearish"}.get(h4["trend_at"][kk], "none"),
        "phase": "shift_pending" if last and last["kind"] == "MSS" else "trend",
        "internal": {"up": "bullish", "down": "bearish"}.get(h4["int"][kk], "none"),
    }


def htf_bias(
    m5: list[dict], times: list[int], cut_t: int, tf: int, crypto: bool = False, h4: dict | None = None
) -> dict | None:
    """EXTERNAL structure bias of timeframe `tf` using only completed M5 bars with time <= cut_t. The bias timeframe (H4) is
    read from its cached series (`h4`), the others from the recent M5 candles."""
    if tf == strategy.HTF_MINUTES:
        return h4_bias(h4, cut_t + 300)
    k = bisect_right(times, cut_t)
    cs = agg_bars(m5[max(0, k - 3000) : k], tf)
    if len(cs) < 26:
        return None
    ext = ext_structure(cs, crypto)
    last = ext["events"][-1] if ext["events"] else None
    return {
        "bias": {"up": "bullish", "down": "bearish"}.get(ext["trend_at"][-1], "none"),
        "phase": "shift_pending" if last and last["kind"] == "MSS" else "trend",
    }


def htf_tag(side: str, tf: int, htf: dict) -> str:
    """with / mixed / against the higher timeframes (only those above the entry timeframe)."""
    want = "bullish" if side == "buy" else "bearish"
    higher = [(t, htf.get(HTF_NAMES[t])) for t in HTF_CHIPS if t > tf]
    if not higher:
        return "n/a"
    top = higher[-1][1]
    if top is None or top["bias"] == "none":
        return "unknown"
    if top["bias"] != want:
        return "against"
    return "mixed" if any(b and b["bias"] != want for _, b in higher[:-1]) else "with"


_TREND: dict = {}  # (symbol, tf, clock setting) -> (built_at, candle times (UTC), closes, 20-period EMA): the H4 / D1 trend tags


def trend_side(conn, sym: str, tf: int, t: int, bs: str | None = None) -> int | None:
    """+1 / -1: the last fully closed `tf` candle (240 = H4, 1440 = D1) before broker time `t` closed above / below its
    20-period EMA. The candles are UTC-aligned (a D1 candle runs 00:00-24:00 UTC, an H4 candle starts at 00, 04, 08 ... UTC), like the
    ones on most Bitcoin charts, not the broker's. It is recorded with each signal so the forward test can be split by it later.
    It never filters anything."""
    bs = bs or broker_setting()
    key, now = (sym, tf, str(bs)), time.time()
    c = _TREND.get(key)
    if c is None or now - c[0] > 900:
        rows = conn.execute(
            "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' ORDER BY time", (sym,)
        ).fetchall()
        cs = agg_bars(
            [dict(time=clockmod.to_utc(bs, r[0]), open=r[1], high=r[2], low=r[3], close=r[4]) for r in rows], tf
        )
        k, ema, em = 2 / 21, None, []
        for b in cs:
            ema = b["close"] if ema is None else ema + k * (b["close"] - ema)
            em.append(ema)
        c = _TREND[key] = (now, [b["time"] for b in cs], [b["close"] for b in cs], em)
    _, ts, cl, em = c
    i = bisect_right(ts, clockmod.to_utc(bs, t) - tf * 60) - 2
    return None if i < 5 else (1 if cl[i] > em[i] else -1)


def trend_tags(conn, sym: str, side: str, t: int) -> dict:
    """with / against the H4 and D1 trend, for one signal (None when there is not enough history)."""
    out, bs = {}, broker_setting()
    for name, tf in (("trend_h4", 240), ("trend_d1", 1440)):
        s = trend_side(conn, sym, tf, t, bs)
        out[name] = None if s is None else ("with" if (s > 0) == (side == "buy") else "against")
    return out


_TAGS_DONE = False


TAGS_VERSION = 2  # 2 = Bitcoin clock: UTC-aligned H4/D1 candles, US-based sessions, UTC day and week levels, weekend flag


def backfill_tags() -> int:
    """Give every saved signal the labels of the current TAGS_VERSION (H4 and D1 trend, broker hour, session, weekend, nearest
    liquidity), once per start. They are all derived from candles that existed at the time, so re-deriving them is safe, and
    it keeps the whole forward test on one definition. Labels only: nothing is filtered by them."""
    global _TAGS_DONE
    conn, n, bs = db_connect(), 0, broker_setting()
    to_u = lambda bt: clockmod.to_utc(bs, bt)  # noqa: E731
    try:
        for id_, sym, tf, t, d, en, sl, cj in conn.execute(
            "SELECT id, symbol, tf, entry_t, dir, entry, sl, context_json FROM mapped"
            f" WHERE context_json IS NULL OR context_json NOT LIKE '%\"tags_v\": {TAGS_VERSION}%'"
        ).fetchall():
            ctx = json.loads(cj or "null") or {}
            side = "sell" if "down" in (d or "").lower() else "buy"
            close_b = t + tf * 60
            ctx.update(trend_tags(conn, sym, side, t))
            ctx["hour_b"] = (close_b // 3600) % 24
            ctx["session"] = session_of(close_b, bs)
            ctx["weekend"] = clockmod.is_weekend(to_u(close_b))
            rows = conn.execute(
                "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' AND time<=? ORDER BY time DESC LIMIT 5000",
                (sym, close_b - 300),
            ).fetchall()
            m5 = [dict(zip(("time", "open", "high", "low", "close"), r)) for r in rows][::-1]
            lv = mkt.liquidity_levels(m5, [b["time"] for b in m5], close_b - 300, to_u, clockmod.session_utc)
            if en is not None and sl is not None:
                ctx.update(mkt.entry_context(lv, {"side": side, "entry": en, "sl": sl}))
            ctx["tags_v"] = TAGS_VERSION
            conn.execute("UPDATE mapped SET context_json=? WHERE id=?", (json.dumps(ctx), id_))
            n += 1
        conn.commit()
        _TAGS_DONE = True
    finally:
        conn.close()
    if n:
        blog(f"Re-labelled {n} saved signals with the Bitcoin clock (UTC-aligned H4/D1, US-based sessions, weekend; labels only, nothing is filtered)", "info")
    return n


_REAL_CACHE: dict = {}


def _early_one(e: dict, m5: list, m5_times: list, tf: int, cfg: dict, point: float, atr15: float, now_b: int | None = None) -> tuple[dict, bool, int]:
    """The EARLY READ of one mapped entry (early.py), tracked only: compact hints with how each played out. Returns
    (payload, final, known): `final` when the window is over and every hint has ended; `known` = the candle time after which this
    read can no longer change (a view that ends earlier must not see it)."""
    t_close = e["t"] + tf * 60
    ea = strategy.early_trades(
        m5, m5_times, e["side"], e["entry"], e["sl"], e["leg_extreme"], atr15, t_close, now_b or m5_times[-1] + 300, point,
        int(float(cfg["sim_fill_bars"])), float(cfg["sim_rr"]), manage_args(cfg),
    )  # fmt: skip
    hints, known, all_closed = [], t_close, True
    for h in ea["hints"]:
        r = h["res"]
        closed = r.get("status") == "closed"
        all_closed = all_closed and r.get("status") in ("closed", "no_fill")
        known = max(known, r.get("exit_time") or h["time"])
        d = {
            "time": h["time"], "kind": h["kind"], "price": h["price"], "top": h["top"], "sl": h["sl"],
            "risk": round(h["risk"], 2), "ladder": h["ladder"], "status": r.get("status"),
        }  # fmt: skip
        if r.get("entry") is not None:
            d.update(fill_time=r.get("fill_time"), fill_price=r["entry"], entry_level=r.get("fill_bid"), sl=r.get("sl", h["sl"]))
        if closed:
            d.update(r=r["r"], exit_time=r.get("exit_time"), exit_price=r.get("exit_price"))
        hints.append(d)
    W = int(earlymod.EARLY_RULES["window"])
    k = bisect_left(m5_times, t_close)
    if len(m5) > k + W - 1:
        known = max(known, m5[k + W - 1]["time"])  # the window ends here
    elif m5:
        known = max(known, m5[-1]["time"])
    done = [h["r"] for h in hints if h.get("r") is not None]
    final = all_closed and (ea["end"] in ("none", "wrong_way") or len(hints) >= int(earlymod.EARLY_RULES["max_hints"]))
    payload = {
        "version": earlymod.EARLY_VERSION, "hints": hints, "wrong": ea["wrong"], "end": ea["end"],
        "n": len(done), "net_r": round(sum(done), 2) if done else None, "final": final,
    }  # fmt: skip
    return payload, final, known


def _real_one(
    e: dict, m5: list, m5_times: list, bar_t: list, tf: int, cfg: dict, point: float, atr15: float
) -> tuple[dict, bool]:
    """THE strategy's score of one mapped entry (_real_strategy) plus its tracked-only EARLY READ (`early`). The early read never
    changes the strategy's result; it only holds the result back from the cache until its own hints have ended."""
    got, final = _real_strategy(e, m5, m5_times, bar_t, tf, cfg, point, atr15)
    if got.get("result") == "unknown":
        return got, final
    try:
        early, e_final, known = _early_one(e, m5, m5_times, tf, cfg, point, atr15)
    except Exception as ex:  # a problem in a tracked-only extra must never stop the strategy's own scoring
        blog(f"Early read error: {type(ex).__name__}: {ex}", "error")
        return got, final
    got["early"] = early
    if final and not e_final:
        return got, False
    if final:
        got["_known"] = max(got.get("_known") or 0, known)
    return got, final


def _real_strategy(
    e: dict, m5: list, m5_times: list, bar_t: list, tf: int, cfg: dict, point: float, atr15: float
) -> tuple[dict, bool]:
    """Score one mapped entry with THE strategy (strategy.py): a setup is not an entry until the watch confirms it. Returns
    (fields, final). Still being watched or still running = open; cancelled or expired = "nofill" (no trade, 0R)."""
    t_close = e["t"] + tf * 60
    k = bisect_left(m5_times, t_close)
    if len(m5[max(0, k - 30) : k]) < 15:
        return {"result": "unknown", "r": None, "exit_i": None, "_known": t_close}, True
    after = m5[k : k + 2500]
    if not after:
        return {"result": "open", "r": None, "exit_i": None}, False
    if after[0]["time"] - t_close > 1800:  # candles are missing right after the entry
        return {"result": "unknown", "r": None, "exit_i": None, "_known": after[0]["time"]}, True
    c = strategy.confirm_trade(
        m5, m5_times, e["side"], e["entry"], e["sl"], e["leg_extreme"], atr15, t_close, m5_times[-1] + 300, point,
        int(float(cfg["sim_fill_bars"])), float(cfg["sim_rr"]), manage_args(cfg),
    )  # fmt: skip
    ev, res = c["ev"], c["res"]
    if ev["status"] == "watching":
        return {"result": "open", "r": None, "exit_i": None, "watch": "watching"}, False
    if ev["status"] in ("cancelled", "expired"):
        n = max(1, min(ev.get("checked") or 1, len(c["wafter"])))
        return {
            "result": "nofill", "r": 0.0, "exit_i": None, "watch": ev["status"], "watch_why": ev.get("why"),
            "_known": c["wafter"][n - 1]["time"] if c["wafter"] else t_close,
        }, True  # fmt: skip
    got = {"watch": "confirmed", "confirm_kind": ev["kind"], "confirm_t": ev["time"], "confirm_price": ev["price"]}
    if res is not None and res.get("entry") is not None and res["status"] in ("open", "closed"):
        # the setup REMAPPED at the confirmation: the real entry, the NEW stop (beyond the pullback extreme), and the ladder re-based on the new risk,
        # with what each order did. This is the trade the simulation plays, so every screen can draw it instead of the mapped signal.
        kc = c["kc"]
        got["remap"] = {
            "time": ev["time"], "kind": ev["kind"], "price": ev["price"], "grade": ev.get("grade"), "room": ev.get("room"),
            "fill_time": res.get("fill_time"), "fill_price": res["entry"], "entry_level": res.get("fill_bid"), "spread": res.get("spread_paid"),
            "sl": res["sl"], "mapped_sl": e["sl"],
            "risk": round(abs(res["entry"] - res["sl"]), 2),
            "legs": [
                {
                    "r": lg["r_target"], "runner": lg["runner"], "price": lg["tp"], "outcome": lg.get("outcome"),
                    "exit_r": lg.get("r"), "exit_price": lg.get("exit_price"),
                    "exit_time": m5[kc + lg["exit_idx"]]["time"] if lg.get("exit_idx") is not None and kc + lg["exit_idx"] < len(m5) else None,
                }
                for lg in (res.get("legs") or [])
            ],
        }  # fmt: skip
    if res is None or res["status"] not in ("closed", "no_fill"):
        return {"result": "open", "r": None, "exit_i": None, **got}, False
    if res["status"] == "no_fill":  # confirmed, but no candle touched the new entry level in time: no trade, no stop
        why = "Confirmed, but no candle touched the entry level within 60 minutes (or price ran a full R away first): no fill, no stop, 0R."
        return {"result": "nofill", "r": 0.0, "exit_i": None, **got, "not_touched": True, "watch_why": why, "_known": res["exit_time"]}, True
    r = res["r"]
    # how far the trade ran for it and against it before it ended, in R (M5 candles, so approximate)
    risk, long = abs(res["entry"] - res["sl"]) or 1e-9, e["dir"] == "Reversal Up"
    mfe = mae = 0.0
    for b in m5[c["kc"] :]:
        if b["time"] < res["fill_time"]:
            continue
        if b["time"] > res["exit_time"]:
            break
        mfe = max(mfe, ((b["high"] - res["entry"]) if long else (res["entry"] - b["low"])) / risk)
        mae = max(mae, ((res["entry"] - b["low"]) if long else (b["high"] - res["entry"])) / risk)
    return {
        **got,
        "mfe_r": round(mfe, 2),
        "mae_r": round(min(mae, 3.0), 2),
        "result": "win" if r > 0.05 else "loss" if r < -0.05 else "be",
        "r": r,
        "exit_i": max(e["i"], bisect_right(bar_t, res["exit_time"]) - 1),
        "exit_price": res.get("exit_price"),
        "exit_time": res["exit_time"],
        "fill_price": res.get("entry"),
        "_known": res["exit_time"],  # the candle that decided it: a view that ends earlier must not see this result
    }, True


def apply_real_results(
    entries: list, bars: list, m5: list, m5_times: list, tf: int, cfg: dict, symbol: str
):
    """Score every mapped entry with the simulator and the rules the bot trades under (fill model, spread, the take-profit
    ladder and the stop management) instead of the engine's plain 1R/2R-at-the-close score. The engine's own score is kept
    as engine_result / engine_r. A finished result can never change, so it is cached."""
    sig = (
        cfg["entry_mode"],
        cfg["sim_fill_bars"],
        cfg["sim_rr"],
        cfg["manage_be_r"],
        cfg["manage_trail_start_r"],
        cfg["manage_trail_r"],
        watchmod.WATCH_VERSION,
        earlymod.EARLY_VERSION,
        tuple(watchmod.WATCH_RULES["forms"]),
        watchmod.WATCH_RULES["window"],
    )
    bar_t = [b["time"] for b in bars]
    point = SYMBOLS[symbol]["point"]
    if len(_REAL_CACHE) > 4000:
        _REAL_CACHE.clear()
    for e in entries:
        e["engine_result"], e["engine_r"] = e["result"], e["r"]
        key = (
            symbol,
            tf,
            e["t"],
            e["dir"],
            round(e["entry"], 4),
            round(e["sl"], 4),
            sig,
            tuple(e.get("ladder") or ()),
        )
        got = _REAL_CACHE.get(key)
        if got is not None and m5_times[-1] < got["_known"]:
            got = None  # cached from later data than this (earlier) view has: recompute, never reveal the future
        if got is None:
            got, final = _real_one(e, m5, m5_times, bar_t, tf, cfg, point, struct_atr(bars, e["i"] + 1))
            if final and key not in _REAL_CACHE:
                _REAL_CACHE[key] = got
        e.update({k: v for k, v in got.items() if k != "_known"})


FINAL = (
    "win",
    "loss",
    "be",
    "nofill",
)  # an outcome in this list is locked once recorded


def record_mapped(conn, v: dict, profile: str = "", source: str = "live") -> int:
    """Keep EVERY entry the engine mapped in this view, with its simulated outcome. A new entry is added once; one that
    is still open is refreshed until it settles, and a settled outcome is never changed. Returns the number added.
    """
    now, tf, sym, added = int(time.time()), v["tf"], v["symbol"], 0
    bs = broker_setting()
    new_main: list[tuple[int, dict]] = (
        []
    )  # fresh, passing entries of the trading line: they start a confirmation watch
    main_tf = int(float(sim_cfg()["struct_tf"]))
    for e in v["entries"]:
        trig = e.get("trigger") or "ext"
        key = (sym, profile, tf, e["t"], e["dir"], trig)
        row = conn.execute(
            "SELECT id, final, version, early_final FROM mapped WHERE symbol=? AND profile=? AND tf=? AND entry_t=? AND dir=? AND trigger=?",
            key,
        ).fetchone()
        res = e.get("result")
        final = 1 if res in FINAL else 0
        vals = (
            res, e.get("r"), final, e.get("fill_price"), e.get("exit_time"), e.get("exit_price"),
            e.get("mfe_r"), e.get("mae_r"), e.get("engine_result"), e.get("engine_r"), now,
        )  # fmt: skip
        if row is None:
            fresh = now - clockmod.to_utc(bs, e["t"] + tf * 60) <= tf * 120 + 300
            cur = conn.execute(
                "INSERT INTO mapped (symbol, profile, tf, entry_t, dir, trigger, entry, sl, ladder, version, source,"
                " first_seen, blocked, blocked_why, context_json, result, r, final, fill_price, exit_time, exit_price,"
                " mfe_r, mae_r, engine_result, engine_r, updated_at, leg) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    *key, e["entry"], e["sl"], json.dumps(e.get("ladder")), STRATEGY_VERSION,
                    source if source != "live" else ("live" if fresh else "catch-up"), now,
                    1 if e.get("blocked") else 0, e.get("blocked_why"), json.dumps(e.get("context")), *vals,
                    e.get("leg_extreme"),
                ),
            )  # fmt: skip
            added += 1
            row = (cur.lastrowid, final, STRATEGY_VERSION, 0)
            if (
                fresh
                and source == "live"
                and profile == ""
                and tf == main_tf
                and not e.get("blocked")
            ):
                new_main.append((cur.lastrowid, e))
        elif not row[1]:
            conn.execute(
                "UPDATE mapped SET result=?, r=?, final=?, fill_price=?, exit_time=?, exit_price=?, mfe_r=?, mae_r=?,"
                " engine_result=?, engine_r=?, updated_at=?, blocked=?, blocked_why=?, version=? WHERE id=?",
                (
                    *vals,
                    1 if e.get("blocked") else 0,
                    e.get("blocked_why"),
                    STRATEGY_VERSION,
                    row[0],
                ),
            )
        elif row[2] != STRATEGY_VERSION:
            # a rule changed since this entry was stored: re-classify it (passed / filtered out) under the current rules.
            # The simulated outcome of a settled entry is never touched.
            conn.execute(
                "UPDATE mapped SET blocked=?, blocked_why=?, version=? WHERE id=?",
                (
                    1 if e.get("blocked") else 0,
                    e.get("blocked_why"),
                    STRATEGY_VERSION,
                    row[0],
                ),
            )
        # the tracked-only early read: kept up to date until its own hints have ended, then never changed
        ea = e.get("early")
        if ea is not None and row is not None and not row[3]:
            conn.execute(
                "UPDATE mapped SET early_json=?, early_n=?, early_r=?, early_final=? WHERE id=?",
                (json.dumps(ea), ea.get("n"), ea.get("net_r"), 1 if ea.get("final") else 0, row[0]),
            )
    conn.commit()
    for mid, e in new_main:
        try:
            watch_start(conn, v, e, mid)
        except Exception as ex:  # an alert problem must never stop the recorder
            blog(f"Watch error (setup #{mid}): {type(ex).__name__}: {ex}", "error")
    return added


def _block(es: list) -> dict:
    done = [e for e in es if e.get("result") in ("win", "loss", "be")]
    rs = [e["r"] for e in done]
    n = len(rs)
    avg = sum(rs) / n if n else None
    sd = (sum((x - avg) ** 2 for x in rs) / (n - 1)) ** 0.5 if n > 1 else None
    return {
        "mapped": len(es),
        "settled": n,
        "wins": sum(1 for e in done if e["result"] == "win"),
        "losses": sum(1 for e in done if e["result"] == "loss"),
        "be": sum(1 for e in done if e["result"] == "be"),
        "nofill": sum(1 for e in es if e.get("result") == "nofill"),
        "open": sum(1 for e in es if e.get("result") == "open"),
        "avg_r": round(avg, 3) if avg is not None else None,
        "ci": round(1.96 * sd / n**0.5, 3) if sd is not None else None,
        "sum_r": round(sum(rs), 2),
    }


def early_summary(entries: list) -> dict:
    """The tracked-only EARLY READ over mapped entries that passed the filters: every hint it marked and how it played out (R per
    order, like the strategy's own numbers), next to the strategy's own confirmed trades on the same entries. A comparison, never a
    result the bot trades on."""
    passing = [e for e in entries if not e.get("blocked") and e.get("early")]
    hs = [h for e in passing for h in e["early"].get("hints", []) if h.get("r") is not None]
    rs = [h["r"] for h in hs]
    conf = [e["r"] for e in passing if e.get("result") in ("win", "loss", "be") and e.get("r") is not None]
    avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
    by_kind = {}
    for k in ("displacement", "rejection", "engulf"):
        g = [h["r"] for h in hs if h["kind"] == k]
        by_kind[k] = {"n": len(g), "avg_r": avg(g), "total_r": round(sum(g), 2) if g else None}
    return {
        "version": earlymod.EARLY_VERSION, "setups": len(passing), "with_hint": sum(1 for e in passing if e["early"].get("hints")),
        "hints": len(rs), "wins": sum(1 for r in rs if r > 0.05), "avg_r": avg(rs), "total_r": round(sum(rs), 2) if rs else None,
        "went_other_way": sum(1 for e in passing if e["early"].get("wrong")),
        "by_kind": by_kind,
        "strategy": {"trades": len(conf), "avg_r": avg(conf), "total_r": round(sum(conf), 2) if conf else None},
    }  # fmt: skip


def entry_summary(entries: list) -> dict:
    """How every mapped entry in the window played out under the rules it was scored with: all of them, the ones the
    higher-timeframe bias lets through, and the ones that passed split by session. R is the average per order.
    """
    passing = [e for e in entries if not e.get("blocked")]
    sess: dict = {}
    for e in passing:
        sess.setdefault((e.get("context") or {}).get("session") or "?", []).append(e)

    def by(fn) -> dict:
        g: dict = {}
        for e in passing:
            k = fn(e.get("context") or {})
            if k is not None:
                g.setdefault(k, []).append(e)
        return {k: _block(v) for k, v in sorted(g.items())}

    room = lambda c: (  # noqa: E731
        None
        if c.get("room_r") is None
        else (
            "under 1R of room"
            if c["room_r"] < 1
            else "1R to 2R of room" if c["room_r"] < 2 else "over 2R of room"
        )
    )
    return {
        "all": _block(entries),
        "passing": _block(passing),
        "by_session": {k: _block(v) for k, v in sorted(sess.items())},
        "by_zone": by(
            lambda c: (
                None
                if "zone_ok" not in c
                else (
                    "deep half of the leg"
                    if c["zone_ok"]
                    else "shallow half of the leg"
                )
            )
        ),
        "by_regime": by(lambda c: (c.get("regime") or {}).get("trend")),
        "by_room": by(room),
    }


def market_view(
    conn,
    cfg: dict,
    as_of: int,
    tf: int | None = None,
    n: int | None = None,
    symbol: str | None = None,
    rows_limit: int = 6000,
    show: int = 600,
    with_candidates: bool = False,
) -> dict:
    """Everything the Analysis tab renders: candles, markings, entries and the written report.
    Built only from COMPLETED M5 bars up to `as_of` (UTC epoch), aggregated to the chosen timeframe.
    """
    tf = tf or int(float(cfg["struct_tf"]))
    n = n or int(float(cfg["struct_swing"]))
    if tf not in (5, 15, 30, 60) or not 1 <= n <= 10:
        raise HTTPException(
            422, "Timeframe must be 5, 15, 30 or 60 and swing size 1-10"
        )
    symbol = pick_symbol(symbol)
    crypto = SYMBOLS[symbol]["crypto"]
    bs = cfg["broker_offset_h"]
    off = boff(cfg, as_of)
    t_b = as_of + off
    to_u = lambda bt: clockmod.to_utc(bs, bt)  # noqa: E731  (broker-clock time -> UTC epoch)
    rows = conn.execute(
        "SELECT time, open, high, low, close, spread FROM bars WHERE symbol=? AND timeframe='5' AND time<=? ORDER BY time DESC LIMIT ?",
        (symbol, t_b - 300, rows_limit),
    ).fetchall()
    if not rows:
        raise HTTPException(
            422, f"No {symbol} bars yet. Is the EA attached to that chart and syncing?"
        )
    m5 = [
        dict(zip(("time", "open", "high", "low", "close", "spread"), r)) for r in rows
    ][::-1]
    m5_times = [b["time"] for b in m5]
    bars = agg_bars(m5, tf)
    if len(bars) < 2 * n + 20:
        raise HTTPException(
            422,
            f"Not enough {symbol} bars before this time ({len(bars)} candles). Is the EA syncing?",
        )
    rules = {
        "retrace": float(cfg["entry_retrace"]),
        "buffer": float(cfg["entry_buffer"]),
        "floor": float(cfg["entry_floor"]),
    }
    h4 = h4_series(conn, symbol, bs)  # the strategy's bias timeframe, built from the whole history
    st = struct_analyze(bars, n, rules, crypto, tf=tf, htf_minutes=strategy.HTF_MINUTES, htf_pre=h4)
    cands: list = []
    bias_bar = None
    if with_candidates:  # tracked-only setups from the INTERNAL tier + the bias bar (chart only, never traded or stored)
        skip = {(e["swing_t"], e["side"]) for e in st["entries"]}
        cands = internal_candidates(bars, st, rules, crypto, h4, strategy.HTF_MINUTES, tf, skip)
        itr = event_trend_series(bars, st["events_all"], crypto)[0][-1] if bars else None
        word = {"up": "bullish", "down": "bearish"}
        h4_now = h4_bias(h4, t_b)
        bias_bar = [
            {"tf": "H4", "ext": (h4_now or {}).get("bias"), "int": (h4_now or {}).get("internal")},
            {"tf": {5: "M5", 15: "M15", 30: "M30", 60: "H1"}.get(tf, f"M{tf}"), "ext": st.get("bias"), "int": word.get(itr, "none")},
        ]
    st["events"] = st["ext_events"][-8:]
    first = max(0, len(bars) - show)
    entries = [e for e in st.pop("entries") if e["i"] >= first]
    st["ext_swings"] = [x for x in st["ext_swings"] if x["i"] >= first]
    st["ext_events"] = [x for x in st["ext_events"] if x["i"] >= first]
    # the chart gets the structure of the WHOLE window it draws, not only the latest few swings and breaks
    st["swings_all"] = [s for s in st["swings_all"] if s["i"] >= first]
    st["events_all"] = [x for x in st["events_all"] if x["i"] >= first]
    for (
        e
    ) in (
        entries
    ):  # what the higher timeframes and the session said when this entry formed
        close_b = e["t"] + tf * 60
        cut = close_b - 300
        htf = {
            HTF_NAMES[t]: htf_bias(m5, m5_times, cut, t, crypto, h4)
            for t in HTF_CHIPS
            if t > tf
        }
        e["context"] = {
            "htf": htf,
            "htf_tag": htf_tag(e["side"], tf, htf),
            "session": session_of(close_b, bs),
        }
        e["context"].update(trend_tags(conn, symbol, e["side"], e["t"]))
        e["context"]["hour_b"] = (close_b // 3600) % 24
        e["context"]["weekend"] = clockmod.is_weekend(clockmod.to_utc(bs, close_b))
        e["context"]["tags_v"] = TAGS_VERSION
        e["context"].update(mkt.zone_of(e["side"], e.get("depth")) or {})
        e["context"].update(
            mkt.entry_context(
                mkt.liquidity_levels(m5, m5_times, cut, to_u, clockmod.session_utc), e
            )
        )
        e["context"]["regime"] = mkt.regime(bars[: e["i"] + 1])
    # the live, still-forming candle, so the chart looks like MT5 (display only: the analysis above never uses it)
    forming = None
    if as_of >= time.time() - 120:
        frow = conn.execute(
            "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' AND time>? ORDER BY time",
            (symbol, t_b - 300),
        ).fetchall()
        if frow:
            tail = (
                m5
                + [dict(zip(("time", "open", "high", "low", "close"), r)) for r in frow]
            )[-60:]
            fc = agg_bars(tail, tf, keep_tail=True)[-1]
            if not bars or fc["time"] > bars[-1]["time"]:
                forming = dict(fc, idx=len(bars), forming=True)
    htf_now = {
        HTF_NAMES[t]: htf_bias(m5, m5_times, t_b - 300, t, crypto, h4) for t in HTF_CHIPS
    }
    apply_real_results(entries, bars, m5, m5_times, tf, cfg, symbol)
    cands = [c for c in cands if c["i"] >= first]
    if cands:
        apply_real_results(cands, bars, m5, m5_times, tf, cfg, symbol)
    usable = [e for e in entries if not e.get("blocked")]
    rep = struct_report({**st, "entries": usable, "bars": len(bars)}, tf, htf_now)
    if (
        rep["active"] is not None
    ):  # index into the full list, so callers can use v["entries"][active]
        rep["active"] = entries.index(usable[rep["active"]])
    blocked = [e for e in entries if e.get("blocked") and e["i"] >= len(bars) - 2]
    if blocked and rep["active"] is None:
        b0 = blocked[-1]
        rep["entry_status"] = (
            f"Entry found but filtered: {b0['side'].upper()} at {b0['entry']:.2f} ({b0['blocked_why']}). "
            + rep["entry_status"]
        )
    price_now = bars[-1]["close"]
    atr_now = mkt.atr14(bars)
    levels_now = mkt.liquidity_levels(m5, m5_times, t_b - 300, to_u, clockmod.session_utc)
    levels_now += mkt.equal_levels(st.get("swings") or [], atr_now)
    lg_ = st.get("leg")
    bias_ = st.get("bias")
    ctx_now = {
        "levels": levels_now,
        "nearest": mkt.nearest(levels_now, price_now),
        "regime": mkt.regime(bars),
        "zone": (
            mkt.zone_of("buy" if bias_ == "bullish" else "sell", lg_["retrace"])
            if bias_ in ("bullish", "bearish")
            and lg_
            and lg_.get("retrace") is not None
            else None
        ),
        "session": session_of(t_b, bs),
        "price": price_now,
        "atr": round(atr_now, 4),
    }
    rep["points"] += mkt.describe(ctx_now, price_now, atr_now, symbol)
    st.update(tf=tf, n=n)
    return {
        "context": ctx_now,
        "summary": entry_summary(entries),
        "early": early_summary(entries),
        "symbol": symbol,
        "tf": tf,
        "n": n,
        "as_of": as_of,
        "offset_h": off / 3600,
        "age_s": t_b - rows[0][0],
        "bars": [dict(b, idx=first + k) for k, b in enumerate(bars[first:])],
        "forming": forming,
        "structure": st,
        "entries": entries,
        "candidates": cands,
        "bias_bar": bias_bar,
        "report": rep,
        "htf": htf_now,
    }


@app.get("/api/market", dependencies=[Depends(require_auth)])
def market(
    at: int | None = None,
    tf: int | None = None,
    n: int | None = None,
    symbol: str | None = None,
):
    conn = db_connect()
    try:
        cfg, as_of = sim_cfg(), at or int(time.time())
        v = market_view(conn, cfg, as_of, tf, n, symbol, with_candidates=True)
        try:
            v["plans"] = _live_plans(conn, cfg, v, as_of + boff(cfg, as_of))
        except Exception as ex:  # the chart still works without the live plans
            blog(f"Live plans failed: {ex}", "warn")
            v["plans"] = []
        return v
    finally:
        conn.close()


@app.get("/api/report/mapped", dependencies=[Depends(require_auth)])
def mapped_report(profile: str = "main", days: int = 14, fmt: str = "json"):
    """History replay: map every entry the strategy would have found over the last `days` days on both pairs and play each
    one out on the real M5 candles under the strategy's own rules (the confirmation watch, spread, stop first, its ladder, breakeven and trailing).
    This is a look back at what the rules would have done, NOT a forecast: the rules were shaped on this same history.
    """
    cfg = sim_cfg()
    P = {
        "tf": int(float(cfg["struct_tf"])),
        "label": "Trading line",
        "about": "Setups mapped by the engine, entered only after the M5 structure-shift confirmation, with three orders (1R, the previous extreme, a runner), breakeven at 1R and then trailing",
    }
    days = max(1, min(int(days), 90))
    bs = cfg["broker_offset_h"]
    per_bar = 1440 // P["tf"]
    conn = db_connect()
    allx, by_sym, trades = [], {}, []
    try:
        for sym in SYMBOLS:
            try:
                v = market_view(
                    conn, cfg, int(time.time()), P["tf"], None, sym,
                    rows_limit=days * 288 + 3000, show=days * per_bar,
                )  # fmt: skip
            except HTTPException:
                continue
            by_sym[sym] = {
                "label": SYMBOLS[sym]["label"],
                **entry_summary(v["entries"]),
            }
            allx += v["entries"]
            for e in v["entries"]:
                trades.append(
                    {
                        "symbol": sym,
                        "time": clockmod.to_utc(bs, e["t"] + P["tf"] * 60),
                        "side": e["side"],
                        "entry": round(e["entry"], 2),
                        "stop": round(e["remap"]["sl"], 2) if e.get("remap") else None,
                        "entered_at": round(e["remap"]["fill_price"], 2) if e.get("remap") else None,
                        "ladder_r": e.get("ladder") or [],
                        "session": (e.get("context") or {}).get("session"),
                        "zone": (e.get("context") or {}).get("zone"),
                        "room_r": (e.get("context") or {}).get("room_r"),
                        "regime": ((e.get("context") or {}).get("regime") or {}).get(
                            "trend"
                        ),
                        "htf_bias_ok": not e.get("blocked"),
                        "filtered_why": e.get("blocked_why"),
                        "result": e.get("result"),
                        "r": e.get("r"),
                        "early_n": (e.get("early") or {}).get("n"),
                        "early_r": (e.get("early") or {}).get("net_r"),
                    }
                )
    finally:
        conn.close()
    trades.sort(key=lambda x: x["time"])
    if fmt == "csv":
        import csv
        import io

        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(
            [
                "time_utc",
                "symbol",
                "side",
                "entry",
                "stop",
                "ladder_r",
                "session",
                "zone",
                "room_r",
                "regime",
                "htf_bias_ok",
                "filtered_why",
                "result",
                "r_per_order",
            ]
        )
        for t in trades:
            w.writerow([time.strftime("%Y-%m-%d %H:%M", time.gmtime(t["time"])), t["symbol"], t["side"], t["entry"], t["stop"],
                        " ".join(f"{x:g}" for x in t["ladder_r"]), t["session"], t["zone"] or "", "" if t["room_r"] is None else t["room_r"], t["regime"] or "", t["htf_bias_ok"], t["filtered_why"] or "", t["result"], "" if t["r"] is None else t["r"]])  # fmt: skip
        return Response(out.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="goldsync_{profile}_replay.csv"'})  # fmt: skip
    return {
        "profile": profile,
        "label": P["label"],
        "about": P["about"],
        "days": days,
        "total": entry_summary(allx),
        "early": early_summary(allx),
        "by_symbol": by_sym,
        "trades": trades[-300:],
    }


def _mapped_rows(conn, profile, symbol, tf, bias, days, limit=None) -> list[dict]:
    """Recorded mapped entries as dicts, newest first. `bias`: all | passing (passed the H4 trend and room filters) | filtered."""
    q, a = "SELECT * FROM mapped WHERE 1=1", []
    if profile is not None:
        q += " AND profile=?"
        a.append("" if profile == "main" else profile)
    if symbol:
        q += " AND symbol=?"
        a.append(symbol)
    if tf:
        q += " AND tf=?"
        a.append(int(tf))
    if bias == "passing":
        q += " AND blocked=0"
    elif bias == "filtered":
        q += " AND blocked=1"
    if days:
        q += " AND entry_t>=?"
        a.append(int(time.time()) - int(days) * 86400)
    q += " ORDER BY entry_t DESC, id DESC" + (f" LIMIT {int(limit)}" if limit else "")
    cur = conn.execute(q, a)
    cols = [c[0] for c in cur.description]
    bs = broker_setting()
    out = []
    for r in cur.fetchall():
        d = dict(zip(cols, r))
        try:
            d["context"] = json.loads(d.pop("context_json") or "null") or {}
        except ValueError:
            d["context"] = {}
        d["ladder"] = json.loads(d["ladder"] or "null") or []
        try:
            d["early"] = json.loads(d.pop("early_json") or "null")
        except ValueError:
            d["early"] = None
        d["side"] = "buy" if d["dir"] == "Reversal Up" else "sell"
        d["blocked"] = bool(d["blocked"])
        d["final"] = bool(d["final"])
        d["label"] = SYMBOLS.get(d["symbol"], {}).get("label", d["symbol"])
        d["time"] = clockmod.to_utc(
            bs, d["entry_t"] + d["tf"] * 60
        )  # UTC epoch of the entry candle's close
        d["time_b"] = d["entry_t"] + d["tf"] * 60  # the same moment on the broker's (MT5's) clock, for display
        d["save_at"] = d["time"] + 20
        out.append(d)
    return out


def _mapped_diagnosis(rows: list[dict]) -> dict:
    """Where the results come from, using only entries that passed the bias and have settled. The excursion numbers are
    from M5 candles, so they are approximate. These are counts, not causes: they show where to look.
    """
    done = [
        r
        for r in rows
        if not r["blocked"]
        and r["result"] in ("win", "loss", "be")
        and r["mfe_r"] is not None
    ]
    lose = [r for r in done if r["result"] == "loss"]
    win = [r for r in done if r["result"] == "win"]
    avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
    flt = [r for r in rows if r["blocked"] and r["result"] in ("win", "loss", "be")]
    d = {
        "settled": len(done),
        "losers": len(lose),
        "losers_ran_1r": sum(1 for r in lose if r["mfe_r"] >= 1.0),
        "losers_half_to_1r": sum(1 for r in lose if 0.5 <= r["mfe_r"] < 1.0),
        "losers_never_worked": sum(1 for r in lose if r["mfe_r"] < 0.25),
        "avg_mfe_losers": avg([r["mfe_r"] for r in lose]),
        "avg_mfe_winners": avg([r["mfe_r"] for r in win]),
        "avg_r_winners": avg([r["r"] for r in win]),
        "avg_mae_winners": avg([r["mae_r"] for r in win]),
        "filtered_avg_r": avg([r["r"] for r in flt]),
        "filtered_n": len(flt),
        "passing_avg_r": avg([r["r"] for r in done]),
    }
    notes = []
    if lose:
        notes.append(
            f"Of {len(lose)} losers, {d['losers_never_worked']} never went 0.25R in favour (the entry was wrong from the start), "
            f"{d['losers_half_to_1r']} reached 0.5R to 1R and {d['losers_ran_1r']} reached 1R or more before the stop."
        )
    if win and d["avg_mfe_winners"]:
        notes.append(
            f"Winners ran {d['avg_mfe_winners']}R at best and paid {d['avg_r_winners']}R on average, "
            f"after sitting {d['avg_mae_winners']}R against the entry at the worst."
        )
    if flt and d["passing_avg_r"] is not None and d["filtered_avg_r"] is not None:
        notes.append(
            f"Passed the filters (H4 trend agrees, enough room): {d['passing_avg_r']}R per entry ({len(done)}). Filtered out: {d['filtered_avg_r']}R ({len(flt)})."
        )
    d["notes"] = notes
    return d


@app.get("/api/records/mapped", dependencies=[Depends(require_auth)])
def mapped_records(
    profile: str | None = None, symbol: str | None = None, tf: int | None = None,
    bias: str = "all", days: int = 30, limit: int = 300,
):  # fmt: skip
    """Every entry the engine mapped, with how it was simulated, so results can be compared and the problem found."""
    days, limit = max(1, min(days, 365)), max(1, min(limit, 2000))
    conn = db_connect()
    try:
        rows = _mapped_rows(conn, profile, symbol, tf, bias, days)
        lines = [
            {"profile": r[0], "tf": r[1], "n": r[2], "label": f"M{r[1]} trading line"}
            for r in conn.execute("SELECT profile, tf, COUNT(*) FROM mapped GROUP BY profile, tf ORDER BY profile DESC, tf")
        ]  # fmt: skip
        for r in rows:
            r["sim_ready"] = True
        first = conn.execute("SELECT MIN(first_seen), COUNT(*) FROM mapped").fetchone()
    finally:
        conn.close()
    entries = [
        {
            "result": r["result"],
            "r": r["r"],
            "blocked": r["blocked"],
            "context": r["context"],
        }
        for r in rows
    ]
    return {
        "early": early_summary(rows),
        "lines": lines,
        "recording_since": first[0],
        "total_recorded": first[1],
        "summary": entry_summary(entries),
        "diagnosis": _mapped_diagnosis(rows),
        "rows": [
            {k: v for k, v in r.items() if k not in ("dir",)} for r in rows[:limit]
        ],
        "shown": min(len(rows), limit),
        "matching": len(rows),
    }


@app.get("/api/records/mapped/export", dependencies=[Depends(require_auth)])
def mapped_export(
    profile: str | None = None,
    symbol: str | None = None,
    tf: int | None = None,
    bias: str = "all",
    days: int = 365,
):
    conn = db_connect()
    try:
        rows = _mapped_rows(conn, profile, symbol, tf, bias, max(1, min(days, 365)))
    finally:
        conn.close()
    import csv
    import io

    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["entry_time_utc", "symbol", "line", "tf", "trigger", "side", "mapped_entry", "mapped_stop_reference", "ladder_r", "htf_bias_ok", "filtered_why",
                "session", "zone", "room_r", "regime", "result", "r", "mfe_r", "mae_r", "fill_price", "exit_time_utc", "exit_price",
                "engine_result", "engine_r", "source", "version", "settled", "early_hints", "early_net_r"])  # fmt: skip
    ts = lambda t: (
        "" if not t else time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))
    )  # noqa: E731
    bs = broker_setting()
    for r in rows:
        c = r["context"]
        w.writerow([ts(r["time"]), r["symbol"], r["profile"] or "main", r["tf"], r["trigger"], r["side"], r["entry"], r["sl"],
                    " ".join(f"{x:g}" for x in r["ladder"]), not r["blocked"], r["blocked_why"] or "", c.get("session", ""),
                    c.get("zone", ""), "" if c.get("room_r") is None else c["room_r"], (c.get("regime") or {}).get("trend", ""),
                    r["result"], "" if r["r"] is None else r["r"], "" if r["mfe_r"] is None else r["mfe_r"],
                    "" if r["mae_r"] is None else r["mae_r"], r["fill_price"] or "", ts(r["exit_time"] and clockmod.to_utc(bs, r["exit_time"])),
                    r["exit_price"] or "", r["engine_result"] or "", "" if r["engine_r"] is None else r["engine_r"], r["source"],
                    r["version"], r["final"], "" if r.get("early_n") is None else r["early_n"],
                    "" if r.get("early_r") is None else r["early_r"]])  # fmt: skip
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="goldsync_mapped_records.csv"'})  # fmt: skip


class BackfillBody(BaseModel):
    profile: str = "main"  # kept for older clients: there is only the trading line now
    days: int = 30


@app.post("/api/records/mapped/backfill", dependencies=[Depends(require_auth)])
def mapped_backfill(body: BackfillBody):
    """Map and simulate the last N days on both pairs and record every entry (marked source "replay"). Entries already
    recorded keep their original record, and settled outcomes never change."""
    days = max(1, min(int(body.days), 90))
    cfg = sim_cfg()
    conn = db_connect()
    added, per = 0, {}
    try:
        for sym in SYMBOLS:
            tfx = int(float(cfg["struct_tf"]))
            try:
                v = market_view(
                    conn,
                    cfg,
                    int(time.time()),
                    tfx,
                    None,
                    sym,
                    rows_limit=days * 288 + 3000,
                    show=days * (1440 // tfx),
                )
            except HTTPException:
                continue
            n = record_mapped(conn, v, source="replay")
            per[SYMBOLS[sym]["label"]] = {"mapped": len(v["entries"]), "new": n}
            added += n
    finally:
        conn.close()
    return {"added": added, "days": days, "by_symbol": per}


NATIVE_TF = {
    15: "15",
    30: "30",
    60: "16385",
}  # how the EA labels MT5's own M15 / M30 / H1 bars


@app.get("/api/parity", dependencies=[Depends(require_auth)])
def parity(symbol: str | None = None, tf: int = 15, count: int = 400):
    """Is the chart the same as MT5's? Compares the candles the site builds from M5 bars with the candles MT5
    itself reported for the same timeframe (stored by the EA), on the most recent `count` candles.
    """
    symbol = pick_symbol(symbol)
    if tf not in NATIVE_TF:
        raise HTTPException(
            422, "Parity is checked on M15, M30 and H1 (M5 is the source data)"
        )
    conn = db_connect()
    try:
        nat = conn.execute(
            "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe=? ORDER BY time DESC LIMIT ?",
            (symbol, NATIVE_TF[tf], max(10, min(count, 2000))),
        ).fetchall()[::-1]
        if not nat:
            return {
                "symbol": symbol,
                "tf": tf,
                "checked": 0,
                "note": "MT5 has not reported its own candles for this timeframe yet",
            }
        t0 = nat[0][0] - tf * 60
        m5 = [
            dict(zip(("time", "open", "high", "low", "close"), r))
            for r in conn.execute(
                "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' AND time>=? ORDER BY time",
                (symbol, t0),
            )
        ]
        site = {b["time"]: b for b in agg_bars(m5, tf)}
        tick = SYMBOLS[symbol]["point"] * 2
        bad, missing = [], 0
        for t, o, h, lo, c in nat:
            s = site.get(t)
            if not s:
                missing += 1
            elif (
                max(
                    abs(s["open"] - o),
                    abs(s["high"] - h),
                    abs(s["low"] - lo),
                    abs(s["close"] - c),
                )
                > tick
            ):
                bad.append(
                    {
                        "time": t,
                        "mt5": [o, h, lo, c],
                        "site": [s["open"], s["high"], s["low"], s["close"]],
                    }
                )
        return {
            "symbol": symbol,
            "tf": tf,
            "checked": len(nat),
            "matching": len(nat) - len(bad) - missing,
            "different": bad[:5],
            "n_different": len(bad),
            "missing_on_site": missing,
            "first": nat[0][0],
            "last_mt5": nat[-1][0],
            "last_site": max(site) if site else None,
        }
    finally:
        conn.close()


class SaveSignal(BaseModel):
    entry_t: int  # broker-time open of the entry candle (from /api/market)
    at: int | None = None
    tf: int | None = None
    n: int | None = None
    symbol: str | None = None


@app.post("/api/signals/save", dependencies=[Depends(require_auth)])
def save_signal(body: SaveSignal):
    """Record a mapped entry as a permanent signal (append-only). Saving the same entry twice returns the first record."""
    cfg, tf, n = sim_cfg(), body.tf, body.n
    conn = db_connect()
    try:
        v = market_view(conn, cfg, body.at or int(time.time()), tf, n, body.symbol)
        e = next((x for x in v["entries"] if x["t"] == body.entry_t), None)
        if not e:
            raise HTTPException(404, "That entry is not in the current analysis window")
        sid, existing = _store_signal(conn, v, e)
        return {"id": sid, "existing": existing}
    finally:
        conn.close()


def _store_signal(conn, v: dict, e: dict) -> tuple[int, bool]:
    """Write a mapped entry to the append-only analyses table. Returns (id, already_existed)."""
    created = (
        e["t"] + v["tf"] * 60 - int(v["offset_h"] * 3600)
    )  # entry candle CLOSE, UTC
    for i, sig, rj in conn.execute(
        "SELECT id, signal, result_json FROM analyses WHERE created_at=?", (created,)
    ).fetchall():
        old = json.loads(rj)
        if (
            sig == e["dir"]
            and abs(old.get("level", 0) - e["entry"]) < 1e-6
            and (old.get("symbol") or DEFAULT_SYMBOL) == v["symbol"]
            and old.get("tf") in (None, v["tf"])
            and (old.get("trigger") or "ext") == (e.get("trigger") or "ext")
        ):
            return i, True
    st = {
        k: v["structure"][k]
        for k in (
            "bias",
            "phase",
            "protected",
            "shift",
            "swings",
            "events",
            "leg",
            "tf",
            "n",
        )
    }
    how = "lower high" if e["side"] == "sell" else "higher low"
    setup = f"{'Shift' if e['type'] == 'shift' else 'Trend continuation'} {e['side']} on a {how}"
    result = {
        "signal": e["dir"],
        "symbol": v["symbol"],
        "level": e["entry"],
        "sl": e["sl"],
        "tp": e["tp"],
        "tps_r": e.get(
            "ladder"
        ),  # per-signal take-profit ladder in R (every entry carries its own); None = the bot's own ladder
        "type": e["type"],
        "trigger": e.get("trigger", "ext"),
        "version": STRATEGY_VERSION,
        "htf_view": e.get("htf"),
        "setup": setup,
        "tf": v["tf"],
        "structure": st,
        "entry": e,
        "report": v["report"],
        "context": e.get("context"),
        "htf_now": v["htf"],
    }
    cur = conn.execute(
        "INSERT INTO analyses (created_at, result_json, signal) VALUES (?,?,?)",
        (created, json.dumps(result), e["dir"]),
    )
    conn.commit()
    return cur.lastrowid, False


@app.get("/api/symbols", dependencies=[Depends(require_auth)])
def symbols():
    conn = db_connect()
    now = int(time.time())
    out = []
    for sym, meta in SYMBOLS.items():
        r = conn.execute(
            "SELECT time, close FROM bars WHERE symbol=? AND timeframe='5' ORDER BY time DESC LIMIT 1",
            (sym,),
        ).fetchone()
        out.append(
            {
                "symbol": sym,
                **meta,
                "price": r[1] if r else None,
                "age_s": (
                    (now + boff() - r[0])
                    if r
                    else None
                ),
            }
        )
    conn.close()
    return out


@app.get("/api/analyses", dependencies=[Depends(require_auth)])
def list_analyses():
    conn = db_connect()
    rows = conn.execute(
        """SELECT a.id, a.created_at, a.signal, a.result_json, t.outcome, t.r
           FROM analyses a LEFT JOIN trades t ON t.analysis_id = a.id ORDER BY a.id DESC"""
    ).fetchall()
    conn.close()
    bs = broker_setting()
    return [
        {
            "id": i,
            "created_at": t,
            "created_b": clockmod.to_broker(bs, t),  # the same moment on the broker's (MT5's) clock, for display
            "signal": sg,
            "result": json.loads(rj),
            "outcome": oc,
            "r": r,
        }
        for i, t, sg, rj, oc, r in rows
    ]


# ---------------------------------------------------------------- simulation

RUNNER_R = 50.0  # the simulator's name for "no take-profit"
SIM_DEFAULTS = {
    "broker_offset_h": "auto",  # "auto" = the broker's EET/EEST clock (UTC+2 winter, UTC+3 summer, see clock.py) or a fixed number of hours
    "sim_symbol": "BTCUSD.m",
    "sim_point": "0.01",
    "sim_atr_mult": "1.0",
    **strategy.STRATEGY_CFG,  # the strategy itself is fixed (strategy.py), never a setting
}


def manage_args(cfg: dict) -> dict:
    """Stop-management settings as the simulator's arguments (None = that step is off)."""
    f = lambda k: float(cfg[k]) or None  # noqa: E731
    return {
        "be_r": f("manage_be_r"),
        "trail_start_r": f("manage_trail_start_r"),
        "trail_r": f("manage_trail_r"),
    }


def sim_tps(own: list[float] | None = None) -> list[float] | None:
    """The take-profit ladder for the simulator: the signal's own or else the bot's.
    A level of 0 means a runner (no target)."""
    t = [RUNNER_R if x == 0 else x for x in (own or bot_cfg()["tps"])]
    return t or None


def sim_cfg() -> dict:
    """The settings, with the strategy's own rules always applied over anything stored in the database."""
    return {**{k: get_setting(k) or v for k, v in SIM_DEFAULTS.items()}, **strategy.STRATEGY_CFG}


class SimCfg(BaseModel):
    broker_offset_h: str  # "auto" (the broker's EET/EEST clock) or a fixed number of hours; it describes the broker, not the strategy


@app.get("/api/settings/sim", dependencies=[Depends(require_auth)])
def read_sim_cfg():
    return {
        **sim_cfg(),
        "broker_offset_now_h": boff() / 3600,  # what the clock is right now (the automatic rule gives 2 in winter, 3 in summer)
        "strategy_version": STRATEGY_VERSION,
        "watch": {**watchmod.WATCH_RULES, "version": watchmod.WATCH_VERSION},
    }


@app.post("/api/settings/sim", dependencies=[Depends(require_auth)])
def write_sim_cfg(c: SimCfg):
    v = c.broker_offset_h.strip().lower()
    if v != "auto":
        try:
            ok = -14 <= float(v) <= 14
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(422, "The broker clock is 'auto' or a fixed offset between -14 and 14 hours")
        v = str(float(v))
    set_setting("broker_offset_h", v)
    return read_sim_cfg()


def _imm_summary(r: dict) -> dict:
    """The few numbers that say how the same signal played out when it was entered at once (kept next to the confirmed
    result so the two entry methods can always be compared)."""
    return {
        k: r.get(k)
        for k in (
            "status",
            "outcome",
            "r",
            "total_r",
            "entry",
            "fill_time",
            "exit_time",
            "exit_price",
        )
    }


def _simulate_analysis(conn, a) -> dict:
    """Replay one saved signal on the stored M5 candles with THE strategy (strategy.py): the setup is watched for a
    confirmation and the trade starts on the candle after it. Nothing is stored here. A trade that is still running comes
    back with the candle that is forming right now (display only).
    """
    analysis = json.loads(a["result_json"])
    cfg = sim_cfg()
    sym = analysis.get("symbol") or DEFAULT_SYMBOL
    # The strategy: the setup is mapped (no stop yet), the confirmation is waited for, and only then is there a trade, with its own stop.
    # Nothing is simulated at the mapped entry. Only an old signal that did not keep what the watch needs falls back to the classic run.
    entry_model = "confirmed"
    res = _confirmed_result(conn, cfg, sym, analysis)
    if res is None:  # never a fallback to "entered at the mapped price with the mapped stop": that is not the strategy
        raise HTTPException(
            422,
            "This saved signal was made before the strategy waited for a confirmation and does not hold what the replay needs. "
            "Open Analysis and press Simulate on the setup again.",
        )
    res.update(
        analysis_id=a["id"],
        setup=analysis.get("setup"),
        context=analysis.get("context") or entry_context(conn, cfg, a["id"], analysis),
        structure=analysis.get("structure"),
        symbol=sym,
        tf=analysis.get("tf"),
        locked=False,
        filtered=(analysis.get("entry") or {}).get("blocked_why") if (analysis.get("entry") or {}).get("blocked") else None,
        entry_model=entry_model,
        params={
            "atr_mult": cfg["sim_atr_mult"],
            "rr": cfg["sim_rr"],
            "mode": "limit",
            "tps": analysis.get("tps_r") or bot_cfg()["tps"],
            **manage_args(cfg),
        },
    )
    try:
        res["early"] = _early_for_analysis(conn, cfg, sym, analysis, int(time.time()) + boff(cfg))
    except Exception as ex:  # a tracked-only extra must never break the simulation itself
        blog(f"Early read error (saved signal): {type(ex).__name__}: {ex}", "error")
    if res["status"] not in ("closed", "no_fill"):
        # a trade that is still running: show the candle that is forming right now (display only, the result
        # above is decided on closed candles only, so a candle that has not finished can never close a trade)
        now_b = int(time.time()) + boff(cfg)
        fr = conn.execute(
            "SELECT time, open, high, low, close, spread FROM bars WHERE symbol=? AND timeframe='5' AND time>? AND time<=? ORDER BY time DESC LIMIT 1",
            (sym, now_b - 300, now_b),
        ).fetchone()
        if fr and res.get("bars"):
            res["forming"] = {
                **dict(fr),
                "idx": res["bars"][-1]["idx"] + 1,
                "forming": True,
            }
        res["as_of"] = int(time.time())
    return res


@app.post("/api/simulate/{analysis_id}", dependencies=[Depends(require_auth)])
def run_simulation(analysis_id: int):
    conn = db_connect()
    conn.row_factory = sqlite3.Row
    a = conn.execute("SELECT * FROM analyses WHERE id=?", (analysis_id,)).fetchone()
    if not a:
        conn.close()
        raise HTTPException(404, "Analysis not found")
    locked = conn.execute(
        "SELECT result_json FROM trades WHERE analysis_id=?", (analysis_id,)
    ).fetchone()
    if (
        locked
    ):  # audit view: the outcome is never recomputed here; only derived labels are added when missing
        out = json.loads(locked["result_json"])
        an_ = json.loads(a["result_json"])
        out.setdefault("setup", an_.get("setup"))
        out.setdefault("structure", an_.get("structure"))
        pl = out.get("plan") or {}
        if out.get("watch") and ("signal_t" not in pl or ((pl.get("confirm") or {}) and "grade" not in pl["confirm"])):
            out["plan"] = _plan_for_saved(conn, an_, out) or (pl if "signal_t" in pl else None)  # display only; the record is not changed
        if not out.get("context"):
            out["context"] = an_.get("context") or entry_context(
                conn, sim_cfg(), analysis_id, an_
            )
        conn.close()
        return {**out, "locked": True}
    if not a["signal"]:
        conn.close()
        raise HTTPException(
            422, "This analysis produced no signal - nothing to simulate"
        )
    try:
        res = _simulate_analysis(conn, a)
        if res["status"] in ("closed", "no_fill"):
            conn.execute(
                "INSERT OR IGNORE INTO trades (analysis_id, closed_at, outcome, r, result_json) VALUES (?,?,?,?,?)",
                (
                    analysis_id,
                    int(time.time()),
                    res["outcome"],
                    res["r"],
                    json.dumps(res),
                ),
            )
            conn.commit()
            res["locked"] = True
    finally:
        conn.close()
    return res


_RECONFIRM_TRY: dict[int, float] = {}


def reconfirm_saved(limit: int | None = None, force: bool = False) -> dict:
    """Bring the SAVED simulations onto the confirmation entry. Each one is replayed again with the confirmation watch and
    its row is replaced by the confirmed result. The result it had before (entered at once) is kept inside the new record
    under "original", so nothing is lost and the two can always be compared. Rows that are already confirmed, and signals
    whose watch has not finished yet, are left alone. Real bot orders are never touched (they are a different table).
    """
    conn = db_connect()
    conn.row_factory = sqlite3.Row
    out = {
        "updated": 0,
        "pending": 0,
        "skipped": 0,
        "before_r": 0.0,
        "after_r": 0.0,
        "moved_to_nofill": 0,
    }
    try:
        rows = conn.execute(
            "SELECT analysis_id, result_json, r FROM trades "
            "WHERE COALESCE(json_extract(result_json, '$.entry_model'), 'immediate') != 'confirmed' "
            "OR COALESCE(json_extract(result_json, '$.watch.version'), '') != ? ORDER BY analysis_id",
            (watchmod.WATCH_VERSION,),
        ).fetchall()
        now = time.time()
        for row in rows:
            aid = row["analysis_id"]
            if not force and now - _RECONFIRM_TRY.get(aid, 0) < 300:
                continue
            _RECONFIRM_TRY[aid] = now
            a = conn.execute("SELECT * FROM analyses WHERE id=?", (aid,)).fetchone()
            if not a or not a["signal"]:
                continue
            try:
                new = _simulate_analysis(conn, a)
            except HTTPException:
                out["skipped"] += 1
                continue
            if new.get("entry_model") != "confirmed":
                out[
                    "skipped"
                ] += 1  # an old signal that did not keep the data the watch needs
                continue
            if new["status"] not in ("closed", "no_fill"):
                out["pending"] += 1
                continue
            old = json.loads(row["result_json"])
            if old.get("entry_model") == "confirmed":
                # made under older watch rules: keep the very first result (entered at once) and note the earlier ones
                new["original"] = old.get("original") or old.get("immediate") or _imm_summary(old)
                new["earlier"] = (old.get("earlier") or []) + [
                    {"watch": (old.get("watch") or {}).get("version"), "outcome": old.get("outcome"), "r": old.get("r")}
                ]
            else:
                new["original"] = _imm_summary(old)
            new["reconfirmed_at"] = int(time.time())
            new["locked"] = True
            conn.execute(
                "UPDATE trades SET outcome=?, r=?, result_json=? WHERE analysis_id=?",
                (new["outcome"], new["r"], json.dumps(new), aid),
            )
            conn.commit()
            out["updated"] += 1
            out["before_r"] += (
                0.0 if old.get("outcome") == "No Fill" else float(old.get("r") or 0)
            )
            out["after_r"] += (
                0.0 if new["outcome"] == "No Fill" else float(new["r"] or 0)
            )
            out["moved_to_nofill"] += (
                1
                if new["outcome"] == "No Fill" and old.get("outcome") != "No Fill"
                else 0
            )
            if limit and out["updated"] >= limit:
                break
    finally:
        conn.close()
    out["before_r"], out["after_r"] = round(out["before_r"], 2), round(
        out["after_r"], 2
    )
    return out


@app.post("/api/records/simulations/reconfirm", dependencies=[Depends(require_auth)])
def reconfirm_endpoint():
    """Re-run every saved simulation with the confirmation entry (see reconfirm_saved)."""
    r = reconfirm_saved(force=True)
    blog(
        f"Saved simulations moved to the confirmation entry: {r['updated']} updated "
        f"({r['before_r']:+.2f}R entered at once, {r['after_r']:+.2f}R after confirmation), {r['pending']} still watching",
        "info",
    )
    return r


# ---------------------------------------------------------------- dashboard


_CTX_CACHE: dict[int, dict | None] = {}


def entry_context(conn, cfg: dict, aid: int, j: dict) -> dict | None:
    """Context for a saved signal that predates context saving, rebuilt from the same bars. The stored
    record is not modified; the result is cached because it can never change."""
    if aid in _CTX_CACHE:
        return _CTX_CACHE[aid]
    e, ctx = j.get("entry"), None
    if e and j.get("tf"):
        tf = int(j["tf"])
        close_b = e["t"] + tf * 60
        sym = j.get("symbol") or DEFAULT_SYMBOL
        crypto = SYMBOLS.get(sym, SYMBOLS[DEFAULT_SYMBOL])["crypto"]
        rows = conn.execute(
            "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' AND time<=? ORDER BY time DESC LIMIT 4000",
            (sym, close_b - 300),
        ).fetchall()
        m5 = [dict(zip(("time", "open", "high", "low", "close"), r)) for r in rows][
            ::-1
        ]
        times = [b["time"] for b in m5]
        h4 = h4_series(conn, sym, cfg["broker_offset_h"])
        htf = {
            HTF_NAMES[t]: htf_bias(m5, times, close_b - 300, t, crypto, h4)
            for t in HTF_CHIPS
            if t > tf
        }
        ctx = {
            "htf": htf,
            "htf_tag": htf_tag(e["side"], tf, htf),
            "session": session_of(close_b, cfg["broker_offset_h"]),
        }
    _CTX_CACHE[aid] = ctx
    return ctx


@app.get("/api/dashboard", dependencies=[Depends(require_auth)])
def dashboard():
    conn = db_connect()
    an = conn.execute(
        "SELECT id, created_at, signal, result_json FROM analyses ORDER BY id DESC"
    ).fetchall()
    tr = conn.execute(
        "SELECT analysis_id, outcome, r FROM trades ORDER BY id"
    ).fetchall()
    conn.close()
    rs = [r for _, o, r in tr if o != "No Fill"]  # unfilled orders are not trades
    kind_of = {}
    for i_, _, _, rj_ in an:
        k_ = json.loads(rj_)
        kind_of[i_] = (
            k_.get("type") or "legacy"
        )  # 'shift' / 'continuation'; older Barchart analyses = legacy
    by_k: dict[str, list[float]] = {}
    for aid, o, r in tr:
        if o != "No Fill":
            by_k.setdefault(kind_of.get(aid, "legacy"), []).append(r)

    def grp(d):
        return {
            k: {
                "trades": len(v),
                "wins": sum(1 for x in v if x > 0),
                "avg_r": round(sum(v) / len(v), 2),
            }
            for k, v in d.items()
        }

    by_type = grp(by_k)
    by_h: dict[str, list[float]] = {}
    by_s: dict[str, list[float]] = {}
    cfg_ = sim_cfg()
    ctx_conn = db_connect()
    ctx_of = {}
    for i_, _, _, rj_ in an:
        j_ = json.loads(rj_)
        ctx_of[i_] = j_.get("context") or entry_context(ctx_conn, cfg_, i_, j_) or {}
    ctx_conn.close()
    for aid, o, r in tr:
        if o == "No Fill" or aid not in ctx_of or not ctx_of[aid]:
            continue
        by_h.setdefault(ctx_of[aid].get("htf_tag", "unknown"), []).append(r)
        by_s.setdefault(ctx_of[aid].get("session", "unknown"), []).append(r)
    no_fills = sum(1 for _, o, _ in tr if o == "No Fill")
    curve, tot = [], 0.0
    for r in rs:
        tot += r
        curve.append(round(tot, 2))
    last = None
    if an:
        i, t, sg, rj = an[0]
        j = json.loads(rj)
        last = {
            "id": i,
            "created_at": t,
            "signal": sg,
            "level": j.get("level"),
            "setup": j.get("setup"),
            "sl": j.get("sl"),
            "tp": j.get("tp"),
        }
    return {
        "analyses": len(an),
        "signals": sum(1 for a in an if a[2]),
        "trades": len(rs),
        "wins": sum(1 for r in rs if r > 0),
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
        "total_r": round(tot, 2),
        "curve": curve,
        "last": last,
        "no_fills": no_fills,
        "by_type": by_type,
        "by_htf": grp(by_h),
        "by_session": grp(by_s),
        "pending": sum(1 for a in an if a[2]) - len(tr),
    }


# ---------------------------------------------------------------- trading bot
# The bot watches the analyzer and, while it is RUNNING, turns each new entry into up to 3 orders
# (same entry and stop, one take-profit per order). The MT5 EA is the only thing that talks to the broker:
# it polls /api/bot/heartbeat, receives PLACE / CANCEL lines and reports what the account really holds.
# Safety: the bot is always stopped when the server starts, live orders are OFF until the user turns them on
# (dry run just records and logs), and at most MAX_TRADES orders can be active at any moment.

import threading

MAX_TRADES = 3
ACTIVE = ("queued", "sent", "pending", "open", "cancel_req")
BOT_LOCK = threading.RLock()
LINK_FRESH_S = 45  # EA heartbeat newer than this = connected

BOT_DEFAULTS = {
    "bot_running": "0",
    "bot_live": "0",  # 0 = dry run (records and logs only), 1 = send real orders to MT5
    "bot_tps": "1,2,3",  # take-profit in R for each order of a signal; its length is the trades per signal
    "bot_symbols": "BTCUSD.m",
    "bot_lot_BTCUSD.m": "0.01",
    "bot_risk_usd": "",  # dollars you want to risk per trade, for the suggested lot shown on every confirmed setup ("" = off)
    "bot_contract_BTCUSD.m": "1",  # BTC in one lot (confirm in MT5: right-click the symbol in Market Watch, Specification)
    "bot_one_campaign": "1",  # 1 = no new signal while a trade on the same symbol and side is still active
}

def bot_cfg() -> dict:
    c = {k: get_setting(k) or v for k, v in BOT_DEFAULTS.items()}
    tps = [float(x) for x in c["bot_tps"].split(",") if x.strip()][:MAX_TRADES]
    return {
        "running": c["bot_running"] == "1",
        "live": c["bot_live"] == "1",
        "tps": tps,
        "symbols": [x for x in c["bot_symbols"].split(",") if x in SYMBOLS],
        "lots": {s: float(c[f"bot_lot_{s}"]) for s in SYMBOLS},
        "risk_usd": float(c["bot_risk_usd"]) if c["bot_risk_usd"] else None,
        "contracts": {s: float(c[f"bot_contract_{s}"]) for s in SYMBOLS},
        "max_trades": MAX_TRADES,
        "one_campaign": c["bot_one_campaign"] != "0",
    }


def blog(msg: str, level: str = "info"):
    conn = db_connect()
    conn.execute(
        "INSERT INTO bot_log (ts, level, msg) VALUES (?,?,?)",
        (int(time.time()), level, msg),
    )
    conn.execute("DELETE FROM bot_log WHERE id <= (SELECT MAX(id) FROM bot_log) - 600")
    conn.commit()
    conn.close()


def link_info() -> dict:
    raw = get_setting("mt5_link")
    j = json.loads(raw) if raw else {}
    age = int(time.time()) - j["last_seen"] if j.get("last_seen") else None
    now = int(time.time())
    return {
        **j,
        "age_s": age,
        "connected": age is not None and age < LINK_FRESH_S,
        "sym_age": {k: now - v for k, v in (j.get("symbols") or {}).items()},
    }


def active_count(conn) -> int:
    q = ",".join("?" * len(ACTIVE))
    return conn.execute(
        f"SELECT COUNT(*) FROM bot_orders WHERE status IN ({q})", ACTIVE
    ).fetchone()[0]


def queue_orders(conn, cfg: dict, signal_id: int, sym: str, e: dict, last_close: float):
    """Turn one analyzer entry into orders. Returns a short text for the log."""
    tps = e.get("ladder") or cfg["tps"]  # each signal carries its own ladder
    tps = tps[:MAX_TRADES]
    if not tps:
        return "no take-profit levels configured, skipped"
    entry, sl = e["entry"], e["sl"]
    risk = abs(entry - sl)
    sell = e["side"] == "sell"
    if (sell and last_close >= sl) or (not sell and last_close <= sl):
        return f"price {last_close:.2f} is already beyond the stop {sl:.2f}, skipped"
    targets = [x for x in tps if x > 0]  # 0 = runner, no take-profit
    if targets:
        first_tp = entry - min(targets) * risk if sell else entry + min(targets) * risk
        if (sell and last_close <= first_tp) or (not sell and last_close >= first_tp):
            return f"price {last_close:.2f} already reached the first target {first_tp:.2f}, skipped"
    live = cfg["live"]
    if live and cfg.get("one_campaign", True):
        q = ",".join("?" * len(ACTIVE))
        n_same = conn.execute(
            f"SELECT COUNT(*) FROM bot_orders WHERE symbol=? AND side=? AND status IN ({q})",
            (sym, e["side"], *ACTIVE),
        ).fetchone()[0]
        if n_same:
            return f"a {e['side']} campaign on {SYMBOLS[sym]['label']} is still running ({n_same} active orders), skipped"
    if live and active_count(conn) + len(tps) > MAX_TRADES:
        return f"{active_count(conn)} trades already active, limit is {MAX_TRADES}, skipped"
    now = int(time.time())
    for r in tps:
        tp = 0.0 if r == 0 else (entry - r * risk if sell else entry + r * risk)
        conn.execute(
            """INSERT INTO bot_orders (signal_id, symbol, side, volume, entry, sl, tp, tp_r, status, created_at, updated_at, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                signal_id,
                sym,
                e["side"],
                cfg["lots"][sym],
                entry,
                sl,
                tp,
                r,
                "queued" if live else "dry",
                now,
                now,
                None if live else "dry run: no order was sent",
            ),
        )
    conn.commit()
    mode = "queued for MT5" if live else "recorded (dry run, nothing sent to MT5)"
    return (
        f"{len(tps)} orders {mode}: {e['side'].upper()} {cfg['lots'][sym]} lot, entry {entry:.2f}, SL {sl:.2f}, TP "
        + " / ".join(
            (
                "runner"
                if r == 0
                else f"{(entry - r * risk if sell else entry + r * risk):.2f} ({r:g}R)"
            )
            for r in tps
        )
    )


_seen_bar: dict[str, int] = {}
_last_note: dict[str, str] = {}


def scan_symbol(sym: str, cfg: dict, record_only: bool = False):
    """Map the trading line of `sym` and record every entry. A fresh entry becomes a Telegram alert, a saved signal and a
    confirmation watch inside record_mapped (watch_start). No order exists yet: orders are created only when the watch
    confirms the setup (place_confirmed, from watch_tick). `record_only` is used while the bot is stopped."""
    conn = db_connect()
    try:
        label = SYMBOLS[sym]["label"]
        try:
            v = market_view(conn, sim_cfg(), int(time.time()), None, None, sym)
        except HTTPException as ex:
            msg = f"{label}: {ex.detail}"
            if _last_note.get(sym) != msg:
                _last_note[sym] = msg
                blog(msg, "warn")
            return
        if v["age_s"] > 25 * 60:
            msg = f"{label}: no fresh candles for {v['age_s'] // 60} min (market closed or EA not syncing), waiting"
            if _last_note.get(sym) != msg:
                _last_note[sym] = msg
                blog(msg, "warn")
            return
        _last_note.pop(sym, None)
        record_mapped(conn, v)
        if record_only:
            return
        last_bar = v["bars"][-1]["time"]
        new_bar = _seen_bar.get(sym) != last_bar
        _seen_bar[sym] = last_bar
        if new_bar:
            blog(f"{label} M{v['tf']}: {v['structure']['bias']} structure, {v['report']['entry_status']}")
    finally:
        conn.close()


def housekeeping(cfg: dict):
    """Cancel orders the EA never picked up, and pending orders that waited longer than the simulator would."""
    conn = db_connect()
    now = int(time.time())
    fill_s = int(float(sim_cfg()["sim_fill_bars"])) * 300
    for oid, st, sym, created in conn.execute(
        "SELECT id, status, symbol, created_at FROM bot_orders WHERE status IN ('queued','sent','pending')"
    ).fetchall():
        if st == "queued" and now - created > 120:
            conn.execute(
                "UPDATE bot_orders SET status='cancelled', note=?, updated_at=? WHERE id=?",
                (
                    "EA did not pick the order up in 2 minutes (is the EA attached, AutoTrading on and Allow_Live_Orders set?)",
                    now,
                    oid,
                ),
            )
            blog(f"Order #{oid} {sym} cancelled: EA did not pick it up in time", "warn")
        elif st == "pending" and now - created > fill_s:
            conn.execute(
                "UPDATE bot_orders SET status='cancel_req', note='limit not filled within the fill window', updated_at=? WHERE id=?",
                (now, oid),
            )
            blog(
                f"Order #{oid} {sym} not filled in {fill_s // 60} min, asking MT5 to cancel it",
                "warn",
            )
    conn.commit()
    conn.close()


def record_all(cfg: dict):
    """Map and record the trading line on both pairs, once per new M5 candle, without creating any order. Used while the
    bot is stopped: the records, the watch and the Telegram alerts carry on."""
    conn = db_connect()
    try:
        for sym in cfg["symbols"]:
            last5 = conn.execute("SELECT MAX(time) FROM bars WHERE symbol=? AND timeframe='5'", (sym,)).fetchone()[0]
            if _seen_m5.get(f"rec:{sym}") == last5:
                continue
            try:
                scan_symbol(sym, cfg, record_only=True)
            except Exception as ex:
                blog(f"Record error ({sym}): {ex}", "error")
            _seen_m5[f"rec:{sym}"] = last5
    finally:
        conn.close()


_SIM_TRY: dict[int, float] = {}
_stale_closes: set[int] = set()  # order ids whose mismatching closed deal was already reported
_seen_m5: dict[str, int] = {}  # newest M5 candle the recorder has already scanned, per symbol


def auto_simulate_signals(limit: int = 12):
    """Resolve saved signals that have no recorded outcome yet, so the forward test fills itself in. This is the same
    simulation the Simulate tab runs (closed candles only); a finished result is locked in the trades table.
    """
    conn = db_connect()
    now = int(time.time())
    ids = [
        r[0]
        for r in conn.execute(
            "SELECT a.id FROM analyses a LEFT JOIN trades t ON t.analysis_id=a.id "
            "WHERE t.id IS NULL AND a.signal IS NOT NULL AND a.created_at > ? ORDER BY a.id",
            (now - 21 * 86400,),
        ).fetchall()
    ]
    conn.close()
    done = 0
    for aid in ids:
        if now - _SIM_TRY.get(aid, 0) < 120:
            continue
        _SIM_TRY[aid] = now
        try:
            run_simulation(aid)
        except HTTPException:
            pass
        done += 1
        if done >= limit:
            break


# ---------------------------------------------------------------- confirmation watch and Telegram alerts
# A mapped setup is a place to look, not an entry. The moment the trading line maps one, an alert goes to Telegram and a
# watch starts on the next M5 candles (rules and reasons in watch.py). A confirmed setup IS the entry (strategy.py): the bot
# places its orders then, and Simulate and every record use the same entry. The at-once entry is kept only for comparison.


def _now_b() -> int:
    """Now on the broker's clock (candle times are broker time)."""
    return int(time.time()) + boff()


def tg_enabled() -> bool:
    return get_setting("tg_enabled") != "0"


def tg_alert(conn, mapped_id: int, kind: str, text: str, event_b: int) -> None:
    """Send one alert at most once per (setup, kind), in the background. Silent when Telegram is not set up, so adding the
    token later never replays old events. A late event (the server was down or busy) is still sent and says how late it is.
    """
    if not tg_enabled() or not notify.status()["configured"]:
        return
    age = _now_b() - event_b
    if age > watchmod.WATCH_LATE_S:
        text = f"\u23f1 <i>Late message: this happened {age // 60} min ago.</i>\n" + text
    now = int(time.time())
    cur = conn.execute(
        "INSERT OR IGNORE INTO alerts (mapped_id, kind, text, created, ts) VALUES (?,?,?,?,?)",
        (mapped_id, kind, text, now, now),
    )
    conn.commit()
    if cur.rowcount:
        threading.Thread(
            target=_deliver, args=(mapped_id, kind), daemon=True, name="telegram"
        ).start()


def _deliver(mapped_id: int, kind: str) -> None:
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT text FROM alerts WHERE mapped_id=? AND kind=?", (mapped_id, kind)
        ).fetchone()
        if not row:
            return
        ok, detail = notify.send(row[0])
        conn.execute(
            "UPDATE alerts SET ok=?, tries=tries+1, ts=?, detail=? WHERE mapped_id=? AND kind=?",
            (1 if ok else 0, int(time.time()), detail, mapped_id, kind),
        )
        conn.commit()
    finally:
        conn.close()
    blog(
        f"Telegram {kind} alert for setup #{mapped_id}: "
        + ("sent" if ok else f"FAILED, {detail}"),
        "info" if ok else "warn",
    )


def retry_alerts() -> None:
    """A message that failed (no internet for a minute) is tried again, up to 4 times within 15 minutes."""
    now = int(time.time())
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT mapped_id, kind FROM alerts WHERE ok=0 AND tries<4 AND ts<=? AND created>=?",
            (now - 60, now - 900),
        ).fetchall()
    finally:
        conn.close()
    for mid, kind in rows:
        threading.Thread(
            target=_deliver, args=(mid, kind), daemon=True, name="telegram"
        ).start()


def watch_start(conn, v: dict, e: dict, mapped_id: int) -> None:
    """A fresh entry of the trading line was mapped: save it as a signal (so Analysis and Simulate have it whether or not the
    bot is running), tell Telegram and begin watching for the confirmation."""
    _store_signal(conn, v, e)
    tf, sym = v["tf"], v["symbol"]
    bars = v["bars"]
    k = next((i for i, b in enumerate(bars) if b["time"] == e["t"]), None)
    atr15 = (
        struct_atr(bars, k + 1) if k is not None else abs(e["entry"] - e["sl"]) / 0.75
    )
    signal_t = e["t"] + tf * 60  # broker time the signal candle closed
    h = e.get("htf")
    h1 = None
    if h:
        h1 = ("no trend" if h.get("bias") == "none" else h["bias"]) + (
            " (agrees)" if h.get("agree") else " (does not agree)"
        )
    now = int(time.time())
    cur = conn.execute(
        "INSERT OR IGNORE INTO watch (mapped_id, symbol, side, tf, signal_t, entry, sl, leg, atr15, setup, h1, rules_version,"
        " status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (mapped_id, sym, e["side"], tf, signal_t, e["entry"], e["sl"], e["leg_extreme"], atr15, e["type"], h1,
         watchmod.WATCH_VERSION, "watching", now, now),
    )  # fmt: skip
    conn.commit()
    if not cur.rowcount:
        return
    label = SYMBOLS[sym]["label"]
    blog(
        f"WATCHING setup #{mapped_id} {label}: {e['side'].upper()} mapped at {e['entry']:.2f}, stop {e['sl']:.2f}. "
        f"Waiting up to {watchmod.WATCH_RULES['window'] * 5} min for a structure shift back in the trade direction.",
        "signal",
    )
    tg_alert(
        conn, mapped_id, "mapped",
        watchmod.mapped_text(label, sym, e["side"], tf, e["type"], e["entry"], e["sl"], e.get("ladder") or [1.0, 2.0, 0.0],
                             e["leg_extreme"], h1, mapped_id, watchmod.WATCH_RULES["window"]),
        signal_t,
    )  # fmt: skip


def _m5_rows(
    conn, sym: str, t0: int, t1: int | None = None, desc_limit: int | None = None
) -> list[dict]:
    q, a = (
        "SELECT time, open, high, low, close, spread FROM bars WHERE symbol=? AND timeframe='5' AND time",
        [sym],
    )
    if desc_limit:
        q += "<? ORDER BY time DESC LIMIT ?"
        a += [t0, desc_limit]
        rows = conn.execute(q, a).fetchall()
        return [dict(r) for r in reversed(rows)]
    q += ">=?" + (" AND time<?" if t1 else "") + " ORDER BY time"
    a += [t0] + ([t1] if t1 else [])
    return [dict(r) for r in conn.execute(q, a).fetchall()]


def _atr_at(conn, sym: str, tf: int, candle_t: int) -> float | None:
    """The M<tf> ATR(14) the engine used when the signal candle (opened at candle_t) closed, rebuilt from stored M5 candles."""
    rows = _m5_rows(conn, sym, candle_t + tf * 60, desc_limit=max(60, tf // 5 * 40))
    agg = agg_bars(rows, tf)
    k = next((i for i, b in enumerate(agg) if b["time"] == candle_t), None)
    return struct_atr(agg, k + 1) if k is not None else None


def confirm_sim(
    conn, cfg: dict, sym: str, side: str, tf: int, entry_t: int, entry: float, sl: float, leg: float, now_b: int
) -> dict:
    """The strategy (strategy.py) on the stored M5 candles for one mapped setup: the confirmation watch and, when a
    confirmation formed, the simulated trade from it. This is the one function Simulate, the saved simulations and the
    history backfill share, so they can never disagree with the live watch or with the scoring of mapped records.
    Returns {"ev", "atr15", "signal_t", "res", "wafter"} (res = simulator result or None)."""
    signal_t = entry_t + tf * 60  # broker time the signal candle closed
    atr15 = _atr_at(conn, sym, tf, entry_t) or abs(entry - sl) / 0.75
    m5 = _m5_rows(conn, sym, signal_t, desc_limit=940) + _m5_rows(conn, sym, signal_t, signal_t + 2100 * 300)
    c = strategy.confirm_trade(
        m5, [b["time"] for b in m5], side, entry, sl, leg, atr15, signal_t, now_b, SYMBOLS[sym]["point"],
        int(float(cfg["sim_fill_bars"])), float(cfg["sim_rr"]), manage_args(cfg),
    )  # fmt: skip
    return {"ev": c["ev"], "atr15": atr15, "signal_t": signal_t, "res": c["res"], "wafter": c["wafter"]}


_KIND_NAME = {"choch": "a structure shift", "rejection": "a rejection candle", "displacement": "a displacement candle", "engulf": "an engulfing candle"}


def size_for(sym: str, px: float, sl: float, orders: int, grade: str | None) -> dict | None:
    """The suggested lot for a confirmed setup, from the risk in dollars set on the Bot screen (None when none is set)."""
    risk = get_setting("bot_risk_usd")
    if not risk:
        return None
    return sizing.suggest_lot(float(risk), abs(px - sl), float(get_setting(f"bot_contract_{sym}") or 1), orders, grade)


def _build_plan(conn, sym: str, e: dict, cs: dict, bars: list[dict] | None, res: dict | None) -> dict:
    """The story of one setup for the charts: where it was mapped, what the watch checked on each candle, the confirmation
    candle, and the new entry with its stop and take-profit ladder. Every point carries its broker time (`t`), so any chart
    can place it whatever its timeframe; Simulate also gets `idx`, its own candle numbers, to drive the replay (`bars` =
    the replay candles; None for the live Analysis chart). Display only: recomputed from stored candles, never a result."""
    ev, signal_t, W = cs["ev"], cs["signal_t"], watchmod.WATCH_RULES["window"]
    idx_of = {b["time"]: b["idx"] for b in bars} if bars else {}
    n = int(ev.get("checked") or 0)
    before = _m5_rows(conn, sym, signal_t, desc_limit=watchmod.WATCH_RULES["history"])
    steps = [
        {"t": t["time"], "idx": idx_of.get(t["time"]), "level": t["level"], "gap": t["gap"], "retested": t["retested"]}
        for t in watchmod.trace(before, cs["wafter"], e["side"], e["entry"], cs["atr15"], n)
    ]  # fmt: skip
    sell = e["side"] == "sell"
    # While the setup waits there is NO stop. The mapped stop is only a reference level: when price passes it, that is shown and ignored.
    stop_passed = None
    last_i = int(ev["i"]) if ev["status"] == "confirmed" else max(n - 1, 0)
    for b in cs["wafter"][: last_i + 1]:
        if (sell and b["high"] >= e["sl"]) or ((not sell) and b["low"] <= e["sl"]):
            stop_passed = {"t": b["time"], "idx": idx_of.get(b["time"]), "price": round(e["sl"], 2)}
            break
    plan: dict = {
        "live": bars is None, "status": ev["status"], "side": e["side"], "minutes": W * 5,
        "mapped_t": signal_t - 300, "signal_t": signal_t, "window_end_t": signal_t + W * 300,
        "signal_idx": idx_of.get(signal_t - 300), "first_idx": idx_of.get(signal_t),
        "last_idx": (idx_of[signal_t] + W - 1) if signal_t in idx_of else None,
        "mapped": {"entry": e["entry"], "leg": e.get("leg_extreme"), "stop_passed": stop_passed},  # a mapped point has no stop: the stop comes with the new entry
        "steps": steps, "confirm": None, "end": None, "entry": None, "tps": [], "result": None,
    }  # fmt: skip
    if ev["status"] == "confirmed":
        plan["confirm"] = {
            "t": ev["time"], "idx": idx_of.get(ev["time"]), "price": ev["price"], "kind": ev.get("kind"),
            "minutes": (ev["time"] - (signal_t - 300)) // 60, "level": steps[-1]["level"] if steps else None,
            "grade": ev.get("grade"), "room": ev.get("room"),
        }  # fmt: skip
    elif ev["status"] in ("cancelled", "expired"):
        last = steps[-1] if steps else None
        plan["end"] = {
            "status": ev["status"], "why": ev.get("why"),
            "t": last["t"] if last else signal_t, "idx": last["idx"] if last else idx_of.get(signal_t - 300),
        }  # fmt: skip
    if res and res.get("status") == "no_fill" and ev["status"] == "confirmed":  # confirmed, but no candle touched the entry level
        plan["order"] = {"t": ev["time"] + 300, "price": ev["price"], "status": "not_touched", "minutes": strategy.ENTRY_WAIT_BARS * 5}
        plan["result"] = {"outcome": "No Fill", "r": 0.0}
    elif res and res.get("fill_idx") is not None:
        mapped_risk = abs(e["entry"] - e["sl"]) or 1.0
        fill_t = next((b["time"] for b in (res.get("bars") or []) if b["idx"] == res["fill_idx"]), ev.get("time", 0) + 300)
        fb = next((b for b in (res.get("bars") or []) if b["idx"] == res["fill_idx"]), None)
        plan["entry"] = {
            "t": fill_t, "idx": res["fill_idx"], "price": res["entry"], "sl": res.get("sl", e["sl"]),
            "risk": res.get("risk"), "risk_ratio": round((res.get("risk") or 0) / mapped_risk, 2), "pending": False,
            "level": res.get("fill_bid"),  # the price a candle touched, as the chart shows it (bid); a buy pays `spread` on top
            "bid_open": fb["open"] if fb else None,
            "spread": res.get("spread_paid"),
        }  # fmt: skip
        plan["size"] = size_for(sym, res["entry"], res.get("sl", e["sl"]), len(res.get("legs") or ev.get("ladder") or []) or 3, ev.get("grade"))
        plan["tps"] = [
            {"price": l.get("tp"), "r": l.get("r_target"), "runner": bool(l.get("runner"))} for l in res.get("legs") or []
        ]
        if res.get("status") in ("closed", "no_fill"):
            plan["result"] = {"outcome": res.get("outcome"), "r": res.get("total_r", res.get("r"))}
    elif ev["status"] == "confirmed":  # confirmed, but the next candle (the market fill) has not closed yet
        px, new_sl = ev["price"], ev.get("sl", e["sl"])
        risk = abs(px - new_sl)
        plan["entry"] = {
            "t": ev["time"] + 300, "idx": None, "price": px, "sl": new_sl, "risk": round(risk, 2),
            "risk_ratio": round(risk / (abs(e["entry"] - e["sl"]) or 1.0), 2), "pending": True,
        }  # fmt: skip
        plan["size"] = size_for(sym, px, new_sl, len(ev.get("ladder") or []) or 3, ev.get("grade"))
        plan["tps"] = [
            {"price": None if not x else round(px + (-1 if sell else 1) * x * risk, 2), "r": x or None, "runner": not x}
            for x in ev.get("ladder") or []
        ]
    return plan


def _live_plans(conn, cfg: dict, v: dict, now_b: int) -> list[dict]:
    """The Analysis chart's live view of every setup the strategy mapped in the last 8 hours (the last 4 that passed the
    filters): still being watched, confirmed with the new entry, or ended. Same watch and same simulator as everywhere."""
    tf, sym = int(v["tf"]), v["symbol"]
    out = []
    prev_factory, conn.row_factory = conn.row_factory, sqlite3.Row  # the helpers read candles by column name
    try:
        for e in [x for x in v["entries"] if not x.get("blocked") and x["t"] + tf * 60 >= now_b - 8 * 3600][-4:]:
            if e.get("leg_extreme") is None:
                continue
            cs = confirm_sim(conn, cfg, sym, e["side"], tf, e["t"], e["entry"], e["sl"], e["leg_extreme"], now_b)
            if cs["ev"]["status"] == "confirmed" and cs["res"] is not None and not cs["res"].get("bars"):
                cs["res"] = None  # not enough candles after the confirmation yet
            p = _build_plan(conn, sym, e, cs, None, cs["res"])
            left = (cs["signal_t"] + watchmod.WATCH_RULES["window"] * 300 - now_b) // 60
            p["minutes_left"] = max(0, int(left)) if p["status"] == "watching" else None
            p["age_min"] = int((now_b - (cs["signal_t"] - 300)) // 60)
            p["active"] = p["status"] == "watching" or (p["status"] == "confirmed" and p["result"] is None)
            out.append(p)
    finally:
        conn.row_factory = prev_factory
    return out


def _plan_for_saved(conn, analysis: dict, out: dict) -> dict | None:
    """The chart story for a saved, locked result that was stored before the plan existed. Rebuilt from the same candles;
    skipped when the watch no longer agrees with what was stored (then the stored record is the only truth)."""
    try:
        e, sym, tf = analysis.get("entry") or {}, analysis.get("symbol") or DEFAULT_SYMBOL, int(analysis.get("tf") or 0)
        if not (e.get("t") and tf and out.get("bars")):
            return None
        cfg = sim_cfg()
        now_b = int(time.time()) + boff(cfg)
        cs = confirm_sim(conn, cfg, sym, e["side"], tf, e["t"], e["entry"], e["sl"], e["leg_extreme"], now_b)
        w = out["watch"]
        if cs["ev"]["status"] != w.get("status") or cs["ev"].get("time") != w.get("conf_t"):
            return None
        return _build_plan(conn, sym, e, cs, out["bars"], out)
    except Exception:  # a display helper must never break the replay
        return None


def _early_for_analysis(conn, cfg: dict, sym: str, analysis: dict, now_b: int) -> dict | None:
    """The tracked-only early read of a saved signal (same function the records and the chart use), or None when the signal
    did not keep what it needs."""
    e = analysis.get("entry") or {}
    tf = int(analysis.get("tf") or 0)
    if not (e.get("t") and tf and e.get("side") and e.get("entry") is not None and e.get("sl") is not None and e.get("leg_extreme") is not None):
        return None
    signal_t = e["t"] + tf * 60
    m5 = _m5_rows(conn, sym, signal_t, desc_limit=940) + _m5_rows(conn, sym, signal_t, signal_t + 2100 * 300)
    atr15 = _atr_at(conn, sym, tf, e["t"]) or abs(e["entry"] - e["sl"]) / 0.75
    payload, _, _ = _early_one(e, m5, [b["time"] for b in m5], tf, cfg, SYMBOLS[sym]["point"], atr15, now_b)
    return payload


def _confirmed_result(
    conn, cfg: dict, sym: str, analysis: dict
) -> dict | None:
    """The Simulate result of a saved signal under the confirmation entry, shaped like a normal simulator result so the
    screen, the chart and the saved record work unchanged. None when the signal did not keep what the watch needs.
    """
    e = analysis.get("entry") or {}
    tf = int(analysis.get("tf") or 0)
    if not (
        e.get("t")
        and tf
        and e.get("side")
        and e.get("entry") is not None
        and e.get("sl") is not None
        and e.get("leg_extreme") is not None
    ):
        return None
    now_b = int(time.time()) + boff(cfg)
    cs = confirm_sim(
        conn,
        cfg,
        sym,
        e["side"],
        tf,
        e["t"],
        e["entry"],
        e["sl"],
        e["leg_extreme"],
        now_b,
    )
    ev, signal_t, W = cs["ev"], cs["signal_t"], watchmod.WATCH_RULES["window"]
    sell = e["side"] == "sell"
    direction = "Reversal Down" if sell else "Reversal Up"
    watch = {
        "version": watchmod.WATCH_VERSION, "status": ev["status"], "kind": ev.get("kind"), "why": ev.get("why"),
        "signal_t": signal_t, "conf_t": ev.get("time"), "conf_price": ev.get("price"), "window_min": W * 5,
        "checked": ev.get("checked"), "mapped_entry": e["entry"],
        "wait_min": (ev["time"] - (signal_t - 300)) // 60 if ev.get("time") else None,
    }  # fmt: skip
    mapped_msg = (
        f"Setup mapped: {e['side']} zone at {e['entry']:.2f}. Not an entry yet and no stop yet: watching the next M5 candles "
        f"for a structure shift back in the trade direction (up to {W * 5} min). The stop is set from the new entry."
    )
    base = {
        "watch": watch,
        "direction": direction,
        "level": e["entry"],
        "order_level": e["entry"],
        "mode": "limit",  # the new entry is a level a candle must touch: no trade and no stop before that
    }
    if ev["status"] == "watching":
        return {**base, "status": "waiting", "bars": [], "events": [],
                "reason": f"Watching for a confirmation candle: {ev.get('checked', 0)} of {W} M5 candles checked"}  # fmt: skip
    if ev["status"] in ("cancelled", "expired"):
        ctx = _m5_rows(conn, sym, signal_t, desc_limit=900)
        n = max(1, min(ev.get("checked") or 1, len(cs["wafter"])))
        bars = [dict(b, idx=k - len(ctx)) for k, b in enumerate(ctx)] + [
            dict(b, idx=k) for k, b in enumerate(cs["wafter"][:n])
        ]
        last = cs["wafter"][n - 1] if cs["wafter"] else None
        events = [
            {"i": -1, "t": signal_t - 300, "msg": mapped_msg},
            {"i": n - 1, "t": last["time"] if last else signal_t,
             "msg": f"{ev['status'].upper()}: {ev['why'][0].upper() + ev['why'][1:]} (0R, not counted)"},
        ]  # fmt: skip
        return {**base, "status": "no_fill", "outcome": "No Fill", "r": 0.0, "total_r": 0.0, "bars": bars, "events": events,
                "atr": round(cs["atr15"], 2), "reason": ev["status"],
                "exit_idx": n - 1, "exit_time": last["time"] if last else signal_t, "bars_held": 0,
                "plan": _build_plan(conn, sym, e, cs, bars, None)}  # fmt: skip
    res = cs["res"]
    if res is None or res["status"] == "waiting" or not res.get("bars"):
        return {**base, "status": "waiting", "bars": [], "events": [],
                "reason": f"{_KIND_NAME.get(ev['kind'], ev['kind']).capitalize()} confirmed the {e['side']}; waiting for a candle to touch the entry level {ev['price']:.2f} (no stop until it does)"}  # fmt: skip
    ctx_n = sum(1 for b in res["bars"] if b["idx"] < 0)
    sig_idx = next(
        (b["idx"] for b in res["bars"] if b["time"] == signal_t - 300), -ctx_n
    )
    pre = [
        {"i": sig_idx, "t": signal_t - 300, "msg": mapped_msg},
        {"i": -1, "t": ev["time"], "msg": f"CONFIRMED: {_KIND_NAME.get(ev['kind'], ev['kind'])} at {ev['price']:.2f}, {watch['wait_min']} min after the signal. This is the new entry LEVEL: there is no trade and no stop until a candle touches it (up to 60 min), and the stop is set from there."},
    ]  # fmt: skip
    res["events"] = pre + res.get("events", [])
    return {**res, "watch": watch, "plan": _build_plan(conn, sym, e, cs, res["bars"], res)}


def place_confirmed(conn, w, ev: dict) -> None:
    """The setup was confirmed, so this is the entry. When the bot is running it becomes orders now (a market order on the
    next candle: the new stop the watch worked out, and its ladder). A stopped bot only records it."""
    label, mid, sell = SYMBOLS[w["symbol"]]["label"], w["mapped_id"], w["side"] == "sell"
    cfg = bot_cfg()
    if not cfg["running"] or w["symbol"] not in cfg["symbols"]:
        blog(f"Setup #{mid} {label} confirmed while the bot is stopped: no order, recorded only", "info")
        return
    age = _now_b() - (ev["time"] + 300)
    if age > watchmod.WATCH_LATE_S:  # no time limit: the EA still refuses the order if price already ran past the entry
        blog(f"Setup #{mid} {label} was confirmed {age // 60} min ago: sending the order anyway (the EA checks the price)", "info")
    sid = next(
        (
            r[0]
            for r in conn.execute(
                "SELECT id, result_json FROM analyses WHERE created_at=? AND signal=?",
                (clockmod.to_utc(broker_setting(), w["signal_t"]), "Reversal Down" if sell else "Reversal Up"),
            ).fetchall()
            if (json.loads(r[1]).get("symbol") or DEFAULT_SYMBOL) == w["symbol"]
        ),
        None,
    )
    if sid is None:
        blog(f"Setup #{mid} {label} confirmed but its saved signal was not found: no order", "warn")
        return
    if conn.execute("SELECT COUNT(*) FROM bot_orders WHERE signal_id=?", (sid,)).fetchone()[0]:
        return  # already handled
    last = conn.execute(
        "SELECT close FROM bars WHERE symbol=? AND timeframe='5' ORDER BY time DESC LIMIT 1", (w["symbol"],)
    ).fetchone()
    new_sl = ev.get("sl", w["sl"])
    e = {"side": w["side"], "entry": ev["price"], "sl": new_sl, "ladder": ev["ladder"]}
    with BOT_LOCK:
        note = queue_orders(conn, cfg, sid, w["symbol"], e, last[0])
        if note.endswith("skipped"):  # remember we looked, so the same signal is not retried every cycle
            now = int(time.time())
            conn.execute(
                "INSERT INTO bot_orders (signal_id, symbol, side, volume, entry, sl, tp, tp_r, status, created_at, updated_at, note)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, w["symbol"], w["side"], 0, ev["price"], new_sl, 0, 0, "skipped", now, now, note),
            )
            conn.commit()
    blog(f"Signal #{sid} confirmed: {note}", "warn" if note.endswith("skipped") else "order")


def watch_tick() -> None:
    """Move every open watch forward on the candles that have closed, and score confirmed entries as they play out."""
    conn = db_connect()
    conn.row_factory = sqlite3.Row
    try:
        now_b, W = _now_b(), watchmod.WATCH_RULES["window"]
        for w in conn.execute(
            "SELECT * FROM watch WHERE final=0 AND status='watching'"
        ).fetchall():
            before = _m5_rows(conn, w["symbol"], w["signal_t"], desc_limit=watchmod.WATCH_RULES["history"])
            after = _m5_rows(
                conn, w["symbol"], w["signal_t"], w["signal_t"] + (W + 10) * 300
            )
            ev = watchmod.evaluate(
                before,
                after,
                w["side"],
                w["entry"],
                w["sl"],
                w["leg"],
                w["atr15"],
                now_b,
                w["signal_t"],
            )
            if ev["status"] == "watching":
                continue
            label, sym, now = (
                SYMBOLS[w["symbol"]]["label"],
                w["symbol"],
                int(time.time()),
            )
            n = ev.get("checked") or 0
            ev_b = after[n - 1]["time"] + 300 if 0 < n <= len(after) else now_b
            if ev["status"] == "confirmed":
                new_sl = ev.get("sl", w["sl"])
                conn.execute(
                    "UPDATE watch SET status='confirmed', conf_kind=?, conf_t=?, conf_price=?, conf_sl=?, ladder=?, updated_at=? WHERE mapped_id=?",
                    (
                        ev["kind"],
                        ev["time"],
                        ev["price"],
                        new_sl,
                        json.dumps(ev["ladder"]),
                        now,
                        w["mapped_id"],
                    ),
                )
                conn.commit()
                blog(
                    f"CONFIRMED setup #{w['mapped_id']} {label}: {_KIND_NAME.get(ev['kind'], ev['kind'])} at {ev['price']:.2f} "
                    f"(stop {new_sl:.2f}, set from the new entry; the mapped {w['sl']:.2f} is no longer used). This is the entry.",
                    "signal",
                )
                tg_alert(
                    conn, w["mapped_id"], "confirmed",
                    watchmod.confirmed_text(
                        label, sym, w["side"], ev["kind"], ev["price"], new_sl, ev["ladder"], w["leg"], w["mapped_id"],
                        ev.get("grade"), ev.get("room"),
                        size_for(w["symbol"], ev["price"], new_sl, len(ev["ladder"]), ev.get("grade")),
                        w["sl"],
                    ),
                    ev["time"] + 300,
                )  # fmt: skip
                place_confirmed(conn, w, ev)
            else:
                conn.execute(
                    "UPDATE watch SET status=?, why=?, result='none', r=0, final=1, updated_at=? WHERE mapped_id=?",
                    (ev["status"], ev["why"], now, w["mapped_id"]),
                )
                conn.commit()
                blog(
                    f"{ev['status'].upper()} setup #{w['mapped_id']} {label}: {ev['why']}",
                    "info",
                )
                tg_alert(
                    conn,
                    w["mapped_id"],
                    ev["status"],
                    watchmod.ended_text(
                        ev["status"], label, sym, w["side"], ev["why"], w["mapped_id"]
                    ),
                    ev_b,
                )

        # score the confirmed entries (market fill after the confirmation candle, the strategy's stop management)
        cfgp = sim_cfg()
        for w in conn.execute(
            "SELECT * FROM watch WHERE final=0 AND status='confirmed'"
        ).fetchall():
            prev = _m5_rows(conn, w["symbol"], w["conf_t"] + 300, desc_limit=900)
            rest = [
                b
                for b in _m5_rows(
                    conn, w["symbol"], w["conf_t"] + 300, w["conf_t"] + 300 + 2600 * 300
                )
                if b["time"] + 300 <= now_b
            ]
            if len(prev) < 15 or not rest:
                continue
            tps = [RUNNER_R if x == 0 else x for x in json.loads(w["ladder"])]
            conf_sl = w["conf_sl"] if w["conf_sl"] is not None else w["sl"]  # the stop it was confirmed with (older rows: the mapped one)
            res = simulate(
                prev, rest, "Reversal Down" if w["side"] == "sell" else "Reversal Up", w["conf_price"], 1.0,
                float(cfgp["sim_rr"]), SYMBOLS[w["symbol"]]["point"], strategy.ENTRY_WAIT_BARS, conf_sl,
                "limit", tps, **manage_args(cfgp),
            )  # fmt: skip  (the new entry is a level: no trade and no stop until a candle touches it)
            if res["status"] not in ("closed", "no_fill"):
                continue
            r = 0.0 if res["status"] == "no_fill" else float(res["r"])
            outcome = "nofill" if res["status"] == "no_fill" else "win" if r > 0.05 else "loss" if r < -0.05 else "be"
            conn.execute(
                "UPDATE watch SET result=?, r=?, final=1, fill_price=?, exit_time=?, updated_at=? WHERE mapped_id=?",
                (outcome, r, res.get("entry"), res.get("exit_time"), int(time.time()), w["mapped_id"]),
            )  # fmt: skip
            conn.commit()
            if res["status"] == "no_fill":
                blog(f"Setup #{w['mapped_id']} confirmed, but no candle touched the entry level in 60 minutes: no fill, no stop", "info")
            if res["status"] == "closed":  # the last message of the setup (a no-fill is not a trade)
                tg_alert(
                    conn, w["mapped_id"], "result",
                    watchmod.result_text(
                        SYMBOLS[w["symbol"]]["label"], w["symbol"], w["side"],
                        "win" if r > 0.05 else "loss" if r < -0.05 else "be", r, res.get("entry"), w["mapped_id"],
                        watchmod.grade_of(w["conf_price"], conf_sl, w["leg"])[0],
                    ),
                    int(res.get("exit_time") or now_b) + 300,
                )  # fmt: skip
    finally:
        conn.close()


def watch_compare(conn) -> dict:
    """How the finished confirmation watches did: the trades the strategy took, by form, grade and context. A setup that
    expired or had no room is 0R (no trade). There is no comparison with entering at the mapped price: the mapped entry has no stop."""
    prev_factory, conn.row_factory = conn.row_factory, sqlite3.Row  # callers differ: read rows by name either way
    try:
        rows = conn.execute(
            """SELECT w.status, w.conf_kind, w.r AS wr, w.result AS wres,
                      w.conf_price, COALESCE(w.conf_sl, w.sl) AS sl, w.leg, m.context_json
               FROM watch w JOIN mapped m ON m.id = w.mapped_id WHERE w.final=1 AND m.final=1"""
        ).fetchall()
    finally:
        conn.row_factory = prev_factory

    def blk(rs: list[float]) -> dict:
        n = len(rs)
        if not n:
            return {"n": 0, "avg_r": None, "ci": None, "sum_r": 0.0, "win": None}
        m, ci = _mean_ci(rs)
        return {"n": n, "avg_r": round(m, 3), "ci": round(ci, 3) if ci is not None else None,
                "sum_r": round(sum(rs), 2), "win": round(sum(1 for x in rs if x > 0.05) / n, 3)}  # fmt: skip

    paired = [r for r in rows if r["wres"] != "nofill"]  # a confirmed level that no candle touched is not a trade
    conf = [float(r["wr"]) for r in paired if r["status"] == "confirmed"]
    can = [r for r in paired if r["status"] == "cancelled"]
    exp = [r for r in paired if r["status"] == "expired"]
    by_kind = {
        k: blk(
            [
                float(r["wr"])
                for r in paired
                if r["status"] == "confirmed" and r["conf_kind"] == k
            ]
        )
        for k in ("choch", "displacement", "rejection", "engulf")
    }
    # the labels recorded for the forward test: the room grade, and the H4 / D1 trend and broker hour of the signal
    cf = [(r, json.loads(r["context_json"] or "null") or {}) for r in paired if r["status"] == "confirmed"]
    by_grade = {g: blk([float(r["wr"]) for r, _ in cf if watchmod.grade_of(r["conf_price"], r["sl"], r["leg"])[0] == g]) for g in ("A", "B")}
    by_tag = {
        "d1_with": blk([float(r["wr"]) for r, c in cf if c.get("trend_d1") == "with"]),
        "d1_against": blk([float(r["wr"]) for r, c in cf if c.get("trend_d1") == "against"]),
        "h4_with": blk([float(r["wr"]) for r, c in cf if c.get("trend_h4") == "with"]),
        "h4_against": blk([float(r["wr"]) for r, c in cf if c.get("trend_h4") == "against"]),
        "us_open": blk([float(r["wr"]) for r, c in cf if c.get("session") == "us_open"]),
        "us_late": blk([float(r["wr"]) for r, c in cf if c.get("session") == "us_late"]),
        "overnight": blk([float(r["wr"]) for r, c in cf if c.get("session") == "overnight"]),
        "weekday": blk([float(r["wr"]) for r, c in cf if c.get("weekend") is False]),
        "weekend": blk([float(r["wr"]) for r, c in cf if c.get("weekend") is True]),
    }  # fmt: skip
    return {
        "paired": len(paired),
        "by_grade": by_grade,
        "by_tag": by_tag,
        "confirmed": blk(conf),
        "cancelled": {"n": len(can)},
        "expired": {"n": len(exp)},
        "by_kind": by_kind,
    }


def watch_refresh_old() -> dict | None:
    """When the watch rules change (a new WATCH_VERSION) the replayed history is recomputed under the new rules, so the
    comparison never mixes two rule sets. Live rows still being watched are left alone."""
    conn = db_connect()
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM watch WHERE final=1 AND rules_version != ?", (watchmod.WATCH_VERSION,)
        ).fetchone()[0]
        if not n:
            return None
        conn.execute("DELETE FROM watch WHERE final=1 AND rules_version != ?", (watchmod.WATCH_VERSION,))
        conn.commit()
    finally:
        conn.close()
    r = watch_backfill()
    blog(
        f"Watch rules changed to {watchmod.WATCH_VERSION}: {n} old results recomputed ({r['added']} signals, {r['confirmed']} confirmed)",
        "info",
    )
    return r


def watch_backfill(days: int = 400, limit: int = 3000) -> dict:
    """Replay the confirmation watch on the mapped history, so the paired comparison (entered at once, or after a
    confirmation) has hundreds of signals to stand on instead of the few that arrive live. A row is written once and is
    final. Nothing is sent to Telegram. The previous extreme comes from the stored `leg`; entries mapped before it was
    stored use the one their ladder implies (entry +/- ladder[1] x risk), which is exact unless it was clamped.
    """
    conn = db_connect()
    conn.row_factory = sqlite3.Row
    out = {
        "checked": 0,
        "added": 0,
        "confirmed": 0,
        "cancelled": 0,
        "expired": 0,
        "watching": 0,
        "no_data": 0,
        "duplicate": 0,
    }
    try:
        now_b = _now_b()
        cfg = sim_cfg()
        seen = {
            (w[0], w[1], w[2], w[3])
            for w in conn.execute("SELECT symbol, tf, signal_t, side FROM watch")
        }
        have = {r[0] for r in conn.execute("SELECT mapped_id FROM watch")}
        rows = conn.execute(
            "SELECT * FROM mapped WHERE profile='' AND blocked=0 AND entry_t>=? ORDER BY entry_t LIMIT ?",
            (now_b - days * 86400, limit),
        ).fetchall()
        for m in rows:
            if m["id"] in have:
                continue
            side = "sell" if m["dir"] == "Reversal Down" else "buy"
            tf = int(m["tf"])
            key = (m["symbol"], tf, m["entry_t"] + tf * 60, side)
            if key in seen:
                out["duplicate"] += 1
                continue
            ladder = json.loads(m["ladder"] or "[]")
            risk = abs(m["entry"] - m["sl"])
            leg = m["leg"]
            if leg is None:
                if len(ladder) < 2 or not risk:
                    continue
                leg = (
                    m["entry"] - ladder[1] * risk
                    if side == "sell"
                    else m["entry"] + ladder[1] * risk
                )
            out["checked"] += 1
            cs = confirm_sim(
                conn,
                cfg,
                m["symbol"],
                side,
                tf,
                m["entry_t"],
                m["entry"],
                m["sl"],
                leg,
                now_b,
            )
            ev = cs["ev"]
            if ev["status"] == "watching":
                out["watching"] += 1
                continue
            r, result, fill, exit_t = 0.0, "none", None, None
            if ev["status"] == "confirmed":
                res = cs["res"]
                if res is None or res["status"] not in ("closed", "no_fill"):
                    out["no_data"] += 1
                    continue
                r = 0.0 if res["status"] == "no_fill" else float(res["r"])
                result = "nofill" if res["status"] == "no_fill" else "win" if r > 0.05 else "loss" if r < -0.05 else "be"
                fill, exit_t = res.get("entry"), res.get("exit_time")
            now = int(time.time())
            conn.execute(
                "INSERT OR IGNORE INTO watch (mapped_id, symbol, side, tf, signal_t, entry, sl, leg, atr15, setup, h1, rules_version,"
                " status, conf_kind, conf_t, conf_price, conf_sl, ladder, why, result, r, final, fill_price, exit_time, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (m["id"], m["symbol"], side, tf, cs["signal_t"], m["entry"], m["sl"], leg, cs["atr15"], m["trigger"], None,
                 watchmod.WATCH_VERSION, ev["status"], ev.get("kind"), ev.get("time"), ev.get("price"), ev.get("sl"),
                 json.dumps(ev.get("ladder")) if ev.get("ladder") else None, ev.get("why"), result, r, 1, fill, exit_t, now, now),
            )  # fmt: skip
            seen.add(key)
            out["added"] += 1
            out[ev["status"]] += 1
        conn.commit()
    finally:
        conn.close()
    return out


@app.post("/api/watch/backfill", dependencies=[Depends(require_auth)])
def watch_backfill_endpoint(days: int = 400):
    r = watch_backfill(max(1, min(days, 800)))
    blog(
        f"Confirmation watch replayed on the mapped history: {r['added']} signals ({r['confirmed']} confirmed, "
        f"{r['cancelled']} cancelled, {r['expired']} expired)",
        "info",
    )
    return r


@app.get("/api/watch", dependencies=[Depends(require_auth)])
def watch_status():
    conn = db_connect()
    conn.row_factory = sqlite3.Row
    now_b = _now_b()
    active, recent = [], []
    for w in conn.execute(
        "SELECT * FROM watch ORDER BY mapped_id DESC LIMIT 40"
    ).fetchall():
        d = {
            "id": w["mapped_id"], "symbol": w["symbol"], "label": SYMBOLS[w["symbol"]]["label"], "side": w["side"],
            "status": w["status"], "kind": w["conf_kind"], "why": w["why"], "entry": w["entry"], "sl": w["sl"],
            "conf_price": w["conf_price"], "conf_sl": w["conf_sl"], "r": w["r"], "final": bool(w["final"]), "signal_t": w["signal_t"],
            "grade": watchmod.grade_of(w["conf_price"], w["conf_sl"] if w["conf_sl"] is not None else w["sl"], w["leg"])[0] if w["conf_price"] else None,
        }  # fmt: skip
        if w["status"] == "watching":
            left = w["signal_t"] + watchmod.WATCH_RULES["window"] * 300 - now_b
            d["minutes_left"] = max(0, left // 60)
            active.append(d)
        elif len(recent) < 10:
            recent.append(d)
    last = conn.execute(
        "SELECT kind, ok, detail, ts, mapped_id FROM alerts ORDER BY id DESC LIMIT 1"
    ).fetchone()
    out = {
        "telegram": {
            **notify.status(),
            "enabled": tg_enabled(),
            "last": dict(last) if last else None,
        },
        "rules": {**watchmod.WATCH_RULES, "version": watchmod.WATCH_VERSION},
        "active": active,
        "recent": recent,
        "compare": watch_compare(conn),
    }
    conn.close()
    return out


class TgToggle(BaseModel):
    enabled: bool


@app.post("/api/watch/telegram", dependencies=[Depends(require_auth)])
def watch_telegram_toggle(body: TgToggle):
    set_setting("tg_enabled", "1" if body.enabled else "0")
    return {"enabled": tg_enabled()}


@app.post("/api/watch/telegram/test", dependencies=[Depends(require_auth)])
def watch_telegram_test():
    ok, detail = notify.send(
        "\u2705 <b>GoldSync is connected</b>\nSetup alerts will reach you here."
    )
    blog(
        "Telegram test message: " + ("sent" if ok else f"FAILED, {detail}"),
        "info" if ok else "warn",
    )
    return {"ok": ok, "detail": detail}


def bot_loop():
    while True:
        try:
            cfg = bot_cfg()
            if cfg["running"]:
                for sym in cfg["symbols"]:
                    scan_symbol(sym, cfg)
                housekeeping(cfg)
            else:  # the bot is stopped: still map and record, so the watch, the alerts and the records carry on
                record_all(cfg)
            auto_simulate_signals()
            if not _TAGS_DONE:
                backfill_tags()
            watch_refresh_old()  # replayed history follows the current watch rules
            reconfirm_saved(limit=6)  # saved simulations follow the strategy too
            watch_tick()
            retry_alerts()
        except Exception as ex:  # never let the thread die
            try:
                blog(f"Scanner error: {ex}", "error")
            except Exception:
                pass
        time.sleep(15)


@app.on_event("startup")
def bot_startup():
    if get_setting("bot_running") == "1":
        set_setting("bot_running", "0")
    blog("Server started. The bot is stopped until you press Start.")
    threading.Thread(target=bot_loop, daemon=True, name="bot-scanner").start()


@app.get("/api/bot/status", dependencies=[Depends(require_auth)])
def bot_status():
    cfg = bot_cfg()
    conn = db_connect()
    conn.row_factory = sqlite3.Row
    orders = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM bot_orders WHERE status NOT IN ('skipped') ORDER BY id DESC LIMIT 30"
        )
    ]
    n_active = active_count(conn)
    last_log = conn.execute("SELECT COALESCE(MAX(id),0) FROM bot_log").fetchone()[0]
    slip = slippage_summary(conn)
    conn.close()
    return {
        "config": cfg,
        "link": link_info(),
        "active": n_active,
        "orders": orders,
        "last_log": last_log,
        "slippage": slip,
    }


def slippage_summary(conn) -> dict:
    """Real fills against the signal price, next to what the simulator assumed for the same kind of order (both in R,
    positive = worse than the signal price)."""
    real = [
        r[0]
        for r in conn.execute(
            "SELECT slip_r FROM bot_orders WHERE slip_r IS NOT NULL ORDER BY id DESC LIMIT 150"
        )
    ]
    simv = []
    for (rj,) in conn.execute(
        "SELECT result_json FROM trades ORDER BY id DESC LIMIT 150"
    ):
        try:
            j = json.loads(rj)
            if j.get("entry") is None or j.get("sl") is None or not j.get("level"):
                continue
            risk = abs(j["entry"] - j["sl"]) or 1
            buy = j.get("direction") == "Reversal Up"
            simv.append(
                ((j["entry"] - j["level"]) if buy else (j["level"] - j["entry"])) / risk
            )
        except (ValueError, KeyError, TypeError):
            continue
    avg = lambda x: round(sum(x) / len(x), 4) if x else None  # noqa: E731
    return {
        "n": len(real),
        "avg_r": avg(real),
        "worst_r": round(max(real), 4) if real else None,
        "sim_n": len(simv),
        "sim_avg_r": avg(simv),
    }


@app.get("/api/records/export", dependencies=[Depends(require_auth)])
def export_records():
    """Every recorded signal with its outcome as one CSV, for keeping your own records. Times are UTC."""
    import csv
    import io

    bs = broker_setting()
    conn = db_connect()
    rows = conn.execute(
        """SELECT a.id, a.created_at, a.signal, a.result_json, t.outcome, t.r, t.closed_at, t.result_json
           FROM analyses a LEFT JOIN trades t ON t.analysis_id=a.id ORDER BY a.id"""
    ).fetchall()
    conn.close()
    iso = lambda t: (  # noqa: E731
        time.strftime("%Y-%m-%d %H:%M", time.gmtime(t)) if t else ""
    )
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        ["id", "signal_time_utc", "symbol", "confirmed_by", "timeframe", "trigger", "side", "kind", "entry", "stop",
         "ladder_r", "session", "h1_bias_vs_trade", "zone", "room_r", "regime", "version", "outcome",
         "r_per_order", "fill_price", "exit_price", "exit_time_utc"]
    )  # fmt: skip
    for aid, created, sig, rj, outcome, r, closed_at, trj in rows:
        a = json.loads(rj)
        tr = json.loads(trj) if trj else {}
        ctx = a.get("context") or {}
        et = tr.get("exit_time")
        w.writerow(
            [
                aid,
                iso(created),
                (a.get("symbol") or DEFAULT_SYMBOL),
                (tr.get("watch") or {}).get("kind") or (tr.get("watch") or {}).get("status") or "",
                f"M{a.get('tf') or 15}",
                a.get("trigger") or "ext",
                "buy" if sig == "Reversal Up" else "sell",
                a.get("type") or "",
                a.get("level"),
                round(a["sl"], 2) if a.get("sl") is not None else "",
                " ".join(f"{x:g}" for x in (a.get("tps_r") or [])),
                ctx.get("session") or "",
                ctx.get("htf_tag") or "",
                ctx.get("zone") or "",
                "" if ctx.get("room_r") is None else ctx["room_r"],
                (ctx.get("regime") or {}).get("trend") or "",
                a.get("version") or "",
                outcome or "open",
                "" if r is None else r,
                tr.get("entry") or "",
                tr.get("exit_price") or "",
                iso(clockmod.to_utc(bs, et)) if et else "",
            ]
        )
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="goldsync_records.csv"'},
    )


# Forward-test verdict rules. They are fixed in code on purpose: if they could be edited after seeing results,
# the test would stop being fair. Changing them is a deliberate code change, not a setting.
FWD_MIN_SHOW = 30  # fewer trades than this: nothing to say yet
FWD_KILL_N = 150  # from here a clearly negative average ends the setup
FWD_PASS_N = 200  # from here a clearly positive, consistent average passes


def _mean_ci(rs: list[float]):
    n = len(rs)
    if n == 0:
        return 0.0, None
    m = sum(rs) / n
    if n < 2:
        return m, None
    sd = (sum((x - m) ** 2 for x in rs) / (n - 1)) ** 0.5
    return m, 1.96 * sd / n**0.5


def forward_verdict(rows: list[tuple[str, float]]) -> dict:
    """rows = (symbol, r) in the order the signals were recorded. Returns state: collecting | undecided | pass | fail,
    a plain-language text and the checks behind it. Pure function so it can be tested without a database.
    """
    n = len(rows)
    rs = [r for _, r in rows]
    m, ci = _mean_ci(rs)
    if n < FWD_MIN_SHOW:
        return {
            "state": "collecting",
            "text": f"Collecting: {n} of {FWD_MIN_SHOW} trades before any reading. Change nothing.",
            "checks": [],
        }
    half = n // 2
    early, late = rs[:half], rs[half:]
    me, _ = _mean_ci(early)
    ml, _ = _mean_ci(late)
    by_sym: dict[str, list[float]] = {}
    for sym, r in rows:
        by_sym.setdefault(sym, []).append(r)
    sym_means = {k: _mean_ci(v)[0] for k, v in by_sym.items()}
    lo = m - (ci or 0.0)
    hi = m + (ci or 0.0)
    checks = [
        {
            "name": f"at least {FWD_PASS_N} trades",
            "ok": n >= FWD_PASS_N,
            "detail": f"{n}",
        },
        {
            "name": "average above zero by more than the margin",
            "ok": lo > 0,
            "detail": f"{m:+.3f} ±{(ci or 0):.3f}",
        },
        {"name": "first half above zero", "ok": me > 0, "detail": f"{me:+.3f}"},
        {"name": "second half above zero", "ok": ml > 0, "detail": f"{ml:+.3f}"},
        {
            "name": "both pairs above zero",
            "ok": len(sym_means) >= 2 and all(v > 0 for v in sym_means.values()),
            "detail": ", ".join(f"{k} {v:+.3f}" for k, v in sorted(sym_means.items()))
            or "no data",
        },
    ]
    if n >= FWD_KILL_N and hi < 0:
        return {
            "state": "fail",
            "text": f"Failed: average {m:+.3f}R, and even the best case in its margin ({hi:+.3f}R) is below zero after {n} trades. Stop trading this setup.",
            "checks": checks,
        }
    if all(c["ok"] for c in checks):
        return {
            "state": "pass",
            "text": f"Passed: average {m:+.3f}R ±{(ci or 0):.3f}, positive in both halves and on both pairs after {n} trades. Enough to trade at small size, not proof.",
            "checks": checks,
        }
    return {
        "state": "undecided",
        "text": f"Undecided after {n} trades: average {m:+.3f}R ±{(ci or 0):.3f}. Keep collecting and change nothing.",
        "checks": checks,
    }


@app.get("/api/stats/forward", dependencies=[Depends(require_auth)])
def forward_stats():
    """The forward test: every recorded signal that has a locked outcome, grouped by timeframe and by whether the bot
    really traded it (traded) or only followed it (tracked). R is the average per order of the ladder.
    """
    conn = db_connect()
    rows = conn.execute(
        """SELECT a.id, a.result_json, t.outcome, t.r,
                  (SELECT COUNT(*) FROM bot_orders o WHERE o.signal_id=a.id AND o.status IN ('open','closed')) AS filled
           FROM analyses a JOIN trades t ON t.analysis_id=a.id ORDER BY a.id"""
    ).fetchall()
    conn.close()
    groups: dict = {}
    allr: list[float] = []
    for _, rj, outcome, r, filled in rows:
        if outcome == "No Fill" or r is None:
            continue
        try:
            j = json.loads(rj)
            tf = int(j.get("tf") or 15)
            trig = j.get("trigger") or "ext"
            sym = str(j.get("symbol") or "?")
        except (ValueError, TypeError):
            tf, trig, sym = 15, "ext", "?"
        kind = "traded" if filled else "tracked"
        groups.setdefault(("", tf, trig, kind), []).append((sym, r))
        allr.append(r)
    out = []
    for (prof, tf, trig, kind), srs in sorted(groups.items()):
        rs = [r for _, r in srs]
        n = len(rs)
        avg = sum(rs) / n
        sd = (sum((x - avg) ** 2 for x in rs) / (n - 1)) ** 0.5 if n > 1 else 0.0
        out.append(
            {
                "tf": tf,
                "trigger": trig,
                "profile": None,
                "profile_label": None,
                "kind": kind,
                "n": n,
                "win": sum(1 for x in rs if x > 0.05) / n,
                "avg_r": round(avg, 3),
                "ci": round(1.96 * sd / n**0.5, 3) if n > 1 else None,
                "sum_r": round(sum(rs), 2),
                "verdict": forward_verdict(srs),
            }
        )
    sd_all = (
        (sum((x - sum(allr) / len(allr)) ** 2 for x in allr) / (len(allr) - 1)) ** 0.5
        if len(allr) > 1
        else 1.0
    )
    # trades one timeframe needs before its average is known to within +-0.1R
    need = int((1.96 * (sd_all or 1.0) / 0.1) ** 2)
    return {"groups": out, "need": need}


def _rblock(rs: list[float]) -> dict:
    """n, win share, average R with its margin and the total, for a list of per-order R values."""
    n = len(rs)
    if not n:
        return {"n": 0, "win": None, "avg_r": None, "ci": None, "sum_r": 0.0}
    m, ci = _mean_ci(rs)
    return {
        "n": n,
        "win": round(sum(1 for x in rs if x > 0.05) / n, 3),
        "avg_r": round(m, 3),
        "ci": round(ci, 3) if ci is not None else None,
        "sum_r": round(sum(rs), 2),
    }


def _plain(b: dict) -> str:
    """One block in words, including whether the average is distinguishable from zero."""
    if not b["n"]:
        return "no finished trades"
    s = f"{b['n']} trades, {round(b['win'] * 100)}% wins, average {b['avg_r']:+.2f}R"
    if b["ci"] is not None:
        s += f" ±{b['ci']:.2f}"
    s += f", total {b['sum_r']:+.1f}R"
    if b["ci"] is not None and abs(b["avg_r"]) <= b["ci"]:
        s += " (inside the margin of error: it says nothing either way yet)"
    return s


@app.get("/api/stats/review", dependencies=[Depends(require_auth)])
def review_stats(days: int = 7):
    """The weekly review: what the finished trades did in the last `days` days (0 = all time), next to the all-time
    record, whether the rules stayed the same, whether the data and the MT5 link were healthy, and ONE plain decision
    taken from the forward-test thresholds that are fixed in the code (the same ones the Bot page uses).
    """
    days = max(0, min(int(days), 365))
    now = int(time.time())
    since = now - days * 86400 if days else 0
    conn = db_connect()
    rows = conn.execute(
        """SELECT a.id, a.created_at, a.result_json, t.outcome, t.r, t.closed_at,
                  (SELECT COUNT(*) FROM bot_orders o WHERE o.signal_id=a.id AND o.status IN ('open','closed')) AS filled
           FROM analyses a JOIN trades t ON t.analysis_id=a.id ORDER BY a.id"""
    ).fetchall()
    trades = []
    for aid, created, rj, outcome, r, closed_at, filled in rows:
        if outcome == "No Fill" or r is None:
            continue
        try:
            j = json.loads(rj)
        except (ValueError, TypeError):
            j = {}
        kind = "traded" if filled else "tracked"
        trades.append(
            {
                "id": aid,
                "t": closed_at or created,
                "symbol": str(j.get("symbol") or "?"),
                "side": "buy" if j.get("signal") == "Reversal Up" else "sell",
                "tf": int(j.get("tf") or 15),
                "profile": "",
                "kind": kind,
                "r": float(r),
                "version": j.get("version") or "?",
            }
        )
    inwin = [x for x in trades if x["t"] >= since]

    # the decision: the same fixed thresholds as the forward test, per group, all-time
    groups: dict = {}
    for x in trades:
        groups.setdefault((x["profile"], x["tf"], x["kind"]), []).append(x)
    lines = []
    for (prof, tf, kind), g in sorted(groups.items()):
        w = [x for x in g if x["t"] >= since]
        lines.append(
            {
                "label": f"M{tf} line",
                "tf": tf,
                "kind": kind,
                "window": _rblock([x["r"] for x in w]),
                "all": _rblock([x["r"] for x in g]),
                "verdict": forward_verdict([(x["symbol"], x["r"]) for x in g]),
            }
        )
    states = [ln["verdict"]["state"] for ln in lines]
    biggest = max(
        (ln["all"]["n"] for ln in lines), default=0
    )
    if "fail" in states:
        fail = next(ln for ln in lines if ln["verdict"]["state"] == "fail")
        decision = {
            "state": "stop",
            "title": "Stop this setup",
            "text": fail["verdict"]["text"],
        }
    elif "pass" in states:
        decision = {
            "state": "live_small",
            "title": "Eligible to go live at small size",
            "text": "A line passed every check of the forward test. That is enough to trade a small live size, not proof. Keep the same rules and keep recording.",
        }
    else:
        left = max(0, FWD_PASS_N - biggest)
        decision = {
            "state": "keep",
            "title": "Keep running. Change nothing.",
            "text": (
                "No finished trades yet. Let the bot and the tracked line collect them."
                if not biggest
                else f"The longest line has {biggest} finished trades; the test needs about {FWD_PASS_N}"
                + (f" ({left} more)." if left else ".")
                + " Until then a good or bad week means nothing: the margin of error is wider than the average."
            ),
        }

    # were the rules the same the whole time?
    vers_win = sorted({x["version"] for x in inwin})
    on_current = sum(1 for x in trades if x["version"] == STRATEGY_VERSION)
    rules = {
        "version": STRATEGY_VERSION,
        "versions_in_window": vers_win,
        "changed_in_window": len(vers_win) > 1,
        "on_current_version": on_current,
        "older_version_trades": len(trades) - on_current,
    }

    # data and link health
    sym_list = sorted({s for (s,) in conn.execute("SELECT DISTINCT symbol FROM bars")})
    feed = []
    for sym in sym_list:
        crypto = SYMBOLS.get(sym, {}).get("crypto", False)
        _, hs = m5_holes(conn, sym, min(days or 14, 14))
        real = [
            (a, b)
            for a, b in hs
            if is_gap(a, b, crypto, 30 * 60 if crypto else 2 * 3600)
        ]
        feed.append(
            {
                "symbol": sym,
                "holes": len(real),
                "missing": sum((b - a) // 300 - 1 for a, b in real),
            }
        )
    slip = slippage_summary(conn)
    confirm = watch_compare(conn)
    open_now = active_count(conn)
    pending = conn.execute(
        "SELECT COUNT(*) FROM analyses a LEFT JOIN trades t ON t.analysis_id=a.id WHERE a.signal IS NOT NULL AND t.id IS NULL"
    ).fetchone()[0]
    conn.close()
    link = link_info()
    cfg = bot_cfg()
    health = {
        "ea_connected": bool(link.get("connected")),
        "ea_version": link.get("version"),
        "bot_running": get_setting("bot_running") == "1",
        "live_orders": bool(cfg.get("live")),
        "open_orders": open_now,
        "unfinished_signals": pending,
        "feed": feed,
        "slippage": slip,
    }

    win_b, all_b = _rblock([x["r"] for x in inwin]), _rblock([x["r"] for x in trades])
    by_symbol = {
        s: _rblock([x["r"] for x in inwin if x["symbol"] == s])
        for s in sorted({x["symbol"] for x in inwin})
    }
    by_kind = {
        k: _rblock([x["r"] for x in inwin if x["kind"] == k])
        for k in sorted({x["kind"] for x in inwin})
    }
    period = f"the last {days} days" if days else "all time"

    scope = f"In the last {days} days" if days else "Over all time"
    points = [f"{scope}: {_plain(win_b)}."]
    if days:
        points.append(f"All time: {_plain(all_b)}.")
    for s, b in by_symbol.items():
        points.append(f"{s.split('.')[0]} ({scope.lower()}): {_plain(b)}.")
    if rules["changed_in_window"]:
        points.append(
            f"The rules changed inside this period (versions {', '.join(vers_win)}). Results from different versions are "
            "not one test, so read this period as separate pieces."
        )
    elif rules["older_version_trades"]:
        points.append(
            f"{rules['older_version_trades']} of the {len(trades)} finished trades are from older rule versions; "
            f"{on_current} are from the current one ({STRATEGY_VERSION})."
        )
    else:
        points.append(
            f"Rules unchanged: every finished trade used version {STRATEGY_VERSION}."
            if trades
            else f"Current rules: version {STRATEGY_VERSION}."
        )
    bad_feed = [f for f in feed if f["holes"]]
    points.append(
        "Data: no missing candles."
        if not bad_feed
        else "Data: "
        + ", ".join(
            f"{f['symbol'].split('.')[0]} is missing {f['missing']} candles in {f['holes']} stretches"
            for f in bad_feed
        )
        + ". The EA repairs these when it is attached."
    )
    if not health["ea_connected"]:
        points.append(
            "MT5 is not connected right now (no recent heartbeat from the EA)."
        )
    if slip and slip.get("n"):
        points.append(
            f"Real fills ({slip['n']}): {slip['avg_r']:+.2f}R against the signal price on average"
            + (
                f"; the simulator assumed {slip['sim_avg_r']:+.2f}R."
                if slip.get("sim_avg_r") is not None
                else "."
            )
        )

    if confirm["paired"]:
        c_ = confirm["confirmed"]
        points.append(
            f"Confirmation watch ({confirm['paired']} setups finished, all time): {c_['n']} confirmed and traded for "
            f"{c_['sum_r']:+.1f}R; {confirm['expired']['n']} expired and {confirm['cancelled']['n']} had no room left (no trade). "
            "A setup has no stop while it waits: the stop is set from the new entry."
        )
    recent = sorted(inwin, key=lambda x: -x["t"])[:12]
    return {
        "confirm": confirm,
        "days": days,
        "period": period,
        "generated_at": now,
        "decision": decision,
        "window": win_b,
        "all_time": all_b,
        "by_symbol": by_symbol,
        "by_kind": by_kind,
        "lines": lines,
        "rules": rules,
        "health": health,
        "points": points,
        "recent": [
            {
                "id": x["id"],
                "t": x["t"],
                "symbol": x["symbol"],
                "side": x["side"],
                "r": round(x["r"], 2),
                "kind": x["kind"],
                "line": f"M{x['tf']}",
            }
            for x in recent
        ],
    }


@app.get("/api/bot/log", dependencies=[Depends(require_auth)])
def bot_log(after: int = 0):
    conn = db_connect()
    rows = conn.execute(
        "SELECT id, ts, level, msg FROM bot_log WHERE id > ? ORDER BY id DESC LIMIT 200",
        (after,),
    ).fetchall()
    conn.close()
    return [{"id": i, "ts": t, "level": lv, "msg": m} for i, t, lv, m in rows[::-1]]


@app.post("/api/bot/start", dependencies=[Depends(require_auth)])
def bot_start():
    cfg = bot_cfg()
    if not cfg["symbols"]:
        raise HTTPException(422, "Enable at least one symbol in the bot settings first")
    set_setting("bot_running", "1")
    names = ", ".join(SYMBOLS[s]["label"] for s in cfg["symbols"])
    blog(
        f"Bot STARTED. Watching {names}. Mode: {'LIVE, orders go to MT5' if cfg['live'] else 'DRY RUN, nothing is sent to MT5'}. "
        f"Up to {len(cfg['tps'])} orders per signal, {MAX_TRADES} active at most.",
        "signal",
    )
    if cfg["live"]:
        lk = link_info()
        if not lk["connected"]:
            blog(
                "MT5 is not connected yet: orders will wait for the EA (attach it and enable AutoTrading).",
                "warn",
            )
        elif not lk.get("orders_enabled"):
            blog(
                "MT5 is connected but the EA has Allow_Live_Orders switched off, so it will refuse orders.",
                "warn",
            )
    _last_note.clear()
    _seen_bar.clear()
    return bot_status()


@app.post("/api/bot/stop", dependencies=[Depends(require_auth)])
def bot_stop():
    set_setting("bot_running", "0")
    now = int(time.time())
    with BOT_LOCK:
        conn = db_connect()
        n_q = conn.execute(
            "UPDATE bot_orders SET status='cancelled', note='bot stopped before the order was sent', updated_at=? WHERE status IN ('queued')",
            (now,),
        ).rowcount
        n_p = conn.execute(
            "UPDATE bot_orders SET status='cancel_req', note='bot stopped', updated_at=? WHERE status IN ('sent','pending')",
            (now,),
        ).rowcount
        n_o = conn.execute(
            "SELECT COUNT(*) FROM bot_orders WHERE status='open'"
        ).fetchone()[0]
        conn.commit()
        conn.close()
    blog(
        f"Bot STOPPED. No new signals will be taken. Cancelled {n_q} queued and asked MT5 to cancel {n_p} waiting orders."
        + (f" {n_o} open positions keep their stop and target." if n_o else ""),
        "signal",
    )
    return bot_status()


class BotCfg(BaseModel):
    risk_usd: float | None = None  # dollars risked per trade for the suggested lot; None = leave alone, 0 = off
    contracts: dict[str, float] | None = None  # units of the asset per 1.00 lot
    live: bool
    tps: list[float] | None = None  # kept for older clients: each signal carries the strategy's own ladder
    symbols: list[str]
    lots: dict[str, float]
    confirm_live: bool = False
    one_campaign: bool | None = None  # None = leave the current value alone


@app.post("/api/bot/config", dependencies=[Depends(require_auth)])
def bot_set_config(c: BotCfg):
    if c.tps is not None and (
        not 1 <= len(c.tps) <= MAX_TRADES
        or any(not (x == 0 or 0.1 <= x <= 20) for x in c.tps)
    ):
        raise HTTPException(
            422,
            f"Give 1 to {MAX_TRADES} take-profit levels between 0.1R and 20R (0 = a runner with no target)",
        )
    if any(s not in SYMBOLS for s in c.symbols):
        raise HTTPException(422, "Unknown symbol")
    for s, lot in c.lots.items():
        if s not in SYMBOLS or not 0.01 <= lot <= 5:
            raise HTTPException(422, "Lot size must be between 0.01 and 5")
    if c.risk_usd is not None and not (c.risk_usd == 0 or 1 <= c.risk_usd <= 1_000_000):
        raise HTTPException(422, "Risk per trade must be between $1 and $1,000,000 (0 = off)")
    for s, k in (c.contracts or {}).items():
        if s not in SYMBOLS or not 0.0001 <= k <= 100000:
            raise HTTPException(422, "Contract size must be a positive number of units per lot")
    now = bot_cfg()
    if c.live and not now["live"] and not c.confirm_live:
        raise HTTPException(422, "Turning on live trading needs confirmation")
    set_setting("bot_live", "1" if c.live else "0")
    if c.tps is not None:
        set_setting(
            "bot_tps", ",".join(f"{x:g}" for x in sorted(c.tps, key=lambda x: (x == 0, x)))
        )  # runners last
    set_setting("bot_symbols", ",".join(c.symbols))
    if c.one_campaign is not None:
        set_setting("bot_one_campaign", "1" if c.one_campaign else "0")
    for s, lot in c.lots.items():
        set_setting(f"bot_lot_{s}", f"{lot:g}")
    if c.risk_usd is not None:
        set_setting("bot_risk_usd", "" if c.risk_usd == 0 else f"{c.risk_usd:g}")
    for s, k in (c.contracts or {}).items():
        set_setting(f"bot_contract_{s}", f"{k:g}")
    if c.live != now["live"]:
        blog(
            f"Mode changed to {'LIVE (real orders)' if c.live else 'DRY RUN (nothing sent)'}",
            "warn",
        )
    return bot_status()


class Heartbeat(BaseModel):
    symbol: str
    version: str = ""
    account: dict = {}
    orders_enabled: bool = False
    algo: bool = False
    positions: list[dict] = []
    pendings: list[dict] = []
    closed: list[dict] = []
    failed: list[dict] = []


def _oid(comment: str) -> int | None:
    if comment and comment.startswith("GS#"):
        try:
            return int(comment[3:])
        except ValueError:
            return None
    return None


@app.post("/api/bot/heartbeat", response_class=PlainTextResponse)
def bot_heartbeat(h: Heartbeat, authorization: str = Header(None)):
    """Called by the EA every few seconds. Reports the account and the orders it holds; the reply is the list of
    commands for it: PLACE;id;symbol;side;volume;entry;sl;tp;market(1/0);be_dist;trail_start_dist;trail_dist  and  CANCEL;id;ticket
    """
    if not ea_authorized(authorization):
        raise HTTPException(401, "Invalid API Key")
    if h.symbol not in SYMBOLS:
        return ""
    now = int(time.time())
    cfg = bot_cfg()
    with BOT_LOCK:
        raw = get_setting("mt5_link")
        link = json.loads(raw) if raw else {}
        was = link.get("last_seen") and now - link["last_seen"] < LINK_FRESH_S
        link.update(
            last_seen=now,
            account=h.account,
            orders_enabled=h.orders_enabled,
            algo=h.algo,
            version=h.version,
        )
        link.setdefault("symbols", {})[h.symbol] = now
        set_setting("mt5_link", json.dumps(link))
        if not was:
            acc = h.account or {}
            blog(
                f"MT5 connected: account {acc.get('login', '?')} on {acc.get('server', '?')} "
                f"({acc.get('mode', '?')}), EA {h.version}",
                "signal",
            )
        conn = db_connect()
        try:
            logs: list = []

            def L(
                m, lv="info"
            ):  # logged after the connection closes (a second writer would hit "database is locked")
                logs.append((m, lv))

            conn.row_factory = sqlite3.Row
            # what the broker really holds
            for p in h.positions:
                oid = _oid(p.get("comment", ""))
                if oid:
                    prev = conn.execute(
                        "SELECT sl, sl_now, side, entry, slip_r FROM bot_orders WHERE id=?",
                        (oid,),
                    ).fetchone()
                    conn.execute(
                        "UPDATE bot_orders SET status='open', ticket=?, open_price=?, profit=?, sl_now=?, updated_at=? WHERE id=? AND status IN ('queued','sent','pending','open','cancel_req')",
                        (
                            p.get("ticket"),
                            p.get("price_open"),
                            p.get("profit"),
                            p.get("sl"),
                            now,
                            oid,
                        ),
                    )
                    if prev and prev["slip_r"] is None and p.get("price_open"):
                        # what the fill cost against the signal price, in R (for buys this includes the spread, as in the simulator)
                        risk_f = abs(prev["entry"] - prev["sl"]) or 1
                        po = p["price_open"]
                        slip = (
                            (po - prev["entry"])
                            if prev["side"] == "buy"
                            else (prev["entry"] - po)
                        ) / risk_f
                        conn.execute(
                            "UPDATE bot_orders SET slip_r=? WHERE id=? AND slip_r IS NULL",
                            (round(slip, 4), oid),
                        )
                        L(
                            f"Order #{oid} filled at {po:.2f}: {slip:+.3f}R vs the signal price ({'worse' if slip > 0.0005 else 'better' if slip < -0.0005 else 'same'})",
                            "order",
                        )
                    if (
                        prev
                        and p.get("sl")
                        and abs((p["sl"]) - (prev["sl_now"] or prev["sl"])) > 1e-6
                    ):
                        L(f"Order #{oid} stop moved to {p['sl']:.2f}", "order")
            for p in h.pendings:
                oid = _oid(p.get("comment", ""))
                if oid:
                    conn.execute(
                        "UPDATE bot_orders SET status=CASE WHEN status='cancel_req' THEN 'cancel_req' ELSE 'pending' END, ticket=?, updated_at=? WHERE id=? AND status IN ('queued','sent','pending','cancel_req')",
                        (p.get("ticket"), now, oid),
                    )
            for c in h.closed:
                oid = _oid(c.get("comment", ""))
                if not oid:
                    continue
                o = conn.execute(
                    "SELECT * FROM bot_orders WHERE id=?", (oid,)
                ).fetchone()
                if o and o["status"] != "closed":
                    risk = abs(o["entry"] - o["sl"]) or 1
                    op = c.get("price_open") or o["open_price"] or o["entry"]
                    # An old deal can carry the same GS#id as a new order (ids restart after a database reset). A real
                    # fill is on this order's symbol, near its entry.
                    stale = (
                        o["symbol"] != h.symbol
                        or not (o["volume"] or 0) > 0
                        or abs(op - o["entry"]) > 3 * risk
                    )
                    if stale:
                        if oid not in _stale_closes:
                            _stale_closes.add(oid)
                            L(
                                f"Ignored a closed MT5 deal tagged GS#{oid} ({h.symbol} at {op}): it does not match order #{oid} ({o['symbol']}, {o['status']}, entry {o['entry']})",
                                "warn",
                            )
                        continue
                    r = (
                        (c["price_close"] - op)
                        if o["side"] == "buy"
                        else (op - c["price_close"])
                    ) / risk
                    conn.execute(
                        "UPDATE bot_orders SET status='closed', close_price=?, profit=?, r=?, updated_at=? WHERE id=?",
                        (c.get("price_close"), c.get("profit"), round(r, 2), now, oid),
                    )
                    L(
                        f"Order #{oid} {o['symbol']} {o['side'].upper()} closed at {c['price_close']}: {r:+.2f}R, {c.get('profit', 0):+.2f} {h.account.get('currency', '')}",
                        "win" if r > 0 else "loss",
                    )
            for f in h.failed:
                oid = _oid(f"GS#{f.get('id')}")
                if oid:
                    conn.execute(
                        "UPDATE bot_orders SET status='failed', note=?, updated_at=? WHERE id=? AND status IN ('queued','sent')",
                        (str(f.get("reason", ""))[:200], now, oid),
                    )
                    L(f"Order #{oid} failed in MT5: {f.get('reason')}", "error")
            # orders the EA no longer holds: a cancelled/expired pending, or a sent order that never appeared
            held = {
                _oid(x.get("comment", "")) for x in h.positions + h.pendings + h.closed
            }
            for o in conn.execute(
                "SELECT * FROM bot_orders WHERE symbol=? AND status IN ('sent','pending','cancel_req','open')",
                (h.symbol,),
            ).fetchall():
                if o["id"] in held or now - o["updated_at"] < 60:
                    continue
                if o["status"] == "open":
                    continue  # closed deals arrive in `closed`; keep it open until they do
                conn.execute(
                    "UPDATE bot_orders SET status='cancelled', updated_at=?, note=COALESCE(note,'') || ' (gone from MT5)' WHERE id=?",
                    (now, o["id"]),
                )
            conn.commit()
            # commands
            lines = []
            for o in conn.execute(
                "SELECT * FROM bot_orders WHERE symbol=? AND status='cancel_req'",
                (h.symbol,),
            ).fetchall():
                if o["ticket"]:
                    lines.append(f"CANCEL;{o['id']};{o['ticket']}")
            if cfg["running"] and cfg["live"]:
                if h.orders_enabled and h.algo:
                    for o in conn.execute(
                        "SELECT * FROM bot_orders WHERE symbol=? AND status='queued' ORDER BY id",
                        (h.symbol,),
                    ).fetchall():
                        sc = sim_cfg()
                        risk_ = abs(o["entry"] - o["sl"])
                        mg = manage_args(sc)
                        be_d, ts_d, tr_d = (
                            round((mg[k] or 0) * risk_, 5)
                            for k in ("be_r", "trail_start_r", "trail_r")
                        )  # price distances, so the EA needs no knowledge of R
                        lines.append(
                            f"PLACE;{o['id']};{o['symbol']};{o['side']};{o['volume']};{o['entry']};{o['sl']};{o['tp']};{1 if sc['entry_mode'] == 'market' else 0};{be_d};{ts_d};{tr_d}"
                        )
                        conn.execute(
                            "UPDATE bot_orders SET status='sent', updated_at=? WHERE id=?",
                            (now, o["id"]),
                        )
                        L(
                            f"Order #{o['id']} sent to MT5: {o['side'].upper()} {o['volume']} {o['symbol']} @ {o['entry']:.2f}, SL {o['sl']:.2f}, TP {'runner' if not o['tp'] else format(o['tp'], '.2f')}",
                            "order",
                        )
                    conn.commit()
        finally:
            conn.close()
    for m, lv in logs:
        blog(m, lv)
    return "\n".join(lines)


# ---------------------------------------------------------------- maintenance (clear junk and caches)
# Never touched here: signals, trades, users, settings, bars. Those are the record.

JUNK_STATUSES = (
    "dry",
    "skipped",
    "cancelled",
    "failed",
)  # bot orders that never became a trade
ROOT = os.path.dirname(os.path.abspath(__file__))


def _backup_files() -> list[str]:
    d = os.path.dirname(os.path.abspath(DB_FILE)) or "."
    base = os.path.basename(DB_FILE)
    return [
        os.path.join(d, f)
        for f in os.listdir(d)
        if f.startswith(base) and f.endswith(".bak")
    ]


def _pycache_dirs() -> list[str]:
    out = []
    for dp, dn, _ in os.walk(ROOT):
        dn[:] = [x for x in dn if x not in ("venv", "node_modules", ".git")]
        if os.path.basename(dp) == "__pycache__":
            out.append(dp)
    return out


def _dir_bytes(path: str) -> int:
    return sum(
        os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(path) for f in fs
    )


@app.get("/api/maintenance", dependencies=[Depends(require_auth)])
def maintenance_preview():
    conn = db_connect()
    page = conn.execute("PRAGMA page_size").fetchone()[0]
    free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    log_rows = conn.execute("SELECT COUNT(*) FROM bot_log").fetchone()[0]
    q = ",".join("?" * len(JUNK_STATUSES))
    junk = conn.execute(
        f"SELECT COUNT(*) FROM bot_orders WHERE status IN ({q})", JUNK_STATUSES
    ).fetchone()[0]
    conn.close()
    now = time.time()
    backups = [
        {
            "name": os.path.basename(f),
            "bytes": os.path.getsize(f),
            "age_days": int((now - os.path.getmtime(f)) // 86400),
        }
        for f in _backup_files()
    ]
    pyc = _pycache_dirs()
    return {
        "db_bytes": os.path.getsize(DB_FILE),
        "reclaimable_bytes": free * page,
        "caches": len(_CTX_CACHE) + len(_REAL_CACHE) + len(_seen_bar) + len(_last_note),
        "log_rows": log_rows,
        "junk_orders": junk,
        "backups": backups,
        "pycache": {"dirs": len(pyc), "bytes": sum(_dir_bytes(d) for d in pyc)},
    }


class CleanReq(BaseModel):
    caches: bool = False
    log: bool = False
    orders: bool = False
    backups: bool = False
    pycache: bool = False
    vacuum: bool = False


@app.post("/api/maintenance/clean", dependencies=[Depends(require_auth)])
def maintenance_clean(c: CleanReq):
    done: dict = {}
    before = os.path.getsize(DB_FILE)
    if c.caches:
        done["caches"] = (
            len(_CTX_CACHE) + len(_REAL_CACHE) + len(_seen_bar) + len(_last_note)
        )
        _CTX_CACHE.clear()
        _REAL_CACHE.clear()  # finished results are rebuilt from the candles on demand
        _seen_bar.clear()
        _last_note.clear()  # rebuilt on demand; login lockouts are kept
    conn = db_connect()
    try:
        if c.log:
            done["log_rows"] = conn.execute("DELETE FROM bot_log").rowcount
        if (
            c.orders
        ):  # never an order that is queued, sent, pending, open or being cancelled
            q = ",".join("?" * len(JUNK_STATUSES))
            done["orders"] = conn.execute(
                f"DELETE FROM bot_orders WHERE status IN ({q})", JUNK_STATUSES
            ).rowcount
        conn.commit()
        if c.vacuum:
            try:
                conn.execute("VACUUM")
                done["vacuum"] = "ok"
            except sqlite3.OperationalError as e:
                done["vacuum"] = f"skipped, database busy ({e}); try again in a moment"
    finally:
        conn.close()
    if c.backups:
        n = 0
        for f in _backup_files():
            try:
                os.remove(f)
                n += 1
            except OSError:
                pass
        done["backups"] = n
    if c.pycache:
        import shutil

        n = 0
        for d in _pycache_dirs():
            shutil.rmtree(d, ignore_errors=True)
            n += 1
        done["pycache"] = n
    done["freed_bytes"] = max(0, before - os.path.getsize(DB_FILE))
    if c.log:
        blog("Maintenance: log cleared")
    return done


# ---------------------------------------------------------------- the built website (production)
# `pnpm build` writes frontend/dist. When it exists the backend serves it, so one program and one address
# (http://127.0.0.1:8000, or your Tailscale address) carry both the site and the API. This must stay the last route.


@app.get("/{path:path}", include_in_schema=False)
def serve_site(path: str):
    if path.startswith("api/") or not os.path.exists(_INDEX):
        raise HTTPException(404, "Not found")
    full = os.path.realpath(os.path.join(_DIST, path))
    if full.startswith(os.path.realpath(_DIST) + os.sep) and os.path.isfile(full):
        return FileResponse(full)
    return FileResponse(
        _INDEX
    )  # a page route such as /app/dashboard: the React router handles it
