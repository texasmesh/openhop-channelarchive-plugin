# Changelog

## Unreleased

### Changed

- New logo and icon, cut out on a transparent background so they sit on
  light and dark pages alike.

## 1.2.2

Repository moved to github.com/texasmesh; links updated. No functional change.

## 1.2.1

Docs only; the plugin itself is unchanged.

- The user guide moved from the README to `docs/USING.md`. `docs/site.json` publishes it, with the licenses and data page, as this plugin's wiki on [openbot.party](https://openbot.party/plugins/channelarchive/), pinned to this release.
- CI checks `docs/site.json` and the pages it lists (`scripts/check_site_docs.py`).

## 1.2.0

- **Sortable tables.** Click a column heading to sort by it, and again to reverse; on a phone, use the **Sort by** menu above the table. The order stays while the page refreshes. This covers the About tab; the audit log stays newest first, because it is loaded a page at a time and sorting one page would mislead.

## 1.1.1

- New logo and icon, provided by the project owner.
- Catalogue category is now `archive` (was the template's `utility`).

## 1.1.0

- Public can be archived, as well as hashtag channels. Type `Public` (any case) as the channel; `#public` is still an ordinary hashtag channel.
- Opting in no longer asks you to notify members. The acknowledgements, removal contact, notice and its reminder banner, obscure-name warning and backfill acknowledgement are removed. Opt-in is the channel name, retention and optional backfill.
- Existing archives keep working with no migration.

## 1.0.0

First release.

- Keeps a searchable archive of the public hashtag channels you opt in, readable only by the repeater's admins. Receive-only: it never transmits.
- Opt-in per channel needs the typed channel name, three acknowledgements and a removal contact, then shows a notice for you to post yourself. A banner stays until you mark it posted. Obscure-looking hashtags get a warning.
- Only messages heard after opt-in are archived. Backfill from openHop's retained packets is off by default and needs its own acknowledgement.
- Retention per channel: 7 days by default, 1 to 31. Lowering it deletes at once. `secure_delete` is on and the log is truncated after deletions.
- Removal requests: delete by sender, message or text, with a preview count. Senders can be suppressed (on by default for delete by sender). Deleted messages are tombstoned for 400 days so they are not archived again.
- Search by text, sender and date. Export of one channel's current results, at most 10,000 rows, to CSV (formula-safe) or JSON, behind a confirmation.
- Audit log of opt-ins, retention changes, backfills, exports, deletions, pauses and removals, kept 400 days.
- Connects to openHop with its own token, `Channel Archive plugin (channelarchive) <date>`, limited in code to `GET /api/filtered_packets` and `/api/stats` on loopback.
- Caps of 200,000 messages per channel and 1,000,000 in total; a warning when a gap in collection is possible.
