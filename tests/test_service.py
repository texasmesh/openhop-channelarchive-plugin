import asyncio
import itertools
import json
import logging
import os
import socket
import time

import pytest

from channelarchive import constants as C
from channelarchive.manager import PluginManager, manager_socket
from channelarchive.service import Service, notice_text, obscure_warning
from channelarchive.store import K_LIVE
from channelarchive._vendor.meshkit.token import TOKEN_FILE, TokenStore

from conftest import packet

NOW = 1_797_030_900.0
DAY = 86400.0
TOKEN = "a1b2c3d4" * 8  # openHop's shape: 64 hex chars
TOKEN_ID = 7
ACKS = {"ack_not_told": True, "ack_will_post": True, "ack_will_honour": True}
_suffix = itertools.count()


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


def cmd_id(at: float = NOW, suffix: str = "abc") -> str:
    return "c-%013d-%s" % (int(at * 1000), suffix)


def make(openhop, *, clock=None, mono=None, **kw) -> Service:
    kw.setdefault("manager", PluginManager(openhop.socket_path))
    return Service(openhop.data, clock=clock or Clock(NOW), monotonic=mono or Clock(1000.0),
                   **kw)


def write_config(openhop, **config) -> None:
    (openhop.data / "config.json").write_text(json.dumps(config))


def runtime(openhop) -> dict:
    return json.loads((openhop.data / "runtime.json").read_text())


def closed_port_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return "http://127.0.0.1:%d" % port


async def connected(openhop, openhop_http, **kw) -> Service:
    """A service whose config points at the fake openHop and that holds a stored token."""
    write_config(openhop, openhop_url=openhop_http.url, **kw.pop("config", {}))
    TokenStore(openhop.data).save(TOKEN, TOKEN_ID)
    service = make(openhop, **kw)
    await service.reload_config()
    return service


async def run_cmd(service, action, args=None, **extra):
    cmd = {"id": cmd_id(service._clock(), "s%d" % next(_suffix)), "action": action, **extra}
    if args is not None:
        cmd["args"] = args
    return await service.handle_command(cmd)


async def ok(service, action, args=None):
    result = await run_cmd(service, action, args)
    assert result["ok"], result
    return result["result"]


async def optin(service, channel="#test", **kw):
    return await ok(service, "optin", {"channel": channel, "contact": "ops@example",
                                       **ACKS, **kw})


def channel_view(openhop, name="#test"):
    return next(c for c in runtime(openhop)["channels"] if c["channel"] == name)


async def search(service, channel="#test", **kw):
    return await ok(service, "search", {"channel": channel, **kw})


# ---------------------------------------------------------------------- config

async def test_defaults_without_config(openhop):
    service = make(openhop)
    await service.reload_config()
    assert (service.openhop_url, service.poll_seconds) == (C.DEFAULT_OPENHOP_URL, 15)
    assert service.problems == []
    rt = runtime(openhop)
    assert rt["connection"] == {"state": "disconnected", "token_id": None, "error": None,
                                "last_poll": None, "next_poll": None,
                                "token_in_config": False}
    assert set(rt) == {"version", "updated_at", "problems", "manager", "connection",
                       "channels", "totals", "suppressed", "gap", "mailbox"}
    assert (rt["channels"], rt["suppressed"], rt["gap"]) == ([], [], False)
    assert rt["totals"]["messages"] == 0


@pytest.mark.parametrize("config, problem", [
    ({"openhop_url": "http://example.com:8000"}, "openhop_url"),
    ({"openhop_url": "http://127.0.0.1:8000/api"}, "openhop_url"),
    ({"openhop_url": 8000}, "openhop_url"),
    ({"poll_seconds": 9}, "poll_seconds"),
    ({"poll_seconds": 121}, "poll_seconds"),
    ({"poll_seconds": 15.5}, "poll_seconds"),
    ({"poll_seconds": True}, "poll_seconds"),
])
async def test_bad_config_values_fall_back_with_a_problem(openhop, config, problem):
    write_config(openhop, **config)
    service = make(openhop)
    await service.reload_config()
    assert (service.openhop_url, service.poll_seconds) == (C.DEFAULT_OPENHOP_URL, 15)
    assert [p for p in service.problems if p.startswith(problem)]


async def test_good_config_is_applied(openhop):
    write_config(openhop, schema_version=1, openhop_url="http://localhost:8123", poll_seconds=120)
    service = make(openhop)
    await service.reload_config()
    assert service.problems == []
    assert (service.openhop_url, service.poll_seconds) == ("http://localhost:8123", 120)


async def test_token_in_config_is_reported(openhop):
    write_config(openhop, note=TOKEN)
    service = make(openhop)
    await service.reload_config()
    assert runtime(openhop)["connection"]["token_in_config"] is True


# ---------------------------------------------------------------------- mailbox

