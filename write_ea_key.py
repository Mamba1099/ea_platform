"""Copies EA_API_KEY from .env into MT5's Common\\Files folder so the EA can read it without copy and paste.

Run it again after you change EA_API_KEY. Leave the EA's API_Key input empty to use the file.
"""

import os
import sys

import config

key = config.get("EA_API_KEY")
if len(key) < 32:
    sys.exit(
        "EA_API_KEY in .env is missing or shorter than 32 characters. Start the backend once to generate it."
    )
d = os.path.join(os.environ["APPDATA"], "MetaQuotes", "Terminal", "Common", "Files")
os.makedirs(d, exist_ok=True)
path = os.path.join(d, "goldsync_key.txt")
with open(path, "w", encoding="ascii", newline="") as f:
    f.write(key)
print(f"Wrote the key ({len(key)} characters) to {path}")
