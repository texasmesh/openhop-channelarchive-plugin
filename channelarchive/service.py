"""The service: reads config.json, answers its `_cmd` mailbox, archives opted-in hashtag
channels from openHop, and writes runtime.json.

Six loops share one asyncio event loop: the config poll, the heartbeat, the plugin manager
check, the openHop poller, the backfill worker and the retention prune. Everything that can
block (the manager socket, openHop's HTTP API, SQLite) runs in a thread, so nothing can
delay the heartbeat, which only serialises views computed elsewhere. See docs/DESIGN.md
(Revision 1, Contracts 1.0).

The openHop API token is administrator-equivalent (Mesh Lens R2, R4). It is read from the
token file only when a request needs it, is never kept on the service, and never reaches
runtime.json, mailbox.json, a `_cmd` result, a problem or a log line.

Message text never reaches runtime.json except inside a `search` result in the mailbox:
those results are capped, expire after TEXT_RESULT_TTL_S, are dropped as soon as anything is
deleted, and are never written to mailbox.json. Nothing here logs message text or senders.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import __version__
from . import constants as C
from ._vendor.meshkit import channels as mk_channels
from ._vendor.meshkit import sanitize
from ._vendor.meshkit.openhop import (
    OpenHopAuthError,
    OpenHopClient,
    OpenHopError,
    check_openhop_url,
    iter_group_text,
)
from ._vendor.meshkit.token import (
    TOKEN_RE,
    TokenStore,
    TokenStoreError,
    token_like_in,
    validate_token,
    validate_token_id,
)
from .manager import ManagerError, PluginManager, manager_socket
from .store import K_GAP, K_LIVE, K_FROM, Archive, ArchiveError

logger = logging.getLogger(__name__)

_CMD_KEYS = {"id", "action", "args"}
_ACTION_ARGS: dict[str, tuple[str, ...]] = {
    "ping": (),
    "connect": ("token", "token_id"),
    "disconnect": (),
    "refresh": (),
    "optin": ("channel", "retention_days", "contact", "ack_not_told", "ack_will_post",
              "ack_will_honour", "backfill", "ack_backfill"),
    "pause": ("channel",),
    "resume": ("channel",),
    "remove": ("channel",),
    "set_retention": ("channel", "days"),
    "notice_posted": ("channel",),
    "search": ("channel", "q", "sender", "since", "until", "offset", "limit"),
    "delete_preview": ("by", "value", "channel"),
    "delete": ("by", "value", "channel", "suppress"),
    "unsuppress": ("sender",),
    "export_done": ("channel", "filter", "rows"),
    "audit": ("offset", "limit"),
}
# Results that carry message text or deletion selectors: short-lived, never persisted.
_TEXT_ACTIONS = ("search", "audit")
_FILTER_KEYS = ("q", "sender", "since", "until")
_ACKS = ("ack_not_told", "ack_will_post", "ack_will_honour")
_DELETE_BY = ("sender", "message", "text")
_VOWELS = set("aeiouy")
_ERROR_MAX = 120


class _GatedClient:
    """A18: one request to openHop in flight at a time. The poller, the backfill and
    connect each make their own client, and every request goes through the same lock."""

    def __init__(self, client: OpenHopClient, lock: threading.Lock):
        self._client, self._lock = client, lock

    def group_text_packets(self, since_ts: float, limit: int,
                           end_ts: Optional[float] = None) -> list[dict]:
        with self._lock:
            return self._client.group_text_packets(since_ts, limit, end_ts=end_ts)

    def stats(self) -> dict:
        with self._lock:
            return self._client.stats()


def obscure_warning(channel: str) -> bool:
    """A3: does this hashtag look obscure, so its members likely think it is private?

    Deliberately simple: the name (without "#") is longer than OBSCURE_NAME_LEN, or, for a
    name of at least 5 letters and digits, at least OBSCURE_DIGIT_SHARE of them are digits
    ("#a1b2c3"), or it mixes letters and digits with no vowel (a, e, i, o, u, y) among the
    letters ("#k7xq9z"). Short everyday names ("#2m", "#ham", "#test1") don't trip it.
    """
    name = channel[1:]
    if len(name) > C.OBSCURE_NAME_LEN:
        return True
    alnum = [c for c in name.lower() if c.isalnum()]
    if len(alnum) < 5:
        return False
    digits = sum(c.isdigit() for c in alnum)
    letters = [c for c in alnum if c.isalpha()]
    if digits / len(alnum) >= C.OBSCURE_DIGIT_SHARE:
        return True
    return bool(digits and letters and not any(c in _VOWELS for c in letters))


def notice_text(site: str, days: int, contact: str) -> str:
    """A3: the notice the operator posts on the channel themselves (the plugin never
    transmits)."""
    return ("This channel is archived by %s for %d %s. Ask %s to remove your messages."
            % (site or "this repeater", days, "day" if days == 1 else "days", contact))


class Service:
    def __init__(self, data_dir: Path | str, *, manager: PluginManager | None = None,
                 clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic):
        self.data_dir = Path(data_dir)
        self.manager = manager or PluginManager(manager_socket(self.data_dir))
        self._clock = clock
        self._mono = monotonic  # scheduling only: immune to wall-clock jumps
        # openHop gives the plugin its own id; PLUGIN_ID is the fallback for local runs.
        self._plugin_id = os.environ.get("OPENHOP_PLUGIN_ID") or C.PLUGIN_ID
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()     # the poller: a poll was requested or schedule moved
        self._bf_wake = asyncio.Event()  # the backfill worker: there may be work
        self._raw_config: str | None = None
        self.openhop_url = C.DEFAULT_OPENHOP_URL
        self.poll_seconds = C.POLL_SECONDS_DEFAULT
        self.token_in_config = False
        self._config_problems: list[str] = []
        self.pings = 0
        self.manager_info: dict[str, Any] = {
            "reachable": False, "error": None, "state": None, "checked_at": None}
        self.processed, self.results = self._load_mailbox()
        # When each result was recorded, for the TTLs (loaded ones count from now).
        self._result_at: dict[str, float] = {cid: self._clock() for cid in self.results}
        self._text_results: set[str] = set()

        self.archive = Archive(self.data_dir / C.STORE_FILE)
        self.tokens = TokenStore(self.data_dir)
        self._http_lock = threading.Lock()  # A18
        self._site_name = ""  # /api/stats site_name, sanitised; for the notice
        self.views: dict[str, Any] = {"channels": [], "totals": {"messages": 0, "db_bytes": 0},
                                      "suppressed": [], "gap": False}
        self.connection: dict[str, Any] = {
            "state": "disconnected", "token_id": None, "error": None,
            "last_poll": None, "next_poll": None}
        # Bumped by connect and disconnect: a poll in flight across either must not
        # overwrite the new connection state with its (old token's) outcome.
        self._token_gen = 0
        self._poll_requested = False
        self._next_due: float | None = None       # monotonic; None = nothing scheduled
        self._last_poll_mono: float | None = None  # start of the last poll attempt
        self._failures = 0                         # consecutive failed polls (backoff)
        self._bf_failures = 0                      # consecutive failed backfill pages
        record = self.tokens.load()
        if record is not None:
            # Provisional until the first poll (run() polls at once) says otherwise.
            self.connection.update(state="connected", token_id=record["token_id"])
            self._poll_requested = True

    @property
    def problems(self) -> list[str]:
        problems = list(self._config_problems)
        if self.tokens.problem:
            problems.append(self.tokens.problem)
        if self.views.get("gap"):
            problems.append("some channel messages were missed: more than %d packets "
                            "arrived between two polls" % (C.LIVE_MAX_PAGES * C.PACKETS_LIMIT))
        return problems

    # ---------------------------------------------------------------- run / stop

    async def run(self) -> None:
        """Run until stop(). Writes runtime.json once more on the way out."""
        await self.reload_config()
        loops = [asyncio.create_task(coro) for coro in
                 (self._config_loop(), self._heartbeat_loop(), self._manager_loop(),
                  self._poll_loop(), self._backfill_loop(), self._prune_loop())]
        await self._stop.wait()
        for task in loops:
            task.cancel()
        # A manager or openHop call still blocked in its thread is abandoned, not awaited:
        # the process exits right after (see main.py).
        await asyncio.gather(*loops, return_exceptions=True)
        self.write_runtime()

    def stop(self) -> None:
        """Ask run() to finish. Call it from the event loop (a signal handler does)."""
        self._stop.set()
        self._wake.set()
        self._bf_wake.set()

    async def _sleep(self, seconds: float) -> None:
        """Sleep, but wake at once on stop()."""
        try:
            await asyncio.wait_for(self._stop.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _config_loop(self) -> None:
        while not self._stop.is_set():
            await self._sleep(C.CONFIG_POLL_S)
            await self.reload_config()

    async def _heartbeat_loop(self) -> None:
        """runtime.json is rewritten every few seconds: the UI reads its age as "alive"."""
        while not self._stop.is_set():
            self.write_runtime()
            await self._sleep(C.RUNTIME_HEARTBEAT_S)

    async def _manager_loop(self) -> None:
        """Ask openHop's plugin manager for our own status, every MANAGER_CHECK_S."""
        while not self._stop.is_set():
            await self._check_manager()
            await self._sleep(C.MANAGER_CHECK_S)

    async def _check_manager(self) -> None:
        info: dict[str, Any] = {"reachable": False, "error": None, "state": None}
        try:
            # The thread may block for up to the socket timeout; the heartbeat carries on.
            status = await asyncio.to_thread(self.manager.status, self._plugin_id)
            info.update(reachable=True, state=str(status.get("state", "")).lower() or None)
        except ManagerError as exc:
            info["error"] = str(exc)
        except Exception:
            logger.exception("manager check failed")
            info["error"] = "unexpected error talking to the plugin manager"
        info["checked_at"] = self._clock()
        self.manager_info = info
        self.write_runtime()

    async def _prune_loop(self) -> None:
        """A5/A2/A9: retention, then tombstones and audit past 400 days, every hour."""
        while not self._stop.is_set():
            await self.prune()
            await self._sleep(C.PRUNE_EVERY_S)

    async def prune(self) -> int:
        try:
            deleted = await asyncio.to_thread(self.archive.prune, self._clock())
        except Exception:
            logger.exception("prune failed")
            return 0
        if deleted:
            self._drop_text_results()
            logger.info("retention: %d messages deleted", deleted)
        await self._refresh_views()
        self.write_runtime()
        return deleted

    # ---------------------------------------------------------------- openHop client

    def _client(self, url: str, token: str) -> _GatedClient:
        return _GatedClient(OpenHopClient(url, token, allowed_paths=C.ALLOWED_GET_PATHS),
                            self._http_lock)

    def _note_stats(self, stats: dict) -> None:
        self._site_name = sanitize.clean_name(stats.get("site_name"), C.SENDER_MAX)

    # ---------------------------------------------------------------- poller (A6, A7, A18)

    async def _poll_loop(self) -> None:
        """Poll when one is requested (start-up, connect, refresh) or due; otherwise wait
        for the schedule, a wake-up or stop()."""
        await self._refresh_views()
        self.write_runtime()
        while not self._stop.is_set():
            due = self._next_due is not None and self._mono() >= self._next_due
            if self._poll_requested or due:
                self._poll_requested = False
                await self.poll()
                continue
            timeout = None
            if self._next_due is not None:
                timeout = max(self._next_due - self._mono(), 0.0)
                self.connection["next_poll"] = self._clock() + timeout
            self._wake.clear()  # no await since the checks above, so no wake-up is lost
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except asyncio.TimeoutError:
                pass

    def _request_poll(self) -> None:
        self._poll_requested = True
        self._wake.set()

    async def poll(self) -> None:
        """One poll: fetch, store, then update the connection state and the schedule."""
        gen = self._token_gen
        record = self.tokens.load()  # re-read each time: the file is the source of truth
        if record is None:
            self.connection.update(state="disconnected", token_id=None, error=None,
                                   next_poll=None)
            self._next_due = None
            self.write_runtime()
            return
        url, now = self.openhop_url, self._clock()
        self._last_poll_mono = self._mono()
        state, error = "connected", None
        try:
            await asyncio.to_thread(self._poll_blocking, url, record["token"], now)
        except OpenHopAuthError as exc:
            state, error = "rejected", "openHop rejected the token (%s)" % exc
        except OpenHopError as exc:
            state, error = "unreachable", str(exc)[:_ERROR_MAX]
        except Exception:
            logger.exception("poll failed")
            state, error = self.connection["state"], "poll failed (see the plugin log)"
        await self._refresh_views()
        if gen != self._token_gen:  # connected or disconnected meanwhile: theirs wins
            self.write_runtime()
            return
        if (state, error) != (self.connection["state"], self.connection["error"]):
            if error:
                logger.warning("openHop poll: %s", error)
            else:
                logger.info("openHop poll: %s", state)
        self.connection.update(state=state, error=error, token_id=record["token_id"])
        if error is None:
            self._failures = 0
            delay = float(self.poll_seconds)
            self.connection["last_poll"] = now  # the last successful poll
            self._bf_wake.set()
        else:
            self._failures += 1  # A18: back off, doubling, up to 5 min
            delay = min(self.poll_seconds * 2.0 ** self._failures, C.BACKOFF_MAX_S)
        self._next_due = self._mono() + delay
        self.connection["next_poll"] = self._clock() + delay
        self.write_runtime()

    def _poll_blocking(self, url: str, token: str, now: float) -> None:
        """In a thread. Reads every GRP_TXT row since the cursor (all pages before any is
        stored, so a failure stores nothing), stores what decrypts with an active opted-in
        channel, then moves the cursor to the newest row - 1 s."""
        client = self._client(url, token)
        floors = []
        for ch in self.archive.channels():
            if ch["state"] != "active":
                continue
            start = self.archive.get_cursor(K_FROM + ch["channel"])
            start = start if isinstance(start, (int, float)) else ch["acked_at"]
            floors.append(max(start, now - ch["retention_days"] * C.DAY_S))
        if not floors:  # nothing to collect: just check the token and openHop
            self._note_stats(client.stats())
            return
        cursor = self.archive.get_cursor(K_LIVE)
        cursor = cursor if isinstance(cursor, (int, float)) else None
        since = min(floors) - 1.0
        if cursor is not None:
            since = max(since, cursor)
        try:
            pages = list(iter_group_text(client, since, limit=C.PACKETS_LIMIT,
                                         max_pages=C.LIVE_MAX_PAGES))
        except OpenHopError as exc:
            if str(exc) != "too many pages":
                raise
            # A7: too much to read since the cursor. Mark the gap, and start again near now
            # rather than never catching up.
            logger.warning("openHop poll: too many packets since the last poll; some "
                           "messages were missed")
            self.archive.set_cursor(K_GAP, now)
            self.archive.set_cursor(K_LIVE, now - C.GAP_RESUME_S)
            return
        newest = None
        for page in pages:
            self.archive.ingest(page, now)
            top = max(row["timestamp"] for row in page)
            newest = top if newest is None else max(newest, top)
        if newest is not None and (cursor is None or newest - 1.0 > cursor):
            self.archive.set_cursor(K_LIVE, newest - 1.0)

    # ---------------------------------------------------------------- backfill (A4, A18)

    async def _backfill_loop(self) -> None:
        """One backfill page at a time, BACKFILL_PAUSE_S apart; idle until woken."""
        while not self._stop.is_set():
            self._bf_wake.clear()
            try:
                delay = await self.backfill_step()
            except Exception:
                logger.exception("backfill failed")
                delay = C.BACKOFF_MAX_S
            if delay is None:
                try:
                    await asyncio.wait_for(self._bf_wake.wait(), self.poll_seconds)
                except asyncio.TimeoutError:
                    pass
            else:
                await self._sleep(delay)

    async def backfill_step(self) -> Optional[float]:
        """Fetch and store one page of the oldest-running backfill, paging backwards from
        the opt-in time to the channel's retention floor (openHop keeps at most 31 days,
        retention is at most 31). Progress is saved after every page, so it survives a
        restart. Returns the delay before the next step, or None when there is nothing to
        do (no backfill running, or not connected)."""
        record = self.tokens.load()
        if record is None or self.connection["state"] != "connected":
            return None
        target = await asyncio.to_thread(self.archive.backfill_target)
        if target is None:
            return None
        name, now = target["channel"], self._clock()
        floor = max(target["acked_at"], now) - target["retention_days"] * C.DAY_S
        end = target["end"]
        if end <= floor:
            await self._backfill_record(name, end, target, "done", now)
            return C.BACKFILL_PAUSE_S
        url = self.openhop_url
        try:
            rows = await asyncio.to_thread(
                lambda: self._client(url, record["token"]).group_text_packets(
                    floor, C.PACKETS_LIMIT, end_ts=end))
            stamps = [row.get("timestamp") for row in rows]
            if any(type(ts) not in (int, float) or not math.isfinite(ts) for ts in stamps):
                raise OpenHopError("unexpected response")
        except OpenHopError as exc:
            if not isinstance(exc, OpenHopAuthError):
                self._bf_failures += 1
            logger.warning("backfill of %s: %s", name, str(exc)[:_ERROR_MAX])
            if self._bf_failures >= C.BACKFILL_MAX_FAILURES:
                self._bf_failures = 0
                await self._backfill_record(name, end, target, "failed", now,
                                            failures=C.BACKFILL_MAX_FAILURES)
                return C.BACKFILL_PAUSE_S
            return min(self.poll_seconds * 2.0 ** max(self._bf_failures, 1), C.BACKOFF_MAX_S)
        self._bf_failures = 0
        await asyncio.to_thread(self.archive.ingest, rows, now, backfill=name)
        if len(rows) < C.PACKETS_LIMIT:
            await self._backfill_record(name, floor, target, "done", now)
        else:
            oldest = float(min(stamps))
            # A full page at one timestamp: step just below it, or this never ends (as
            # meshkit's iter_group_text). Otherwise the inclusive bound re-reads the
            # boundary rows, and packet_hash UNIQUE makes that harmless.
            new_end = oldest if oldest < end else math.nextafter(end, -math.inf)
            await self._backfill_record(name, new_end, target, "running", now)
        return C.BACKFILL_PAUSE_S

    async def _backfill_record(self, name: str, end: float, target: dict, state: str,
                               now: float, failures: int = 0) -> None:
        done = int(max(target["acked_at"] - end, 0.0) // C.DAY_S)
        await asyncio.to_thread(self.archive.backfill_progress, name, end=end, done=done,
                                state=state, now=now, failures=failures)
        if state != "running":
            logger.info("backfill of %s: %s", name, state)
        await self._refresh_views()
        self.write_runtime()

    # ---------------------------------------------------------------- views

    async def _refresh_views(self) -> None:
        try:
            self.views = await asyncio.to_thread(self._compute_views, self._clock())
        except Exception:
            logger.exception("could not read the archive")

    def _compute_views(self, now: float) -> dict[str, Any]:
        """In a thread. No message text, ever: counts, times and settings only."""
        stats = self.archive.stats()
        at_total_cap = stats["messages"] >= C.TOTAL_ROWS_MAX
        channels = []
        for ch in self.archive.channels():
            per = stats["per_channel"].get(ch["channel"], {})
            count = per.get("messages", 0)
            channels.append({
                "channel": ch["channel"], "state": ch["state"],
                "retention_days": ch["retention_days"], "contact": ch["contact"],
                "notice_posted_at": ch["notice_posted_at"], "messages": count,
                "oldest": per.get("oldest"), "newest": per.get("newest"),
                # A7: new rows push out old ones while at a cap.
                "evicting": count > 0 and (count >= C.CHANNEL_ROWS_MAX or at_total_cap),
                "backfill": {"state": ch["backfill_state"], "done": ch["backfill_done"],
                             "total": ch["backfill_total"]},
            })
        gap_at = self.archive.get_cursor(K_GAP)
        # The gap matters while some archived message could be from around it.
        gap = isinstance(gap_at, (int, float)) and \
            gap_at > now - C.RETENTION_DAYS_RANGE[1] * C.DAY_S
        return {"channels": channels,
                "totals": {"messages": stats["messages"], "db_bytes": stats["db_bytes"]},
                "suppressed": self.archive.suppressed(C.SUPPRESSED_RUNTIME_MAX),
                "gap": bool(gap)}

    # ---------------------------------------------------------------- config

    async def reload_config(self) -> None:
        """Re-read config.json when it changed; apply it and run its `_cmd`, if any."""
        try:
            raw = (self.data_dir / "config.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            raw = ""
        except OSError:
            logger.warning("could not read config.json")
            return
        if raw == self._raw_config:
            return
        self._raw_config = raw
        config, problems, token_in_config = self._parse_config(raw)
        self._apply_config(config)
        if token_in_config and not self.token_in_config:
            logger.warning("config.json contains a token-like value; re-save the settings")
        self.token_in_config = token_in_config
        cmd = config.get("_cmd")
        if cmd is not None:
            if self._cmd_id(cmd) is None:
                problems.append("_cmd ignored: it needs an id like c-<13 digits>-<suffix>")
            else:
                await self.handle_command(cmd)
        if problems != self._config_problems:
            for problem in problems:
                logger.warning("config: %s", problem)
        self._config_problems = problems
        self.write_runtime()

    def _apply_config(self, config: dict[str, Any]) -> None:
        old_seconds = self.poll_seconds
        self.openhop_url = config["openhop_url"]
        self.poll_seconds = config["poll_seconds"]
        if (self.poll_seconds != old_seconds and self._next_due is not None
                and self._last_poll_mono is not None and self._failures == 0):
            # Move the next regular poll to the new interval (a backoff keeps its own).
            self._next_due = self._last_poll_mono + self.poll_seconds
            self._wake.set()

    @staticmethod
    def _parse_config(raw: str) -> tuple[dict[str, Any], list[str], bool]:
        """Validate, never raise: a bad value falls back to its default and is reported.
        Also says whether a token-like value is anywhere in the file (R2a)."""
        config: dict[str, Any] = {}
        problems: list[str] = []
        token_in_config = False
        if raw.strip():
            try:
                loaded = json.loads(raw)
            except ValueError:
                loaded = None
                problems.append("config.json is not valid JSON; using the defaults")
                token_in_config = token_like_in(TOKEN_RE.findall(raw))
            if isinstance(loaded, dict):
                config = loaded  # unknown keys are kept and ignored
            elif loaded is not None:
                problems.append("config.json must be a JSON object; using the defaults")
            if loaded is not None:
                token_in_config = token_like_in(loaded)
        # A rejected value is never echoed: it could be anything, even a token.
        url = check_openhop_url(config.get("openhop_url", C.DEFAULT_OPENHOP_URL))
        if url is None:
            problems.append("openhop_url must be http://127.0.0.1, http://[::1] or "
                            "http://localhost with a port and no path; using "
                            + C.DEFAULT_OPENHOP_URL)
            url = C.DEFAULT_OPENHOP_URL
        seconds = config.get("poll_seconds", C.POLL_SECONDS_DEFAULT)
        low, high = C.POLL_SECONDS_RANGE
        # bool is an int in Python; True must not pass as 1.
        if not (type(seconds) is int and low <= seconds <= high):
            problems.append("poll_seconds must be a whole number from %d to %d" % (low, high))
            seconds = C.POLL_SECONDS_DEFAULT
        return ({**config, "openhop_url": url, "poll_seconds": seconds}, problems,
                token_in_config)

    # ---------------------------------------------------------------- mailbox

    @staticmethod
    def _cmd_id(cmd: Any) -> re.Match[str] | None:
        cid = cmd.get("id") if isinstance(cmd, dict) else None
        return C.CMD_ID_RE.match(cid) if isinstance(cid, str) else None

    async def handle_command(self, cmd: Any) -> dict[str, Any] | None:
        """Run one `_cmd` once. Returns its recorded result, or None when the id is unusable
        or was already processed (the config file keeps its `_cmd` until someone replaces it,
        so every poll and every restart sees the same one again).

        Only the config loop calls this, one command at a time, so an id cannot start twice
        while its action awaits a thread."""
        match = self._cmd_id(cmd)
        if match is None or cmd["id"] in self.processed:
            return None
        sent_at = int(match.group(1)) / 1000
        now = self._clock()
        if now - sent_at > C.CMD_MAX_AGE_S or sent_at - now > C.CMD_MAX_FUTURE_S:
            result: dict[str, Any] = _error("expired")
        else:
            try:
                result = await self._run_action(cmd)
            except ArchiveError as exc:
                result = _error(str(exc)[:_ERROR_MAX])
            except Exception:
                logger.exception("a command failed")
                result = _error("internal error (see the plugin log)")
        # Remember the id before anything else can go wrong: at most once, never twice.
        self.processed = (self.processed + [cmd["id"]])[-C.MAILBOX_PROCESSED_KEPT:]
        self.results[cmd["id"]] = result
        self._result_at[cmd["id"]] = now
        if cmd.get("action") in _TEXT_ACTIONS and result.get("ok"):
            self._text_results.add(cmd["id"])
        self._trim_results(now)
        self._save_mailbox()
        await self._refresh_views()
        self.write_runtime()
        return result

    async def _run_action(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """The strict schema: only id, action and args; only known actions and args."""
        extra = sorted(str(k)[:40] for k in set(cmd) - _CMD_KEYS)
        if extra:
            return _error("unknown keys: " + ", ".join(extra))
        args = cmd.get("args", {})
        if not isinstance(args, dict):
            return _error("args must be an object")
        action = cmd.get("action")
        if not isinstance(action, str) or action not in _ACTION_ARGS:
            return _error("unknown action")
        unknown = sorted(str(k)[:40] for k in args if k not in _ACTION_ARGS[action])
        if unknown:
            return _error("unknown args: " + ", ".join(unknown))
        if action == "ping":
            self.pings += 1
            return _ok({"pong": True, "pings": self.pings})
        if action == "connect":
            return await self._connect(args)
        if action == "disconnect":
            return await self._disconnect()
        if action == "refresh":
            return self._refresh()
        return await getattr(self, "_cmd_" + action)(args)

    # ---- connection (Mesh Lens R2a)

    async def _connect(self, args: dict[str, Any]) -> dict[str, Any]:
        """Test the token against /api/stats; store it only if that works (R2a). Nothing
        about the token itself is ever put in a result."""
        token, token_id = args.get("token"), args.get("token_id")
        if not validate_token(token):
            return _error("token must be 20-200 characters of A-Z, a-z, 0-9, _ or -")
        if not validate_token_id(token_id):
            return _error("token_id must be a positive integer")
        url = self.openhop_url
        try:
            stats = await asyncio.to_thread(lambda: self._client(url, token).stats())
        except OpenHopAuthError as exc:
            return _error("openHop rejected the token (%s)" % exc)
        except OpenHopError as exc:
            return _error("could not reach openHop: %s" % str(exc)[:_ERROR_MAX])
        try:
            self.tokens.save(token, token_id)
        except (TokenStoreError, ValueError) as exc:
            return _error(str(exc)[:_ERROR_MAX])
        self._note_stats(stats)
        self._token_gen += 1
        self._failures = 0
        self.connection.update(state="connected", token_id=token_id, error=None)
        await asyncio.to_thread(self.archive.audit, self._clock(), "connect",
                                {"token_id": token_id})
        logger.info("connected to openHop (token id %d)", token_id)
        self._request_poll()
        self._bf_wake.set()
        return _ok({"connected": True, "token_id": token_id})

    async def _disconnect(self) -> dict[str, Any]:
        try:
            self.tokens.clear()
        except TokenStoreError as exc:
            return _error(str(exc)[:_ERROR_MAX])
        self._token_gen += 1
        self._next_due = None
        self._poll_requested = False
        self.connection.update(state="disconnected", token_id=None, error=None,
                               next_poll=None)
        await asyncio.to_thread(self.archive.audit, self._clock(), "disconnect", {})
        logger.info("disconnected from openHop")
        return _ok({"disconnected": True})

    def _refresh(self) -> dict[str, Any]:
        if self.connection["state"] == "disconnected":
            return _error("not connected")
        if (self._last_poll_mono is not None
                and self._mono() - self._last_poll_mono < C.REFRESH_MIN_S):
            return _ok({"polled": False, "reason": "too soon"})
        self._request_poll()
        return _ok({"polled": True})

    # ---- channels (A3, A4, A5)

    async def _cmd_optin(self, args: dict[str, Any]) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        days = args.get("retention_days", C.RETENTION_DAYS_DEFAULT)
        _days_arg(days, "retention_days")
        contact = args.get("contact")
        if not (isinstance(contact, str) and 1 <= len(contact) <= C.CONTACT_MAX):
            raise ArchiveError("contact must be text of 1-%d characters" % C.CONTACT_MAX)
        contact = sanitize.clean_text(contact, C.CONTACT_MAX)
        if not contact:
            raise ArchiveError("contact must be text of 1-%d characters" % C.CONTACT_MAX)
        for ack in _ACKS:
            if args.get(ack) is not True:
                raise ArchiveError("every acknowledgement must be true: " + ", ".join(_ACKS))
        backfill = args.get("backfill", False)
        if type(backfill) is not bool:
            raise ArchiveError("backfill must be true or false")
        ack_backfill = args.get("ack_backfill", False)
        if type(ack_backfill) is not bool:
            raise ArchiveError("ack_backfill must be true or false")
        if backfill and not ack_backfill:
            raise ArchiveError("a backfill needs ack_backfill: these people had no notice")
        obscure = obscure_warning(channel)
        site = await self._site()
        now = self._clock()
        detail = {"channel": channel, "retention_days": days, "contact": contact,
                  **{ack: True for ack in _ACKS}, "backfill": backfill,
                  "ack_backfill": ack_backfill, "obscure_warning": obscure}
        await asyncio.to_thread(self.archive.opt_in, channel, retention_days=days,
                                contact=contact, backfill=backfill, detail=detail, now=now)
        logger.info("opted in %s (%d days%s)", channel, days, ", backfill" if backfill else "")
        if backfill:
            self._bf_wake.set()
        return _ok({"channel": channel, "notice": notice_text(site, days, contact),
                    "obscure_warning": obscure})

    async def _site(self) -> str:
        """The repeater's site name for the notice: asked of openHop when connected, else the
        last one seen, else "" (the notice then says "this repeater")."""
        record = self.tokens.load()
        if record is not None:
            url = self.openhop_url
            try:
                stats = await asyncio.to_thread(
                    lambda: self._client(url, record["token"]).stats())
                self._note_stats(stats)
            except OpenHopError:
                pass
        return self._site_name

    async def _cmd_pause(self, args: dict[str, Any]) -> dict[str, Any]:
        return await self._set_state(args, "paused")

    async def _cmd_resume(self, args: dict[str, Any]) -> dict[str, Any]:
        result = await self._set_state(args, "active")
        self._bf_wake.set()
        return result

    async def _set_state(self, args: dict[str, Any], state: str) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        await asyncio.to_thread(self.archive.set_state, channel, state, self._clock())
        return _ok({"channel": channel, "state": state})

    async def _cmd_remove(self, args: dict[str, Any]) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        deleted = await asyncio.to_thread(self.archive.remove, channel, self._clock())
        self._drop_text_results()
        logger.info("removed %s (%d messages deleted)", channel, deleted)
        return _ok({"channel": channel, "state": "removed"})

    async def _cmd_set_retention(self, args: dict[str, Any]) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        days = args.get("days")
        _days_arg(days, "days")
        deleted = await asyncio.to_thread(self.archive.set_retention, channel, days,
                                          self._clock())
        if deleted:
            self._drop_text_results()
        return _ok({"channel": channel, "days": days, "deleted": deleted})

    async def _cmd_notice_posted(self, args: dict[str, Any]) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        at = await asyncio.to_thread(self.archive.notice_posted, channel, self._clock())
        return _ok({"channel": channel, "notice_posted_at": at})

    # ---- search (A13)

    async def _cmd_search(self, args: dict[str, Any]) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        query = _filter_args(args, self._clock())
        offset, limit = _page_args(args)
        page = await asyncio.to_thread(lambda: self.archive.search(
            channel, offset=offset, limit=limit, **query))
        return _ok_capped(page, "messages")

    # ---- deletion (A2, A14, A15)

    def _delete_args(self, args: dict[str, Any]) -> tuple[str, Any, Optional[str], dict]:
        by = args.get("by")
        if not isinstance(by, str) or by not in _DELETE_BY:
            raise ArchiveError("by must be sender, message or text")
        value = args.get("value")
        channel = args.get("channel")
        if channel is not None:
            channel = _channel_arg(channel)
        if by == "sender":
            value = _sender_arg(value, "value")
            if not value:
                raise ArchiveError("value must be a sender of 1-%d characters" % C.SENDER_MAX)
            detail: dict[str, Any] = {"by": by, "sender": value}
        elif by == "message":
            if type(value) is not int or value < 1:
                raise ArchiveError("value must be a message id")
            detail = {"by": by, "message": value}
        else:
            if channel is None:
                raise ArchiveError("deleting by text needs a channel")
            if not (isinstance(value, str) and value.strip()
                    and len(value) <= C.QUERY_MAX):
                raise ArchiveError("value must be text of 1-%d characters" % C.QUERY_MAX)
            # The audit keeps the selector's length, not the text being deleted.
            detail = {"by": by, "text_chars": len(value)}
        detail["channel"] = channel if channel is not None else "all"
        return by, value, channel, detail

    async def _cmd_delete_preview(self, args: dict[str, Any]) -> dict[str, Any]:
        by, value, channel, _ = self._delete_args(args)
        count = await asyncio.to_thread(self.archive.delete_preview, by, value, channel)
        return _ok({"count": count})

    async def _cmd_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        by, value, channel, detail = self._delete_args(args)
        suppress = args.get("suppress", by == "sender")
        if type(suppress) is not bool:
            raise ArchiveError("suppress must be true or false")
        if suppress and by != "sender":
            raise ArchiveError("suppress is only for deleting by sender")
        detail["suppress"] = suppress
        deleted = await asyncio.to_thread(lambda: self.archive.delete(
            by, value, channel, suppress=suppress, audit_detail=detail, now=self._clock()))
        self._drop_text_results()
        logger.info("deleted %d messages by %s", deleted, by)
        return _ok({"deleted": deleted, "suppressed": suppress})

    async def _cmd_unsuppress(self, args: dict[str, Any]) -> dict[str, Any]:
        sender = _sender_arg(args.get("sender"), "sender")
        if not sender:
            raise ArchiveError("sender must be 1-%d characters" % C.SENDER_MAX)
        removed = await asyncio.to_thread(self.archive.unsuppress, sender, self._clock())
        return _ok({"removed": removed})

    # ---- export (A10-A12) and audit (A9)

    async def _cmd_export_done(self, args: dict[str, Any]) -> dict[str, Any]:
        channel = _channel_arg(args.get("channel"))
        filt = args.get("filter", {})
        if not isinstance(filt, dict):
            raise ArchiveError("filter must be an object")
        unknown = sorted(str(k)[:40] for k in filt if k not in _FILTER_KEYS)
        if unknown:
            raise ArchiveError("unknown filter keys: " + ", ".join(unknown))
        query = _filter_args(filt, self._clock())
        rows = args.get("rows")
        if not (type(rows) is int and 0 <= rows <= C.EXPORT_ROWS_MAX):
            raise ArchiveError("rows must be a whole number from 0 to %d" % C.EXPORT_ROWS_MAX)
        if await asyncio.to_thread(self.archive.channel, channel) is None:
            raise ArchiveError("channel is not archived")
        await asyncio.to_thread(self.archive.audit, self._clock(), "export",
                                {"channel": channel, "filter": query, "rows": rows})
        return _ok({"audited": True})

    async def _cmd_audit(self, args: dict[str, Any]) -> dict[str, Any]:
        offset, limit = _page_args(args)
        page = await asyncio.to_thread(self.archive.audit_page, offset, limit)
        return _ok_capped(page, "entries")

    # ---- mailbox storage

    def _load_mailbox(self) -> tuple[list[str], dict[str, Any]]:
        """mailbox.json survives restarts, so a command is not run again after one."""
        try:
            data = json.loads((self.data_dir / "mailbox.json").read_text(encoding="utf-8"))
            processed, results = data["processed"], data["results"]
            if isinstance(processed, list) and isinstance(results, dict):
                return [str(i) for i in processed][-C.MAILBOX_PROCESSED_KEPT:], results
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("mailbox.json is unreadable; starting with an empty mailbox")
        return [], {}

    def _save_mailbox(self) -> None:
        """Results that carry message text stay in memory (and runtime.json) only."""
        results = {cid: r for cid, r in self.results.items() if cid not in self._text_results}
        self._write_json("mailbox.json", {"processed": self.processed, "results": results})

    def _mailbox_payload(self) -> dict[str, Any]:
        return {"processed": self.processed, "results": self.results}

    def _drop_text_results(self) -> None:
        """After a delete, no result may still show what was deleted."""
        for cid in list(self._text_results):
            self.results.pop(cid, None)
            self._result_at.pop(cid, None)
        self._text_results.clear()

    # ---------------------------------------------------------------- runtime.json

    def runtime_payload(self) -> dict[str, Any]:
        views = self.views
        return {
            "version": __version__,
            "updated_at": self._clock(),
            "problems": self.problems,
            "manager": dict(self.manager_info),
            "connection": {**self.connection, "token_in_config": self.token_in_config},
            "channels": views["channels"],
            "totals": views["totals"],
            "suppressed": views["suppressed"],
            "gap": views["gap"],
            "mailbox": self._mailbox_payload(),
        }

    def _trim_results(self, now: float) -> None:
        """Keep mailbox results few, small and recent: runtime.json is rewritten every
        heartbeat. Text results go after TEXT_RESULT_TTL_S; then, oldest first: past
        MAILBOX_RESULTS_KEPT, past MAILBOX_RESULTS_MAX_BYTES in total, or older than
        MAILBOX_RESULT_TTL_S."""
        def drop(cid: str) -> None:
            del self.results[cid]
            self._result_at.pop(cid, None)
            self._text_results.discard(cid)
        for cid in list(self._text_results):
            if cid not in self.results:
                self._text_results.discard(cid)
            elif now - self._result_at.get(cid, now) > C.TEXT_RESULT_TTL_S:
                drop(cid)
        while self.results and now - self._result_at.get(next(iter(self.results)), now) \
                > C.MAILBOX_RESULT_TTL_S:
            drop(next(iter(self.results)))
        while len(self.results) > C.MAILBOX_RESULTS_KEPT:
            drop(next(iter(self.results)))
        while self.results and len(json.dumps(self.results)) > C.MAILBOX_RESULTS_MAX_BYTES:
            drop(next(iter(self.results)))

    def write_runtime(self) -> None:
        self._trim_results(self._clock())
        self._write_json("runtime.json", self.runtime_payload())

    def _write_json(self, name: str, payload: dict[str, Any]) -> None:
        """Atomic: write a temp file in the same directory, then rename it over the target, so
        a reader (the UI, a crash, a power cut) sees the old file or the new one, never half."""
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=self.data_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.data_dir / name)
        except OSError as exc:
            logger.error("could not write %s: %s", name, exc.strerror or type(exc).__name__)
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


# ---------------------------------------------------------------------- arg validation

def _channel_arg(value: Any) -> str:
    if type(value) is not str or not mk_channels.HASHTAG_RE.fullmatch(value):
        raise ArchiveError("channel must be # and 1-31 of A-Z, a-z, 0-9, _ or -")
    return value


def _days_arg(value: Any, name: str) -> None:
    low, high = C.RETENTION_DAYS_RANGE
    if not (type(value) is int and low <= value <= high):
        raise ArchiveError("%s must be a whole number from %d to %d" % (name, low, high))


def _sender_arg(value: Any, name: str) -> str:
    """A sender as stored: sanitised, at most SENDER_MAX. "" when absent or empty."""
    if value is None:
        return ""
    if not (isinstance(value, str) and len(value) <= C.SENDER_MAX):
        raise ArchiveError("%s must be at most %d characters" % (name, C.SENDER_MAX))
    return sanitize.clean_name(value, C.SENDER_MAX)


def _time_arg(value: Any, name: str) -> Optional[float]:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ArchiveError("%s must be a timestamp" % name)
    return float(value)


def _filter_args(args: dict[str, Any], now: float) -> dict[str, Any]:
    """A13: q <= 64, sender exact (<= 32), the time range clamped to [0, now + 1 day]."""
    q = args.get("q", "")
    if not (isinstance(q, str) and len(q) <= C.QUERY_MAX):
        raise ArchiveError("q must be at most %d characters" % C.QUERY_MAX)
    sender = _sender_arg(args.get("sender"), "sender")
    since, until = _time_arg(args.get("since"), "since"), _time_arg(args.get("until"), "until")
    high = now + C.DAY_S
    if since is not None:
        since = min(max(since, 0.0), high)
    if until is not None:
        until = min(max(until, 0.0), high)
    return {"q": q, "sender": sender, "since": since, "until": until}


def _page_args(args: dict[str, Any]) -> tuple[int, int]:
    """R12: whole numbers, clamped: offset 0-OFFSET_MAX, limit 1-200."""
    offset = args.get("offset", 0)
    limit = args.get("limit", C.PAGE_LIMIT_DEFAULT)
    for name, value in (("offset", offset), ("limit", limit)):
        if type(value) is not int:
            raise ArchiveError("%s must be a whole number" % name)
    return min(max(offset, 0), C.OFFSET_MAX), min(max(limit, 1), C.PAGE_LIMIT_MAX)


def _ok(result: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "result": result}


def _error(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


def _size(obj: Any) -> int:
    return len(json.dumps(obj).encode("utf-8"))


def _ok_capped(result: dict[str, Any], key: str) -> dict[str, Any]:
    """{"ok": true, "result"} of at most RESULT_MAX_BYTES (R12): when larger, the list under
    ``key`` is cut short and the result gets ``"truncated": true``."""
    entry = _ok(result)
    if _size(entry) <= C.RESULT_MAX_BYTES:
        return entry
    kept: list[Any] = []
    size = _size(_ok({**result, key: [], "truncated": True}))
    for item in result[key]:
        size += _size(item) + 2  # the ", " separator
        if size > C.RESULT_MAX_BYTES:
            break
        kept.append(item)
    return _ok({**result, key: kept, "truncated": True})
