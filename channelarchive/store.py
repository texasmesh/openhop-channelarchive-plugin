"""<data>/archive.db: the archive, its tombstones, suppressions and audit (DESIGN.md, Contracts
1.0). SQLite in WAL mode with ``secure_delete`` on, file mode 0600.

Privacy rules this module enforces (Revision 1):

- A18: the ONLY keys ever used to decrypt are derived here, by channel_keys(), from the
  channels table, and only for channels that are opted in and active (or, for a backfill,
  the one channel being backfilled). No key comes from config, a command or anywhere else.
- A2: every delete (by request, or removing a channel) writes each packet_hash to
  ``deleted_hashes`` in the same transaction; ingest skips tombstoned hashes and suppressed
  senders inside the transaction that inserts, so a delete racing an ingest cannot lose.
- A5: deletes are followed by ``wal_checkpoint(TRUNCATE)``, so with secure_delete the text
  is gone from the database file and the WAL.
- A7: text <= 256 and sender <= 32 (sanitised); <= CHANNEL_ROWS_MAX rows per channel and
  <= TOTAL_ROWS_MAX in total, the oldest (by ts_heard) evicted.
- A8: rows whose text is not valid UTF-8 (meshkit decodes with U+FFFD replacement, so a
  U+FFFD anywhere means the bytes were not UTF-8) or that have no "sender: " are dropped.
- A9: every state change writes an ``audit`` row in its own transaction; the table refuses
  UPDATE (a trigger) and is only ever pruned by age.
- A13: search is parameterised; the query is matched with ``LIKE ? ESCAPE '\\'`` after
  escaping ``\\`` then ``%`` and ``_``.

Every method is blocking: call it from a thread. One lock serialises the connection.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Iterator, NamedTuple, Optional

from . import constants as C
from ._vendor.meshkit import channels as mk_channels
from ._vendor.meshkit import sanitize

# contact, acked_at and notice_posted_at date from before 1.1.0, when opting in took a contact
# and a notice. They stay so archive.db files from then keep working (no migration); new rows
# write contact = '' and notice_posted_at = NULL, and acked_at is the collection start.
SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    channel          TEXT PRIMARY KEY,
    state            TEXT NOT NULL CHECK (state IN ('active', 'paused')),
    retention_days   INTEGER NOT NULL,
    contact          TEXT NOT NULL,
    acked_at         REAL NOT NULL,
    notice_posted_at REAL,
    backfill_state   TEXT NOT NULL DEFAULT 'off'
                     CHECK (backfill_state IN ('off', 'running', 'done', 'failed')),
    backfill_done    INTEGER NOT NULL DEFAULT 0,
    backfill_total   INTEGER NOT NULL DEFAULT 0,
    created_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel     TEXT NOT NULL,
    ts_sent     INTEGER,
    ts_heard    REAL NOT NULL,
    sender      TEXT NOT NULL,
    text        TEXT NOT NULL,
    hops        INTEGER,
    packet_hash TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS messages_channel_heard ON messages (channel, ts_heard);
CREATE INDEX IF NOT EXISTS messages_sender ON messages (sender COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS deleted_hashes (
    packet_hash TEXT PRIMARY KEY,
    at          REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS suppressed (
    sender_lc TEXT PRIMARY KEY,
    at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    action      TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_append_only BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END;
CREATE TABLE IF NOT EXISTS cursor (
    k TEXT PRIMARY KEY,
    v
);
"""

# cursor keys: the live poll's since_ts, when a gap happened, and per channel the time live
# collection starts from (opt-in, then each resume) and the backfill's next end_timestamp.
K_LIVE, K_GAP = "live", "gap_at"
K_FROM, K_BF_END = "from:", "bf_end:"

_PACKET_HASH_RE = re.compile(r"[0-9A-Fa-f]{8,64}")
_MSG_COLS = "id, ts_sent, ts_heard, sender, text, hops"


