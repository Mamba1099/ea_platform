"""Versioned database migrations for market_data.db.

How it works
- SQLite keeps a number in the file header (PRAGMA user_version). It starts at 0.
- MIGRATIONS is an ordered list. Entry N takes the database from version N-1 to N.
- On start-up, run() applies every entry the database has not seen yet, each in its own transaction.
  If a step fails it is rolled back, the version is not advanced and start-up stops with a clear error.
- Before the first pending step, the file is copied to market_data.db.v<current>.bak (git-ignored).

To change the schema later: append ONE new entry to MIGRATIONS. Never edit or reorder an entry that
has already shipped, because databases that ran it will not run it again.
A step is either a list of SQL strings or a function taking the connection.
New tables belong in init_db() (CREATE TABLE IF NOT EXISTS) so a fresh database is created complete;
use a migration for anything that changes a table that may already hold data.
"""

import os
import sqlite3


def _drop_barchart_columns(conn: sqlite3.Connection):
    """The retired Barchart flow stored these on every analysis; nothing reads them now."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(analyses)")}
    for c in ("spot", "futures", "image", "rows_json"):
        if c in cols:
            conn.execute(f"ALTER TABLE analyses DROP COLUMN {c}")


def _add_sl_now(conn: sqlite3.Connection):
    """The stop an open order has right now (it moves with breakeven and trailing)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bot_orders)")}
    if "sl_now" not in cols:
        conn.execute("ALTER TABLE bot_orders ADD COLUMN sl_now REAL")


def _add_slip_r(conn: sqlite3.Connection):
    """What each fill cost against the signal price, in R (positive = worse)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bot_orders)")}
    if "slip_r" not in cols:
        conn.execute("ALTER TABLE bot_orders ADD COLUMN slip_r REAL")


def _add_mapped(conn: sqlite3.Connection):
    """Every entry the engine mapped, with its simulated outcome, kept so results can be compared over time."""
    conn.execute("""CREATE TABLE IF NOT EXISTS mapped (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, profile TEXT NOT NULL DEFAULT '', tf INTEGER NOT NULL,
            entry_t INTEGER NOT NULL, dir TEXT NOT NULL, trigger TEXT NOT NULL DEFAULT 'rejection',
            entry REAL, sl REAL, ladder TEXT, version TEXT, source TEXT, first_seen INTEGER,
            blocked INTEGER NOT NULL DEFAULT 0, blocked_why TEXT, context_json TEXT,
            result TEXT, r REAL, final INTEGER NOT NULL DEFAULT 0,
            fill_price REAL, exit_time INTEGER, exit_price REAL, mfe_r REAL, mae_r REAL,
            engine_result TEXT, engine_r REAL, updated_at INTEGER,
            UNIQUE (symbol, profile, tf, entry_t, dir, trigger)
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS mapped_by_line ON mapped (profile, final, entry_t)"
    )


def _add_mapped_leg(conn: sqlite3.Connection):
    """The previous extreme of each mapped entry (its first target), so the confirmation watch can be replayed on it later."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(mapped)")}
    if "leg" not in cols:
        conn.execute("ALTER TABLE mapped ADD COLUMN leg REAL")


def _add_watch_conf_sl(conn: sqlite3.Connection):
    """The stop a confirmed setup is traded with (the new structure stop). `sl` stays the mapped stop, the level that cancels it."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(watch)")}
    if "conf_sl" not in cols:
        conn.execute("ALTER TABLE watch ADD COLUMN conf_sl REAL")


def _add_mapped_early(conn: sqlite3.Connection):
    """The EARLY READ (early.py), tracked only: the hints it marked for each mapped setup and how they played out."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(mapped)")}
    for name, typ in (("early_json", "TEXT"), ("early_n", "INTEGER"), ("early_r", "REAL"), ("early_final", "INTEGER DEFAULT 0")):
        if name not in cols:
            conn.execute(f"ALTER TABLE mapped ADD COLUMN {name} {typ}")


def _broker_clock_auto(conn: sqlite3.Connection):
    """The broker clock is now automatic (UTC+2 in winter, UTC+3 in summer). A saved fixed '2' would keep it wrong in summer."""
    conn.execute("DELETE FROM settings WHERE key='broker_offset_h' AND value IN ('2', '2.0')")


MIGRATIONS = [
    _drop_barchart_columns,  # 1
    _add_sl_now,  # 2
    _add_slip_r,  # 3
    _add_mapped,  # 4
    _add_mapped_leg,  # 5
    _broker_clock_auto,  # 6
    _add_watch_conf_sl,  # 7
    _add_mapped_early,  # 8
    # 9: next change goes here, for example ["ALTER TABLE bot_orders ADD COLUMN something REAL"]
]


def current_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def run(db_file: str, migrations=None) -> list[int]:
    """Apply pending migrations. Returns the version numbers that were applied."""
    migrations = MIGRATIONS if migrations is None else migrations
    conn = sqlite3.connect(
        db_file, isolation_level=None
    )  # we manage transactions ourselves
    applied: list[int] = []
    try:
        v = current_version(conn)
        if v > len(migrations):
            raise RuntimeError(
                f"{db_file} is at schema version {v} but this code only knows {len(migrations)}. "
                "It was made by a newer version of the app; refusing to touch it."
            )
        pending = migrations[v:]
        if not pending:
            return applied
        backup = f"{db_file}.v{v}.bak"
        if not os.path.exists(backup):
            dst = sqlite3.connect(backup)
            try:
                conn.backup(dst)  # consistent copy, includes data still in the WAL file
            finally:
                dst.close()
        for n, step in enumerate(pending, start=v + 1):
            conn.execute("BEGIN")
            try:
                for sql in (step if isinstance(step, (list, tuple)) else []):
                    conn.execute(sql)
                if callable(step):
                    step(conn)
                conn.execute(f"PRAGMA user_version = {n}")
                conn.execute("COMMIT")
            except Exception as ex:
                conn.execute("ROLLBACK")
                raise RuntimeError(
                    f"Migration {n} failed and was rolled back ({ex}). Backup: {backup}"
                ) from ex
            applied.append(n)
        if applied:
            conn.execute(
                "VACUUM"
            )  # return freed space (it cannot run inside a transaction)
    finally:
        conn.close()
    return applied
