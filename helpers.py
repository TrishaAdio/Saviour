"""Helper accounts: extra Telegram accounts that share the invite-link checks.

Add one with ``.login`` in your chat with the main account (up to
``MAX_HELPERS``, default 2). Helpers never join, post or change anything.
They only open each invite link the way a visitor would, which shows whether
the link really works for people outside the channel.

Checks rotate across the main account and every helper, one channel after
another, so no single account hits Telegram's rate limits. An account that
gets a flood-wait is rested until it expires and the next account takes over.

Sessions live in ``helpers/helperN.session`` (gitignored, mode 600). They are
full access to those accounts, the same as ``saviour.session``.
"""

import logging
import os
import time

from telethon import TelegramClient
from telethon.errors import (
    AuthKeyUnregisteredError,
    SessionRevokedError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)

import config

log = logging.getLogger(__name__)

DIR = config.HERE / "helpers"
# Telegram's answers when a helper's session no longer works.
SIGNED_OUT = (AuthKeyUnregisteredError, SessionRevokedError,
              UserDeactivatedError, UserDeactivatedBanError)


class Helper:
    def __init__(self, slot, client, me):
        self.slot = slot
        self.client = client
        self.id = me.id
        self.name = f"@{me.username}" if me.username else (me.first_name or str(me.id))
        self.cool_until = 0.0
        self.problem = None       # what went wrong last; None = working

    @property
    def label(self):
        return f"helper {self.slot} ({self.name})"

    def cooling(self):
        return time.time() < self.cool_until

    def cool(self, seconds):
        self.cool_until = time.time() + max(int(seconds or 0), 1) + 1
        log.warning("%s rate-limited for %ss, using the other accounts",
                    self.label, seconds)


_helpers = {}         # slot -> Helper
# Waiting to be told to the owner (saviour.py empties these after each round):
lost = []             # (slot, name, why) - helpers that stopped working for good
trouble_news = []     # (Helper, what) - a helper couldn't open a link
recovered = []        # Helper - working again after a problem


def trouble(helper, kind, what, cool=None):
    """A helper failed a check. The owner hears once per problem, not per link."""
    if cool:
        helper.cool(cool)
    if helper.problem != kind:
        helper.problem = kind
        trouble_news.append((helper, what))


def worked(helper):
    if helper.problem:
        helper.problem = None
        recovered.append(helper)


def session_path(slot):
    return DIR / f"helper{slot}"


def new_client(slot):
    DIR.mkdir(mode=0o700, exist_ok=True)
    # receive_updates=False: helpers only make requests, they never need events.
    return TelegramClient(str(session_path(slot)), config.API_ID, config.API_HASH,
                          receive_updates=False)


def secure(slot):
    for extra in ("", "-journal"):
        f = session_path(slot).with_suffix(f".session{extra}")
        if f.exists():
            os.chmod(f, 0o600)


def all_helpers():
    return [_helpers[s] for s in sorted(_helpers)]


def ready():
    """Helpers that can take a check right now."""
    return [h for h in all_helpers() if not h.cooling()]


def free_slot():
    return next((s for s in range(1, config.MAX_HELPERS + 1) if s not in _helpers), None)


def by_id(user_id):
    return next((h for h in _helpers.values() if h.id == user_id), None)


def add(slot, client, me):
    secure(slot)
    _helpers[slot] = Helper(slot, client, me)
    log.info("helper %s is %s (%s)", slot, _helpers[slot].name, me.id)
    return _helpers[slot]


async def load():
    """Reconnect every saved helper session at startup."""
    for slot in range(1, config.MAX_HELPERS + 1):
        if not session_path(slot).with_suffix(".session").exists():
            continue
        client = new_client(slot)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                log.warning("helper %s session is signed out; run .login again", slot)
                await client.disconnect()
                forget_session(slot)
                lost.append((slot, f"helper {slot}", "its session was logged out"))
                continue
            add(slot, client, await client.get_me())
        except SIGNED_OUT as exc:
            log.warning("helper %s was signed out: %s", slot, type(exc).__name__)
            await _quiet_disconnect(client)
            forget_session(slot)
            lost.append((slot, f"helper {slot}", "its session was logged out"))
        except Exception as exc:              # one bad session can't stop the bot
            log.warning("helper %s could not connect: %s", slot, exc)
            try:
                await client.disconnect()
            except Exception:
                pass


async def _quiet_disconnect(client):
    try:
        await client.disconnect()
    except Exception:
        pass


def forget_session(slot):
    for extra in ("", "-journal"):
        f = session_path(slot).with_suffix(f".session{extra}")
        if f.exists():
            f.unlink()


SIGNED_OUT_WHY = {
    "AuthKeyUnregisteredError": "its session was logged out",
    "SessionRevokedError": "its session was terminated from another device",
    "UserDeactivatedError": "the account was deleted",
    "UserDeactivatedBanError": "Telegram has banned the account",
}


async def signed_out(helper, exc):
    """Telegram says this helper's session is dead: stop using it."""
    why = SIGNED_OUT_WHY.get(type(exc).__name__, type(exc).__name__)
    log.error("%s stopped working (%s); dropping it", helper.label, why)
    _helpers.pop(helper.slot, None)
    await _quiet_disconnect(helper.client)
    forget_session(helper.slot)
    lost.append((helper.slot, helper.name, why))


async def remove(slot):
    """Log a helper out and delete its session. Returns the Helper or None."""
    helper = _helpers.pop(slot, None)
    if helper is not None:
        try:
            await helper.client.log_out()      # ends only this helper's session
        except Exception as exc:
            log.info("helper %s log out: %s", slot, exc)
            await _quiet_disconnect(helper.client)
    forget_session(slot)
    return helper