class ArchiveError(ValueError):
    """A short, safe message for a `_cmd` result (no message text, no paths)."""


class IngestResult(NamedTuple):
    stored: int
    channels: frozenset  # channels that got rows


class _Key(NamedTuple):
    channel: str
    secret: bytes
    floor: float  # rows heard before this are not stored for this channel


def lower(s: str) -> str:
    """The case-folding used for suppression and delete-by-sender (Unicode-aware, unlike
    SQLite's ASCII-only NOCASE)."""
    return s.lower()


def like_escape(q: str) -> str:
    """A13: escape the backslash first, then % and _, for ``LIKE ? ESCAPE '\\'``."""
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# MeshCore's Public channel: one fixed, published key (channel hash byte 0x11). Not derived
# from the name; every other channel here is a hashtag channel.
PUBLIC_SECRET = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")


def channel_keys(channels: Iterable[tuple[str, float]]) -> dict[int, list[_Key]]:
    """A18: the one place decryption keys come from. ``channels`` is (name, floor) for the
    opted-in channels being collected; the keys are grouped by their channel hash byte."""
    keys: dict[int, list[_Key]] = {}
    for name, floor in channels:
        secret = PUBLIC_SECRET if name == C.PUBLIC_CHANNEL else mk_channels.hashtag_secret(name)
        keys.setdefault(mk_channels.channel_hash_byte(secret), []).append(
            _Key(name, secret, floor))
    return keys


def parse_hops(original_path: Any) -> Optional[int]:
    """openHop stores the path hashes as a JSON list (NULL when there were none)."""
    if original_path is None:
        return 0
    if isinstance(original_path, list):
        return len(original_path)
    if isinstance(original_path, str):
        try:
            value = json.loads(original_path)
        except ValueError:
            return None
        if isinstance(value, list):
            return len(value)
        if value is None:
            return 0
    return None


def _ts(value: Any) -> Optional[float]:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