async def test_each_id_runs_once_and_survives_a_restart(openhop):
    cmd = {"id": cmd_id(), "action": "ping"}
    first = make(openhop)
    assert (await first.handle_command(cmd))["ok"] is True
    assert await first.handle_command(cmd) is None
    second = make(openhop)
    assert await second.handle_command(cmd) is None
    assert second.pings == 0


async def test_expired_and_future_ids_are_recorded_as_expired(openhop):
    service = make(openhop)
    for n, offset in enumerate((-C.CMD_MAX_AGE_S - 1, C.CMD_MAX_FUTURE_S + 1)):
        cmd = {"id": cmd_id(NOW + offset, "e%d" % n), "action": "ping"}
        assert await service.handle_command(cmd) == {"ok": False, "error": "expired"}


@pytest.mark.parametrize("cmd, error", [
    ({"action": "ping", "args": {"loud": True}}, "unknown args: loud"),
    ({"action": "search", "args": {"channel": "#test", "order": "x"}}, "unknown args: order"),
    ({"action": "optin", "args": {"channel": "#t", "sql": "1"}}, "unknown args: sql"),
    ({"action": "ping", "args": [1]}, "args must be an object"),
    ({"action": "ping", "colour": "red"}, "unknown keys: colour"),
    ({"action": "reboot"}, "unknown action"),
    ({"action": "send", "args": {}}, "unknown action"),
])
async def test_strict_command_schema(openhop, cmd, error):
    service = make(openhop)
    assert await service.handle_command({"id": cmd_id(), **cmd}) == {"ok": False,
                                                                     "error": error}


async def test_mailbox_results_are_trimmed_by_size_and_age(openhop):
    clock = Clock(NOW)
    service = make(openhop, clock=clock)
    big = {"ok": True, "result": {"blob": "x" * 200_000}}
    for i in range(5):
        cid = cmd_id(NOW, "big%d" % i)
        service.results[cid] = big
        service._result_at[cid] = NOW
    service._trim_results(NOW)
    assert len(service.results) == 2
    service._trim_results(NOW + C.MAILBOX_RESULT_TTL_S + 1)
    assert service.results == {}


# ---------------------------------------------------------------------- connection

async def test_connect_tests_the_token_then_stores_it(openhop, openhop_http):
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop)
    await service.reload_config()
    result = await run_cmd(service, "connect", {"token": TOKEN, "token_id": TOKEN_ID})
    assert result == {"ok": True, "result": {"connected": True, "token_id": TOKEN_ID}}
    assert openhop_http.paths() == ["/api/stats"]
    headers = openhop_http.requests[0]["headers"]
    assert headers["x-api-key"] == TOKEN and "authorization" not in headers
    record = TokenStore(openhop.data).load()
    assert (record["token"], record["token_id"]) == (TOKEN, TOKEN_ID)
    assert runtime(openhop)["connection"]["state"] == "connected"
    assert service._poll_requested
    assert service.archive.audit_page(0, 10)["entries"][0]["action"] == "connect"


@pytest.mark.parametrize("args, error", [
    ({"token": "short", "token_id": 1}, "token must be"),
    ({"token": TOKEN + "!", "token_id": 1}, "token must be"),
    ({"token": TOKEN, "token_id": True}, "token_id must be"),
    ({"token": TOKEN}, "token_id must be"),
])
async def test_connect_rejects_bad_args_without_calling_openhop(openhop, openhop_http, args,
                                                                error):
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop)
    await service.reload_config()
    result = await run_cmd(service, "connect", args)
    assert result["ok"] is False and result["error"].startswith(error)
    assert openhop_http.requests == []
    assert not (openhop.data / TOKEN_FILE).exists()


async def test_connect_failing_stores_nothing(openhop, openhop_http):
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop)
    await service.reload_config()
    openhop_http.status = 401
    result = await run_cmd(service, "connect", {"token": TOKEN, "token_id": 1})
    assert result == {"ok": False, "error": "openHop rejected the token (HTTP 401)"}
    write_config(openhop, openhop_url=closed_port_url())
    await service.reload_config()
    result = await run_cmd(service, "connect", {"token": TOKEN, "token_id": 1})
    assert result == {"ok": False, "error": "could not reach openHop: connection failed"}
    assert not (openhop.data / TOKEN_FILE).exists()
    assert runtime(openhop)["connection"]["state"] == "disconnected"


