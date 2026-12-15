"""Names and limits. See docs/DESIGN.md (Revision 1 and Contracts 1.0)."""

import re

PLUGIN_ID = "channelarchive"          # must equal openhop-plugin.json "id"
DISPLAY_NAME = "Channel Archive"

CONFIG_POLL_S = 2.0
RUNTIME_HEARTBEAT_S = 5.0
CMD_MAX_AGE_S, CMD_MAX_FUTURE_S = 600.0, 120.0
MAILBOX_RESULTS_KEPT, MAILBOX_PROCESSED_KEPT = 50, 200
CMD_ID_RE = re.compile(r"^c-([0-9]{13})-[a-z0-9]{1,16}$")

# runtime.json is rewritten every heartbeat (SD cards on a Pi): keep mailbox results small
# and short-lived. The page reads a result within seconds of it appearing. Results that
# carry message text (search) or deletion selectors (audit) live shorter still, are dropped
# as soon as anything is deleted, and are never written to mailbox.json.
MAILBOX_RESULTS_MAX_BYTES = 512 * 1024
MAILBOX_RESULT_TTL_S = 300.0
TEXT_RESULT_TTL_S = 60.0
RESULT_MAX_BYTES = 256 * 1024

# ---- openHop connection (Mesh Lens R2-R5, A16-A18) ----
DEFAULT_OPENHOP_URL = "http://127.0.0.1:8000"
POLL_SECONDS_DEFAULT, POLL_SECONDS_RANGE = 15, (10, 120)
REFRESH_MIN_S = 10.0
BACKOFF_MAX_S = 300.0                                    # A18: errors back off up to 5 min
TOKEN_NAME_PREFIX = "Channel Archive plugin (channelarchive)"   # A17: + " <YYYY-MM-DD>"
STATS_PATH = "/api/stats"
FILTERED_PACKETS_PATH = "/api/filtered_packets"
ALLOWED_GET_PATHS = (FILTERED_PACKETS_PATH, STATS_PATH)  # A16, exactly
PACKETS_LIMIT = 1000                                     # A16: limit <= 1000
LIVE_MAX_PAGES = 50          # more than 50 000 GRP_TXT packets since the cursor: a gap (A7)
GAP_RESUME_S = 60.0          # after a gap, polling restarts this far back from now
MANAGER_CHECK_S = 30.0

# ---- backfill (A4, A18) ----
BACKFILL_PAUSE_S = 1.0
BACKFILL_MAX_FAILURES = 5

# ---- archive (A2, A5, A7, A13) ----
STORE_FILE = "archive.db"
RETENTION_DAYS_DEFAULT, RETENTION_DAYS_RANGE = 7, (1, 31)
SENDER_MAX = 32
TEXT_MAX = 256
CHANNEL_ROWS_MAX = 200_000
TOTAL_ROWS_MAX = 1_000_000
TOMBSTONE_KEEP_DAYS = AUDIT_KEEP_DAYS = 400
PRUNE_EVERY_S = 3600.0
QUERY_MAX = 64
PAGE_LIMIT_DEFAULT, PAGE_LIMIT_MAX = 50, 200
OFFSET_MAX = 10_000_000
EXPORT_ROWS_MAX = 10_000
SUPPRESSED_RUNTIME_MAX = 1000
DAY_S = 86400.0

# The Public channel, archived by this exact name. Its key is MeshCore's fixed, published
# one (store.PUBLIC_SECRET), not derived from the name. "#public" is a hashtag channel.
PUBLIC_CHANNEL = "Public"
