# Channel Archive: design (draft for threat model)

Channel Archive keeps a searchable record of messages on the **hashtag** channels and the **Public** channel the
operator opts in, readable **only by the repeater's admins** on the plugin page. It never
transmits. Plugin id `channelarchive`, repo `texasmesh/openhop-channelarchive-plugin`, made
from `openhop-plugin-starter`, sharing meshkit (vendored) with Mesh Lens and Mesh Bridge.

## Owner decisions

- Readers: admins only (the plugin page behind openHop's login). No public page.
- Channels: hashtag channels (key = `sha256("#name")[:16]`, derivable from the name) and,
  since 1.1.0, Public (MeshCore's fixed published key). Private channels and DMs are never
  archived.
- Data source: openHop's API with an API token, as Mesh Lens (`X-API-Key`, loopback,
  R2-R5, R11).

## How it works

- Every 15 s: `GET /api/filtered_packets?type=5&start_timestamp=<last>&limit=1000`.
  Deduplicate by `packet_hash`. Decrypt each payload against the opted-in channels' keys
  only (meshkit, openhop-core crypto). Store `(channel, ts_sender, ts_heard, sender, text,
  hops, packet_hash)` in `<data>/archive.db` (SQLite WAL, secure_delete, 0600).
- On opt-in, backfill from openHop's retained packets (up to its 31 days), clearly labelled.
- Retention: a per-channel setting, default 30 days, range 1-365. Expired rows are deleted, and
  secure_delete zeroes them on disk.
- Page: pick a channel, search the text and sender, a time range, and paging. Export (JSON or CSV) of
  the current view for admins. **Delete by sender**, for "please remove my messages" requests.
  **Pause** a channel (stops collecting, keeps what's stored), or **remove** it (deletes all of
  its messages).

## Open questions for the threat model

1. (Answered in Revision 1 with acknowledgements and a notice; superseded by Revision 2,
   which removed them.) Consent and notice: channel members don't know they're archived. What should the page
   require or show (a per-channel acknowledgement by the operator, a suggested on-air notice
   text the operator can send themselves), and what limits (max retention)?
2. Stored text: encryption at rest beyond file mode 0600? (Same-user plugins can read it.)
3. Export: risks of exporting people's messages (files leaving the repeater), and limits or
   warnings.
4. Search and rendering: mesh text is attacker-controlled, and rendering it on an admin page is
   XSS = admin takeover. Confirm the textContent-only rules and search-input safety
   (parameterised LIKE, escaping `%`/`_`).
5. Deletion requests: by sender name, which anyone can spoof. Is deleting by name enough, and
   should deletes also drop the packet_hash dedupe rows?
6. Anything about the API-token use (packets endpoint at a 15 s poll) beyond Mesh Lens's model.

---

## Revision 1: threat-model requirements (accepted in full; these override the draft)

Mesh Lens's R2-R12 (openhop-meshlens-plugin/docs/DESIGN.md, Revision 1) apply as-is to the
token, URL, rendering, sanitising and `_cmd` handling. New here:

- **A1 Rendering:** R6, plus search hits are highlighted by splitting text into text nodes and
  `<mark>` elements built with `h()`. No auto-linking. Export filenames use only `[a-z0-9-]`.
- **A2 Tombstones:** every delete records the packet_hash in `deleted_hashes`, kept 400 days.
  Ingest and backfill skip tombstoned hashes and suppressed senders. Removing a channel
  tombstones its hashes. Suppressions survive remove and re-add.
- **A3 Opt-in dialog** (per channel). It asks for the channel name typed again to confirm
  (`Public` or a hashtag), the retention (1-31 days, default 7) and optional backfill.
  The plugin never transmits.
- **A4 Backfill:** off by default and labelled on the page.
- **A5 Retention:** 7 days by default, range 1-31 days. Lowering it deletes older rows at once,
  then runs `wal_checkpoint(TRUNCATE)`. `secure_delete` is on.
- **A6 Polling:** `meshkit.openhop.iter_group_text` (pages backwards; cursor = newest − 1 s;
  dedupe by packet_hash).
- **A7 Caps:** text ≤ 256 chars and sender ≤ 32 (sanitised); ≤ 200k rows per channel and
  ≤ 1M rows in total, oldest evicted; the page shows when eviction happens.
- **A8 Unverified sender:** the UI and exports say "claimed sender, unverified". Rows that
  aren't UTF-8 or lack `name: ` are dropped.
- **A9 Audit:** an append-only `audit` table (opt-in as `{channel, retention_days, backfill}`, retention changes,
  backfill, export with channel, filter and row count, delete with selector and count, pause,
  remove), kept 400 days and shown on the page.
- **A10-A12 Export:** one channel and the current filter only, ≤ 10k rows, behind a confirm
  ("This file is outside retention and deletion requests; you are responsible for it").
  CSV cells starting with `= + - @ \t \r` are prefixed with `'`, every field is quoted, and the file is
  UTF-8 with a BOM. The file is built client-side as a Blob, and every export is audited.
- **A13 Search:** `LIKE ? ESCAPE '\'` (escape `\` first, then `%` and `_`), query ≤ 64
  chars, time range clamped, page ≤ 200, sender filter an exact case-insensitive match.
- **A14-A15 Deletion:** by sender (exact, case-insensitive, preview count first, all
  channels by default), by single message, and by text search. "Stop archiving this sender"
  is on by default and adds the sender to the suppression list.
- **A16 Token allowlist:** exactly GET `/api/filtered_packets` (with `type=5` forced and `limit`
  ≤ 1000) and `/api/stats`.
- **A17 Token name:** `Channel Archive plugin (channelarchive) <date>`. The token is never shared
  with other plugins.
- **A18 Load:** one request in flight at a time; backfill pages 1 s apart; errors back off
  up to 5 min. Only opted-in channels' keys are ever used to decrypt: hashtag keys from names, plus the fixed Public key when Public is opted in (a test asserts no
  other key source exists).

Accepted as inherent:
- hashtag channels are readable by anyone who knows the name, so this adds search, not access;
- senders can't be verified;
- admins are fully trusted, and the audit can't name which admin acted;
- same-user plugins can read the DB;
- secure_delete is best-effort on flash;
- exported files can't be recalled;
- backups and snapshots of the data dir carry the archive.

## Revision 2 (1.1.0)

Owner decision: the plugin no longer asks the admin to notify channel members; whether and how
to tell a channel is the operator's call, not the plugin's. Changes:

- A3 is now the typed channel name, retention and optional backfill. Removed: the three
  acknowledgements, the removal contact, the notice text and copy step, the "Mark notice as
  posted" banner, the obscure-name warning and the backfill acknowledgement (A4).
- The `notice_posted` action is removed. Runtime channel objects no longer carry `contact` or
  `notice_posted_at`. The `channels` table keeps its old columns for 1.0 databases; there is no
  migration.
- Public can be archived. The channel arg is `Public` or a hashtag. Typing `public` in any case
  on the page means Public; `#public` is an ordinary hashtag channel. Public's key is
  MeshCore's fixed published key (`docs/companion_protocol.md`), not derived from a name.
- Everything else in Revision 1 stands: admin-only reading, retention, deletion tools,
  tombstones, audit, export limits, token handling, caps. The plugin never transmits.

## Contracts (1.0, amended by Revision 2)

meshkit 0.1.0 is vendored at `channelarchive/_vendor/meshkit`. Token handling follows Mesh Lens,
and its service is the reference: /Users/zfouts/Development/openhop-meshlens-plugin/meshlens/service.py.
Archive **state lives in `<data>/archive.db`**, not in config, so the opt-in (A3) can't be bypassed by
editing config.

**config.json**: `{"schema_version": 1, "openhop_url": "http://127.0.0.1:8000", "poll_seconds": 15}` (10-120).

**archive.db** (SQLite WAL, secure_delete, 0600):
- `channels(channel PK, state active|paused, retention_days, contact, acked_at, notice_posted_at, backfill_state, backfill_done, backfill_total, created_at)`. `contact`, `acked_at` and `notice_posted_at` are unused since 1.1.0: new rows store `''`/NULL, and 1.0 databases keep their values (no migration).
- `messages(id, channel, ts_sent, ts_heard, sender, text, hops, packet_hash UNIQUE)`, indexed on (channel, ts_heard) and (sender COLLATE NOCASE)
- `deleted_hashes(packet_hash PK, at)`
- `suppressed(sender_lc PK, at)`
- `audit(id, at, action, detail_json)`
- `cursor(k PK, v)`

**`_cmd` actions** (every arg allowlisted, R12)

| action | args | result |
|---|---|---|
| `connect` / `disconnect` / `refresh` | as Mesh Lens | as Mesh Lens |
| `optin` | `channel` (`Public` or a hashtag), `retention_days` 1-31, `backfill` bool | `{"channel"}` |
| `pause` / `resume` / `remove` | `channel` | `{"channel", "state"}` (remove deletes and tombstones the channel's messages) |
| `set_retention` | `channel`, `days` 1-31 | `{"channel", "days", "deleted": n}` |
| `search` | `channel`, `q` (≤ 64), `sender` (exact, ≤ 32), `since`, `until`, `offset`, `limit` ≤ 200 | `{"messages": [{"id","ts_sent","ts_heard","sender","text","hops"}], "total", "offset", "limit"}` |
| `delete_preview` | `by` ∈ sender/message/text, `value`, `channel` (optional; sender defaults to all channels) | `{"count": n}` |
| `delete` | as preview + `suppress` bool (default true for `by: sender`) | `{"deleted": n, "suppressed": bool}` |
| `unsuppress` | `sender` | `{"removed": bool}` |
| `export_done` | `channel`, `filter` (object), `rows` ≤ 10 000 | `{"audited": true}` (the page builds the file from `search` pages, then reports it) |
| `audit` | `offset`, `limit` ≤ 200 | `{"entries": [{"at","action","detail"}], "total"}` |

**runtime.json**
```json
{"version": "", "updated_at": 0, "problems": [], "manager": {},
 "connection": {"state": "disconnected", "token_id": null, "error": null, "last_poll": null,
                "next_poll": null, "token_in_config": false},
 "channels": [{"channel", "state", "retention_days", "messages": 0,
               "oldest": null, "newest": null, "evicting": false,
               "backfill": {"state": "off|running|done|failed", "done": 0, "total": 0}}],
 "totals": {"messages": 0, "db_bytes": 0},
 "suppressed": ["sender", "..."],
 "gap": false,
 "mailbox": {"processed": [], "results": {}}}
```