async def test_disconnect_deletes_the_token_and_stops_polling(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    assert await ok(service, "disconnect") == {"disconnected": True}
    assert not (openhop.data / TOKEN_FILE).exists()
    before = len(openhop_http.requests)
    await service.poll()
    assert len(openhop_http.requests) == before
    assert service.connection["state"] == "disconnected" and service._next_due is None


async def test_a_poll_in_flight_does_not_undo_a_disconnect(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    openhop_http.hang["/api/stats"] = 10
    openhop_http.status = 401
    task = asyncio.create_task(service.poll())
    while not openhop_http.requests:
        await asyncio.sleep(0.01)
    await ok(service, "disconnect")
    openhop_http.release.set()
    await asyncio.wait_for(task, 5)
    assert service.connection["state"] == "disconnected"


async def test_a_401_sets_rejected_and_keeps_the_token(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    openhop_http.status = 401
    await service.poll()
    conn = runtime(openhop)["connection"]
    assert conn["state"] == "rejected"
    assert conn["error"] == "openHop rejected the token (HTTP 401)"
    assert (openhop.data / TOKEN_FILE).exists()


async def test_errors_back_off_doubling_up_to_5_minutes(openhop, openhop_http):
    service = await connected(openhop, openhop_http, config={"poll_seconds": 10})
    write_config(openhop, openhop_url=closed_port_url(), poll_seconds=10)
    await service.reload_config()
    delays = []
    for _ in range(6):
        await service.poll()
        delays.append(service.connection["next_poll"] - NOW)
    assert delays == [20, 40, 80, 160, 300, 300]
    assert service.connection["state"] == "unreachable"
    write_config(openhop, openhop_url=openhop_http.url, poll_seconds=10)
    await service.reload_config()
    await service.poll()
    assert service.connection["state"] == "connected"
    assert service.connection["next_poll"] - NOW == 10


async def test_refresh_is_rate_limited(openhop, openhop_http):
    mono = Clock(1000.0)
    service = await connected(openhop, openhop_http, mono=mono)
    await service.poll()
    assert await ok(service, "refresh") == {"polled": False, "reason": "too soon"}
    mono.t += C.REFRESH_MIN_S
    assert await ok(service, "refresh") == {"polled": True}


# ---------------------------------------------------------------------- ingest (A6, A16)

async def test_polling_archives_only_opted_in_channels(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service, "#test")
    openhop_http.packets = [
        packet("#test", "alice", "before opt-in", heard=NOW - 30),
        packet("#test", "alice", "hello mesh", heard=NOW + 5, path=["ab"]),
        packet("#other", "bob", "not opted in", heard=NOW + 6),
        packet(None, "carol", "private", heard=NOW + 7, secret=bytes(range(16))),
    ]
    clock.t = NOW + 10
    await service.poll()
    page = await search(service)
    assert [(m["sender"], m["text"], m["hops"]) for m in page["messages"]] == [
        ("alice", "hello mesh", 1)]
    assert service.archive.get_cursor(K_LIVE) == NOW + 7 - 1.0
    view = channel_view(openhop)
    assert (view["messages"], view["newest"], view["evicting"]) == (1, NOW + 5, False)
    assert runtime(openhop)["totals"]["messages"] == 1
    # A16: exactly these paths, type=5 forced, limit <= 1000, all with the token header.
    assert set(openhop_http.paths()) == {"/api/stats", "/api/filtered_packets"}
    for r in openhop_http.requests:
        assert r["headers"]["x-api-key"] == TOKEN
        if r["path"] == "/api/filtered_packets":
            assert r["query"]["type"] == "5" and r["query"]["limit"] == "1000"
    assert service._client(service.openhop_url, TOKEN)._client.allowed_paths == \
        frozenset({"/api/filtered_packets", "/api/stats"})


async def test_polling_pages_a_burst_and_moves_the_cursor(openhop, openhop_http, monkeypatch):
    monkeypatch.setattr(C, "PACKETS_LIMIT", 3)
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "a", "m%d" % i, heard=NOW + i) for i in range(10)]
    clock.t = NOW + 20
    await service.poll()
    assert (await search(service))["total"] == 10
    openhop_http.packets.append(packet("#test", "a", "late", heard=NOW + 30))
    clock.t = NOW + 40
    await service.poll()
    last = [r for r in openhop_http.requests if r["path"] == "/api/filtered_packets"][-1]
    assert float(last["query"]["start_timestamp"]) == NOW + 9 - 1.0
    assert (await search(service))["total"] == 11


async def test_a_paused_channel_is_not_ingested(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    assert await ok(service, "pause", {"channel": "#test"}) == {"channel": "#test",
                                                                "state": "paused"}
    openhop_http.packets = [packet("#test", text="while paused", heard=NOW + 5)]
    clock.t = NOW + 10
    await service.poll()
    assert channel_view(openhop)["messages"] == 0
    assert not [r for r in openhop_http.requests if r["path"] == "/api/filtered_packets"]
    clock.t = NOW + 20
    assert (await ok(service, "resume", {"channel": "#test"}))["state"] == "active"
    openhop_http.packets.append(packet("#test", text="after resume", heard=NOW + 25))
    clock.t = NOW + 30
    await service.poll()
    assert [m["text"] for m in (await search(service))["messages"]] == ["after resume"]


async def test_tombstones_stop_reingest_after_delete(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "bob", "delete me", heard=NOW + 5),
                            packet("#test", "bob", "keep me", heard=NOW + 6)]
    clock.t = NOW + 10
    await service.poll()
    target = next(m for m in (await search(service))["messages"] if m["text"] == "delete me")
    assert await ok(service, "delete_preview", {"by": "message", "value": target["id"]}) == \
        {"count": 1}
    assert await ok(service, "delete", {"by": "message", "value": target["id"]}) == \
        {"deleted": 1, "suppressed": False}
    service.archive.set_cursor(K_LIVE, NOW)  # make the next poll re-read both rows
    await service.poll()
    assert [m["text"] for m in (await search(service))["messages"]] == ["keep me"]


async def test_suppression(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service, "#a")
    await optin(service, "#b")
    openhop_http.packets = [packet("#a", "Bob", "a1", heard=NOW + 1),
                            packet("#b", "bob", "b1", heard=NOW + 2),
                            packet("#b", "carol", "c1", heard=NOW + 3)]
    clock.t = NOW + 10
    await service.poll()
    assert await ok(service, "delete_preview", {"by": "sender", "value": "BOB"}) == {"count": 2}
    assert await ok(service, "delete", {"by": "sender", "value": "BOB"}) == \
        {"deleted": 2, "suppressed": True}  # all channels, suppressed by default
    assert runtime(openhop)["suppressed"] == ["bob"]
    openhop_http.packets.append(packet("#a", "bOb", "again", heard=NOW + 15))
    clock.t = NOW + 20
    await service.poll()
    assert (await search(service, "#a"))["total"] == 0
    assert await ok(service, "unsuppress", {"sender": "Bob"}) == {"removed": True}
    assert await ok(service, "unsuppress", {"sender": "Bob"}) == {"removed": False}
    openhop_http.packets.append(packet("#a", "bob", "welcome back", heard=NOW + 25))
    clock.t = NOW + 30
    await service.poll()
    assert [m["text"] for m in (await search(service, "#a"))["messages"]] == ["welcome back"]


async def test_delete_by_sender_in_one_channel_without_suppression(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service, "#a")
    await optin(service, "#b")
    openhop_http.packets = [packet("#a", "bob", "a1", heard=NOW + 1),
                            packet("#b", "bob", "b1", heard=NOW + 2)]
    clock.t = NOW + 10
    await service.poll()
    assert await ok(service, "delete", {"by": "sender", "value": "bob", "channel": "#a",
                                        "suppress": False}) == {"deleted": 1,
                                                                "suppressed": False}
    assert (await search(service, "#b"))["total"] == 1
    assert runtime(openhop)["suppressed"] == []


async def test_delete_by_text(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "a", "my number is 555", heard=NOW + 1),
                            packet("#test", "b", "50% off", heard=NOW + 2),
                            packet("#test", "c", "500 off", heard=NOW + 3)]
    clock.t = NOW + 10
    await service.poll()
    assert await ok(service, "delete_preview", {"by": "text", "value": "0%",
                                                "channel": "#test"}) == {"count": 1}
    assert (await ok(service, "delete", {"by": "text", "value": "555",
                                         "channel": "#test"}))["deleted"] == 1
    assert (await search(service))["total"] == 2
    entry = service.archive.audit_page(0, 1)["entries"][0]
    assert entry["detail"] == {"by": "text", "text_chars": 3, "channel": "#test",
                               "suppress": False, "deleted": 1}


