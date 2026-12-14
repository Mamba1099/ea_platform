"""Create or update login accounts without going through the sign-up screen.

Usage:
  python seed_users.py                      # reads seed_users.json
  python seed_users.py --user alice --password s3cretpw
  python seed_users.py --file other.json

seed_users.json format:  [{"username": "admin", "password": "change-me-123"}]
Copy seed_users.example.json to seed_users.json first. seed_users.json is git-ignored.
Re-running updates the password of an existing username.
"""

import argparse
import json
import secrets
import sqlite3
import sys
from pathlib import Path

from main import DB_FILE, _hash, init_db  # importing main also creates the tables


def upsert(username: str, password: str) -> str:
    if not username.strip() or len(password) < 6:
        raise SystemExit(
            f"Skipped '{username}': username required and password must be 6+ characters"
        )
    salt = secrets.token_hex(16)
    conn = sqlite3.connect(DB_FILE)
    existed = conn.execute(
        "SELECT 1 FROM users WHERE username=?", (username.strip(),)
    ).fetchone()
    conn.execute(
        "INSERT OR REPLACE INTO users VALUES (?,?,?)",
        (username.strip(), salt, _hash(password, salt)),
    )
    conn.commit()
    conn.close()
    return "updated" if existed else "created"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--file", default="seed_users.json")
    a = ap.parse_args()
    init_db()

    if a.user:
        if not a.password:
            sys.exit("--password is required with --user")
        users = [{"username": a.user, "password": a.password}]
    else:
        f = Path(a.file)
        if not f.exists():
            sys.exit(f"{f} not found. Copy seed_users.example.json to {f} and edit it.")
        users = json.loads(f.read_text(encoding="utf-8"))

    for u in users:
        print(f"{u['username']}: {upsert(u['username'], u['password'])}")


if __name__ == "__main__":
    main()
