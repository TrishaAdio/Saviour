"""Settings, read once from .env (written by setup.py)."""

import os
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
ENV = HERE / ".env"
load_dotenv(ENV)


def _int(key, default):
    try:
        return int((os.getenv(key) or "").strip())
    except ValueError:
        return default


def _bool(key, default):
    raw = (os.getenv(key) or "").strip().lower()
    if raw in ("1", "true", "yes", "y", "on"):
        return True
    if raw in ("0", "false", "no", "n", "off"):
        return False
    return default


# --- the account (https://my.telegram.org/apps) ----------------------------
API_ID = _int("API_ID", 0)
API_HASH = (os.getenv("API_HASH") or "").strip()
SESSION = (os.getenv("SESSION_NAME") or "saviour").strip()

# Your main account: every notification goes here and only it may command.
OWNER_ID = _int("OWNER_ID", 0)
# Sending exactly this text to the bot account in a private chat makes the
# sender the owner (OWNER_ID is rewritten in .env). Empty = switched off.
# Keep it secret: whoever knows it controls the bot.
OWNER_PHRASE = (os.getenv("OWNER_PHRASE") or "").strip()

# Extra accounts added with .login that share the invite-link checks.
MAX_HELPERS = max(_int("MAX_HELPERS", 2), 0)

# --- the redirect post -----------------------------------------------------
SLOTS = _int("POST_SLOTS", 5)                 # link lines in the post
TITLE = (os.getenv("POST_TITLE") or "none").strip()   # "none" = no title line

# --- timing ----------------------------------------------------------------
CHECK_EVERY = _int("CHECK_EVERY", 900)        # seconds between "." tests (15 min)
# Invite links are opened, visitor-style, far more often: every LINK_CHECK_MIN
# to LINK_CHECK_MAX seconds (a random time in that window, 3-4 min default).
LINK_MIN = max(_int("LINK_CHECK_MIN", 180), 30)
LINK_MAX = max(_int("LINK_CHECK_MAX", 240), LINK_MIN)
SYNC_EVERY = _int("SYNC_EVERY", 900)          # seconds between dialog scans
GAP = max(_int("GAP", 3), 1)                  # seconds between two channels
MAX_WAIT = max(_int("MAX_WAIT", 300), 10)     # longest flood-wait to sit out

# --- safety ----------------------------------------------------------------
# Failed rounds in a row before a channel leaves the post. One bad answer is
# never enough; anything unclear doesn't even count as a failure.
STRIKES = max(_int("STRIKES", 3), 1)

# If the redirect post gets deleted, put a fresh one up automatically.
REPOST = _bool("REPOST_IF_DELETED", True)

DATA = HERE / "data.json"
LOG = HERE / "saviour.log"


def set_env(key, value):
    """Write one KEY=value into .env, keeping every other line as it is."""
    lines = ENV.read_text("utf-8").splitlines() if ENV.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key and not line.lstrip().startswith("#"):
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    tmp = ENV.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", "utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV)
