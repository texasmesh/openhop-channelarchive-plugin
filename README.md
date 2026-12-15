# openhop-channelarchive-plugin

**Channel Archive** is a plugin for the [openHop](https://openhop.dev) Repeater that keeps a searchable archive of the public **hashtag** channels you choose, so you can find what was said on them. It is receive-only: it never transmits and runs no companion. It reads the channel packets openHop has already logged, through openHop's own HTTP API on the same machine, and decrypts only the channels you opted in.

**This plugin stores other people's messages.** The people who sent them did not ask to be archived, and on most channels they will not know unless you tell them. Opting in asks you to confirm that you will, and to name someone who will remove messages on request. Read [What can't be guaranteed](#what-cant-be-guaranteed) before you turn it on.

It needs openHop Repeater 1.1.4 or newer and an openHop API token. Read [Connect](#connect) before you install it: that token is more powerful than Channel Archive needs.

## Who can read it

Only the repeater's administrators, on the plugin's own page, behind openHop's login. There is no public page, no share link and no anonymous API. The page is the only way to read the archive. It can also export a file (see [Export](#export)), and a file you export is yours to look after.

## What's archived

- **Hashtag channels only**, such as `#weather`: `#` and 1 to 31 letters, digits, `_` or `-`. A hashtag channel's key comes from its name, so anyone who knows the name can read the channel; that is why these, and only these, can be archived. Names are case-sensitive: `#Bot` and `#bot` are different channels. (`channel_keys` in `channelarchive/store.py`, `hashtag_secret` in `channelarchive/_vendor/meshkit/channels.py`)
- **Opted in one at a time.** Nothing is archived until you opt a channel in, and only that channel's key is ever used to decrypt. No key comes from config, a command or anywhere else.
- **Only messages heard after you opt in**, unless you turn on [backfill](#backfill). Pausing a channel stops collecting; resuming restarts from that moment, so nothing heard while paused is stored.
- **Never**: private channels, the Public channel, and direct messages. They are not hashtag channels, and the plugin has no key for them.

What is kept for each message:

| Field | Notes |
|---|---|
| Channel | The hashtag |
| Heard at | When your repeater heard it |
| Sent at | The sender's own clock, which may be wrong |
| Sender | The name the message claims, at most 32 characters. **Unverified:** anyone can send under any name |
| Text | At most 256 characters, with control characters removed |
| Hops | How many repeaters it passed through |
| Packet hash | openHop's identifier for the packet; used to avoid storing a message twice and to remember deletions |

Signal strength, routing paths and keys are not kept. Messages that are not valid UTF-8, or that have no `name: ` prefix, are dropped. (`_decode` in `channelarchive/store.py`)

## Install

Either:

- install **Channel Archive** from the [openCatalog plugin](https://github.com/zfouts/openhop-opencatalog-plugin), which reads the [zfouts/opencatalog](https://github.com/zfouts/opencatalog) catalogue; or
- download `openhop_channelarchive_plugin-<version>-py3-none-any.whl` from the [Releases page](https://github.com/zfouts/openhop-channelarchive-plugin/releases) and upload it with **Install** on the repeater's **Plugins** page.

Then enable **Channel Archive**, open its page and go to **Connection**. Nothing is archived until you connect and opt a channel in.

## Opting in

On the **Channels** tab, choose to archive a channel. The dialog requires all of the following; the service refuses the opt-in if any is missing (`_cmd_optin` in `channelarchive/service.py`):

1. **The channel name, typed again** to confirm it.
2. **Three acknowledgements**, each ticked:
   - "Members are not told by this plugin"
   - "I will post the notice below on the channel"
   - "I will honour removal requests"
3. **A removal contact**, 1 to 120 characters of free text: how members can ask you to remove their messages, for example "DM KB1XYZ on the mesh". It goes into the notice.
4. **A retention**, 1 to 31 days, default 7 (see [Retention](#retention)).

Archiving starts as soon as you confirm. The plugin then shows the **notice** to post:

> This channel is archived by *<your repeater's name>* for *N* days. Ask *<contact>* to remove your messages.

**You post it yourself**, from your own radio or companion app. The plugin never transmits, so it cannot post for you and cannot tell whether you did. Until you click **Mark notice as posted**, a banner on every tab reads "Notice posted: not confirmed". That marks your word, nothing more, and the date is recorded in the [audit log](#audit-log). The notice is built when you opt in: if you change the retention later, post an updated notice yourself. (`notice_text` in `channelarchive/service.py`; banner in `ui/js/app.js`)

**Obscure names.** If the hashtag looks long or random, the page warns that its members probably think it is private. The check is a simple guess: a name longer than 16 characters, or one with at least 5 letters and digits of which 40% or more are digits, or a mix of letters and digits with no vowel. It only warns; it does not block. If members chose a hard-to-guess name so that only people they told would find it, archiving it is likely against their expectations, so consider removing it. (`obscure_warning` in `channelarchive/service.py`)

### Backfill

openHop already holds recent encrypted packets, so Channel Archive can import messages from before you opted in. This is **off by default**, and turning it on needs its own acknowledgement, "These people had no notice", because those messages were sent before anyone could have seen your notice. It pages backwards from the moment you opted in, no further than the channel's retention, at one request a second. The channel's card on the page is labelled while it runs ("Backfill running") and after ("Backfilled"), and the opt-in and the backfill's result are in the audit log. If it fails five times in a row it stops and says so. (`backfill_step` in `channelarchive/service.py`, `BACKFILL_*` in `channelarchive/constants.py`)

## Retention

Each channel has its own retention: **7 days by default, 31 at most.** Messages older than that, counted from when your repeater heard them, are deleted. Expired messages are removed when you save a lower retention and then hourly. (`prune` in `channelarchive/store.py`, `PRUNE_EVERY_S` in `channelarchive/constants.py`)

The cap is deliberate. openHop already keeps the encrypted packets for about 31 days, so the archive adds search, not lifetime. A longer archive would turn a short-lived mesh chat into a permanent record, which is something the senders did not sign up for.

- **Lowering retention deletes at once.** The page counts what would go and asks you to confirm. Raising it does not bring back anything already deleted.
- **Size caps.** At most 200,000 messages per channel and 1,000,000 in total; when a cap is hit the oldest are deleted first and the page says so. (`CHANNEL_ROWS_MAX`, `TOTAL_ROWS_MAX`)
- **Deletion is best-effort on flash.** The database uses SQLite `secure_delete`, and after every deletion the plugin checkpoints and truncates the write-ahead log, so deleted text is zeroed in the database file and gone from the log. SD cards and SSDs may still keep old copies in blocks the operating system can't reach, and filesystem snapshots and backups are not touched. (`checkpoint` in `channelarchive/store.py`)

## Removal requests

The **Removal requests** tab deletes messages three ways, each with a preview count before anything is deleted:

- **By sender:** every message claiming that name, case ignored, in all channels or one. **Stop archiving this sender** is ticked by default: the name goes on a suppression list and its future messages are not stored, in any channel, until you unsuppress it.
- **By message:** one message, from its row on the **Search** tab.
- **By text:** every message in one channel that contains some text (up to 64 characters), for example a phone number someone posted.

**Tombstones.** Every deletion, and removing a channel, records the deleted packets' hashes for 400 days. Ingest and backfill skip those hashes, so deleted messages are not archived again, even if openHop still holds the packets, and even if you opt the channel in again. Suppressions survive removing and re-adding a channel. A message heard from a suppressed name is tombstoned too, so unsuppressing a name does not bring back what was sent while it was suppressed. Messages that leave by retention or the size caps are not tombstoned. (`delete`, `remove`, `_decode` in `channelarchive/store.py`)

**Names are unverified.** Anyone can send under any name, including yours, so a name matches who wrote a message only by honour. Deleting by sender deletes everything claiming that name, including messages by someone impersonating that person. That errs toward deleting more, which is the right side to err on for a removal request. It cannot catch the same person under another name; for that, delete by text or by message. Suppressing a name does not stop an impersonator under a different name.

Deleting removes messages from this archive only. It does not touch openHop's own packet store, files you have exported, backups, or anyone's radio.

## Export

On the **Search** tab, **Export** saves the current results as CSV or JSON. It is deliberately narrow:

- one channel and the current search filter only, at most 10,000 messages (narrow the search if more match);
- a confirmation first: "This file is outside retention and deletion requests; you are responsible for it.";
- the file is built in your browser; the service never writes an export to disk;
- every export is written to the [audit log](#audit-log) with its channel, filter and row count before the file is saved, so if the audit entry fails no file is saved;
- file names use only `a-z`, `0-9` and `-`: `channelarchive-<channel>-<YYYYMMDD-HHMM>.csv`;
- CSV is UTF-8 with a byte-order mark, every field quoted, and any cell starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'`, so a spreadsheet does not run message text as a formula. Senders are labelled `sender_claimed_unverified`, and the JSON carries the same note. (`ui/js/api.js`, `runExport` in `ui/js/archive.js`)

An exported file is outside everything above: it is never deleted when retention expires or when someone asks to be removed. It can't be recalled.

## Audit log

The **Audit log** tab lists, newest first: connect and disconnect, every opt-in with its acknowledgements and contact, backfill start and result, retention changes (with how many messages went), notice marked as posted, pause, resume and remove, every deletion (selector and count), suppress and unsuppress, and every export. It is kept for 400 days. (`audit` table in `channelarchive/store.py`)

- The table is append-only as far as the plugin goes: a database trigger refuses updates, and the plugin only deletes entries by age. Anyone with file access to the database can still change it.
- It can't say **which admin** acted. All admins are fully trusted.
- It records the selector, not message text: a delete by text keeps only the length of the text. A delete by sender or an unsuppress keeps the sender name, since that is what was asked for.

## Connect

Channel Archive gets its data from openHop's API, and that needs an API token. Connecting makes one for you: the page asks openHop to create a token named `Channel Archive plugin (channelarchive) <date>` and hands it to the service. You must be signed in to openHop as an administrator. The token belongs to Channel Archive alone and is never shared with other plugins.

**openHop API tokens can't be limited.** A token has full administrator access, exactly like your own sign-in. It never expires, and a token can create more tokens. Channel Archive only reads with it, but the token itself could do anything. Anyone or anything that gets the token controls your repeater.

What Channel Archive does to reduce the risk:

- **A private file.** The token is stored only in a file in the plugin's data directory, mode `0600`, written atomically. The plugin refuses to use it if the file is a symlink, is owned by someone else, or is readable by anyone but its owner. (`channelarchive/_vendor/meshkit/token.py`)
- **Never shown or logged.** The token is not kept in `config.json` or `runtime.json`, and is never displayed, logged or put in an error message. If a token-like value turns up in the plugin's settings, the page warns you and tells you to remove it and Reconnect. (`channelarchive/service.py`, `ui/js/app.js`)
- **Two read-only endpoints.** The service sends the token only on `GET` requests to `/api/filtered_packets` (always `type=5`, group text, and at most 1,000 rows) and `/api/stats`. Any other path is refused in the code. One request is in flight at a time, and failures back off up to 5 minutes. (`ALLOWED_GET_PATHS` in `channelarchive/constants.py`, `channelarchive/_vendor/meshkit/openhop.py`)
- **Only to openHop on this machine.** `openhop_url` must be `http://` to `127.0.0.1`, `::1` or `localhost`. No redirects, no proxy; anything else is rejected and the default `http://127.0.0.1:8000` is used.

None of this makes the token safe from other software on the same machine: openHop plugins aren't sandboxed and run as the same operating-system user. Install only plugins you trust.

### Disconnect, Reconnect and leftover tokens

- **Disconnect** revokes the token in openHop first, then deletes the plugin's copy. If openHop can't revoke it, the plugin stays connected rather than forget a token that still works. Archived messages are kept and retention keeps running.
- **Reconnect** creates a new token, gives it to the plugin, then revokes the old one. Use it if openHop says the token was rejected or the token was exposed.
- **Leftover tokens.** Tokens named `Channel Archive plugin (channelarchive)...` that the plugin isn't using are listed under **Leftover tokens** so you can revoke them. Each still has full access until you do.

**Disconnect before uninstalling,** or the token stays valid in openHop. Also remove your channels first if you want the messages gone: removing a channel deletes all its messages, and the archive is a file (`archive.db`) in the plugin's data directory, which you should check is gone after uninstalling.

If Channel Archive is stopped or disconnected, it catches up on return from what openHop still holds. If more than 50,000 channel packets built up in the meantime, it skips ahead and the page warns "There may be a gap in the archive".

## Settings

In the plugin's `config.json` (the page doesn't edit them):

| Setting | Default | Meaning |
|---|---|---|
| `poll_seconds` | `15` | How often to read new packets from openHop, 10 to 120 |
| `openhop_url` | `http://127.0.0.1:8000` | Where openHop listens; change only for another local port |

The archive's state (channels, acknowledgements, retention) is in `archive.db`, not in config, so editing config can't bypass the opt-in.

## Security and privacy

Channel Archive keeps what it learns on the repeater, in `archive.db` in the plugin's data directory (SQLite, mode `0600`). It sends nothing to any outside service and the page loads nothing from outside.

What it does:

- Decrypts only the hashtag channels you opted in, using keys derived from those names and nothing else (a test asserts this).
- Treats every message and name as hostile: they reach the page only as text, never as HTML, and are never turned into links. Search is parameterised and matches `%` and `_` literally.
- Keeps message text out of `runtime.json` and logs, except in search results, which sit in `runtime.json` for up to 60 seconds and are dropped when anything is deleted. (`channelarchive/service.py`, `TEXT_RESULT_TTL_S`)
- Is fully readable only by admins through the plugin page.

What is inherent, and cannot be fixed by this plugin:

- **Anyone who knows a hashtag can read it.** Channel Archive adds search to something already open to people who know the name; but hashtag names are often shared on the assumption that the channel is private. See [Opting in](#opting-in).
- **Senders can't be verified.** Names, and sent times, are whatever the sender claims.
- **Same-user plugins can read the database.** openHop plugins are not sandboxed. The archive is protected by file mode `0600`, not encrypted.
- **Backups and snapshots carry the archive,** including messages you have since deleted from the live database.
- **Exported files can't be recalled.**
- **Deletion on flash is best-effort** (see [Retention](#retention)).
- **Admins are fully trusted,** and the audit log can't name which one acted.

### What can't be guaranteed

The notice only reaches people who read the channel, who may not be on it any more. Marking it posted is your word. Deleting by name matches claimed names. A message can sit in an exported file, a backup or another listener's radio long after you delete it. Archiving a mesh channel may carry legal or etiquette obligations where you live. This plugin gives you the tools to be a responsible operator; it can't make you one.

## Development

Python 3.10 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ruff check .
pytest
```

The design and threat-model notes are in [docs/DESIGN.md](docs/DESIGN.md) (Revision 1 overrides the draft above it). openHop plugin facts are in [docs/GUIDE.md](docs/GUIDE.md), and [docs/CATALOGUE.md](docs/CATALOGUE.md) covers listing a release in a catalogue.

Channel Archive is built from [openhop-plugin-starter](https://github.com/zfouts/openhop-plugin-starter) and vendors `meshkit` 0.1.0 (`channelarchive/_vendor/meshkit`), shared with Mesh Lens and Mesh Bridge.

## License

MIT. See [LICENSE](LICENSE).
Licenses and attribution, outside services and what leaves the repeater: [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md).
