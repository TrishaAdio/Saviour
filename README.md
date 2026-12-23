# Saviour

A redirect keeper that is **one Telegram user account and nothing else** — no
bot token, no Bot API. It keeps a post in your public channel always pointing
at a backup channel that is actually alive.

You add the account to your channels and promote it. It does the rest.

## Install

```bash
python3 setup.py
```

It installs the dependencies, asks for your **API_ID / API_HASH**
([my.telegram.org](https://my.telegram.org/apps) → *API development tools*),
then the account's **phone number**, the **login code**, and the **2FA
password** if it has one. Finally it asks which account is *you* (the owner),
sends you a test message, and prints the start command:

```bash
python3 saviour.py        # or venv/bin/python3 saviour.py
```

> The session file is full access to that account — **use a spare one** and
> never share `saviour.session` (it's gitignored).

## How it works

### 1. Adding a backup channel
Add the account, promote it to admin. It needs **Invite Users via Link**;
it also needs **Post Messages** for the `.` test. The moment you
promote it:

```
🟢 Channel synced: Movies Backup
ID: -1001234567890
Invite: t.me/+AbCdEf123456
Bio updates: on
Pool: 3 live
```

- Promoted without *Invite Users via Link* → it tells you which right is
  missing and adds the channel itself once you tick it.
- Demoted or kicked → parked immediately, the post is fixed, you're told.
  Re-promote it and it comes back on its own.
- Missed a promotion (bot was down)? It re-scans its own chat list every
  `SYNC_EVERY` seconds, or run `/find`. Channels you removed with `/forget`,
  and channels Telegram reported as banned, deleted or private, are skipped.

### 2. The redirect post
**Already have a post you like?** Reply **`.set`** to it. The account takes
that post over and keeps its exact look: quotes, bold, emoji, custom emoji,
hidden hyperlinks. Only the t.me links inside it are swapped from then on. It
needs the **Post Messages** and **Edit Messages of Others** rights. If it made
a default post in the same channel earlier, that duplicate is deleted.

Otherwise add the account to your public channel and post **`.set`** there
(or `.set 3` for 3 lines). If a redirect post is already up in that channel,
a plain `.set` updates it instead of posting a second one.

- **Already admin** → your `.set` is deleted and the post appears at once.
- **Not admin yet** → *nothing happens*. It quietly remembers, tells you it's
  waiting, and keeps retrying in the background. The second you promote it,
  the post goes up and you get **✅ The redirect post is up**.

```
https://t.me/+pbib86sOwyU1NjRh
https://t.me/+pbib86sOwyU1NjRh
https://t.me/+pbib86sOwyU1NjRh
https://t.me/+pbib86sOwyU1NjRh
https://t.me/+pbib86sOwyU1NjRh
```

Every line shows the channel that is currently live. When it dies, the **same
post is edited** to show the next one — never reposted.

### 3. Invite-link checks — every 3 to 4 minutes
At a random time every 3 to 4 minutes (`LINK_CHECK_MIN` / `LINK_CHECK_MAX`),
each live channel's invite link is opened the way a visitor would open it.

- **The link works** → nothing changes.
- **The link is dead** → a second account confirms it first (if you have a
  helper), then a fresh link is made and the post is edited to show it.
- **The link is dead and no new one can be made** (for example the
  *Invite Users via Link* right was removed) → the channel leaves the post
  **at once** and the post switches to the next working channel. It is
  re-tested every round and returns by itself once it has a working link.

The checks rotate between the main account and your helper accounts (see
*Helper accounts* below), one channel after another, so no single account
runs into Telegram's rate limits.

### 4. The "." test — every 15 minutes
Every `CHECK_EVERY` seconds (default 900 = 15 min), or when you send
**`.check`**, the account **posts a `.` in each channel and deletes it at
once**. Nothing else is ever changed: no bio, no name.

- **it posts** → the channel is alive. Its invite link is also checked
  (read-only); if that link was revoked, a fresh one is made and verified.
- **Telegram refuses it, for any reason** → the channel is treated as deleted
  and leaves the post **immediately**. The post switches to the next working
  channel and you get *🔁 Post switched to a working channel*.
- **Telegram doesn't answer at all** (your server's connection) → nothing
  changes; a network outage must not wipe the whole pool.

Removed channels keep getting the `.` test; the moment one posts again it's
back in the pool.

**Channels Telegram has banned are caught before the `.` test.** A
Terms-of-Service ban often still lets admins post, so the `.` would pass
while visitors see *"this channel is banned"*. Every round the account reads
the channel's ban flag from Telegram. A banned channel is removed straight
away, and banned channels are refused when you paste or promote them. The
redirect post's channel is checked the same way.

**Banned, deleted or private channels are dropped from the list.** If
Telegram answers *"the chat is restricted"* (banned by Telegram), *"the
channel is private"* (deleted, or the account was kicked/banned) or *"the
channel doesn't exist"*, the channel is removed for good and no longer
tested. You get one *🔴 Removed from the list* message for the round. The
periodic channel search will not re-add it. Paste its link again, or
re-promote the account, if you want it back. If this happens to the channel holding
the redirect post, the post is forgotten and you're asked to `.set` a new
one. Other refusals (for example a missing Post Messages right) still only
park the channel.

> The account needs the **Post Messages** right in every backup channel.
> Without it the `.` is refused and the channel counts as deleted.

### 5. Helper accounts
Send **`.login`** in your chat with the bot account to add a helper (up to
`MAX_HELPERS`, default 2). It asks for the helper's phone number, the login
code and the 2FA password. Send the code **with spaces** (`1 2 3 4 5`):
Telegram cancels a code that is sent unchanged in a chat. The code and
password messages are deleted as soon as they are read. `.cancel` stops a
login; it also stops by itself after 5 minutes without an answer.

Helpers do not join, post or need admin rights. They only take turns opening
the invite links. You are told when a helper:

- is rate-limited or can't open a link (once, then again when it recovers), or
- is logged out, terminated from another device, deleted or banned. Its
  session is removed and the other accounts carry on.

`/helpers` lists them; `.logout <slot>` logs one out and deletes its session.
Sessions are stored in `helpers/` (gitignored, readable only by you).

### 6. Owner phrase
Set `OWNER_PHRASE` in `.env` (or answer the question in `setup.py`). Whoever
sends that exact text to the bot account in a private chat becomes the owner:
`OWNER_ID` in `.env` is rewritten, the message with the phrase is deleted, and
the previous owner is told. Capitals and extra spaces don't matter. There is
only ever one owner. Leave it empty to switch this off, and keep it secret:
whoever knows it controls the bot.

### 7. Why you can't lose a working channel
- **Unclear is not dead.** A timeout, a server error, a flood-wait or a reply
  we can't read counts as *unsure* — no strike, no change.
- **Strikes only for the rest.** Problems the `.` test can't settle (e.g. a
  dead link without the invite right) still need `STRIKES` rounds in a row
  (default 3). Any success resets the count, and you get a 🟠 warning
  on the very first failure.
- **Nothing is ever deleted.** A channel that fails is *parked*: out of the
  post, still in the list, still checked every round. If it answers again it
  returns by itself with a 🟢 message.
- Pool empty → 🆘 you're asked for links. Paste them in the chat and the post
  is fixed immediately.

## Commands (your chat with the account)

Commands are accepted from two places, both in a **private chat**:

- your owner account (`OWNER_ID`), messaging the bot account, or
- the bot account itself: type them in its Saved Messages or any private chat.

Anyone else is ignored. If your commands get no answer, check `saviour.log`.
It names the user ID that was ignored. That's the ID `OWNER_ID` needs to be
(re-run `python3 setup.py`, or edit `.env`, then restart).

| command | |
|---|---|
| `/status` | pool, post, last check |
| `/channels` | every channel and its state |
| `/links` | every invite link |
| `.check` | `.` test every channel right now (also `/check`, `/scan`) |
| `/find` | look for channels it's admin in |
| `/use <id>` | show this channel in the post |
| `/slots <n>` | how many link lines the post has |
| `/redraw` | rewrite the post now |
| `.login` | add a helper account (phone → code → 2FA) |
| `/helpers` | list the helper accounts |
| `.logout <slot>` | log a helper out and remove it |
| `/forget <id>` | remove a channel; it is not re-added until you paste its link or re-promote the account |
| `/unset` | forget the redirect post |
| `.clearall` | wipe the account (asks first) |

Paste channel links any time (`@name`, `t.me/name`, `+invite`, `-100…`) and
they're checked and added. In a channel: `.set` claims the redirect post.

### Auto-join from a link
If the account isn't in a pasted channel yet, it **joins it on its own**
(both `t.me/+invite` and public `t.me/name` links). The reply lists it under
*👀 Joined, waiting for admin*. Promote it with **Invite Users via Link** and
**Post Messages** and the channel is added by itself, as in step 1.

- Only **broadcast channels** are joined. Group links are refused before
  joining.
- A link that needs approval sends a **join request**. Approve it, then
  promote the account.
- Expired or revoked links, and "too many channels", are reported as such.
- Only links from your owner account are acted on. A `-100…` id can't be
  joined; use a link for channels it isn't in.

### `.clearall`
For starting over or retiring the account. `.clearall` shows what it will do;
`.clearall confirm` does it: **deletes** every group/channel the account
created, **leaves** every other one, and **blocks + wipes** every private
chat. Your own chat and Saved Messages are kept, and the pool and post reset.

## Keep it running

```bash
cp saviour.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now saviour
systemctl status saviour
```

`/status` shows **Last check** — if that's more than a few minutes old, it
isn't running. A lock file stops a second copy (two copies would corrupt the
session); clean up with `pkill -f saviour.py`.