@pytest.mark.parametrize("args, error", [
    ({"by": "everything", "value": "x"}, "by must be"),
    ({"by": "sender", "value": ""}, "value must be"),
    ({"by": "sender", "value": "x" * 33}, "value must be"),
    ({"by": "message", "value": "7"}, "value must be a message id"),
    ({"by": "message", "value": True}, "value must be a message id"),
    ({"by": "text", "value": "x"}, "deleting by text needs a channel"),
    ({"by": "text", "value": "  ", "channel": "#test"}, "value must be"),
    ({"by": "text", "value": "x" * 65, "channel": "#test"}, "value must be"),
    ({"by": "text", "value": "x", "channel": "#test", "suppress": True}, "suppress is only"),
    ({"by": "sender", "value": "x", "suppress": "yes"}, "suppress must be"),
    ({"by": "sender", "value": "x", "channel": "#nope"}, "channel is not archived"),
    ({"by": "sender", "value": "x", "channel": "nope"}, "channel must be"),
])
async def test_delete_args_are_strict(openhop, args, error):
    service = make(openhop)
    await optin(service)
    result = await run_cmd(service, "delete", args)
    assert result["ok"] is False and result["error"].startswith(error), result


# ---------------------------------------------------------------------- opt-in (A3, A4)

@pytest.mark.parametrize("change, error", [
    ({"ack_not_told": False}, "every acknowledgement"),
    ({"ack_will_post": None}, "every acknowledgement"),
    ({"ack_will_honour": "true"}, "every acknowledgement"),
    ({"ack_will_honour": 1}, "every acknowledgement"),
    ({"backfill": True}, "a backfill needs ack_backfill"),
    ({"backfill": True, "ack_backfill": False}, "a backfill needs ack_backfill"),
    ({"backfill": "yes"}, "backfill must be"),
    ({"retention_days": 0}, "retention_days must be"),
    ({"retention_days": 32}, "retention_days must be"),
    ({"retention_days": 7.0}, "retention_days must be"),
    ({"contact": ""}, "contact must be"),
    ({"contact": "x" * 121}, "contact must be"),
    ({"contact": "\x07\x07"}, "contact must be"),
    ({"channel": "test"}, "channel must be"),
    ({"channel": "#bad name"}, "channel must be"),
    ({"channel": "#" + "x" * 32}, "channel must be"),
])
async def test_optin_refuses_without_every_ack(openhop, change, error):
    service = make(openhop)
    args = {"channel": "#test", "contact": "ops@example", **ACKS, **change}
    for ack in ACKS:
        if args.get(ack) is None:
            args.pop(ack, None)
    result = await run_cmd(service, "optin", args)
    assert result["ok"] is False and result["error"].startswith(error), result
    assert service.archive.channels() == []
    assert service.archive.audit_page(0, 10)["total"] == 0


