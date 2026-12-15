import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from bisect import bisect_right

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

import config
import migrations
from sim import simulate
from structure import (
    aggregate as agg_bars,
    analyze as struct_analyze,
    report as struct_report,
)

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
    server console (length and where it first differs, never the characters), at most once every 30 seconds."""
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
    work at the same time; the 30 s wait lets a writer queue behind another writer instead of failing at once."""
    conn = sqlite3.connect(DB_FILE, timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA synchronous = NORMAL")  # safe with WAL, and much fewer disk syncs per write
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
    "XAUUSD.m": {"label": "Gold", "short": "XAU", "point": 0.01, "crypto": False},
    "BTCUSD.m": {"label": "Bitcoin", "short": "BTC", "point": 0.01, "crypto": True},
}
DEFAULT_SYMBOL = "XAUUSD.m"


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


@app.post("/api/ingest/bulk")
def ingest_bulk(body: BulkBars, authorization: str = Header(None)):
    """History backfill: many bars per request instead of one HTTP call per bar."""
    if not ea_authorized(authorization):
        raise HTTPException(status_code=401, detail="Invalid API Key")
    if len(body.bars) > 2000:
        raise HTTPException(422, "At most 2000 bars per request")
    conn = db_connect()
    try:
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO bars (symbol, timeframe, time, open, high, low, close, volume, spread) VALUES (?,?,?,?,?,?,?,?,?)",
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
    return {"status": "success", "received": len(body.bars), "inserted": inserted}


# ---------------------------------------------------------------- status


@app.get("/api/status", dependencies=[Depends(require_auth)])
def status():
    conn = db_connect()
    rows = conn.execute(
        "SELECT symbol, timeframe, MAX(time), COUNT(*) FROM bars GROUP BY symbol, timeframe"
    ).fetchall()
    n = conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
    conn.close()
    now = int(time.time())
    feeds = [
        {"symbol": s, "timeframe": tf, "last_bar": t, "age_s": now - t, "bars": c}
        for s, tf, t, c in rows
    ]
    # Live if any M5 feed has a bar newer than 15 min (gold is closed on weekends).
    live = any(f["age_s"] < 900 for f in feeds)
    return {"live": live, "feeds": feeds, "analyses": n}


# ---------------------------------------------------------------- EA signal feed


@app.get("/api/signals/active", response_class=PlainTextResponse)
def active_signals(authorization: str = Header(None)):
    """Plain-text feed for the MT5 EA (same API key as /api/ingest).
    One line per signal still waiting to be simulated: id;direction;level;created_utc;symbol
    """
    if not ea_authorized(authorization):
        raise HTTPException(401, "Invalid API Key")
    cutoff = int(time.time()) - 2 * 86400
    conn = db_connect()
    rows = conn.execute(
        """SELECT a.id, a.signal, a.result_json, a.created_at FROM analyses a
           LEFT JOIN trades t ON t.analysis_id = a.id
           WHERE a.signal IS NOT NULL AND t.id IS NULL AND a.created_at >= ?
           ORDER BY a.id""",
        (cutoff,),
    ).fetchall()
    conn.close()
    out = []
    for i, sig, rj, t in rows:
        j = json.loads(rj)
        out.append(f"{i};{sig};{j['level']};{t};{j.get('symbol') or DEFAULT_SYMBOL}")
    return "\n".join(out)


# ---------------------------------------------------------------- market structure


HTF_NAMES = {15: "M15", 30: "M30", 60: "H1"}


def session_of(utc_hour: int) -> str:
    """Rough gold sessions in UTC: Asian 22-07, London 07-12, New York 12-22."""
    if utc_hour >= 22 or utc_hour < 7:
        return "asian"
    return "london" if utc_hour < 12 else "newyork"


def htf_bias(
    m5: list[dict], times: list[int], cut_t: int, tf: int, crypto: bool = False
) -> dict | None:
    """Structure bias of timeframe `tf` using only completed M5 bars with time <= cut_t."""
    k = bisect_right(times, cut_t)
    cs = agg_bars(m5[max(0, k - 3000) : k], tf)
    if len(cs) < 26:
        return None
    st = struct_analyze(cs, 3 if tf < 60 else 2, None, crypto)
    return {"bias": st["bias"], "phase": st["phase"]}


