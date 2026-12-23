"""Everything that talks to Telegram.

The one rule this file obeys: **only Telegram, answering clearly, may call a
channel dead.** Every unclear answer - a timeout, a server error, a
flood-wait, a reply we can't read - comes back as UNSURE and changes nothing.
A false "dead" verdict is the only thing that can cost you a channel, so the
code is biased against ever producing one.
"""

import asyncio
import html
import logging
import re
import time

from telethon import functions, types
from telethon.errors import (
    ChannelInvalidError,
    ChannelPrivateError,
    ChatAdminRequiredError,
    ChatRestrictedError,
    ChannelsTooMuchError,
    FloodWaitError,
    InviteHashExpiredError,
    InviteHashInvalidError,
    InviteRequestSentError,
    MessageIdInvalidError,
    MessageNotModifiedError,
    RPCError,
    ServerError,
    SlowModeWaitError,
    TimedOutError,
    UserAlreadyParticipantError,
    UserNotParticipantError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

import config
import helpers
import template
from state import state

log = logging.getLogger(__name__)

# Telegram hiccupping. Never evidence that a channel is gone.
HICCUP = (ServerError, TimedOutError, asyncio.TimeoutError, ConnectionError, OSError)
# Telegram being definite: the channel is gone, or we are banned from it.
GONE = (ChannelPrivateError, ChannelInvalidError, ChatRestrictedError)

# Verdicts from check().
OK = "ok"              # verified working
RELINKED = "relinked"  # was broken, fixed itself with a fresh link
DEAD = "dead"          # (kept for old data; check() no longer returns it)
UNSURE = "unsure"      # no idea - change nothing
GONE_FOR_SURE = "gone-for-sure"  # the "." test was refused: out of the post now
REMOVE = "remove"

tg = None        # the TelegramClient, set by connect_client()
ME = 0           # our own user id


def bind(client, me_id):
    global tg, ME
    tg, ME = client, me_id


_SHORT = {
    "ChannelPrivateError": "the channel is private or deleted, or this account was banned",
    "ChannelInvalidError": "the channel doesn't exist any more",
    "ChatRestrictedError": "Telegram has restricted (banned) the channel",
    "ChatWriteForbiddenError": "this account is not allowed to post there",
    "ChatAdminRequiredError": "this account is missing an admin right",
    "UserBannedInChannelError": "this account is banned from posting there",
}


def brief(exc):
    """An error as one short line, fit for a message to the owner."""
    if type(exc).__name__ in _SHORT:
        return _SHORT[type(exc).__name__]
    text = (str(exc) or type(exc).__name__).split("\n")[0]
    return re.sub(r"\s*\(caused by \w+\)$", "", text)[:160]


def peer(entity):
    """The -100… id Telegram shows for a channel."""
    raw = int(getattr(entity, "id", 0))
    return raw if raw < 0 else int(f"-100{raw}")


async def call(make, what, retries=1):
    """Run one request. ``make`` builds it fresh each attempt.

    It must be a callable, not an awaitable: a coroutine can only be awaited
    once, so a retry needs a brand new one.
    """
    tries = 0
    while True:
        try:
            return await make()
        except (FloodWaitError, SlowModeWaitError) as exc:
            wait = int(getattr(exc, "seconds", 0) or 0)
            if wait > config.MAX_WAIT:
                log.error("flood-wait of %ss on %s is too long to sit out", wait, what)
                raise
            log.warning("flood-wait %ss on %s - waiting", wait, what)
            await asyncio.sleep(wait + 1)
        except HICCUP as exc:
            if tries >= retries:
                raise
            log.warning("%s failed (%s) - one more try", what, brief(exc))
            await asyncio.sleep(3)
        tries += 1
        if tries > retries + 1:
            raise RuntimeError(f"{what}: gave up")


async def entity_of(ref):
    return await call(lambda: tg.get_entity(ref), f"open {ref}")


async def rights_in(entity):
    """Our admin rights, or None if Telegram says clearly we have none.

    Unclear answers are raised so the caller can report UNSURE rather than
    punish the channel.
    """
    try:
        return await call(lambda: tg.get_permissions(entity, "me"), "read rights")
    except (UserNotParticipantError, ChatAdminRequiredError):
        return None


def cached_rights(entity):
    """Rights Telegram already sent with the dialog list - free to read."""
    if getattr(entity, "creator", False):
        return types.ChatAdminRights(
            change_info=True, post_messages=True, edit_messages=True,
            delete_messages=True, ban_users=True, invite_users=True,
            pin_messages=True, add_admins=True)
    return getattr(entity, "admin_rights", None)


# --------------------------------------------------------------- the link
def invite_code(link):
    for marker in ("t.me/+", "t.me/joinchat/"):
        if marker in (link or ""):
            return link.split(marker, 1)[1].strip("/").split("?")[0]
    return None


def public_name(link):
    """``name`` from t.me/name or @name, or None."""
    name = re.sub(r"^(?:https?://)?(?:t|telegram)\.(?:me|dog)/", "", (link or "").strip())
    name = name.strip("/").split("?")[0].lstrip("@")
    return name if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", name) else None


# --------------------------------------------- invite-link checks, rotated
# Link checks are done by the helper accounts, taking turns: helper 1, then
# helper 2, then helper 1 again. The main account only steps in when no
# helper is free (none added, or all rate-limited), so it stays rested for
# the "." test and the post. A rate-limited helper sits out until its wait
# is over; the other one takes its turns.
_turn = 0
_main_cool = 0.0


def _lineup():
    """Every account that may check right now: helpers in turn, main last."""
    ready = helpers.ready()
    if ready:
        start = _turn % len(ready)
        ready = ready[start:] + ready[:start]
    return ready + ([None] if time.time() >= _main_cool else [])


def _who(account):
    return "main account" if account is None else account.label


async def _open_link(client, link, channel_id):
    """Open a link the way a visitor would. (works, note); raises if unclear."""
    code = invite_code(link)
    if code:
        try:
            found = await client(functions.messages.CheckChatInviteRequest(code))
        except (InviteHashExpiredError, InviteHashInvalidError):
            return False, "the invite link has expired or was revoked"
        chat = getattr(found, "chat", None)          # Already / Peek carry it
        if chat is not None and ban_reason(chat):
            return False, ban_reason(chat)
        return True, ""
    name = public_name(link)
    if not name:
        return False, "the saved link is not a t.me link"
    # ResolveUsername always asks Telegram. get_entity() may answer from the
    # local cache, which kept a lost or reused username looking fine.
    try:
        found = await client(functions.contacts.ResolveUsernameRequest(name))
    except (UsernameNotOccupiedError, UsernameInvalidError):
        return False, f"@{name} no longer exists"
    chat = next((c for c in found.chats if isinstance(c, types.Channel)), None)
    if chat is None or (channel_id and peer(chat) != channel_id):
        return False, f"@{name} now belongs to a different chat"
    if ban_reason(chat):
        return False, ban_reason(chat)
    return True, ""


async def _one_check(link, channel_id, skip=()):
    """One account checks the link. (works, note, account).

    works is None when no account could give a clear answer.
    """
    global _turn, _main_cool
    problems = []
    for account in _lineup():
        if account in skip:
            continue
        _turn += 1
        client = tg if account is None else account.client
        try:
            works, note = await asyncio.wait_for(
                _open_link(client, link, channel_id), 30)
        except (FloodWaitError, SlowModeWaitError) as exc:
            wait = int(getattr(exc, "seconds", 0) or 0)
            if account is None:
                _main_cool = time.time() + wait + 1
                log.warning("main account rate-limited for %ss on link checks", wait)
            else:
                helpers.trouble(account, "flood",
                                f"Telegram rate-limited it for {wait}s", cool=wait)
            problems.append(f"{_who(account)}: rate-limited")
            continue
        except helpers.SIGNED_OUT as exc:
            if account is None:
                raise
            await helpers.signed_out(account, exc)
            problems.append(f"{_who(account)}: logged out")
            continue
        except (RPCError, *HICCUP) as exc:
            if account is not None:
                helpers.trouble(account, "error",
                                f"it could not open an invite link ({brief(exc)})")
            problems.append(f"{_who(account)}: {brief(exc)}")
            continue
        if account is not None:
            helpers.worked(account)
        return works, note, account
    return None, "; ".join(problems) or "no account is free to check", None


async def link_check(link, channel_id=None, confirm=True):
    """Does this invite link work for visitors? (True/False/None, note).

    A "dead" answer is confirmed by a second account when there is one, so a
    single account's odd answer can't make us revoke a working link.
    """
    if not link:
        return False, "the channel has no invite link saved"
    works, note, account = await _one_check(link, channel_id)
    if works is False and confirm:
        again, _, other = await _one_check(link, channel_id, skip=(account,))
        if again is True:
            log.warning("%s said %s is dead (%s) but %s opened it: keeping it",
                        _who(account), link, note, _who(other))
            return True, ""
    return works, note


async def make_link(entity, replace=False):
    """Create - or with replace=True, rotate - the channel's invite link."""
    try:
        made = await call(
            lambda: tg(functions.messages.ExportChatInviteRequest(
                entity, legacy_revoke_permanent=replace)),
            f"new invite for {peer(entity)}")
    except ChatAdminRequiredError:
        return None, 'missing the "Invite Users via Link" right'
    except (RPCError, *HICCUP) as exc:
        return None, brief(exc)
    link = getattr(made, "link", None) or getattr(getattr(made, "invite", None), "link", None)
    return (link, "") if link else (None, "Telegram returned no link")


async def relink(channel, entity, why):
    """The link people see is dead: put a fresh, verified one in its place.

    Returns (verdict, note). A dead link that can't be replaced takes the
    channel out of the post at once - showing a link nobody can open is the
    one thing the post must never do.
    """
    link, err = await make_link(entity, replace=True)
    if not link:
        return GONE_FOR_SURE, (f"its invite link stopped working ({why}) and no "
                               f"new one could be made ({err})")
    channel["link"] = link
    await state.save()
    await asyncio.sleep(2)            # give Telegram a moment to register it
    works, note = await link_check(link, channel["id"], confirm=False)
    if works is False:
        return GONE_FOR_SURE, f"even a brand-new invite link fails ({note})"
    # True, or nobody could check yet: Telegram just made this link for us,
    # so it is still far better than the dead one.
    return RELINKED, f"its old invite link stopped working ({why})"


# ------------------------------------------------------------ the dot test
ALIVE, GONE_NOW, BANNED, NO_ANSWER = "alive", "gone", "banned", "no-answer"


async def dot_test(target):
    """Post a "." in the channel and delete it again at once.

    Posted -> the channel is alive. Refused, for any reason -> treated as
    deleted. Only a failure to reach Telegram at all (our own connection)
    proves nothing and comes back as NO_ANSWER.

    Returns (result, what_happened).
    """
    if target is None:
        return GONE_NOW, "the channel can no longer be reached"
    try:
        sent = await call(lambda: tg.send_message(target, ".", silent=True), "dot test")
    except HICCUP as exc:
        return NO_ANSWER, f"Telegram didn't answer the test post ({brief(exc)})"
    except GONE as exc:
        return BANNED, f'a test "." post was refused ({brief(exc)})'
    except (RPCError, ValueError) as exc:
        return GONE_NOW, f'a test "." post was refused ({brief(exc)})'
    try:
        await call(lambda: tg.delete_messages(target, [sent.id]), "dot test undo")
    except (RPCError, *HICCUP) as exc:
        log.error("left a test dot in %s: %s", target, brief(exc))
    return ALIVE, ""


def ban_reason(entity):
    """Why Telegram has banned this channel for the people who'd join it, or ""."""
    if not getattr(entity, "restricted", False):
        return ""
    reasons = [f"{r.text or r.reason} ({r.platform})"
               for r in getattr(entity, "restriction_reason", None) or []]
    return "Telegram has banned the channel: " + ("; ".join(reasons) or "restricted")


async def _fresh(cid):
    """The channel as Telegram sees it right now, or None if it won't open."""
    try:
        return await entity_of(cid)
    except ValueError:
        return None


# --------------------------------------------------------------- one check
async def check(channel, full=True):
    """Check one channel. Returns (verdict, note).

    full=True  : the "." test, then the invite link (every CHECK_EVERY).
    full=False : the invite link only (every 1-2 minutes).
    Nothing is ever changed in the channel - no bio, no name.
    """
    try:
        target = await _fresh(channel["id"])
    except GONE as exc:
        return REMOVE, brief(exc)
    except (RPCError, *HICCUP) as exc:
        return UNSURE, f"Telegram did not answer ({brief(exc)})"
    if target is not None:
        banned = ban_reason(target)
        if banned:
            return REMOVE, banned

    if full:
        result, how = await dot_test(target)
        if result == BANNED:
            return REMOVE, how
        if result == GONE_NOW:
            return GONE_FOR_SURE, how
        if result == NO_ANSWER:
            return UNSURE, how
    elif target is None:
        return UNSURE, "the channel did not open; the next \".\" test decides"

    works, note = await link_check(channel.get("link"), channel["id"])
    if works is None:
        return UNSURE, f"nobody could check the invite link ({note})"
    if works:
        return OK, ""
    log.warning("%s: invite link dead (%s), making a new one", channel["id"], note)
    return await relink(channel, target, note)


# ------------------------------------------------------- joining from a link
NOT_A_CHANNEL = "that is not a broadcast channel"
JOIN_REFUSED = {
    InviteHashExpiredError: "that invite link has expired or was revoked",
    InviteHashInvalidError: "that invite link is not valid",
    ChannelsTooMuchError: "this account is in too many channels to join another",
    ChannelPrivateError: "that channel is private, or this account is banned from it",
}


def _is_broadcast(chat):
    return isinstance(chat, types.Channel) and getattr(chat, "broadcast", False)


def _refused(exc):
    for kind, why in JOIN_REFUSED.items():
        if isinstance(exc, kind):
            return why
    return brief(exc)


async def join_invite(code):
    """Join a private channel from its invite code.

    Returns (entity, joined_now, why_not). Groups are never joined.
    """
    try:
        found = await call(
            lambda: tg(functions.messages.CheckChatInviteRequest(code)),
            f"check invite {code}")
    except (RPCError, *HICCUP) as exc:
        return None, False, _refused(exc)
    if isinstance(found, types.ChatInviteAlready):
        return found.chat, False, ""
    if isinstance(found, types.ChatInvitePeek):
        if not _is_broadcast(found.chat):
            return None, False, NOT_A_CHANNEL
        if ban_reason(found.chat):
            return None, False, ban_reason(found.chat)
    elif not getattr(found, "broadcast", False):
        return None, False, NOT_A_CHANNEL
    try:
        updates = await call(
            lambda: tg(functions.messages.ImportChatInviteRequest(code)),
            f"join invite {code}")
    except UserAlreadyParticipantError:
        return None, False, "this account is already a member, but Telegram did not return the channel"
    except InviteRequestSentError:
        return None, False, ("this link requires approval; a join request was sent. "
                             "Approve it, then promote this account")
    except (RPCError, *HICCUP) as exc:
        return None, False, _refused(exc)
    chat = next((c for c in getattr(updates, "chats", []) if _is_broadcast(c)), None)
    if chat is None:
        return None, False, "joined, but Telegram didn't say which channel it was"
    log.info("joined %s (%s) from an invite link", chat.title, peer(chat))
    return chat, True, ""


async def join_public(entity):
    """Join a public channel we are not in yet. (entity, joined_now, why_not)."""
    if not _is_broadcast(entity):
        return None, False, NOT_A_CHANNEL
    if not getattr(entity, "left", False):
        return entity, False, ""
    try:
        await call(lambda: tg(functions.channels.JoinChannelRequest(entity)),
                   f"join {peer(entity)}")
    except UserAlreadyParticipantError:
        return entity, False, ""
    except (RPCError, *HICCUP) as exc:
        return None, False, _refused(exc)
    log.info("joined %s (%s) from a public link", entity.title, peer(entity))
    return entity, True, ""


# ------------------------------------------------------------ joining the pool
async def adopt(entity):
    """Check an entity over and put it in the pool. (added, why_not)."""
    if not _is_broadcast(entity):
        return False, NOT_A_CHANNEL
    if ban_reason(entity):
        return False, ban_reason(entity)
    cid = peer(entity)
    if state.is_post_channel(cid):
        return False, "that channel holds the redirect post"
    # adopt() only runs when the owner asks for this channel (pasted link or a
    # fresh promotion), so an earlier /forget no longer applies.
    state.unforget(cid)
    if state.get(cid):
        state.revive(cid)
        await state.save()
        return True, ""
    try:
        rights = await rights_in(entity)
    except (RPCError, *HICCUP) as exc:
        return False, f"could not read our rights ({brief(exc)})"
    if rights is None or not getattr(rights, "is_admin", False):
        return False, "we are not admin there"
    if not getattr(rights, "invite_users", False):
        return False, 'missing the "Invite Users via Link" right'
    link, why = await make_link(entity)
    if not link:
        return False, f"could not make an invite link ({why})"
    state.add(cid, entity.title or "channel", getattr(entity, "username", None), link)
    await state.save()
    log.info("pooled %s (%s)", entity.title, cid)
    return True, ""


async def discover():
    """Find channels we admin that aren't pooled yet.

    A userbot can simply list its own chats, and the dialog list already
    carries our admin rights - so this costs one request per 100 chats
    instead of one per channel.
    """
    out = []
    try:
        chats = [d async for d in tg.iter_dialogs()]
    except (RPCError, *HICCUP) as exc:
        log.warning("could not list chats: %s", brief(exc))
        return out
    for chat in chats:
        entity = chat.entity
        if not isinstance(entity, types.Channel) or not getattr(entity, "broadcast", False):
            continue
        if getattr(entity, "left", False) or ban_reason(entity):
            continue
        cid = peer(entity)
        if state.is_post_channel(cid) or state.get(cid) or state.is_forgotten(cid):
            continue
        rights = cached_rights(entity)
        if rights is None:
            continue                                  # we're only a member
        if not getattr(rights, "invite_users", False):
            out.append(("needs-invite-right", entity))
            continue
        link, why = await make_link(entity)
        if not link:
            log.info("skipping %s: %s", cid, why)
            continue
        state.add(cid, entity.title or "channel",
                  getattr(entity, "username", None), link)
        out.append(("pooled", entity))
        await asyncio.sleep(config.GAP)
    await state.save()
    return out


# -------------------------------------------------------------- the post
def post_text():
    """The post body as HTML.

    HTML and not markdown, because invite codes legitimately contain "_",
    which markdown would read as italics and break every link.
    """
    lines = []
    if config.TITLE.lower() not in ("", "none"):
        lines.append(f"<b>{html.escape(config.TITLE)}</b>")
    chosen = state.active_channel()
    if chosen:
        lines += [html.escape(chosen["link"])] * state.slots()
    else:
        lines.append("⏳ Redirecting…")
    return "\n".join(lines)


def post_body(tpl=None):
    """What to send: (text, kwargs) for send_message / edit_message.

    With a template (a post taken over with a reply ".set") its own text and
    formatting are rebuilt with today's link. Without one, the default post.
    """
    chosen = state.active_channel()
    if tpl and chosen:
        text, entities = template.render(tpl, chosen["link"])
        return text, {"formatting_entities": entities,
                      "link_preview": bool(tpl.get("preview"))}
    if tpl:                    # nothing live: leave the old links standing
        text, entities = tpl["text"], [template._build(e) for e in tpl["entities"]]
        return text, {"formatting_entities": [e for e in entities if e],
                      "link_preview": bool(tpl.get("preview"))}
    return post_text(), {"parse_mode": "html"}


async def _can_post(chat_id, need_edit=False):
    """(entity, why_not)."""
    try:
        entity = await entity_of(chat_id)
    except (ValueError, RPCError, *HICCUP) as exc:
        return None, f"cannot open the channel ({brief(exc)})"
    try:
        rights = await rights_in(entity)
    except (RPCError, *HICCUP) as exc:
        return None, f"could not read our rights ({brief(exc)})"
    if rights is None or not getattr(rights, "is_admin", False):
        return None, "not an admin there yet"
    if not getattr(rights, "post_messages", False):
        return None, 'admin, but without the "Post Messages" right'
    if need_edit and not getattr(rights, "edit_messages", False):
        return None, 'admin, but without the "Edit Messages of Others" right'
    return entity, ""


async def put_post(chat_id, slots, tpl=None):
    """Publish the redirect post. (done, why_not).

    A template made from a media post can't be re-sent (we don't have the
    media), so a deleted one comes back as text with the same formatting.
    """
    entity, why = await _can_post(chat_id)
    if entity is None:
        return False, why
    text, extra = post_body(tpl)
    try:
        sent = await call(lambda: tg.send_message(entity, text, **extra),
                          "publish post")
    except (RPCError, *HICCUP) as exc:
        return False, brief(exc)
    state.set_post(chat_id, sent.id, slots, tpl)
    await state.save()
    log.info("redirect post is up in %s (message %s)", chat_id, sent.id)
    return True, ""


async def adopt_post(chat_id, msg_id):
    """Take over an existing post: keep its look, swap only its links.

    (done, why_not, slots).
    """
    entity, why = await _can_post(chat_id, need_edit=True)
    if entity is None:
        return False, why, 0
    try:
        message = await call(lambda: tg.get_messages(entity, ids=msg_id), "read post")
    except (RPCError, *HICCUP) as exc:
        return False, f"could not read that post ({brief(exc)})", 0
    if message is None:
        return False, "that post is gone", 0
    tpl = template.snapshot(message)
    if tpl is None:
        return False, "that post has no text", 0
    slots = template.slot_count(tpl)
    if not slots:
        return False, "that post has no t.me links to keep updated", 0
    state.set_post(chat_id, msg_id, slots, tpl)
    await state.save()
    log.info("took over post %s in %s (%s link slot(s))", msg_id, chat_id, slots)
    return True, "", slots


async def delete_message(chat_id, msg_id):
    try:
        await call(lambda: tg.delete_messages(chat_id, [msg_id]), "delete old post")
        return True
    except (ValueError, RPCError, *HICCUP) as exc:
        log.info("could not delete %s in %s: %s", msg_id, chat_id, brief(exc))
        return False


async def drop_post_if_banned():
    """Forget the post when Telegram has banned its channel. Returns the reason."""
    post = state.post
    if not post:
        return ""
    try:
        why = ban_reason(await entity_of(post["chat"]))
    except (ValueError, RPCError, *HICCUP):
        return ""
    if why:
        log.error("post channel %s: %s - forgetting the post", post["chat"], why)
        state.forget_post()
        await state.save()
    return why


async def redraw_post():
    """Bring the post in line with the pool. Returns a one-word result."""
    post = state.post
    if not post:
        return "none"
    text, extra = post_body(post.get("template"))
    try:
        await call(lambda: tg.edit_message(post["chat"], post["msg"], text, **extra),
                   "edit post")
        return "updated"
    except MessageNotModifiedError:
        return "already-right"
    except GONE as exc:
        log.error("lost access to the post channel %s: %s - forgetting the post",
                  post["chat"], brief(exc))
        state.forget_post()
        await state.save()
        return "post-lost"
    except MessageIdInvalidError:
        if not config.REPOST:
            state.forget_post()
            await state.save()
            return "post-deleted"
        done, why = await put_post(post["chat"], post["slots"], post.get("template"))
        return "reposted" if done else f"error ({why})"
    except (RPCError, *HICCUP) as exc:
        return f"error ({brief(exc)})"