async def test_optin_missing_acks_are_refused(openhop):
    service = make(openhop)
    for ack in ACKS:
        args = {"channel": "#test", "contact": "ops", **ACKS}
        del args[ack]
        assert (await run_cmd(service, "optin", args))["ok"] is False
    assert service.archive.channels() == []


async def test_optin_notice_uses_the_site_name(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    result = await optin(service, "#test", retention_days=14, contact="Zach on #ops")
    assert result == {"channel": "#test", "obscure_warning": False, "notice":
                      "This channel is archived by Oink Hill for 14 days. "
                      "Ask Zach on #ops to remove your messages."}
    assert (await run_cmd(service, "optin", {"channel": "#test", "contact": "x", **ACKS})
            )["error"] == "channel is already archived"
    view = channel_view(openhop)
    assert (view["state"], view["retention_days"], view["contact"], view["notice_posted_at"],
            view["backfill"]) == ("active", 14, "Zach on #ops", None,
                                  {"state": "off", "done": 0, "total": 0})


async def test_optin_notice_without_a_site_name(openhop, openhop_http):
    service = make(openhop)  # not connected
    result = await optin(service, "#test")
    assert result["notice"] == ("This channel is archived by this repeater for 7 days. "
                                "Ask ops@example to remove your messages.")
    service = await connected(openhop, openhop_http)
    openhop_http.site_name = "‮\x00  "
    result = await optin(service, "#two", retention_days=1)
    assert result["notice"].startswith("This channel is archived by this repeater for 1 day.")


def test_notice_text():
    assert notice_text("", 3, "me") == ("This channel is archived by this repeater for 3 days."
                                        " Ask me to remove your messages.")


@pytest.mark.parametrize("name, obscure", [
    ("#test", False), ("#2m", False), ("#ham", False), ("#test1", False), ("#bot", False),
    ("#Mesh_Ops-2", False), ("#austin-mesh", False),
    ("#abcdefghijklmnopq", True),   # longer than 16
    ("#a1b2c3", True),              # half digits
    ("#k7xq9z", True),              # letters and digits, no vowel
    ("#839201", True),
])
def test_obscure_warning(name, obscure):
    assert obscure_warning(name) is obscure


async def test_notice_posted(openhop):
    service = make(openhop)
    await optin(service)
    assert await ok(service, "notice_posted", {"channel": "#test"}) == {
        "channel": "#test", "notice_posted_at": NOW}
    assert channel_view(openhop)["notice_posted_at"] == NOW
    assert (await run_cmd(service, "notice_posted", {"channel": "#none"}))["ok"] is False


# ---------------------------------------------------------------------- backfill (A4)

async def test_backfill_pages_back_with_progress(openhop, openhop_http, monkeypatch):
    monkeypatch.setattr(C, "PACKETS_LIMIT", 4)
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    old = [packet("#test", "a", "old%02d" % i, heard=NOW - (i + 0.5) * DAY) for i in range(10)]
    noise = [packet("#other", "z", "noise", heard=NOW - 2.2 * DAY)]
    expired = [packet("#test", "a", "too old", heard=NOW - 3.5 * DAY)]
    openhop_http.packets = old + noise + expired
    await optin(service, "#test", retention_days=3, backfill=True, ack_backfill=True)
    assert channel_view(openhop)["backfill"] == {"state": "running", "done": 0, "total": 3}
    progress = []
    for _ in range(10):
        clock.t += 1
        await service.backfill_step()
        progress.append(channel_view(openhop)["backfill"])
        if progress[-1]["state"] == "done":
            break
    assert progress[-1] == {"state": "done", "done": 3, "total": 3}
    dones = [p["done"] for p in progress]
    assert dones == sorted(dones) and len(progress) >= 2  # incremental, never backwards
    assert sorted(m["text"] for m in (await search(service))["messages"]) == \
        ["old00", "old01", "old02"]
    fetches = [r["query"] for r in openhop_http.requests if r["path"] == "/api/filtered_packets"]
    ends = [float(q["end_timestamp"]) for q in fetches]
    assert ends[0] == NOW and ends == sorted(ends, reverse=True)
    assert all(q["type"] == "5" and q["limit"] == "4" for q in fetches)
    actions = [(e["action"], e["detail"].get("state"))
               for e in service.archive.audit_page(0, 10)["entries"]]
    assert ("backfill", "done") in actions and ("backfill", "running") in actions
    assert await service.backfill_step() is None  # nothing left to do


async def test_backfill_skips_tombstones_on_reoptin_and_stops_on_remove(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "a", "gone", heard=NOW + 5),
                            packet("#test", "a", "stays", heard=NOW + 6)]
    clock.t = NOW + 10
    await service.poll()
    await ok(service, "remove", {"channel": "#test"})
    assert runtime(openhop)["channels"] == []
    clock.t = NOW + 100
    await optin(service, backfill=True, ack_backfill=True)
    await service.backfill_step()
    assert channel_view(openhop)["backfill"]["state"] == "done"
    assert (await search(service))["total"] == 0  # both were tombstoned by the remove

    await ok(service, "remove", {"channel": "#test"})
    await optin(service, "#test", backfill=True, ack_backfill=True)
    await ok(service, "remove", {"channel": "#test"})
    assert await service.backfill_step() is None