def htf_tag(side: str, tf: int, htf: dict) -> str:
    """with / mixed / against the higher timeframes (only those above the entry timeframe)."""
    want = "bullish" if side == "buy" else "bearish"
    higher = [(t, htf.get(HTF_NAMES[t])) for t in (15, 30, 60) if t > tf]
    if not higher:
        return "n/a"
    top = higher[-1][1]
    if top is None or top["bias"] == "none":
        return "unknown"
    if top["bias"] != want:
        return "against"
    return "mixed" if any(b and b["bias"] != want for _, b in higher[:-1]) else "with"


def market_view(
    conn,
    cfg: dict,
    as_of: int,
    tf: int | None = None,
    n: int | None = None,
    symbol: str | None = None,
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
    off = int(float(cfg["broker_offset_h"]) * 3600)
    t_b = as_of + off
    rows = conn.execute(
        "SELECT time, open, high, low, close FROM bars WHERE symbol=? AND timeframe='5' AND time<=? ORDER BY time DESC LIMIT 6000",
        (symbol, t_b - 300),
    ).fetchall()
    if not rows:
        raise HTTPException(
            422, f"No {symbol} bars yet. Is the EA attached to that chart and syncing?"
        )
    m5 = [dict(zip(("time", "open", "high", "low", "close"), r)) for r in rows][::-1]
    m5_times = [b["time"] for b in m5]
    bars = agg_bars(m5, tf)
    if len(bars) < 2 * n + 20:
        raise HTTPException(
            422,
            f"Not enough {symbol} bars before this time ({len(bars)} candles). Is the EA syncing?",
        )
    rules = {
        "retrace": float(cfg["entry_retrace"]),
        "wick": float(cfg["entry_wick"]),
        "buffer": float(cfg["entry_buffer"]),
        "floor": float(cfg["entry_floor"]),
        "rr": float(cfg["sim_rr"]),
    }
    st = struct_analyze(bars, n, rules, crypto)
    first = max(0, len(bars) - 600)
    entries = [e for e in st.pop("entries") if e["i"] >= first]
    for (
        e
    ) in (
        entries
    ):  # what the higher timeframes and the session said when this entry formed
        close_b = e["t"] + tf * 60
        cut = close_b - 300
        htf = {
            HTF_NAMES[t]: htf_bias(m5, m5_times, cut, t, crypto)
            for t in (15, 30, 60)
            if t > tf
        }
        e["context"] = {
            "htf": htf,
            "htf_tag": htf_tag(e["side"], tf, htf),
            "session": session_of(((close_b - off) // 3600) % 24),
        }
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
        HTF_NAMES[t]: htf_bias(m5, m5_times, t_b - 300, t, crypto) for t in (15, 30, 60)
    }
    rep = struct_report({**st, "entries": entries, "bars": len(bars)}, tf, htf_now)
    st.update(tf=tf, n=n)
    return {
        "symbol": symbol,
        "tf": tf,
        "n": n,
        "as_of": as_of,
        "offset_h": float(cfg["broker_offset_h"]),
        "age_s": t_b - rows[0][0],
        "bars": [dict(b, idx=first + k) for k, b in enumerate(bars[first:])],
        "forming": forming,
        "structure": st,
        "entries": entries,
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
        return market_view(conn, sim_cfg(), at or int(time.time()), tf, n, symbol)
    finally:
        conn.close()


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
    cfg = sim_cfg()
    conn = db_connect()
    try:
        v = market_view(
            conn, cfg, body.at or int(time.time()), body.tf, body.n, body.symbol
        )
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
    setup = f"{'Shift' if e['type'] == 'shift' else 'Trend continuation'} {e['side']} on a {'lower high' if e['side'] == 'sell' else 'higher low'}"
    result = {
        "signal": e["dir"],
        "symbol": v["symbol"],
        "level": e["entry"],
        "sl": e["sl"],
        "tp": e["tp"],
        "type": e["type"],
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
                    (now + int(float(sim_cfg()["broker_offset_h"]) * 3600) - r[0])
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
    return [
        {
            "id": i,
            "created_at": t,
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
    "sim_atr_mult": "1.0",
    "sim_rr": "2.0",
    "broker_offset_h": "0",
    "sim_symbol": "XAUUSD.m",
    "sim_point": "0.01",
    "sim_fill_bars": "24",
    "struct_tf": "15",
    "struct_swing": "3",
    "entry_retrace": "0.3",
    "entry_wick": "2.0",
    "entry_buffer": "0.2",
    "entry_floor": "0.75",  # minimum stop distance in ATR14 (backtest: removes noise-sized stops)
    "entry_mode": "market",  # market = fill at the next open; limit = wait for price to return to the entry
    # Stop management after the fill, in R (multiples of the initial stop distance). 0 turns a step off.
    "manage_be_r": "1.0",  # move the stop to breakeven once price is this far in profit
    "manage_trail_start_r": "1.5",  # start trailing at this much profit
    "manage_trail_r": "1.5",  # keep the stop this far behind the best price
}


def manage_args(cfg: dict) -> dict:
    """Stop-management settings as the simulator's arguments (None = that step is off)."""
    f = lambda k: float(cfg[k]) or None  # noqa: E731
    return {"be_r": f("manage_be_r"), "trail_start_r": f("manage_trail_start_r"), "trail_r": f("manage_trail_r")}


def sim_tps() -> list[float] | None:
    """The bot's take-profit ladder for the simulator. A level of 0 means a runner (no target)."""
    t = [RUNNER_R if x == 0 else x for x in bot_cfg()["tps"]]
    return t or None


def sim_cfg() -> dict:
    return {k: get_setting(k) or v for k, v in SIM_DEFAULTS.items()}


class SimCfg(BaseModel):
    sim_rr: float
    broker_offset_h: float
    sim_fill_bars: int = 24
    struct_tf: int = 15
    struct_swing: int = 3
    entry_retrace: float = 0.3
    entry_wick: float = 2.0
    entry_buffer: float = 0.2
    entry_floor: float = 0.75
    entry_mode: str = "market"
    manage_be_r: float = 1.0
    manage_trail_start_r: float = 1.5
    manage_trail_r: float = 1.5


@app.get("/api/settings/sim", dependencies=[Depends(require_auth)])
def read_sim_cfg():
    return sim_cfg()


@app.post("/api/settings/sim", dependencies=[Depends(require_auth)])
def write_sim_cfg(c: SimCfg):
    if (
        c.sim_rr <= 0
        or not 0 <= c.entry_retrace < 1
        or c.entry_wick < 0
        or c.entry_buffer < 0
        or c.entry_floor < 0
        or not 0 <= c.manage_be_r <= 10
        or not 0 <= c.manage_trail_start_r <= 20
        or not 0 <= c.manage_trail_r <= 10
    ):
        raise HTTPException(
            422, "R target must be positive, pullback 0-1, wick and buffer not negative"
        )
    if c.struct_tf not in (5, 15, 30, 60) or not 1 <= c.struct_swing <= 10:
        raise HTTPException(
            422, "Structure timeframe must be 5, 15, 30 or 60 and swing size 1-10"
        )
    if c.entry_mode not in ("market", "limit"):
        raise HTTPException(422, "Entry mode must be market or limit")
    for k, v in c.model_dump().items():
        set_setting(k, str(v))
    return sim_cfg()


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
    ):  # audit view: the outcome is never recomputed; only derived labels are added when missing
        out = json.loads(locked["result_json"])
        an_ = json.loads(a["result_json"])
        out.setdefault("setup", an_.get("setup"))
        out.setdefault("structure", an_.get("structure"))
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

    cfg = sim_cfg()
    analysis = json.loads(a["result_json"])
    sym = analysis.get("symbol") or DEFAULT_SYMBOL
    level = analysis["level"]
    t0 = a["created_at"] + int(
        float(cfg["broker_offset_h"]) * 3600
    )  # UTC -> broker clock
    cols = "time, open, high, low, close, spread"
    q = f"SELECT {cols} FROM bars WHERE symbol=? AND timeframe='5' AND time"
    before = [
        dict(r)
        for r in conn.execute(q + " < ? ORDER BY time DESC LIMIT 900", (sym, t0))
    ][::-1]
    after = [
        dict(r)
        for r in conn.execute(
            q + " >= ? AND time <= ? ORDER BY time LIMIT 2000",
            (
                sym,
                t0,
                int(time.time()) + int(float(cfg["broker_offset_h"]) * 3600) - 300,
            ),
        )
    ]
    try:
        res = simulate(
            before,
            after,
            a["signal"],
            level,
            float(cfg["sim_atr_mult"]),
            float(cfg["sim_rr"]),
            SYMBOLS[sym]["point"],
            int(float(cfg["sim_fill_bars"])),
            analysis.get("sl"),
            cfg["entry_mode"],
            sim_tps(),
            **manage_args(cfg),
        )
    except ValueError as e:
        conn.close()
        raise HTTPException(422, str(e))
    if after and after[0]["time"] - t0 > 1800:
        res.setdefault("events", []).insert(
            0,
            {
                "i": 0,
                "t": after[0]["time"],
                "msg": f"WARNING: first available bar is {(after[0]['time'] - t0) // 60} min after the signal (data gap)",
            },
        )
    res.update(
        analysis_id=analysis_id,
        setup=analysis.get("setup"),
        context=analysis.get("context")
        or entry_context(conn, cfg, analysis_id, analysis),
        structure=analysis.get("structure"),
        symbol=sym,
        locked=False,
        params={
            "atr_mult": cfg["sim_atr_mult"],
            "rr": cfg["sim_rr"],
            "mode": cfg["entry_mode"],
            "tps": bot_cfg()["tps"],
            **manage_args(cfg),
        },
    )
    if res["status"] not in ("closed", "no_fill"):
        # a trade that is still running: show the candle that is forming right now (display only, the result
        # above is decided on closed candles only, so a candle that has not finished can never close a trade)
        now_b = int(time.time()) + int(float(cfg["broker_offset_h"]) * 3600)
        fr = conn.execute(
            "SELECT time, open, high, low, close, spread FROM bars WHERE symbol=? AND timeframe='5' AND time>? AND time<=? ORDER BY time DESC LIMIT 1",
            (sym, now_b - 300, now_b),
        ).fetchone()
        if fr:
            nxt = res["bars"][-1]["idx"] + 1 if res.get("bars") else 0
            res["forming"] = {**dict(fr), "idx": nxt, "forming": True}
        res["as_of"] = int(time.time())
    if res["status"] in ("closed", "no_fill"):
        conn.execute(
            "INSERT OR IGNORE INTO trades (analysis_id, closed_at, outcome, r, result_json) VALUES (?,?,?,?,?)",
            (analysis_id, int(time.time()), res["outcome"], res["r"], json.dumps(res)),
        )
        conn.commit()
        res["locked"] = True
    conn.close()
    return res


# ---------------------------------------------------------------- dashboard


_CTX_CACHE: dict[int, dict | None] = {}


def entry_context(conn, cfg: dict, aid: int, j: dict) -> dict | None:
    """Context for a saved signal that predates context saving, rebuilt from the same bars. The stored
    record is not modified; the result is cached because it can never change."""
    if aid in _CTX_CACHE:
        return _CTX_CACHE[aid]
    e, ctx = j.get("entry"), None
    if e and j.get("tf"):
        tf, off = int(j["tf"]), int(float(cfg["broker_offset_h"]) * 3600)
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
        htf = {
            HTF_NAMES[t]: htf_bias(m5, times, close_b - 300, t, crypto)
            for t in (15, 30, 60)
            if t > tf
        }
        ctx = {
            "htf": htf,
            "htf_tag": htf_tag(e["side"], tf, htf),
            "session": session_of(((close_b - off) // 3600) % 24),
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
    "bot_symbols": "XAUUSD.m,BTCUSD.m",
    "bot_lot_XAUUSD.m": "0.01",
    "bot_lot_BTCUSD.m": "0.01",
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
        "max_trades": MAX_TRADES,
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
    tps = cfg["tps"]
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
            ("runner" if r == 0 else f"{(entry - r * risk if sell else entry + r * risk):.2f} ({r:g}R)")
            for r in tps
        )
    )


_seen_bar: dict[str, int] = {}
_last_note: dict[str, str] = {}


def scan_symbol(sym: str, cfg: dict):
    conn = db_connect()
    try:
        scfg = sim_cfg()
        label = SYMBOLS[sym]["label"]
        try:
            v = market_view(conn, scfg, int(time.time()), None, None, sym)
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
        last_bar = v["bars"][-1]["time"]
        rep = v["report"]
        new_bar = _seen_bar.get(sym) != last_bar
        _seen_bar[sym] = last_bar
        if rep.get("active") is None:
            if new_bar:
                st = v["structure"]
                blog(
                    f"{label} M{v['tf']}: {st['bias']} structure, {rep['entry_status']}"
                )
            return
        e = v["entries"][-1]
        sid, existing = _store_signal(conn, v, e)
        if conn.execute(
            "SELECT COUNT(*) FROM bot_orders WHERE signal_id=?", (sid,)
        ).fetchone()[0]:
            return  # already handled
        blog(
            f"SIGNAL #{sid} {label}: {e['side'].upper()} {'shift' if e['type'] == 'shift' else 'continuation'} "
            f"at {e['entry']:.2f}, stop {e['sl']:.2f} ({'saved to Analysis' if not existing else 'already in Analysis'})",
            "signal",
        )
        last = conn.execute(
            "SELECT close FROM bars WHERE symbol=? AND timeframe='5' ORDER BY time DESC LIMIT 1",
            (sym,),
        ).fetchone()
        with BOT_LOCK:
            note = queue_orders(conn, cfg, sid, sym, e, last[0])
            if note.endswith(
                "skipped"
            ):  # remember we looked, so the same signal is not retried every cycle
                conn.execute(
                    "INSERT INTO bot_orders (signal_id, symbol, side, volume, entry, sl, tp, tp_r, status, created_at, updated_at, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        sid,
                        sym,
                        e["side"],
                        0,
                        e["entry"],
                        e["sl"],
                        e["tp"],
                        0,
                        "skipped",
                        int(time.time()),
                        int(time.time()),
                        note,
                    ),
                )
                conn.commit()
        blog(f"Signal #{sid}: {note}", "warn" if note.endswith("skipped") else "order")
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


def bot_loop():
    while True:
        try:
            cfg = bot_cfg()
            if cfg["running"]:
                for sym in cfg["symbols"]:
                    scan_symbol(sym, cfg)
                housekeeping(cfg)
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
            "SELECT * FROM bot_orders WHERE status != 'skipped' ORDER BY id DESC LIMIT 30"
        )
    ]
    n_active = active_count(conn)
    last_log = conn.execute("SELECT COALESCE(MAX(id),0) FROM bot_log").fetchone()[0]
    conn.close()
    return {
        "config": cfg,
        "link": link_info(),
        "active": n_active,
        "orders": orders,
        "last_log": last_log,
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
    live: bool
    tps: list[float]
    symbols: list[str]
    lots: dict[str, float]
    confirm_live: bool = False


@app.post("/api/bot/config", dependencies=[Depends(require_auth)])
def bot_set_config(c: BotCfg):
    if not 1 <= len(c.tps) <= MAX_TRADES or any(not (x == 0 or 0.1 <= x <= 20) for x in c.tps):
        raise HTTPException(
            422, f"Give 1 to {MAX_TRADES} take-profit levels between 0.1R and 20R (0 = a runner with no target)"
        )
    if any(s not in SYMBOLS for s in c.symbols):
        raise HTTPException(422, "Unknown symbol")
    for s, lot in c.lots.items():
        if s not in SYMBOLS or not 0.01 <= lot <= 5:
            raise HTTPException(422, "Lot size must be between 0.01 and 5")
    now = bot_cfg()
    if c.live and not now["live"] and not c.confirm_live:
        raise HTTPException(422, "Turning on live trading needs confirmation")
    set_setting("bot_live", "1" if c.live else "0")
    set_setting("bot_tps", ",".join(f"{x:g}" for x in sorted(c.tps, key=lambda x: (x == 0, x))))  # runners last
    set_setting("bot_symbols", ",".join(c.symbols))
    for s, lot in c.lots.items():
        set_setting(f"bot_lot_{s}", f"{lot:g}")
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
                    prev = conn.execute("SELECT sl, sl_now, side FROM bot_orders WHERE id=?", (oid,)).fetchone()
                    conn.execute(
                        "UPDATE bot_orders SET status='open', ticket=?, open_price=?, profit=?, sl_now=?, updated_at=? WHERE id=? AND status IN ('queued','sent','pending','open','cancel_req')",
                        (p.get("ticket"), p.get("price_open"), p.get("profit"), p.get("sl"), now, oid),
                    )
                    if prev and p.get("sl") and abs((p["sl"]) - (prev["sl_now"] or prev["sl"])) > 1e-6:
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
                o = conn.execute("SELECT * FROM bot_orders WHERE id=?", (oid,)).fetchone()
                if o and o["status"] != "closed":
                    risk = abs(o["entry"] - o["sl"]) or 1
                    op = c.get("price_open") or o["open_price"] or o["entry"]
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
            held = {_oid(x.get("comment", "")) for x in h.positions + h.pendings + h.closed}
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
                            round((mg[k] or 0) * risk_, 5) for k in ("be_r", "trail_start_r", "trail_r")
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

JUNK_STATUSES = ("dry", "skipped", "cancelled", "failed")  # bot orders that never became a trade
ROOT = os.path.dirname(os.path.abspath(__file__))


def _backup_files() -> list[str]:
    d = os.path.dirname(os.path.abspath(DB_FILE)) or "."
    base = os.path.basename(DB_FILE)
    return [os.path.join(d, f) for f in os.listdir(d) if f.startswith(base) and f.endswith(".bak")]


def _pycache_dirs() -> list[str]:
    out = []
    for dp, dn, _ in os.walk(ROOT):
        dn[:] = [x for x in dn if x not in ("venv", "node_modules", ".git")]
        if os.path.basename(dp) == "__pycache__":
            out.append(dp)
    return out


def _dir_bytes(path: str) -> int:
    return sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(path) for f in fs)


@app.get("/api/maintenance", dependencies=[Depends(require_auth)])
def maintenance_preview():
    conn = db_connect()
    page = conn.execute("PRAGMA page_size").fetchone()[0]
    free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    log_rows = conn.execute("SELECT COUNT(*) FROM bot_log").fetchone()[0]
    q = ",".join("?" * len(JUNK_STATUSES))
    junk = conn.execute(f"SELECT COUNT(*) FROM bot_orders WHERE status IN ({q})", JUNK_STATUSES).fetchone()[0]
    conn.close()
    now = time.time()
    backups = [
        {"name": os.path.basename(f), "bytes": os.path.getsize(f), "age_days": int((now - os.path.getmtime(f)) // 86400)}
        for f in _backup_files()
    ]
    pyc = _pycache_dirs()
    return {
        "db_bytes": os.path.getsize(DB_FILE),
        "reclaimable_bytes": free * page,
        "caches": len(_CTX_CACHE) + len(_seen_bar) + len(_last_note),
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
        done["caches"] = len(_CTX_CACHE) + len(_seen_bar) + len(_last_note)
        _CTX_CACHE.clear(); _seen_bar.clear(); _last_note.clear()  # rebuilt on demand; login lockouts are kept
    conn = db_connect()
    try:
        if c.log:
            done["log_rows"] = conn.execute("DELETE FROM bot_log").rowcount
        if c.orders:  # never an order that is queued, sent, pending, open or being cancelled
            q = ",".join("?" * len(JUNK_STATUSES))
            done["orders"] = conn.execute(f"DELETE FROM bot_orders WHERE status IN ({q})", JUNK_STATUSES).rowcount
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
                os.remove(f); n += 1
            except OSError:
                pass
        done["backups"] = n
    if c.pycache:
        import shutil
        n = 0
        for d in _pycache_dirs():
            shutil.rmtree(d, ignore_errors=True); n += 1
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
    return FileResponse(_INDEX)  # a page route such as /app/dashboard: the React router handles it
