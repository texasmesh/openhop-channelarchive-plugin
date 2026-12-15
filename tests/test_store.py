import ast
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from channelarchive import constants as C
from channelarchive import store as store_mod
from channelarchive.store import Archive, ArchiveError, K_GAP, PUBLIC_SECRET, like_escape

from conftest import packet, secret_for

NOW = 1_797_030_900.0
DAY = 86400.0
PKG = Path(store_mod.__file__).parent


def opt(archive, channel="#test", *, days=7, backfill=False, at=NOW - 30 * DAY):
    archive.opt_in(channel, retention_days=days, backfill=backfill,
                   detail={"channel": channel}, now=at)


@pytest.fixture
def archive(tmp_path):
    a = Archive(tmp_path / "archive.db")
    yield a
    a.close()


def texts(archive, channel="#test"):
    return sorted(m["text"] for m in archive.search(
        channel, q="", sender="", since=None, until=None, offset=0, limit=200)["messages"])


# ---------------------------------------------------------------------- the file

def test_the_database_is_0600_wal_and_secure_delete(archive, tmp_path):
    opt(archive)
    archive.ingest([packet("#test", heard=NOW)], NOW)
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(tmp_path / "archive.db") + suffix)
        if path.exists():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, suffix
    with archive._lock:
        assert archive._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert archive._db.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_schema_matches_the_contract(archive):
    def cols(table):
        return [r["name"] for r in archive._q("PRAGMA table_info(%s)" % table)]
    assert cols("channels") == ["channel", "state", "retention_days", "contact", "acked_at",
                                "notice_posted_at", "backfill_state", "backfill_done",
                                "backfill_total", "created_at"]
    assert cols("messages") == ["id", "channel", "ts_sent", "ts_heard", "sender", "text",
                                "hops", "packet_hash"]
    assert cols("deleted_hashes") == ["packet_hash", "at"]
    assert cols("suppressed") == ["sender_lc", "at"]
    assert cols("audit") == ["id", "at", "action", "detail_json"]
    assert cols("cursor") == ["k", "v"]
    indexes = {r["name"]: r["sql"] for r in archive._q(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL")}
    assert "(channel, ts_heard)" in indexes["messages_channel_heard"]
    assert "(sender COLLATE NOCASE)" in indexes["messages_sender"]


def test_audit_is_append_only(archive):
    archive.audit(NOW, "export", {"rows": 1})
    with pytest.raises(sqlite3.DatabaseError):
        with archive._lock:
            archive._db.execute("UPDATE audit SET action = 'x'")


# ---------------------------------------------------------------------- ingest

def test_ingest_stores_only_opted_in_active_channels(archive):
    opt(archive, "#test")
    opt(archive, "#paused")
    archive.set_state("#paused", "paused", NOW - 29 * DAY)
    rows = [packet("#test", "alice", "mine", heard=NOW - 10, sent=NOW - 12, path=["ab", "cd"]),
            packet("#other", "bob", "not opted in", heard=NOW - 9),
            packet("#paused", "carol", "paused", heard=NOW - 8),
            packet(None, "dave", "private", heard=NOW - 7,
                   secret=bytes(range(16)))]
    result = archive.ingest(rows, NOW)
    assert result.stored == 1 and result.channels == {"#test"}
    (row,) = archive._q("SELECT * FROM messages")
    assert (row["channel"], row["sender"], row["text"], row["hops"]) == ("#test", "alice",
                                                                         "mine", 2)
    assert (row["ts_heard"], row["ts_sent"]) == (NOW - 10, int(NOW - 12))
    assert archive._q("SELECT COUNT(*) AS n FROM messages WHERE channel != '#test'")[0]["n"] == 0


def test_rows_from_before_opt_in_or_outside_retention_are_not_stored(archive):
    opt(archive, "#test", days=7, at=NOW - DAY)
    archive.ingest([packet("#test", text="before opt-in", heard=NOW - DAY - 5),
                    packet("#test", text="after", heard=NOW - 5)], NOW)
    assert texts(archive) == ["after"]


def test_a8_non_utf8_and_senderless_rows_are_dropped(archive):
    opt(archive)
    secret = secret_for("#test")
    rows = [packet("#test", body=b"eve: bad \xff\xfe bytes", heard=NOW - 4),
            packet("#test", body=b"no sender here", heard=NOW - 3),
            packet("#test", body=b": empty sender", heard=NOW - 2),
            packet("#test", body=b"\x07\x1b: only controls", heard=NOW - 2),
            packet("#test", body=b"ok: kept", heard=NOW - 1, secret=secret)]
    assert archive.ingest(rows, NOW).stored == 1
    assert texts(archive) == ["kept"]


def test_a7_sender_and_text_are_sanitised_and_capped(archive):
    opt(archive)
    body = ("‮bad‬" + "n" * 40 + ": line\nbreak\x07 " + "t" * 300)
    archive.ingest([packet("#test", body=body.encode(), heard=NOW - 1)], NOW)
    (row,) = archive._q("SELECT sender, text FROM messages")
    assert row["sender"] == "bad" + "n" * 29 and len(row["sender"]) == C.SENDER_MAX
    assert row["text"].startswith("line break ") and len(row["text"]) == C.TEXT_MAX
    assert "\u202e" not in row["sender"] and "\x07" not in row["text"]


def test_duplicates_and_bad_rows_are_ignored(archive):
    opt(archive)
    good = packet("#test", heard=NOW - 1)
    bad_hex = dict(good, payload="zz", packet_hash="AAAAAAAAAAAAAAAA")
    no_hash = dict(good, packet_hash=None)
    assert archive.ingest([good, dict(good), bad_hex, no_hash, "nope",
                           dict(good, timestamp="x")], NOW).stored == 1
    assert archive.ingest([good], NOW).stored == 0


def test_tombstones_and_suppressions_stop_ingest(archive):
    opt(archive)
    first = packet("#test", "Alice", "one", heard=NOW - 3)
    archive.ingest([first], NOW)
    (mid,) = [r["id"] for r in archive._q("SELECT id FROM messages")]
    assert archive.delete("message", mid, None, suppress=False, audit_detail={}, now=NOW) == 1
    archive.ingest([first], NOW)
    assert texts(archive) == []
    assert archive._q("SELECT packet_hash FROM deleted_hashes")[0][0] == first["packet_hash"]

    archive.delete("sender", "ALICE", None, suppress=True, audit_detail={}, now=NOW)
    archive.ingest([packet("#test", "alice", "two", heard=NOW - 2)], NOW)
    assert texts(archive) == []
    assert archive.unsuppress("Alice", NOW) is True
    archive.ingest([packet("#test", "alice", "three", heard=NOW - 1)], NOW)
    assert texts(archive) == ["three"]


def test_remove_tombstones_and_keeps_suppressions(archive):
    opt(archive)
    rows = [packet("#test", "bob", "x%d" % i, heard=NOW - i - 1) for i in range(3)]
    archive.ingest(rows, NOW)
    archive.delete("sender", "carol", None, suppress=True, audit_detail={}, now=NOW)
    assert archive.remove("#test", NOW) == 3
    assert archive.channel("#test") is None
    assert {r[0] for r in archive._q("SELECT packet_hash FROM deleted_hashes")} == \
        {r["packet_hash"] for r in rows}
    opt(archive, at=NOW - 10 * DAY)  # re-opted in
    archive.ingest(rows + [packet("#test", "carol", "hi", heard=NOW)], NOW)
    assert texts(archive) == []
    assert archive.suppressed(10) == ["carol"]


# ---------------------------------------------------------------------- A7 caps

def test_caps_evict_the_oldest(archive, monkeypatch):
    monkeypatch.setattr(C, "CHANNEL_ROWS_MAX", 3)
    monkeypatch.setattr(C, "TOTAL_ROWS_MAX", 5)
    opt(archive, "#a")
    opt(archive, "#b")
    archive.ingest([packet("#a", text="a%d" % i, heard=NOW - 100 + i) for i in range(5)], NOW)
    assert texts(archive, "#a") == ["a2", "a3", "a4"]
    archive.ingest([packet("#b", text="b%d" % i, heard=NOW - 50 + i) for i in range(3)], NOW)
    assert texts(archive, "#a") == ["a3", "a4"]  # the total cap took the oldest overall
    assert texts(archive, "#b") == ["b0", "b1", "b2"]
    assert archive.stats()["messages"] == 5
    assert archive._q("SELECT COUNT(*) FROM deleted_hashes")[0][0] == 0  # not tombstoned


# ---------------------------------------------------------------------- A13 search

@pytest.fixture
def searchable(archive):
    opt(archive)
    samples = ["100% sure", "100 percent", "a_b", "axb", "back\\slash", "backslash",
               "it's fine", "plain"]
    archive.ingest([packet("#test", "Zoë" if i == 0 else "bob", t, heard=NOW - 100 + i)
                    for i, t in enumerate(samples)], NOW)
    return archive


def find(archive, q="", sender="", **kw):
    args = dict(q=q, sender=sender, since=None, until=None, offset=0, limit=200)
    args.update(kw)
    return [m["text"] for m in archive.search("#test", **args)["messages"]]


@pytest.mark.parametrize("q, expected", [
    ("%", ["100% sure"]),
    ("0%", ["100% sure"]),
    ("_", ["a_b"]),
    ("a_b", ["a_b"]),
    ("\\", ["back\\slash"]),
    ("k\\s", ["back\\slash"]),
    ("\\%", []),
    ("PLAIN", ["plain"]),
    ("' OR 1=1 --", []),
    ("'; DROP TABLE messages; --", []),
    ("it's", ["it's fine"]),
])
def test_search_escapes_like_wildcards_and_is_parameterised(searchable, q, expected):
    assert find(searchable, q) == expected
    assert searchable.stats()["messages"] == 8


def test_like_escape_order():
    assert like_escape("\\%_") == "\\\\\\%\\_"


def test_search_sender_is_exact_and_case_insensitive(searchable):
    assert len(find(searchable, sender="BOB")) == 7
    assert find(searchable, sender="bo") == []
    assert find(searchable, sender="x' OR '1'='1") == []
    assert find(searchable, sender="Zoë") == ["100% sure"]


def test_search_pages_newest_first_with_a_total(searchable):
    page = searchable.search("#test", q="", sender="", since=NOW - 98, until=NOW - 95,
                             offset=1, limit=2)
    assert page["total"] == 4 and page["offset"] == 1 and page["limit"] == 2
    assert [m["text"] for m in page["messages"]] == ["back\\slash", "axb"]
    assert set(page["messages"][0]) == {"id", "ts_sent", "ts_heard", "sender", "text", "hops"}
    with pytest.raises(ArchiveError):
        searchable.search("#nope", q="", sender="", since=None, until=None, offset=0, limit=1)


# ---------------------------------------------------------------------- A5 retention, on disk

def _disk(tmp_path) -> bytes:
    data = b""
    for suffix in ("", "-wal"):
        path = Path(str(tmp_path / "archive.db") + suffix)
        if path.exists():
            data += path.read_bytes()
    return data


def test_lowering_retention_scrubs_the_text_from_the_file_and_the_wal(archive, tmp_path):
    opt(archive, days=7)
    old = ["SECRETOLD%03dXYZ" % i for i in range(50)]
    archive.ingest([packet("#test", "oldsender", t, heard=NOW - 5 * DAY + i)
                    for i, t in enumerate(old)], NOW)
    archive.ingest([packet("#test", "newsender", "KEEPNEWXYZ", heard=NOW - 60)], NOW)
    disk = _disk(tmp_path)
    assert b"SECRETOLD000XYZ" in disk or b"SECRETOLD000XYZ" in archive._q(
        "SELECT group_concat(text) FROM messages")[0][0].encode()

    assert archive.set_retention("#test", 2, NOW) == 50
    disk = _disk(tmp_path)
    for t in old:
        assert t.encode() not in disk, t
    assert b"oldsender" not in disk
    wal = Path(str(tmp_path / "archive.db") + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0  # checkpoint(TRUNCATE)
    assert texts(archive) == ["KEEPNEWXYZ"]


def test_prune_enforces_retention_and_400_days(archive, tmp_path):
    opt(archive, days=7, at=NOW - 500 * DAY)
    archive.ingest([packet("#test", text="EXPIREDTEXT", heard=NOW - 2 * DAY),
                    packet("#test", text="fresh", heard=NOW - 60)], NOW - 60)
    with archive._tx() as db:  # as if retention had been lowered without a scrub
        db.execute("UPDATE channels SET retention_days = 1")
    with archive._tx() as db:
        db.execute("INSERT INTO deleted_hashes VALUES ('OLDHASH0', ?), ('NEWHASH0', ?)",
                   (NOW - 401 * DAY, NOW - 399 * DAY))
        db.execute("INSERT INTO audit (at, action, detail_json) VALUES (?, 'old', '{}')",
                   (NOW - 401 * DAY,))
    assert archive.prune(NOW) == 1
    assert texts(archive) == ["fresh"]
    assert [r[0] for r in archive._q("SELECT packet_hash FROM deleted_hashes")] == ["NEWHASH0"]
    assert "old" not in [r[0] for r in archive._q("SELECT action FROM audit")]
    assert b"EXPIREDTEXT" not in _disk(tmp_path)


def test_gap_cursor_round_trips(archive):
    archive.set_cursor(K_GAP, NOW)
    archive.set_cursor(K_GAP, NOW + 1)
    assert archive.get_cursor(K_GAP) == NOW + 1


# ---------------------------------------------------------------------- A18 key source

def test_only_opted_in_channel_keys_are_ever_used(archive, monkeypatch):
    """Behaviour: every secret handed to decrypt is the hashtag key of an active opted-in
    channel, whatever channels the packets are for."""
    used = []
    real = store_mod.mk_channels.decrypt_group_text

    def spy(secret, payload):
        used.append(bytes(secret))
        return real(secret, payload)
    monkeypatch.setattr(store_mod.mk_channels, "decrypt_group_text", spy)
    opt(archive, "#test")
    opt(archive, "#off")
    archive.set_state("#off", "paused", NOW - DAY)
    rows = [packet(c, heard=NOW - 1) for c in ("#test", "#off", "#other", "#bot")]
    rows.append(packet(None, heard=NOW - 1, secret=bytes(range(16))))
    archive.ingest(rows, NOW)
    assert used and set(used) == {secret_for("#test")}
    # Opting in Public adds exactly its fixed key, and nothing else.
    used.clear()
    opt(archive, "Public")
    archive.ingest(rows + [packet(None, heard=NOW - 1, secret=PUBLIC_SECRET)], NOW)
    assert set(used) == {secret_for("#test"), PUBLIC_SECRET}


def test_public_key_is_the_published_one_with_hash_byte_0x11():
    assert PUBLIC_SECRET.hex() == "8b3387e9c5cdea6ac9e5edbaa115cd72"
    keys = store_mod.channel_keys([("Public", NOW), ("#public", NOW)])
    assert keys[0x11][0].channel == "Public" and keys[0x11][0].secret == PUBLIC_SECRET
    (hashtag,) = [k for ks in keys.values() for k in ks if k.channel == "#public"]
    assert hashtag.secret == secret_for("#public") != PUBLIC_SECRET


def test_public_is_decrypted_and_stored_under_its_name(archive):
    opt(archive, "Public")
    opt(archive, "#public")
    archive.ingest([packet(None, "alice", "to all", heard=NOW - 5, secret=PUBLIC_SECRET),
                    packet("#public", "bob", "to the tag", heard=NOW - 4)], NOW)
    assert texts(archive, "Public") == ["to all"]
    assert texts(archive, "#public") == ["to the tag"]


def test_public_traffic_is_not_stored_unless_public_is_opted_in(archive):
    opt(archive, "#public")
    result = archive.ingest([packet(None, "alice", "to all", heard=NOW - 5,
                                    secret=PUBLIC_SECRET)], NOW)
    assert result.stored == 0


def test_a_pre_1_1_row_with_a_contact_and_notice_still_loads(archive):
    with archive._lock:
        archive._db.execute(
            "INSERT INTO channels (channel, state, retention_days, contact, acked_at,"
            " notice_posted_at, backfill_state, backfill_done, backfill_total, created_at)"
            " VALUES ('#old', 'active', 5, 'ops@example', ?, ?, 'off', 0, 0, ?)",
            (NOW - DAY, NOW - DAY + 60, NOW - DAY))
    opt(archive, "#new")
    rows = {c["channel"]: c for c in archive.channels()}
    assert rows["#old"]["contact"] == "ops@example" and rows["#old"]["notice_posted_at"]
    assert (rows["#new"]["contact"], rows["#new"]["notice_posted_at"]) == ("", None)
    assert rows["#new"]["acked_at"] == NOW - 30 * DAY
    archive.ingest([packet("#old", "alice", "still here", heard=NOW - 5)], NOW)
    assert texts(archive, "#old") == ["still here"]


def test_no_other_key_source_exists_in_the_code():
    """Structure: in the whole package (not _vendor), decrypt_group_text is called in
    exactly one place, with a key built by channel_keys(), which is the only caller of
    hashtag_secret (PUBLIC_SECRET is the one other key, a constant there) and takes only
    channel names from the channels table."""
    decrypt_calls, secret_calls = [], []
    for path in PKG.rglob("*.py"):
        if "_vendor" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "decrypt_group_text":
                    decrypt_calls.append((path.name, ast.unparse(node.args[0])))
                if node.func.attr == "hashtag_secret":
                    secret_calls.append(path.name)
            if isinstance(node, ast.ImportFrom) and node.module and "meshkit" in node.module:
                names = {a.name for a in node.names}
                assert not names & {"decrypt_group_text", "hashtag_secret"}, path.name
        source = path.read_text(encoding="utf-8")
        assert "bytes.fromhex(" not in source or path.name == "store.py", path.name
    assert decrypt_calls == [("store.py", "key.secret")]
    assert secret_calls == ["store.py"]
    src = (PKG / "store.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_decode")
    assert "for key in candidates" in ast.unparse(fn)
    # channel_keys is only fed from the channels table, inside ingest.
    callers = [n.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)
               and "channel_keys(" in ast.unparse(n) and n.name != "channel_keys"]
    assert callers == ["ingest"]
    assert os.path.basename(store_mod.__file__) == "store.py"