## .env

| key | default | |
|---|---|---|
| `API_ID` / `API_HASH` | — | from my.telegram.org |
| `OWNER_ID` | — | your own account, not the bot's |
| `POST_SLOTS` | `5` | link lines in the post |
| `POST_TITLE` | `none` | bold line above the links |
| `CHECK_EVERY` | `900` | seconds between `.` tests (15 min) |
| `LINK_CHECK_MIN` / `LINK_CHECK_MAX` | `180` / `240` | invite links are checked at a random time in this window (seconds) |
| `MAX_HELPERS` | `2` | helper accounts `.login` may add |
| `OWNER_PHRASE` | — | sending this text makes the sender the owner; empty = off |
| `SYNC_EVERY` | `900` | seconds between searches for new channels (`0` = off) |
| `GAP` | `3` | seconds between two channels in one round |
| `MAX_WAIT` | `300` | longest flood-wait to sit out |
| `STRIKES` | `3` | failed rounds in a row before a channel is parked |
| `REPOST_IF_DELETED` | `true` | replace the post if it gets deleted |

State lives in `data.json`, logs in `saviour.log`.

## Files

```
saviour.py   the bot: events, commands, the check loop
engine.py    all Telegram work: the "." test, rotated link checks, the post
helpers.py   helper accounts added with .login
ui.py        how every message looks: cards, lists, escaping, paging
template.py  reply-.set posts: keep their formatting, swap only the links
state.py     the JSON file it remembers things in
config.py    reads .env
setup.py     the installer
```