async def test_backfill_waits_while_paused_and_fails_after_errors(openhop, openhop_http):
    service = await connected(openhop, openhop_http)
    await optin(service, backfill=True, ack_backfill=True)
    await ok(service, "pause", {"channel": "#test"})
    assert await service.backfill_step() is None
    await ok(service, "resume", {"channel": "#test"})
    openhop_http.status = 500
    for _ in range(C.BACKFILL_MAX_FAILURES):
        await service.backfill_step()
    assert channel_view(openhop)["backfill"]["state"] == "failed"


async def test_one_request_in_flight(openhop, openhop_http, monkeypatch):
    """A18: the poller, the backfill and opt-in's stats call never overlap."""
    monkeypatch.setattr(C, "PACKETS_LIMIT", 2)
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service, backfill=True, ack_backfill=True)
    openhop_http.packets = [packet("#test", "a", "m%d" % i, heard=NOW + (i - 5) * 3600)
                            for i in range(10)]
    openhop_http.delay = 0.03
    openhop_http.requests.clear()
    clock.t = NOW + 10 * 3600
    await asyncio.gather(service.poll(), service.backfill_step(), service.backfill_step(),
                         service._site(), service.poll())
    assert len(openhop_http.requests) >= 5
    assert openhop_http.max_inflight == 1


async def test_too_many_pages_sets_gap(openhop, openhop_http, monkeypatch):
    monkeypatch.setattr(C, "PACKETS_LIMIT", 2)
    monkeypatch.setattr(C, "LIVE_MAX_PAGES", 2)
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "a", "m%d" % i, heard=NOW + i) for i in range(9)]
    clock.t = NOW + 100
    await service.poll()
    rt = runtime(openhop)
    assert rt["gap"] is True and any("missed" in p for p in rt["problems"])
    assert rt["connection"]["state"] == "connected"
    assert service.archive.get_cursor(K_LIVE) == NOW + 100 - C.GAP_RESUME_S


# ---------------------------------------------------------------------- retention (A5)

async def test_set_retention_scrubs_at_once(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service, retention_days=7)
    openhop_http.packets = [packet("#test", "a", "OLDTEXTMARK", heard=NOW + 1),
                            packet("#test", "a", "new", heard=NOW + 3 * DAY)]
    clock.t = NOW + 3 * DAY + 10
    await service.poll()
    assert await ok(service, "set_retention", {"channel": "#test", "days": 1}) == {
        "channel": "#test", "days": 1, "deleted": 1}
    data = b"".join((openhop.data / n).read_bytes() for n in os.listdir(openhop.data)
                    if n.startswith(C.STORE_FILE))
    assert b"OLDTEXTMARK" not in data
    assert channel_view(openhop)["retention_days"] == 1
    for days in (0, 32, "7"):
        assert (await run_cmd(service, "set_retention", {"channel": "#test", "days": days})
                )["ok"] is False


# ---------------------------------------------------------------------- search (A13)

