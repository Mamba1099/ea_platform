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


MIGRATIONS = [
    _drop_barchart_columns,  # 1
    _add_sl_now,  # 2
    # 3: next change goes here, for example ["ALTER TABLE bot_orders ADD COLUMN slippage REAL"]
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
