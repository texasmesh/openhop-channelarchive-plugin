# Channel Archive: design (draft for threat model)

Channel Archive keeps a searchable record of messages on public **hashtag** channels the
operator opts in, readable **only by the repeater's admins** on the plugin page. It never
transmits. Plugin id `channelarchive`, repo `zfouts/openhop-channelarchive-plugin`, made
from `openhop-plugin-starter`, sharing meshkit (vendored) with Mesh Lens and Mesh Bridge.

## Owner decisions

- Readers: admins only (the plugin page behind openHop's login). No public page.
- Channels: hashtag channels only (key = `sha256("#name")[:16]`, derivable from the name).
  Private channels and DMs are never archived.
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

1. Consent and notice: channel members don't know they're archived. What should the page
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