async def test_search_args_are_validated_and_clamped(openhop):
    service = make(openhop)
    await optin(service)
    page = await search(service, limit=1000, offset=-5, since=-1e12, until=1e18)
    assert (page["limit"], page["offset"]) == (C.PAGE_LIMIT_MAX, 0)
    for bad in ({"q": "x" * 65}, {"q": 5}, {"sender": "x" * 33}, {"limit": "10"},
                {"offset": 1.5}, {"since": "yesterday"}, {"until": float("nan")},
                {"channel": "#nope"}, {"channel": None}, {"limit": True}):
        result = await run_cmd(service, "search", {"channel": "#test", **bad})
        assert result["ok"] is False, bad


async def test_search_results_carry_text_but_are_short_lived(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "a", "TEXTMARKER one", heard=NOW + 1)]
    clock.t = NOW + 10
    await service.poll()
    assert b"TEXTMARKER" not in (openhop.data / "runtime.json").read_bytes()
    page = await search(service, q="marker")
    assert page["messages"][0]["text"] == "TEXTMARKER one"
    assert b"TEXTMARKER" in (openhop.data / "runtime.json").read_bytes()  # the page reads it
    assert b"TEXTMARKER" not in (openhop.data / "mailbox.json").read_bytes()
    clock.t += C.TEXT_RESULT_TTL_S + 1
    service.write_runtime()
    assert b"TEXTMARKER" not in (openhop.data / "runtime.json").read_bytes()

    await search(service, q="marker")
    await ok(service, "delete", {"by": "sender", "value": "a"})  # a delete drops them at once
    assert b"TEXTMARKER" not in (openhop.data / "runtime.json").read_bytes()


async def test_large_search_results_are_truncated(openhop, openhop_http, monkeypatch):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service)
    openhop_http.packets = [packet("#test", "a", "x" * 100, heard=NOW + i) for i in range(30)]
    clock.t = NOW + 100
    await service.poll()
    monkeypatch.setattr(C, "RESULT_MAX_BYTES", 2048)
    result = await run_cmd(service, "search", {"channel": "#test", "limit": 200})
    assert result["result"]["truncated"] is True and result["result"]["total"] == 30
    assert len(json.dumps(result).encode()) <= 2048


# ---------------------------------------------------------------------- export, audit (A9)

async def test_export_done_is_audit_only(openhop):
    service = make(openhop)
    await optin(service)
    assert await ok(service, "export_done", {"channel": "#test", "rows": 12, "filter": {
        "q": "hi", "sender": "bob"}}) == {"audited": True}
    entry = service.archive.audit_page(0, 1)["entries"][0]
    assert entry["action"] == "export"
    assert entry["detail"] == {"channel": "#test", "rows": 12, "filter": {
        "q": "hi", "sender": "bob", "since": None, "until": None}}
    for bad in ({"rows": 10_001}, {"rows": -1}, {"rows": "1"}, {"filter": {"x": 1}},
                {"filter": []}, {"channel": "#nope"}):
        args = {"channel": "#test", "rows": 1, "filter": {}, **bad}
        assert (await run_cmd(service, "export_done", args))["ok"] is False, bad


async def test_every_state_change_is_audited(openhop, openhop_http):
    clock = Clock(NOW)
    service = make(openhop, clock=clock)
    write_config(openhop, openhop_url=openhop_http.url)
    await service.reload_config()
    steps = [("connect", {"token": TOKEN, "token_id": TOKEN_ID}),
             ("optin", {"channel": "#test", "contact": "ops", **ACKS, "backfill": True,
                        "ack_backfill": True}),
             ("notice_posted", {"channel": "#test"}),
             ("set_retention", {"channel": "#test", "days": 3}),
             ("pause", {"channel": "#test"}),
             ("resume", {"channel": "#test"}),
             ("delete", {"by": "sender", "value": "Mallory"}),
             ("unsuppress", {"sender": "mallory"}),
             ("export_done", {"channel": "#test", "rows": 0, "filter": {}}),
             ("remove", {"channel": "#test"}),
             ("disconnect", {})]
    for action, args in steps:
        clock.t += 1
        await ok(service, action, args)
    # Reads change nothing and are not audited.
    await ok(service, "audit", {})
    page = await ok(service, "audit", {"offset": 0, "limit": 200})
    actions = [e["action"] for e in reversed(page["entries"])]
    assert actions == ["connect", "optin", "backfill", "notice_posted", "set_retention",
                       "pause", "resume", "delete", "unsuppress", "export", "remove",
                       "disconnect"]
    assert page["total"] == 12
    optin_detail = page["entries"][-2]["detail"]
    assert optin_detail["ack_not_told"] is optin_detail["ack_backfill"] is True
    assert page["entries"][0]["at"] == NOW + len(steps)
    second = await ok(service, "audit", {"offset": 10, "limit": 5})
    assert [e["action"] for e in second["entries"]] == ["optin", "connect"]
    assert (await run_cmd(service, "audit", {"limit": "5"}))["ok"] is False


