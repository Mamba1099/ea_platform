"""Telegram alerts. The bot token and your chat id live in `.env` only (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).

`.env` is re-read on every call, so pasting the token needs no restart. The token is part of the Telegram URL, so every
error text built here is cleaned: it never contains the token, the chat id or the URL, and nothing is written to the
log except a short reason.
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.request

import config

_API = "https://api.telegram.org/bot{token}/sendMessage"
_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_CHAT_RE = re.compile(r"^-?\d{3,}$|^@[A-Za-z0-9_]{4,}$")


def credentials() -> tuple[str, str]:
    """(token, chat id) from .env, falling back to the environment. Empty strings when not set."""
    f = config._read()
    get = lambda k: (f.get(k) or os.environ.get(k) or "").strip()  # noqa: E731
    return get("TELEGRAM_BOT_TOKEN"), get("TELEGRAM_CHAT_ID")


def status() -> dict:
    """What is set up, without revealing any secret."""
    tok, chat = credentials()
    problem = None
    if tok and not _TOKEN_RE.match(tok):
        problem = "TELEGRAM_BOT_TOKEN does not look like a bot token (it should look like 123456789:AA...)."
    elif chat and not _CHAT_RE.match(chat):
        problem = "TELEGRAM_CHAT_ID should be a number such as 123456789 (a group id starts with -)."
    return {
        "token_set": bool(tok),
        "chat_set": bool(chat),
        "configured": bool(tok and chat and not problem),
        "problem": problem,
    }


def _plain(text: str) -> str:
    """The same message without HTML tags, used when Telegram cannot parse the formatting."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def send(text: str, timeout: float = 8.0, _html: bool = True) -> tuple[bool, str]:
    """Send one message (Telegram HTML formatting). Returns (ok, short reason). Never raises, never leaks the token."""
    st = status()
    if not st["configured"]:
        return (
            False,
            st["problem"]
            or "Telegram is not set up: add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env.",
        )
    tok, chat = credentials()
    payload = {
        "chat_id": chat,
        "text": (text if _html else _plain(text))[:3900],
        "disable_web_page_preview": True,
    }
    if _html:
        payload["parse_mode"] = "HTML"
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        _API.format(token=tok), data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return (r.status == 200), (
                "sent" if r.status == 200 else f"Telegram answered {r.status}"
            )
    except urllib.error.HTTPError as ex:
        if (
            ex.code == 400 and _html
        ):  # most likely a formatting problem: send it again as plain text
            return send(text, timeout, _html=False)
        hint = {
            400: "Telegram refused the message (check TELEGRAM_CHAT_ID, and send your bot a message first so it may reply)",
            401: "Telegram rejected the token (check TELEGRAM_BOT_TOKEN)",
            403: "the bot is blocked or was never started (open your bot in Telegram and press Start)",
            404: "Telegram does not know this token (check TELEGRAM_BOT_TOKEN)",
            429: "Telegram asked us to slow down, will retry",
        }.get(ex.code, "")
        return False, f"Telegram answered {ex.code}" + (f": {hint}" if hint else "")
    except urllib.error.URLError:
        return False, "could not reach Telegram (internet down?)"
    except Exception as ex:  # a timeout, a reset, anything else: report the kind only
        return False, f"could not send ({type(ex).__name__})"
