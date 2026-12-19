"""Settings and secrets come from environment variables or a local `.env` file (git-ignored), never from code.

The `.env` file wins over environment variables of the same name. (VS Code copies `.env` into every terminal when it opens, so a
terminal opened before you edited `.env` carries a stale copy; letting that win silently broke the EA key.) A disagreement is
printed at start-up. Environment variables are still used for any name that `.env` does not set, e.g. on a server. Missing secrets are generated once and appended to `.env`, so a fresh
checkout works without hand-writing keys. See `.env.example` for every option.
"""

import os
import secrets
from pathlib import Path

ENV_FILE = Path(__file__).with_name(".env")
_WEAK = {"", "secret-test-key-123", "change-me", "changeme", "password", "secret"}


def _read() -> dict[str, str]:
    out: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


_file = _read()


_warned: set[str] = set()


def get(key: str, default: str = "") -> str:
    f, e = _file.get(key), os.environ.get(key)
    if f and e and f != e and key not in _warned:
        _warned.add(key)
        print(
            f"[config] WARNING: {key} in the environment differs from .env. Using .env. "
            "(A terminal opened before .env changed keeps the old value.)"
        )
    return f or e or default


def flag(key: str, default: bool = False) -> bool:
    return get(key, "1" if default else "0").lower() in ("1", "true", "yes", "on")


def secret(key: str, nbytes: int = 24, min_len: int = 24) -> str:
    """A required secret. Generated and saved to .env the first time. A weak or short value is refused."""
    v = get(key)
    if not v:
        v = secrets.token_urlsafe(nbytes)
        with ENV_FILE.open("a", encoding="utf-8") as f:
            f.write(f"\n{key}={v}\n")
        _file[key] = v
        print(f"[config] generated {key} and saved it to {ENV_FILE.name}")
    if v.lower() in _WEAK or len(v) < min_len:
        raise RuntimeError(
            f"{key} in .env is too weak (use at least {min_len} random characters). Delete the line to generate a new one."
        )
    return v