async def test_prune_runs_retention(openhop, openhop_http):
    clock = Clock(NOW)
    service = await connected(openhop, openhop_http, clock=clock)
    await optin(service, retention_days=1)
    openhop_http.packets = [packet("#test", "a", "x", heard=NOW + 1)]
    clock.t = NOW + 10
    await service.poll()
    clock.t = NOW + 2 * DAY
    assert await service.prune() == 1
    assert channel_view(openhop)["messages"] == 0


# ---------------------------------------------------------------------- the token never leaks

async def test_the_token_never_reaches_runtime_results_or_logs(openhop, openhop_http, caplog):
    caplog.set_level(logging.DEBUG)
    clock = Clock(NOW)
    mono = Clock(1000.0)
    write_config(openhop, openhop_url=openhop_http.url)
    service = make(openhop, clock=clock, mono=mono)
    await service.reload_config()
    openhop_http.packets = [packet("#test", "a", "hi", heard=NOW + 1)]
    await run_cmd(service, "connect", {"token": TOKEN[:-1] + "!", "token_id": 1})
    await run_cmd(service, "connect", {"token": TOKEN, "token_id": TOKEN_ID})
    await optin(service, backfill=True, ack_backfill=True)
    clock.t = NOW + 10
    await service.poll()
    await service.backfill_step()
    await search(service)
    await ok(service, "audit", {})
    openhop_http.status = 401
    await service.poll()
    await service.backfill_step()
    openhop_http.status = 500
    await service.poll()
    await run_cmd(service, "connect", {"token": TOKEN, "token_id": 9})
    write_config(openhop, openhop_url=closed_port_url(), note=TOKEN)
    await service.reload_config()
    await service.poll()
    await run_cmd(service, "disconnect", {})

    for result in service.results.values():
        assert TOKEN not in json.dumps(result)
    for name in os.listdir(openhop.data):
        if name not in ("config.json", TOKEN_FILE):  # incl. runtime, mailbox and the db
            assert TOKEN.encode() not in (openhop.data / name).read_bytes(), name
    assert runtime(openhop)["connection"]["token_in_config"] is True
    assert TOKEN not in caplog.text
    assert "hi" not in [r.getMessage() for r in caplog.records]
    assert any("rejected" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------- loops and the manager

async def test_heartbeat_continues_while_openhop_hangs(openhop, openhop_http, monkeypatch):
    monkeypatch.setattr(C, "RUNTIME_HEARTBEAT_S", 0.05)
    openhop_http.hang["/api/stats"] = 30
    write_config(openhop, openhop_url=openhop_http.url)
    TokenStore(openhop.data).save(TOKEN, TOKEN_ID)
    service = Service(openhop.data, manager=PluginManager(openhop.socket_path))
    task = asyncio.create_task(service.run())
    rt_path = openhop.data / "runtime.json"
    seen = set()
    deadline = time.monotonic() + 3
    while len(seen) < 4 and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        if rt_path.exists():
            seen.add(json.loads(rt_path.read_text())["updated_at"])
    assert len(seen) >= 4, "runtime.json stopped being rewritten"
    assert "/api/stats" in openhop_http.paths()  # the poll is hanging
    started = time.monotonic()
    service.stop()
    await asyncio.wait_for(task, 2)
    assert time.monotonic() - started < 1
    openhop_http.release.set()


async def test_manager_state_is_lowercased(openhop):
    service = make(openhop)
    await service._check_manager()
    info = service.runtime_payload()["manager"]
    assert (info["reachable"], info["error"], info["state"]) == (True, None, "running")
    assert openhop.requests[-1]["plugin_id"] == C.PLUGIN_ID


async def test_manager_errors_are_short_and_have_no_paths(openhop):
    openhop.fail["status"] = ("boom at /srv/secret/venv", 500)
    service = make(openhop)
    await service._check_manager()
    assert service.manager_info["reachable"] is False
    assert "/" not in service.manager_info["error"]


def test_manager_socket_follows_openhops_layout(openhop, monkeypatch):
    monkeypatch.delenv("OPENHOP_PLUGIN_SOCKET", raising=False)
    assert manager_socket(openhop.data) == openhop.socket_path


async def test_heartbeat_continues_while_the_manager_hangs(openhop, monkeypatch):
    monkeypatch.setattr(C, "RUNTIME_HEARTBEAT_S", 0.05)
    openhop.delay["status"] = 30
    service = Service(openhop.data, manager=PluginManager(openhop.socket_path))
    task = asyncio.create_task(service.run())
    rt_path = openhop.data / "runtime.json"
    seen = set()
    deadline = time.monotonic() + 3
    while len(seen) < 4 and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        if rt_path.exists():
            seen.add(json.loads(rt_path.read_text())["updated_at"])
    assert len(seen) >= 4, "runtime.json stopped being rewritten"
    started = time.monotonic()
    service.stop()
    await asyncio.wait_for(task, 2)
    assert time.monotonic() - started < 1
    openhop.stop()
