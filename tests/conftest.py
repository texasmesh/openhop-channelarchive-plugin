import hashlib
import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from openhop_core.protocol.crypto import CryptoUtils
from openhop_core.protocol.identity import LocalIdentity
from openhop_core.protocol.packet_builder import PacketBuilder

from channelarchive.constants import PLUGIN_ID

from openhop_fake import FakeOpenHop


@pytest.fixture
def openhop(tmp_path):
    """A fake plugin manager with this plugin registered; ``openhop.data`` is its data dir."""
    with FakeOpenHop(tmp_path / "state") as fake:
        fake.data = fake.add_plugin(PLUGIN_ID)
        yield fake


# ---------------------------------------------------------------------- real GRP_TXT payloads

def secret_for(channel: str) -> bytes:
    """sha256("#name")[:16], computed here independently of meshkit."""
    return hashlib.sha256(channel.encode("ascii")).digest()[:16]


def _hash_byte(secret: bytes) -> int:
    return hashlib.sha256(secret).digest()[0]


_IDENTITY = LocalIdentity()
_ids = itertools.count(1)


def grp_payload(secret: bytes, sender: str, text: str, ts: int) -> bytes:
    """Through openhop_core's PacketBuilder, as a node sending to the channel would (as
    meshkit's tests/vectors/make_group_text.py)."""
    channels = [{"name": "c", "secret": secret}]
    packet = PacketBuilder.create_group_datagram("c", _IDENTITY, text, sender, channels,
                                                 timestamp=ts)
    return bytes(packet.get_payload())


def raw_payload(secret: bytes, body: bytes, ts: int) -> bytes:
    """Any plaintext body, encrypted as openhop_core and the firmware do."""
    key = secret.ljust(32, b"\x00")
    plain = ts.to_bytes(4, "little") + bytes([0]) + body
    return bytes([_hash_byte(secret)]) + CryptoUtils.encrypt_then_mac(key[:16], key, plain)


def packet(channel, sender="alice", text="hello", *, heard, sent=None, body=None,
           packet_hash=None, path=None, secret=None):
    """An openHop packets row (as /api/filtered_packets returns it) carrying a real GRP_TXT
    payload for ``channel`` (a "#name", or pass ``secret`` for a private channel)."""
    secret = secret or secret_for(channel)
    ts = int(sent if sent is not None else heard)
    payload = raw_payload(secret, body, ts) if body is not None else \
        grp_payload(secret, sender, text, ts)
    n = next(_ids)
    return {"id": n, "timestamp": float(heard), "type": 5, "route": 1,
            "payload": payload.hex().upper(),
            "packet_hash": packet_hash or hashlib.sha256(b"%d" % n).hexdigest()[:16].upper(),
            "original_path": json.dumps(path) if path else None, "rssi": -90, "snr": 5.0}


# ---------------------------------------------------------------------- fake openHop HTTP API

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep the test output quiet
        pass

    def do_GET(self):
        server = self.server
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        with server.lock:
            server.inflight += 1
            server.max_inflight = max(server.max_inflight, server.inflight)
            server.requests.append({"path": parts.path, "query": query,
                                    "headers": {k.lower(): v for k, v in self.headers.items()}})
        try:
            self._answer(server, parts.path, query)
        finally:
            with server.lock:
                server.inflight -= 1

    def _answer(self, server, path, query):
        if server.delay:
            server.release.wait(server.delay)
        hang = server.hang.get(path)
        if hang:
            server.release.wait(hang)  # a hanging openHop; release frees it
        if server.status != 200:
            return self._send(server.status, {"error": "Unauthorized"})
        if path == "/api/stats":  # openHop: no envelope
            return self._send(200, {"version": "1.1.5", "uptime_seconds": 42,
                                    "site_name": server.site_name})
        if path == "/api/filtered_packets":
            return self._send(200, {"success": True, "data": server.filtered(query)})
        self._send(404, {"success": False, "error": "not found"})

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeOpenHopHTTP(ThreadingHTTPServer):
    """openHop's HTTP API on 127.0.0.1, as far as Channel Archive uses it.

    /api/filtered_packets is openHop's get_filtered_packets exactly (sqlite_handler.py):
    ``WHERE type = ? AND timestamp >= ? AND timestamp <= ? ORDER BY timestamp DESC
    LIMIT ?``, inside ``{"success": true, "data": rows}``. Test hooks: ``packets`` (rows),
    ``site_name``, ``status`` (answer every request with it, e.g. 401), ``hang`` (path ->
    seconds to stall until ``release`` is set), ``delay`` (seconds every request takes),
    ``requests`` (path, query and lowercase headers), ``max_inflight``."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests: list[dict] = []
        self.packets: list[dict] = []
        self.site_name = "Oink Hill"
        self.status = 200
        self.hang: dict[str, float] = {}
        self.delay = 0.0
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.inflight = self.max_inflight = 0
        self.thread = threading.Thread(target=self.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)

    def filtered(self, q: dict) -> list[dict]:
        rows = list(self.packets)
        if "type" in q:
            rows = [r for r in rows if r["type"] == int(q["type"])]
        if "start_timestamp" in q:
            rows = [r for r in rows if r["timestamp"] >= float(q["start_timestamp"])]
        if "end_timestamp" in q:
            rows = [r for r in rows if r["timestamp"] <= float(q["end_timestamp"])]
        rows.sort(key=lambda r: r["timestamp"], reverse=True)
        return rows[:int(q.get("limit", 1000))]

    def handle_error(self, request, client_address):
        pass  # a client that gave up mid-response is expected

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d" % self.server_address[1]

    def paths(self) -> list[str]:
        return [r["path"] for r in self.requests]


@pytest.fixture
def openhop_http():
    """A fake openHop HTTP API; ``openhop_http.url`` goes in config.json's openhop_url."""
    server = FakeOpenHopHTTP()
    server.thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