class Archive:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False,
                                   isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.create_function("py_lower", 1, lambda s: lower(s) if isinstance(s, str)
                                 else s, deterministic=True)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA secure_delete=ON")
            self._db.executescript(SCHEMA)
        self._chmod()

    def _chmod(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(FileNotFoundError):
                os.chmod(str(self.path) + suffix, 0o600)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _q(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def checkpoint(self) -> None:
        """A5: fold the WAL into the file (secure_delete zeroes freed content there) and
        truncate it, so deleted text is in neither."""
        with self._lock:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._chmod()

    @staticmethod
    def _audit(db: sqlite3.Connection, now: float, action: str, detail: dict) -> None:
        db.execute("INSERT INTO audit (at, action, detail_json) VALUES (?, ?, ?)",
                   (now, action, json.dumps(detail, sort_keys=True)))

    def audit(self, now: float, action: str, detail: dict) -> None:
        with self._tx() as db:
            self._audit(db, now, action, detail)

    # ---------------------------------------------------------------- cursor

    def get_cursor(self, k: str) -> Any:
        rows = self._q("SELECT v FROM cursor WHERE k = ?", (k,))
        return rows[0]["v"] if rows else None

    def set_cursor(self, k: str, v: Any) -> None:
        with self._lock:
            self._db.execute("INSERT INTO cursor (k, v) VALUES (?, ?) "
                             "ON CONFLICT (k) DO UPDATE SET v = excluded.v", (k, v))

    # ---------------------------------------------------------------- channels

    def channel(self, name: str) -> Optional[dict]:
        rows = self._q("SELECT * FROM channels WHERE channel = ?", (name,))
        return dict(rows[0]) if rows else None

    def channels(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM channels ORDER BY channel")]

    def _need(self, db: sqlite3.Connection, name: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM channels WHERE channel = ?", (name,)).fetchone()
        if row is None:
            raise ArchiveError("channel is not archived")
        return row

    def opt_in(self, name: str, *, retention_days: int, backfill: bool,
               detail: dict, now: float) -> None:
        with self._tx() as db:
            if db.execute("SELECT 1 FROM channels WHERE channel = ?", (name,)).fetchone():
                raise ArchiveError("channel is already archived")
            # contact, acked_at and notice_posted_at are kept for old databases: contact is
            # always '', acked_at is the collection start, notice_posted_at stays NULL.
            db.execute(
                "INSERT INTO channels (channel, state, retention_days, contact, acked_at,"
                " notice_posted_at, backfill_state, backfill_done, backfill_total, created_at)"
                " VALUES (?, 'active', ?, '', ?, NULL, ?, 0, ?, ?)",
                (name, retention_days, now, "running" if backfill else "off",
                 retention_days if backfill else 0, now))
            db.execute("DELETE FROM cursor WHERE k IN (?, ?)", (K_FROM + name, K_BF_END + name))
            db.execute("INSERT INTO cursor (k, v) VALUES (?, ?)", (K_FROM + name, now))
            if backfill:
                db.execute("INSERT INTO cursor (k, v) VALUES (?, ?)", (K_BF_END + name, now))
            self._audit(db, now, "optin", detail)
            if backfill:
                self._audit(db, now, "backfill", {"channel": name, "state": "running"})

    def set_state(self, name: str, state: str, now: float) -> bool:
        """pause / resume. True when it changed. Resuming restarts live collection from now:
        nothing heard while paused is stored."""
        with self._tx() as db:
            row = self._need(db, name)
            if row["state"] == state:
                return False
            db.execute("UPDATE channels SET state = ? WHERE channel = ?", (state, name))
            if state == "active":
                db.execute("INSERT INTO cursor (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE"
                           " SET v = excluded.v", (K_FROM + name, now))
            self._audit(db, now, "pause" if state == "paused" else "resume",
                        {"channel": name})
            return True

    def remove(self, name: str, now: float) -> int:
        """Delete the channel and all its messages, tombstoning every hash (A2).
        Suppressions are kept."""
        with self._tx() as db:
            self._need(db, name)
            db.execute("INSERT OR IGNORE INTO deleted_hashes (packet_hash, at)"
                       " SELECT packet_hash, ? FROM messages WHERE channel = ?", (now, name))
            deleted = db.execute("DELETE FROM messages WHERE channel = ?", (name,)).rowcount
            db.execute("DELETE FROM channels WHERE channel = ?", (name,))
            db.execute("DELETE FROM cursor WHERE k IN (?, ?)", (K_FROM + name, K_BF_END + name))
            self._audit(db, now, "remove", {"channel": name, "deleted": deleted})
        self.checkpoint()
        return deleted

    def set_retention(self, name: str, days: int, now: float) -> int:
        with self._tx() as db:
            row = self._need(db, name)
            deleted = db.execute("DELETE FROM messages WHERE channel = ? AND ts_heard < ?",
                                 (name, now - days * C.DAY_S)).rowcount
            db.execute("UPDATE channels SET retention_days = ? WHERE channel = ?", (days, name))
            self._audit(db, now, "set_retention", {"channel": name, "from":
                        row["retention_days"], "to": days, "deleted": deleted})
        self.checkpoint()
        return deleted

    # ---------------------------------------------------------------- backfill

    def backfill_target(self) -> Optional[dict]:
        """The next channel whose backfill should run: active, state running."""
        rows = self._q("SELECT channel, acked_at, retention_days, backfill_done, backfill_total"
                       " FROM channels WHERE state = 'active' AND backfill_state = 'running'"
                       " ORDER BY created_at, channel LIMIT 1")
        if not rows:
            return None
        target = dict(rows[0])
        end = self.get_cursor(K_BF_END + target["channel"])
        target["end"] = float(end) if _ts(end) is not None else target["acked_at"]
        return target

    def backfill_progress(self, name: str, *, end: float, done: int, state: str,
                          now: float, failures: int = 0) -> None:
        """Record where the backfill got to. The row must still be running (a pause leaves it
        running; a remove deletes it, and then this changes nothing)."""
        with self._tx() as db:
            row = db.execute("SELECT backfill_state, backfill_total FROM channels"
                             " WHERE channel = ?", (name,)).fetchone()
            if row is None or row["backfill_state"] != "running":
                return
            done = min(done, row["backfill_total"])
            if state == "done":
                done = row["backfill_total"]
            db.execute("UPDATE channels SET backfill_state = ?, backfill_done = ?"
                       " WHERE channel = ?", (state, done, name))
            db.execute("INSERT INTO cursor (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE"
                       " SET v = excluded.v", (K_BF_END + name, end))
            if state != "running":
                detail = {"channel": name, "state": state, "days": done}
                if failures:
                    detail["failures"] = failures
                self._audit(db, now, "backfill", detail)

    # ---------------------------------------------------------------- ingest

    def ingest(self, rows: Iterable[dict], now: float, *,
               backfill: Optional[str] = None) -> IngestResult:
        """Store the GRP_TXT ``rows`` (openHop packet rows) that decrypt with an opted-in,
        active channel's key. Live (``backfill`` None): every active channel, rows heard
        from its collection start. Backfill: only that channel, and only while it is active
        and its backfill is running. Both: nothing older than the channel's retention."""
        stored = 0
        touched: set[str] = set()
        with self._tx() as db:
            if backfill is None:
                found = db.execute(
                    "SELECT c.channel, c.retention_days, c.acked_at, k.v AS start"
                    " FROM channels c LEFT JOIN cursor k ON k.k = ? || c.channel"
                    " WHERE c.state = 'active'", (K_FROM,)).fetchall()
            else:
                found = db.execute(
                    "SELECT channel, retention_days, acked_at, NULL AS start FROM channels"
                    " WHERE channel = ? AND state = 'active' AND backfill_state = 'running'",
                    (backfill,)).fetchall()
            collect = []
            for r in found:
                floor = now - r["retention_days"] * C.DAY_S
                if backfill is None:
                    start = _ts(r["start"])
                    floor = max(floor, start if start is not None else r["acked_at"])
                collect.append((r["channel"], floor))
            keys = channel_keys(collect)
            if not keys:
                return IngestResult(0, frozenset())
            for row in rows:
                channel, message = self._decode(db, row, keys, now)
                if message is None:
                    continue
                cur = db.execute(
                    "INSERT OR IGNORE INTO messages (channel, ts_sent, ts_heard, sender, text,"
                    " hops, packet_hash) VALUES (?, ?, ?, ?, ?, ?, ?)", (channel, *message))
                if cur.rowcount:
                    stored += 1
                    touched.add(channel)
            if touched:
                self._evict(db, touched)
        return IngestResult(stored, frozenset(touched))

    @staticmethod
    def _decode(db: sqlite3.Connection, row: Any, keys: dict[int, list[_Key]],
                now: float) -> tuple[Optional[str], Optional[tuple]]:
        """(channel, insert values) for a row to store, else (None, None)."""
        if not isinstance(row, dict):
            return None, None
        heard = _ts(row.get("timestamp"))
        packet_hash = row.get("packet_hash")
        payload_hex = row.get("payload")
        if heard is None or type(packet_hash) is not str or type(payload_hex) is not str:
            return None, None
        if not _PACKET_HASH_RE.fullmatch(packet_hash) or len(payload_hex) > 2048:
            return None, None
        try:
            payload = bytes.fromhex(payload_hex)
        except ValueError:
            return None, None
        candidates = keys.get(payload[0]) if payload else None
        if not candidates:
            return None, None
        packet_hash = packet_hash.upper()
        if db.execute("SELECT 1 FROM deleted_hashes WHERE packet_hash = ?",
                      (packet_hash,)).fetchone():
            return None, None
        for key in candidates:
            if heard < key.floor:
                continue
            decoded = mk_channels.decrypt_group_text(key.secret, payload)
            if decoded is None:
                continue
            if "�" in decoded.sender or "�" in decoded.text:
                return None, None  # A8: not UTF-8
            sender = sanitize.clean_name(decoded.sender, C.SENDER_MAX)
            if not sender:
                return None, None  # A8: no "name: "
            if db.execute("SELECT 1 FROM suppressed WHERE sender_lc = ?",
                          (lower(sender),)).fetchone():
                # Tombstoned too, so a message sent while suppressed is never archived
                # later (the cursor overlap or a backfill would re-read it after an
                # unsuppress).
                db.execute("INSERT OR IGNORE INTO deleted_hashes (packet_hash, at)"
                           " VALUES (?, ?)", (packet_hash, now))
                return None, None
            text = sanitize.clean_text(decoded.text, C.TEXT_MAX)
            return key.channel, (decoded.timestamp, heard, sender, text,
                                 parse_hops(row.get("original_path")), packet_hash)
        return None, None

    @staticmethod
    def _evict(db: sqlite3.Connection, touched: Iterable[str]) -> None:
        """A7: the oldest rows go first, per channel and then in total. Not tombstoned."""
        for channel in touched:
            count = db.execute("SELECT COUNT(*) FROM messages WHERE channel = ?",
                               (channel,)).fetchone()[0]
            if count > C.CHANNEL_ROWS_MAX:
                db.execute("DELETE FROM messages WHERE id IN (SELECT id FROM messages WHERE"
                           " channel = ? ORDER BY ts_heard, id LIMIT ?)",
                           (channel, count - C.CHANNEL_ROWS_MAX))
        total = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        if total > C.TOTAL_ROWS_MAX:
            db.execute("DELETE FROM messages WHERE id IN (SELECT id FROM messages"
                       " ORDER BY ts_heard, id LIMIT ?)", (total - C.TOTAL_ROWS_MAX,))

    # ---------------------------------------------------------------- search

    def search(self, channel: str, *, q: str, sender: str, since: Optional[float],
               until: Optional[float], offset: int, limit: int) -> dict:
        """A13. All values are already validated and clamped by the caller."""
        where = ["channel = ?"]
        args: list[Any] = [channel]
        if q:
            where.append("text LIKE ? ESCAPE '\\'")
            args.append("%" + like_escape(q) + "%")
        if sender:
            where.append("sender = ? COLLATE NOCASE")
            args.append(sender)
        if since is not None:
            where.append("ts_heard >= ?")
            args.append(since)
        if until is not None:
            where.append("ts_heard <= ?")
            args.append(until)
        sql_where = " AND ".join(where)
        with self._lock:
            if self._db.execute("SELECT 1 FROM channels WHERE channel = ?",
                                (channel,)).fetchone() is None:
                raise ArchiveError("channel is not archived")
            total = self._db.execute("SELECT COUNT(*) FROM messages WHERE " + sql_where,
                                     args).fetchone()[0]
            rows = self._db.execute(
                "SELECT " + _MSG_COLS + " FROM messages WHERE " + sql_where
                + " ORDER BY ts_heard DESC, id DESC LIMIT ? OFFSET ?",
                args + [limit, offset]).fetchall()
        return {"messages": [dict(r) for r in rows], "total": total, "offset": offset,
                "limit": limit}

    # ---------------------------------------------------------------- deletion (A2, A14)

    @staticmethod
    def _selector(by: str, value: Any, channel: Optional[str]) -> tuple[str, list[Any]]:
        if by == "sender":
            where, args = "py_lower(sender) = ?", [lower(value)]
        elif by == "message":
            where, args = "id = ?", [value]
        else:  # text
            where, args = "text LIKE ? ESCAPE '\\'", ["%" + like_escape(value) + "%"]
        if channel is not None:
            where += " AND channel = ?"
            args.append(channel)
        return where, args

    def _check_channel(self, db: sqlite3.Connection, channel: Optional[str]) -> None:
        if channel is not None:
            self._need(db, channel)

    def delete_preview(self, by: str, value: Any, channel: Optional[str]) -> int:
        where, args = self._selector(by, value, channel)
        with self._lock:
            self._check_channel(self._db, channel)
            return self._db.execute("SELECT COUNT(*) FROM messages WHERE " + where,
                                    args).fetchone()[0]

    def delete(self, by: str, value: Any, channel: Optional[str], *, suppress: bool,
               audit_detail: dict, now: float) -> int:
        where, args = self._selector(by, value, channel)
        with self._tx() as db:
            self._check_channel(db, channel)
            db.execute("INSERT OR IGNORE INTO deleted_hashes (packet_hash, at)"
                       " SELECT packet_hash, ? FROM messages WHERE " + where, [now] + args)
            deleted = db.execute("DELETE FROM messages WHERE " + where, args).rowcount
            if suppress:
                db.execute("INSERT OR IGNORE INTO suppressed (sender_lc, at) VALUES (?, ?)",
                           (lower(value), now))
            self._audit(db, now, "delete", {**audit_detail, "deleted": deleted})
        self.checkpoint()
        return deleted

    def unsuppress(self, sender: str, now: float) -> bool:
        with self._tx() as db:
            removed = db.execute("DELETE FROM suppressed WHERE sender_lc = ?",
                                 (lower(sender),)).rowcount > 0
            if removed:
                self._audit(db, now, "unsuppress", {"sender": sender})
        return removed

    def suppressed(self, limit: int) -> list[str]:
        return [r["sender_lc"] for r in
                self._q("SELECT sender_lc FROM suppressed ORDER BY sender_lc LIMIT ?",
                        (limit,))]

    # ---------------------------------------------------------------- audit (A9)

    def audit_page(self, offset: int, limit: int) -> dict:
        with self._lock:
            total = self._db.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
            rows = self._db.execute("SELECT at, action, detail_json FROM audit"
                                    " ORDER BY id DESC LIMIT ? OFFSET ?",
                                    (limit, offset)).fetchall()
        return {"entries": [{"at": r["at"], "action": r["action"],
                             "detail": json.loads(r["detail_json"])} for r in rows],
                "total": total}

    # ---------------------------------------------------------------- retention (A5)

    def prune(self, now: float) -> int:
        """Messages past their channel's retention (and any whose channel is gone), and
        tombstones and audit rows past 400 days. Checkpoints when anything was deleted."""
        with self._tx() as db:
            deleted = db.execute(
                "DELETE FROM messages WHERE id IN (SELECT m.id FROM messages m"
                " LEFT JOIN channels c ON c.channel = m.channel"
                " WHERE c.channel IS NULL OR m.ts_heard < ? - c.retention_days * ?)",
                (now, C.DAY_S)).rowcount
            other = db.execute("DELETE FROM deleted_hashes WHERE at < ?",
                               (now - C.TOMBSTONE_KEEP_DAYS * C.DAY_S,)).rowcount
            other += db.execute("DELETE FROM audit WHERE at < ?",
                                (now - C.AUDIT_KEEP_DAYS * C.DAY_S,)).rowcount
        if deleted or other:
            self.checkpoint()
        return deleted

    # ---------------------------------------------------------------- views

    def stats(self) -> dict:
        """Per-channel counts and time range, totals and the file size, for runtime.json."""
        with self._lock:
            per = {r["channel"]: {"messages": r["n"], "oldest": r["oldest"],
                                  "newest": r["newest"]} for r in self._db.execute(
                "SELECT channel, COUNT(*) AS n, MIN(ts_heard) AS oldest,"
                " MAX(ts_heard) AS newest FROM messages GROUP BY channel")}
        size = 0
        for suffix in ("", "-wal"):
            with contextlib.suppress(OSError):
                size += os.stat(str(self.path) + suffix).st_size
        return {"per_channel": per, "messages": sum(p["messages"] for p in per.values()),
                "db_bytes": size}
