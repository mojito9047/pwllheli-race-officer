"""The club API: what the tracker gateway knows, asked for by this app.

A club's own trackers report to a gateway on a server the club does not run.
Until now the gateway pushed positions here and that was all. Everything else a
tracker says stopped at the gateway: its battery and mode, whether it is on its
charger, and above all its own claims of a start, a mark and a finish.

This module is the calling side of the club API, slice 1. The contract is the
tracker repository's docs/CLUB-API.md; its example replies are copied into
tests/fixtures/club_api/ and the tests drive this module from them. The app
always calls and the gateway never does, because the hut is behind an
outbound-only tunnel. It keeps:

  * a long-poll on the gateway's feed, storing each claim, status and charger
    change once however often it is delivered,
  * the gateway's summary of each tracker, fetched once a minute,
  * a cursor saying how far the feed has been read, moved on only after the
    items it covers are safely stored,
  * the difference between this PC's clock and the gateway's.

It also asks the gateway to make one tracker flash its light ("identify").

Slice 2 added positions and history. Slice 3, courses published from a race
and finishes recorded from the trackers' claims, is core.gatewaycourses, which
is built on this module; the worker below calls its steps between its own.

Its store is a SQLite file of its own (data/gateway_feed.db), like the power
history's, so that the feed can be written to without holding the race database.
Only trackers added here as gateway trackers are stored or acted on, for the
reason the push endpoint holds to: the gateway's word is not enough to write
against a tracker this club has not said is its own.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import appstate, horn
from core import db as core_db
from core import track
from core.eventlog import log_event

API_PREFIX = "/club/v1"

# Plain http is allowed only to a gateway on this PC. Anywhere else the token
# would cross a network in the clear.
LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")

FEED_WAIT_S = 25                 # the longest the gateway will hold a feed call open
FEED_TIMEOUT_MARGIN_S = 10.0     # and how much longer this side waits before giving up
CALL_TIMEOUT_S = 8.0             # every call that is not held open
FLEET_EVERY_S = 60.0
IDLE_S = 5.0                     # how often the worker looks at the settings while it has nothing to do
BACKOFF_FIRST_S = 5.0            # the wait after a failed call, doubling
BACKOFF_MAX_S = 300.0            # to five minutes
# A cursor the gateway refuses is forgotten and the feed read again at once.
# Twice within this long is a gateway that is not making sense, and it is then
# left alone as after any other failure.
RESET_AGAIN_S = 300.0
# A gateway that answers a feed call at once with nothing, instead of holding it
# open, would otherwise be called in a tight loop.
EMPTY_PAUSE_S = 1.0

# A reply that took longer than this says nothing useful about the clocks: half
# the round trip is the allowance for the journey, and a feed call that was held
# open for 25 seconds spent that time waiting, not travelling.
CLOCK_MAX_ROUND_TRIP_S = 2.0
CLOCK_WARN_S = 1.0
# The gateway stamps its replies to the whole second, so one reply can be half a
# second out either way. The last few are kept and the one nearest to agreement
# is believed: a warning that came and went with each reply would be ignored.
CLOCK_READINGS_KEPT = 5

# What the gateway says in words is shown to a race officer and, in a flash
# message, carried in the session cookie. It is a stranger's text: one line of
# it, and not a long one.
SAID_MAX_CHARS = 200

# Something the race officer was told about the feed is shown for a day.
NOTICE_KEPT_S = 24 * 3600.0

# What is stored of a tracker's health is believed only while the feed is being
# read. Older than this, the page goes back to the tracker's newest position.
HEALTH_MAX_AGE_S = 300.0

IDENTIFY_DEFAULT_S = 120
# How far back a tracker's history is fetched when it is first added here.
# Before that, the push and the feed both set its positions aside, and this is
# what gets them back. A week covers a tracker switched on and tried out ashore
# for some days before anyone added it; older than that is not worth the call.
BACKFILL_DAYS = 7
HISTORY_FIXES_LIMIT = 5000       # the most the gateway gives in one history call
HISTORY_CLAIMS_LIMIT = 500
BACKFILL_RETRY_S = 60.0          # the wait after a history call that failed
IDENTIFY_MAX_S = 600

# How often each kind of tracker sends, for deciding that one has gone silent:
# three sending intervals with nothing heard.
SEND_INTERVAL_RACE_S = 30.0
SEND_INTERVAL_STANDBY_S = 300.0
SEND_INTERVAL_SATELLITE_S = 600.0
SILENT_AFTER_INTERVALS = 3

# The tracker's own numbers. The gateway sends a name beside each, but the number
# is what the tracker said, so the number decides what is shown.
KIND_START, KIND_MARK, KIND_FINISH, KIND_LINE = 1, 2, 3, 4
KIND_NAMES = {KIND_START: "start", KIND_MARK: "mark", KIND_FINISH: "finish", KIND_LINE: "line"}
METHOD_INFERRED, METHOD_EARLY = 5, 6
METHOD_NAMES = {0: "line", 1: "radius", 2: "gate", 3: "depart", 4: "via",
                METHOD_INFERRED: "inferred", METHOD_EARLY: "early"}
LINK_TEXT = {"cell": "phone signal", "sat": "satellite"}
LTE_MODE_SATELLITE = 14          # what a tracker on satellite reports as its radio mode

STOP_UNAUTHORIZED = "unauthorized"
STOP_NOT_FOUND = "not_found"
STOP_INSTALLATION = "installation_mismatch"


# ---------------------------------------------------------------------------
# Settings and the address rule
# ---------------------------------------------------------------------------
def feed_config() -> Dict[str, str]:
    """The gateway's address and this club's token, resolved like the other
    hardware settings."""
    cfg = horn.hardware_config()
    url = str(cfg.get("gateway_api_url", "") or "").strip().rstrip("/")
    # The address is the gateway's. Somebody who pastes the whole of the API's
    # address has told us the same thing.
    if url.lower().endswith(API_PREFIX):
        url = url[:-len(API_PREFIX)].rstrip("/")
    return {"url": url, "token": str(cfg.get("gateway_api_token", "") or "").strip()}


def feed_configured(cfg: Optional[Dict[str, str]] = None) -> bool:
    """True when there is a gateway to call. Most clubs have none."""
    cfg = cfg or feed_config()
    return bool(cfg["url"] and cfg["token"])


def address_refusal(cfg: Dict[str, str]) -> Optional[str]:
    """Why this address will not be called, or None when it may be.

    https anywhere. Plain http only to this PC, which is how a gateway running
    beside the app is reached. Anything else would send the club's token where
    it can be read on the way.
    """
    url = cfg.get("url", "")
    for field, value in (("address", url), ("token", cfg.get("token", ""))):
        for ch in str(value):
            # Request lines and headers are latin-1. Say which character, rather
            # than leave urllib to raise a UnicodeEncodeError nobody can read.
            if ord(ch) > 255 or ch in "\r\n":
                return f"The gateway {field} has a character that cannot be sent ({ch!r})."
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "The gateway address cannot be read as a web address."
    scheme = (parts.scheme or "").lower()
    if scheme not in ("https", "http") or not host:
        return "The gateway address must start with https://."
    if scheme == "http" and host not in LOCAL_HOSTS:
        return (f"The gateway address uses plain http, which is allowed only for a gateway on this PC "
                f"(127.0.0.1, ::1 or localhost). Use https for {host}.")
    return None


# ---------------------------------------------------------------------------
# The installation id
# ---------------------------------------------------------------------------
INSTALLATION_ID_FILE = "installation_id.txt"
# What the gateway accepts as an id. Ours is 32 hex digits, but one written by
# hand to the gateway's rule is as good.
_INSTALLATION_ID_SHAPE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_INSTALLATION_LOCK = threading.Lock()
# The id once read, and the file it was read from. Held so that a file that
# cannot be read for a moment (a virus scanner, a backup program) never costs
# the installation its name.
_INSTALLATION_HELD: Optional[Tuple[Path, str]] = None


def installation_id_path() -> Path:
    """Where this installation's id is kept: data/installation_id.txt.

    In data/ because an upgrade carries the data folder to the new version and
    nothing else. Kept in runtime/, every release would have presented a new id
    and been refused by the gateway. It must still never travel in a backup: a
    hut backup opened on a development PC must not present itself as the hut.
    So core.backup leaves this one file out of every backup and never restores
    over it (core.backup.NEVER_IN_A_BACKUP).

    Resolved when called, because the tests point appstate.DATA_DIR at a
    sandbox.
    """
    return Path(appstate.DATA_DIR) / INSTALLATION_ID_FILE


def forget_installation_id() -> None:
    """Drop the id held in memory, as a restart does. The file is untouched."""
    global _INSTALLATION_HELD
    with _INSTALLATION_LOCK:
        _INSTALLATION_HELD = None


def installation_id() -> str:
    """This installation's id, made the first time it is needed.

    A new one is made only when there is no file, or the file holds nothing
    that could be an id. A file that is there and cannot be read raises
    instead: the gateway answers only the id it knows, so a new id made
    because of a passing fault would lock the hut out until the gateway's
    operator released it.
    """
    global _INSTALLATION_HELD
    with _INSTALLATION_LOCK:
        path = installation_id_path()
        if _INSTALLATION_HELD is not None and _INSTALLATION_HELD[0] == path:
            return _INSTALLATION_HELD[1]
        try:
            held = path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            held = ""
        except UnicodeDecodeError:
            held = ""               # not text at all: nothing that could be an id
        if not _INSTALLATION_ID_SHAPE.match(held):
            held = uuid.uuid4().hex
            path.parent.mkdir(parents=True, exist_ok=True)
            # Written beside and moved into place, so that a PC switched off at
            # the wrong moment leaves either no id or a whole one, never half.
            staged = path.with_name(path.name + ".new")
            staged.write_text(held + "\n", encoding="ascii")
            os.replace(staged, path)
        _INSTALLATION_HELD = (path, held)
        return held


# ---------------------------------------------------------------------------
# The store: data/gateway_feed.db
# ---------------------------------------------------------------------------
GATEWAY_FEED_DB_PATH = appstate.DATA_DIR / "gateway_feed.db"
GATEWAY_FEED_DB_INIT_LOCK = threading.Lock()
GATEWAY_FEED_DB_INITIALIZED = False


def get_feed_db() -> sqlite3.Connection:
    """Open the gateway feed's own database with row access."""
    conn = sqlite3.connect(GATEWAY_FEED_DB_PATH, timeout=core_db.busy_timeout_seconds())
    conn.row_factory = sqlite3.Row
    return conn


@contextlib.contextmanager
def _feed_db():
    """A connection that is closed when done. sqlite3's own ``with`` only ends
    the transaction, and Windows will not replace a file a restore is writing
    over while a handle on it is still open."""
    init_feed_db()
    conn = get_feed_db()
    try:
        yield conn
    finally:
        conn.close()


def init_feed_db() -> None:
    """Create the feed's tables once per process (own guard, own database)."""
    global GATEWAY_FEED_DB_INITIALIZED
    if GATEWAY_FEED_DB_INITIALIZED and GATEWAY_FEED_DB_PATH.exists():
        return
    with GATEWAY_FEED_DB_INIT_LOCK:
        if GATEWAY_FEED_DB_INITIALIZED and GATEWAY_FEED_DB_PATH.exists():
            return
        GATEWAY_FEED_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = get_feed_db()
        try:
            # One row. How far the feed has been read, and of which gateway: a
            # cursor means nothing to any gateway but the one that issued it.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS feed_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    address TEXT,
                    epoch TEXT,
                    cursor TEXT,
                    last_ok_utc TEXT,
                    last_error TEXT,
                    last_error_utc TEXT,
                    notice TEXT,
                    notice_utc TEXT
                )
                """
            )
            # What the trackers have claimed. The time is kept as whole
            # milliseconds so that the same claim delivered twice compares equal;
            # every other time in the app is cut to the second, and this table is
            # where the rest of it is kept.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracker_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit TEXT NOT NULL,
                    kind INTEGER NOT NULL,
                    kind_name TEXT,
                    method INTEGER,
                    method_name TEXT,
                    mark_index INTEGER,
                    mark_code TEXT,
                    mark_dist_m REAL,
                    course_id INTEGER,
                    revision INTEGER,
                    race_ref TEXT,
                    grp TEXT,
                    t_ms INTEGER NOT NULL,
                    lat REAL,
                    lon REAL,
                    sog_kn REAL,
                    cog_deg REAL,
                    seg_gap_ms INTEGER,
                    start_utc TEXT,
                    start_signalled_utc TEXT,
                    link TEXT,
                    received_utc TEXT,
                    conflicts TEXT,
                    claim_id INTEGER,
                    epoch TEXT,
                    first_seen TEXT
                )
                """
            )
            # The contract's key for a claim. The gateway's own row ids cannot be
            # used: they come back with a restored gateway and mean other claims.
            # IFNULL because SQLite counts every NULL in a unique index as
            # different from every other, which would let a claim with no course
            # number be stored again at each delivery.
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS tracker_events_once ON tracker_events
                    (unit, IFNULL(course_id, -1), IFNULL(revision, -1), kind, IFNULL(mark_index, -1), t_ms)
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS tracker_events_by_time ON tracker_events (t_ms)")
            # The latest each tracker has said about itself. One row a tracker:
            # the page wants what is true now, and the gateway keeps the history.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracker_status (
                    unit TEXT PRIMARY KEY,
                    t_utc TEXT,
                    t_ms INTEGER,
                    received_utc TEXT,
                    link TEXT,
                    mode TEXT,
                    battery_pct REAL,
                    battery_mv INTEGER,
                    gps_fix INTEGER,
                    firmware TEXT,
                    rsrp_dbm INTEGER,
                    lte_mode INTEGER,
                    plmn INTEGER,
                    unsent INTEGER,
                    course_id INTEGER,
                    revision INTEGER,
                    next_mark INTEGER,
                    charger_on INTEGER,
                    charging INTEGER,
                    full_t_utc TEXT,
                    full_t_ms INTEGER,
                    updated_at REAL
                )
                """
            )
            # A store made before the full status kept its own time.
            if "full_t_ms" not in {r["name"] for r in conn.execute("PRAGMA table_info(tracker_status)")}:
                conn.execute("ALTER TABLE tracker_status ADD COLUMN full_t_ms INTEGER")
                conn.execute("UPDATE tracker_status SET full_t_ms = t_ms WHERE full_t_utc IS NOT NULL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracker_chargers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit TEXT NOT NULL,
                    gateway_id INTEGER,
                    is_on INTEGER NOT NULL,
                    changed_utc TEXT,
                    changed_ms INTEGER NOT NULL,
                    off_for_s REAL,
                    charging INTEGER,
                    battery_pct REAL,
                    missed INTEGER,
                    received_utc TEXT,
                    first_seen TEXT,
                    UNIQUE (unit, changed_ms, is_on)
                )
                """
            )
            # The gateway's own summary of each tracker, as it sent it. Kept whole
            # so that a field the gateway adds later is there to be read.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracker_fleet (
                    unit TEXT PRIMARY KEY,
                    fleet_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            # The last time each tracker's saved track was all in. A finish is
            # worked out again then, from the whole of it.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracker_track_in (
                    unit TEXT PRIMARY KEY,
                    through_utc TEXT,
                    unsent INTEGER,
                    course_id INTEGER,
                    received_utc TEXT,
                    received_ms INTEGER,
                    updated_at REAL
                )
                """
            )
            # Trackers whose history is to be fetched, and how far each has got.
            # Kept in the store, not in memory, so a restart part way through a
            # long one carries on rather than starting again or forgetting it.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS backfill_wanted (
                    unit TEXT PRIMARY KEY,
                    from_s INTEGER NOT NULL,
                    fixes_from TEXT,
                    claims_from TEXT,
                    fixes_done INTEGER NOT NULL DEFAULT 0,
                    claims_done INTEGER NOT NULL DEFAULT 0,
                    asked_at REAL NOT NULL
                )
                """
            )
            # Slice 3: the course each race publishes to its trackers
            # (core.gatewaycourses). One row a race, by its reference rather than
            # its id: a backup restored onto a database whose ids were re-used
            # gives the same id to another race, never the same reference.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS race_publish (
                    race_ref TEXT PRIMARY KEY,
                    race_id INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'live',
                    doc_hash TEXT,
                    gateway_hash TEXT,
                    doc_json TEXT,
                    meta_json TEXT,
                    reply_json TEXT,
                    warnings TEXT,
                    accepted_at REAL,
                    held_sent_at REAL,
                    republish INTEGER NOT NULL DEFAULT 0,
                    refused_hash TEXT,
                    refusal TEXT,
                    refusal_fields TEXT,
                    refused_at REAL,
                    error TEXT,
                    next_try_at REAL NOT NULL DEFAULT 0,
                    backoff_s REAL NOT NULL DEFAULT 0,
                    deleted_reason TEXT,
                    deleted_at REAL,
                    deleted_start TEXT,
                    deleted_reply TEXT
                )
                """
            )
            # Every course number and revision the gateway gave a race's start
            # groups, with when each came into force. A claim is judged against
            # this: a number given for that group counts, an older revision of it
            # is a doubt, and any other number is evidence only.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS race_courses (
                    race_ref TEXT NOT NULL,
                    grp TEXT NOT NULL,
                    course_id INTEGER NOT NULL,
                    revision INTEGER NOT NULL,
                    state TEXT,
                    change TEXT,
                    in_force_from_utc TEXT,
                    start_utc TEXT,
                    reason TEXT,
                    recorded_at REAL,
                    UNIQUE (race_ref, grp, course_id, revision)
                )
                """
            )
            # What the last accepted document's reply said about each tracker:
            # whether it holds the course yet, and on which link it was heard.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS race_course_units (
                    race_ref TEXT NOT NULL,
                    unit TEXT NOT NULL,
                    grp TEXT,
                    taken INTEGER,
                    holds_course_id INTEGER,
                    holds_revision INTEGER,
                    holds_age_s REAL,
                    link TEXT,
                    heard_age_s REAL,
                    taken_from TEXT,
                    recorded_at REAL,
                    PRIMARY KEY (race_ref, unit)
                )
                """
            )
            # The first message from a tracker showing it holds a course, once
            # for each number and revision, as the gateway sends it.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS course_taken (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit TEXT NOT NULL,
                    course_id INTEGER NOT NULL,
                    revision INTEGER NOT NULL,
                    race_ref TEXT,
                    grp TEXT,
                    taken_utc TEXT,
                    taken_ms INTEGER,
                    seen_in TEXT,
                    link TEXT,
                    received_utc TEXT,
                    first_seen TEXT,
                    UNIQUE (unit, course_id, revision)
                )
                """
            )
            # What became of each entry's finish claim, and the reasons it is to
            # be checked. Worked out again whenever anything it rests on may have
            # changed, so a row is the latest verdict, not a log.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS finish_claims (
                    race_ref TEXT NOT NULL,
                    entry_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    race_id INTEGER NOT NULL,
                    unit TEXT,
                    event_id INTEGER,
                    t_ms INTEGER,
                    outcome TEXT,
                    note TEXT,
                    reasons TEXT,
                    updated_at REAL,
                    PRIMARY KEY (race_ref, entry_id, role)
                )
                """
            )
            # Which entry each tracker stood for in each course number and
            # revision the gateway accepted. A claim is tied to its boat through
            # this, not through whichever boat carries the tracker today: a
            # tracker moved to another boat after a race must not carry that
            # race's finish over to the new boat.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS course_units_map (
                    race_ref TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    grp TEXT NOT NULL,
                    course_id INTEGER NOT NULL,
                    revision INTEGER NOT NULL,
                    unit TEXT NOT NULL,
                    entry_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    UNIQUE (race_ref, course_id, revision, unit)
                )
                """
            )
            # The same, with the time each pairing came into force. A tracker
            # moved from one boat to another within a race changes neither the
            # course number nor its revision, so a pairing alone cannot say which
            # boat a claim on that course was made aboard: the claim's own time
            # does. Replaces course_units_map, which is left as it was.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS course_units_held (
                    race_ref TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    grp TEXT NOT NULL,
                    course_id INTEGER NOT NULL,
                    revision INTEGER NOT NULL,
                    unit TEXT NOT NULL,
                    entry_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    in_force_ms INTEGER NOT NULL,
                    PRIMARY KEY (race_ref, generation, course_id, revision, unit, in_force_ms)
                )
                """
            )
            # A general recall, as first seen: the start it recalled and that
            # start's time then. Kept so that it is not worked out again from a
            # start plan the race officer has since edited.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS race_recalls (
                    race_ref TEXT NOT NULL,
                    event_id INTEGER NOT NULL,
                    start_index INTEGER,
                    start_time TEXT,
                    PRIMARY KEY (race_ref, event_id)
                )
                """
            )
            # Added after the tables above were first made (all additive).
            for table, column, definition in (
                    # Each sailing of a race sheet: begun again by a document
                    # sent after the gateway was told the race was over.
                    ("race_publish", "generation", "INTEGER NOT NULL DEFAULT 0"),
                    ("race_courses", "generation", "INTEGER NOT NULL DEFAULT 0"),
                    # What a finish claim's verdict was worked out from, so it is
                    # worked out again only when that changes.
                    ("finish_claims", "inputs", "TEXT"),
                    # Which of the race's trackers a later race took, and why,
                    # for its page.
                    ("race_publish", "taken_note", "TEXT"),
                    # The document the race officer chose to send anyway after
                    # the gateway refused it for marks changed after the start.
                    ("race_publish", "force_hash", "TEXT")):
                if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            conn.execute("INSERT OR IGNORE INTO feed_state (id) VALUES (1)")
            conn.commit()
        finally:
            conn.close()
        GATEWAY_FEED_DB_INITIALIZED = True


# ---------------------------------------------------------------------------
# Small readers of what a stranger's server might send
# ---------------------------------------------------------------------------
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _utc_ms(value: Any) -> Optional[int]:
    """An ISO 8601 time as whole milliseconds since 1970, UTC. None if unreadable.

    Worked in whole numbers. Through a float, 12:41:07.482 can come back a
    millisecond out, and the millisecond is part of what makes a claim the same
    claim the second time it arrives.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    try:
        return (when - _EPOCH) // timedelta(milliseconds=1)
    except OverflowError:
        return None


def _iso_utc(epoch_s: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if epoch_s is None else epoch_s,
                                  tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The largest whole number SQLite holds. A larger one cannot be bound to a
# statement at all.
_INT_MAX = 2 ** 63 - 1


def _float(value: Any) -> Optional[float]:
    """A number, or None for anything that is not one this app can hold.

    OverflowError is caught with the rest: JSON has no limit on a number's
    size, and float() of a whole number of four hundred digits raises it. Left
    to escape, one such item would fail its batch, the batch would never be
    committed, and the same batch would be sent and fail for ever.
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _int(value: Any) -> Optional[int]:
    """A whole number SQLite can hold, or None."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if abs(value) <= _INT_MAX else None
    number = _float(value)
    if number is None or abs(number) > _INT_MAX:
        return None
    return int(number)


def _flag(value: Any) -> Optional[int]:
    return None if value is None else (1 if value else 0)


def _one_line(value: Any, limit: int = SAID_MAX_CHARS) -> str:
    """Text from the gateway made fit to show: one line, nothing unprintable,
    and cut to ``limit`` characters."""
    text = " ".join(str(value if value is not None else "").split())
    text = "".join(ch for ch in text if ch.isprintable())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _text(value: Any) -> Optional[str]:
    """A text field of an item, kept to one line of a sensible length. Every
    one of them is shown on a page sooner or later."""
    return None if value is None else _one_line(value)


# ---------------------------------------------------------------------------
# Calling the gateway
# ---------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is answered as the error it is. urllib would otherwise follow
    it and send the club's token to wherever it pointed, plain http included,
    which is the thing the address rule is there to prevent."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _make_opener(local: bool) -> urllib.request.OpenerDirector:
    """An opener that follows no redirect, and for a gateway on this PC uses
    no proxy.

    urllib hands a request to the system's proxy unless told otherwise, and a
    call to http://127.0.0.1 is plain http: the proxy would be given the club's
    token in the clear, and would then call its own 127.0.0.1, not this one.
    The system proxy is kept for a gateway elsewhere, since a club may need
    one to reach the internet at all, and that call is https.
    """
    handlers: List[Any] = [_NoRedirect]
    if local:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


_OPENER = _make_opener(local=False)
_LOCAL_OPENER = _make_opener(local=True)

# The most that is read of one reply. A feed reply stops at about 1 MiB by the
# contract; this is room for that and no more than a stranger should be given.
REPLY_MAX_BYTES = 8 * 1024 * 1024


def _open(request: urllib.request.Request, timeout: float) -> Any:
    host = (urllib.parse.urlsplit(request.full_url).hostname or "").lower()
    return (_LOCAL_OPENER if host in LOCAL_HOSTS else _OPENER).open(request, timeout=timeout)


class Reply:
    """One answer from the gateway: its status, its JSON, and when it was asked
    for and arrived by this PC's clock."""

    def __init__(self, status: int, body: Dict[str, Any], headers: Any, sent_at: float, received_at: float):
        self.status = status
        self.body = body
        self.headers = headers
        self.sent_at = sent_at
        self.received_at = received_at

    def _error(self) -> Dict[str, Any]:
        error = self.body.get("error")
        return error if isinstance(error, dict) else {}

    @property
    def error_code(self) -> str:
        return _one_line(self._error().get("code") or "", 40)

    @property
    def error_message(self) -> str:
        return _one_line(self._error().get("message") or "")

    def fields_text(self) -> str:
        """What a 422 says is wrong, field by field, in one line."""
        fields = self._error().get("fields")
        said = []
        for field in fields if isinstance(fields, list) else []:
            if isinstance(field, dict) and field.get("problem"):
                said.append(_one_line(f"{field.get('path') or ''} {field['problem']}".strip()))
        return _one_line("; ".join(said))

    def retry_after_s(self) -> Optional[float]:
        try:
            seconds = float(self.headers.get("Retry-After", ""))
        except (TypeError, ValueError, AttributeError):
            return None
        return seconds if 0 <= seconds <= BACKOFF_MAX_S else None

    def describe(self) -> str:
        """The gateway's refusal in a line, for the status box."""
        said = self.error_message or self.error_code
        return f"the gateway answered {self.status}" + (f" ({said})" if said else "")


def _call(cfg: Dict[str, str], method: str, path: str, body: Optional[Dict[str, Any]] = None,
          timeout: float = CALL_TIMEOUT_S, headers: Optional[Dict[str, str]] = None,
          with_installation_id: bool = True) -> Reply:
    """Call one path of the club API. Returns the reply whatever its status;
    raises only when no answer came at all, or the address may not be called.

    A browser's User-Agent is sent because a gateway behind Cloudflare answers
    python-urllib's own with a 403 (the same trap as the Traccar client).
    """
    refusal = address_refusal(cfg)
    if refusal:
        raise ValueError(refusal)
    send = {
        "Accept": "application/json",
        "Authorization": f"Bearer {cfg['token']}",
        "User-Agent": "Mozilla/5.0 (RaceOfficer)",
    }
    if with_installation_id:
        send["X-Installation-Id"] = installation_id()
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        send["Content-Type"] = "application/json"
    send.update(headers or {})
    request = urllib.request.Request(cfg["url"] + API_PREFIX + path, data=data, method=method, headers=send)
    sent_at = time.time()
    try:
        with _open(request, timeout) as response:
            raw, status, reply_headers = response.read(REPLY_MAX_BYTES + 1), int(response.status), response.headers
    except urllib.error.HTTPError as exc:
        # A refusal with a body is still an answer, and the body says which.
        raw, status, reply_headers = exc.read(REPLY_MAX_BYTES + 1), int(exc.code), exc.headers
    received_at = time.time()
    if len(raw) > REPLY_MAX_BYTES:
        raise ValueError("the reply was too large to be a tracker gateway's")
    try:
        decoded = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    except (ValueError, RecursionError):
        decoded = {}
    # Anything that is not a JSON object is no reply of this API's: a web page
    # from a wrong address, or a bare list. It is read as an empty answer, and
    # each step then finds that the fields it needs are missing.
    return Reply(status, decoded if isinstance(decoded, dict) else {}, reply_headers, sent_at, received_at)


# ---------------------------------------------------------------------------
# What the worker remembers between calls
# ---------------------------------------------------------------------------
# The feed and the summary of each tracker are called on their own timetables
# and fail on their own. Each keeps its own back-off: a /fleet that answers
# every minute must not keep resetting the wait that a failing /feed has earned.
CHANNEL_FEED, CHANNEL_FLEET = "feed", "fleet"
# Publishing races' courses (core.gatewaycourses) has its own for the same
# reason: a gateway that refuses a course must not hold up the feed, nor the
# feed's failures the courses.
CHANNEL_COURSES = "courses"


def _fresh_channel() -> Dict[str, Any]:
    return {"ok_at": None, "error": "", "error_at": None, "backoff_s": 0.0, "next_try_at": 0.0}


def _fresh_state() -> Dict[str, Any]:
    return {
        "settings": None,          # the address and token everything below belongs to
        "hello": None,             # what the gateway said about itself
        "stopped": "",             # why calling has stopped, until the settings change
        CHANNEL_FEED: _fresh_channel(),     # GET / and /feed
        CHANNEL_FLEET: _fresh_channel(),    # /fleet
        CHANNEL_COURSES: _fresh_channel(),  # PUT, GET and DELETE of a race's course
        "last_fleet_at": 0.0,
        "last_review_at": 0.0,     # when the races' finish claims were last looked over
        "course_notes": {},        # race id -> why its course is not being sent, for the status line
        "history_wanted": set(),   # race references whose course history is to be asked for
        "history_asked": {},       # race reference -> when its course history was last asked for
        "last_reset_at": None,     # when a refused cursor was last forgotten
        "clock_readings": [],      # (when, this PC's clock less the gateway's, stamped to the whole second)
        "unknown_items": 0,
        "not_kept_items": 0,
        "other_unit_items": 0,
        "unreadable_items": 0,
        "fixes_stored": 0,         # positions this app stored from the feed since it started
        "last_fix_stored_at": None,
        "backfill_next_try_at": 0.0,
        "backfill_error": "",
    }


FEED_STATE: Dict[str, Any] = {"started": False, **_fresh_state()}
FEED_LOCK = threading.Lock()
# One writer at a time from this process. The worker and a request never write
# the same rows, but SQLite gives a second writer an error rather than a turn.
_STORE_LOCK = threading.Lock()

NOT_A_GATEWAY = "the address answered, but not as a tracker gateway"


def reset_feed_state() -> None:
    """Forget everything remembered about the gateway (the worker's start latch
    aside). What is stored stays stored."""
    with FEED_LOCK:
        FEED_STATE.update(_fresh_state())


def _same_settings(cfg: Dict[str, str]) -> None:
    """Start afresh when the address or the token has changed. A stop is a
    verdict on one pair of settings: a corrected token deserves another try."""
    wanted = (cfg["url"], cfg["token"])
    with FEED_LOCK:
        if FEED_STATE["settings"] != wanted:
            FEED_STATE.update(_fresh_state())
            FEED_STATE["settings"] = wanted


def _may_call(cfg: Dict[str, str]) -> bool:
    if not feed_configured(cfg):
        return False
    _same_settings(cfg)
    if address_refusal(cfg):
        return False
    with FEED_LOCK:
        return not FEED_STATE["stopped"]


def _reply_is_current(cfg: Dict[str, str], reply: Reply) -> bool:
    """False when the settings were changed while the call was out.

    A feed call is held open for 25 seconds, which is long enough for somebody
    to save a different gateway in Settings. The reply then belongs to the old
    one: its items, its cursor and its clock must not be written against the
    new. It is dropped, and the next pass calls the new address.
    """
    now = feed_config()
    if (now["url"], now["token"]) != (cfg["url"], cfg["token"]):
        return False
    _note_clock(reply)
    return True


def _note_clock(reply: Reply) -> None:
    """Compare this PC's clock with the gateway's ``now_utc``.

    The gateway stamped the reply somewhere between its being asked for and its
    arriving, so the middle of the round trip is the fairest guess at when. It
    matters because the hut's clock times the start and the tracker's own (GPS)
    times the finish: a hut clock that is out shifts every elapsed time.

    The gateway's stamp is cut to the whole second, so the moment it stands for
    is anywhere in that second. The middle of the second is taken, which leaves
    one reading up to half a second out either way; clock_offset_s() settles
    that over several.
    """
    stamp = reply.body.get("now_utc")
    gateway_ms = _utc_ms(stamp)
    round_trip = reply.received_at - reply.sent_at
    if gateway_ms is None or round_trip < 0 or round_trip > CLOCK_MAX_ROUND_TRIP_S:
        return
    whole = "." not in str(stamp)
    offset = (reply.received_at - round_trip / 2.0) - (gateway_ms / 1000.0 + (0.5 if whole else 0.0))
    with FEED_LOCK:
        readings = FEED_STATE["clock_readings"]
        readings.append((reply.received_at, offset, whole))
        del readings[:-CLOCK_READINGS_KEPT]


def _clock_reading() -> Tuple[Optional[float], bool]:
    """The offset believed, and whether it rests on a whole-second stamp: of
    the last few quick replies, the one nearest to the clocks agreeing."""
    with FEED_LOCK:
        readings = list(FEED_STATE["clock_readings"])
    if not readings:
        return None, False
    _when, offset, whole = min(readings, key=lambda r: abs(r[1]))
    return offset, whole


def clock_offset_s() -> Optional[float]:
    """How far this PC's clock is ahead of the gateway's, in seconds (negative
    when behind). None until a reply has allowed it to be measured."""
    return _clock_reading()[0]


def _update_feed_row(**values: Any) -> None:
    columns = ", ".join(f"{name} = ?" for name in values)
    with _STORE_LOCK, _feed_db() as db:
        db.execute(f"UPDATE feed_state SET {columns} WHERE id = 1", tuple(values.values()))
        db.commit()


def _load_feed_row(address: str) -> Dict[str, Any]:
    """How far the feed has been read. A cursor issued by another gateway is
    forgotten first: it would be refused, or worse, half understood. So is
    anything the race officer was told about that gateway's feed."""
    with _STORE_LOCK, _feed_db() as db:
        row = dict(db.execute("SELECT * FROM feed_state WHERE id = 1").fetchone())
        if (row.get("address") or "") != address:
            db.execute("UPDATE feed_state SET address = ?, epoch = NULL, cursor = NULL, "
                       "notice = NULL, notice_utc = NULL WHERE id = 1", (address,))
            db.commit()
            row.update(address=address, epoch=None, cursor=None, notice=None, notice_utc=None)
    return row


def _save_cursor(epoch: str, cursor: Optional[str]) -> None:
    """Record how far the feed has been read. Called only once the items up to
    there are committed: a cursor ahead of the store is items lost for good,
    while a cursor behind it only has them sent again."""
    _update_feed_row(epoch=epoch, cursor=cursor or None, last_ok_utc=_iso_utc(),
                     last_error=None, last_error_utc=None)


def _notice_age_s(row: Dict[str, Any], now: Optional[float] = None) -> Optional[float]:
    raised_ms = _utc_ms(row.get("notice_utc"))
    if not row.get("notice") or raised_ms is None:
        return None
    return (time.time() if now is None else now) - raised_ms / 1000.0


def _raise_notice(text: str) -> None:
    """Something a race officer should know has happened to the feed.

    Said once. The same thing happening again while it is still on show adds
    nothing, and a gateway at fault would otherwise fill the race log with it.
    """
    try:
        with _feed_db() as db:
            held = dict(db.execute("SELECT notice, notice_utc FROM feed_state WHERE id = 1").fetchone())
        age = _notice_age_s(held)
        if held.get("notice") == text and age is not None and age < NOTICE_KEPT_S:
            return
        _update_feed_row(notice=text, notice_utc=_iso_utc())
    except sqlite3.Error:
        pass
    try:
        log_event(None, "gps", text, source="gateway")
    except Exception:
        pass


def _succeeded(reply: Reply, channel: str = CHANNEL_FEED) -> None:
    with FEED_LOCK:
        FEED_STATE[channel].update(ok_at=reply.received_at, backoff_s=0.0, next_try_at=0.0)


def _failed(message: str, wait_s: Optional[float] = None, channel: str = CHANNEL_FEED) -> float:
    """Note a call that did not work and say how long to leave the gateway
    alone: five seconds, doubling to five minutes, or what the gateway asked."""
    now = time.time()
    message = _one_line(message)
    with FEED_LOCK:
        state = FEED_STATE[channel]
        backoff = min(BACKOFF_MAX_S, state["backoff_s"] * 2.0) if state["backoff_s"] else BACKOFF_FIRST_S
        delay = backoff if wait_s is None else max(wait_s, EMPTY_PAUSE_S)
        state.update(backoff_s=backoff, next_try_at=now + delay, error=message, error_at=now)
    if channel == CHANNEL_FEED:
        try:
            _update_feed_row(last_error=message, last_error_utc=_iso_utc(now))
        except sqlite3.Error:
            pass
    return delay


def _stop(reason: str) -> None:
    with FEED_LOCK:
        FEED_STATE["stopped"] = reason


def _stops_the_client(reply: Reply, unknown_address_too: bool = True) -> bool:
    """True, and the client stopped, when the gateway's answer will be the same
    however often it is asked. Trying again changes nothing until somebody
    changes the settings, and each try is a line in the gateway's log.

    Without a good token the gateway answers 401 at every address, whether it
    exists or not, so a 404 is only ever seen with a token it accepts: there is
    then something at this address that is not the club API.
    """
    if reply.status == 401:
        _stop(STOP_UNAUTHORIZED)
    elif reply.status == 409 and reply.error_code == STOP_INSTALLATION:
        _stop(STOP_INSTALLATION)
    elif reply.status == 404 and unknown_address_too:
        _stop(STOP_NOT_FOUND)
    else:
        return False
    return True


# ---------------------------------------------------------------------------
# Storing what the feed delivers
# ---------------------------------------------------------------------------
def _store_claim(db: sqlite3.Connection, item: Dict[str, Any], unit: str, epoch: str, seen: str) -> Optional[bool]:
    t_ms = _utc_ms(item.get("t_utc"))
    kind = _int(item.get("kind"))
    if t_ms is None or kind is None:
        return None
    conflicts = item.get("conflicts_with")
    conflicts = [c for c in (_int(c) for c in conflicts) if c is not None] if isinstance(conflicts, list) else []
    cur = db.execute(
        """
        INSERT OR IGNORE INTO tracker_events
            (unit, kind, kind_name, method, method_name, mark_index, mark_code, mark_dist_m, course_id, revision,
             race_ref, grp, t_ms, lat, lon, sog_kn, cog_deg, seg_gap_ms, start_utc, start_signalled_utc, link,
             received_utc, conflicts, claim_id, epoch, first_seen)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (unit, kind, _text(item.get("kind_name")), _int(item.get("method")), _text(item.get("method_name")),
         _int(item.get("mark_index")), _text(item.get("mark_code")), _float(item.get("mark_dist_m")),
         _int(item.get("course_id")), _int(item.get("revision")), _text(item.get("race_ref")),
         _text(item.get("group")), t_ms, _float(item.get("lat")), _float(item.get("lon")),
         _float(item.get("sog_kn")), _float(item.get("cog_deg")), _int(item.get("seg_gap_ms")),
         _text(item.get("start_utc")), _text(item.get("start_signalled_utc")), _text(item.get("link")),
         _text(item.get("received_utc")), json.dumps(conflicts), _int(item.get("claim_id")), epoch or None, seen),
    )
    return cur.rowcount == 1


def _store_status(db: sqlite3.Connection, item: Dict[str, Any], unit: str, epoch: str, seen: str) -> Optional[bool]:
    # The tracker's own time, or when the gateway received it: a tracker that
    # has just been switched on has no clock yet and sends none.
    own_ms = _utc_ms(item.get("t_utc"))
    received_ms = _utc_ms(item.get("received_utc"))
    t_ms = own_ms if own_ms is not None else received_ms
    if t_ms is None:
        return None
    held = db.execute("SELECT t_ms, full_t_ms, t_utc, received_utc, full_t_utc FROM tracker_status WHERE unit = ?",
                      (unit,)).fetchone()

    def later_than(held_ms: Optional[int], held_text: Optional[str]) -> bool:
        """Whether this item is at least as new as the one held.

        By the tracker's own clock where both have one. Where either has none,
        by when the gateway received them. The two clocks cannot be compared
        with each other: a tracker just switched on sends a status with no time,
        and stamped with its arrival it sat "later" than the real ones that
        followed, whose own times were a little behind the gateway's. The first
        run against the real gateway showed a racing tracker as in standby for
        that reason (16 December 2026).
        """
        if held is None or held_ms is None:
            return True
        held_is_own = held_text is not None and held_text != held["received_utc"]
        if own_ms is not None and held_is_own:
            return own_ms >= held_ms
        held_received = _utc_ms(held["received_utc"])
        if received_ms is None or held_received is None:
            return t_ms >= held_ms
        return received_ms >= held_received

    # One tracker's items come as they were received, not in time order, and a
    # replay sends old ones again. An older status must not replace a newer.
    newest = later_than(held["t_ms"] if held is not None else None, held["t_utc"] if held is not None else None)
    # A full status is judged against the last FULL one, not against the row. A
    # short status rides on every position message, so a full one sent a few
    # seconds before it and delivered after it is older than the row and still
    # the newest word there is on the firmware, the course held and the charger.
    newest_full = bool(item.get("full", True)) and later_than(
        held["full_t_ms"] if held is not None else None, held["full_t_utc"] if held is not None else None)
    if not newest and not newest_full:
        return False
    if held is None:
        db.execute("INSERT INTO tracker_status (unit) VALUES (?)", (unit,))
    t_utc = _text(item.get("t_utc")) or _text(item.get("received_utc"))
    values: Dict[str, Any] = {"updated_at": time.time()}
    if newest:
        # Every status carries these.
        values.update({
            "t_utc": t_utc, "t_ms": t_ms,
            "received_utc": _text(item.get("received_utc")), "link": _text(item.get("link")),
            "mode": _text(item.get("mode")), "battery_pct": _float(item.get("battery_pct")),
            "battery_mv": _int(item.get("battery_mv")), "gps_fix": _flag(item.get("gps_fix")),
        })
    if newest_full:
        # Only a full one carries the rest. A short one must leave the firmware,
        # the course held and the charger as the last full status had them, not
        # blank them.
        course = item.get("course_held") if isinstance(item.get("course_held"), dict) else {}
        charger = item.get("charger") if isinstance(item.get("charger"), dict) else {}
        values.update({
            "firmware": _text(item.get("firmware")), "rsrp_dbm": _int(item.get("rsrp_dbm")),
            "lte_mode": _int(item.get("lte_mode")), "plmn": _int(item.get("plmn")),
            "unsent": _int(item.get("unsent")), "course_id": _int(course.get("course_id")),
            "revision": _int(course.get("revision")), "next_mark": _int(item.get("next_mark")),
            "charger_on": _flag(charger.get("on")), "charging": _flag(charger.get("charging")),
            "full_t_utc": t_utc, "full_t_ms": t_ms,
        })
    columns = ", ".join(f"{name} = ?" for name in values)
    db.execute(f"UPDATE tracker_status SET {columns} WHERE unit = ?", (*values.values(), unit))
    return True


def _store_charger(db: sqlite3.Connection, item: Dict[str, Any], unit: str, epoch: str, seen: str) -> Optional[bool]:
    # The gateway sends no time of its own for the first change heard from a
    # tracker, or one from a tracker that had restarted. When it was received
    # is then both the time shown and part of the key, and it is the same at
    # every delivery, so the change is still stored once.
    changed_utc = item.get("changed_utc") if _utc_ms(item.get("changed_utc")) is not None else item.get("received_utc")
    changed_ms = _utc_ms(changed_utc)
    if changed_ms is None or item.get("on") is None:
        return None
    cur = db.execute(
        """
        INSERT OR IGNORE INTO tracker_chargers
            (unit, gateway_id, is_on, changed_utc, changed_ms, off_for_s, charging, battery_pct, missed,
             received_utc, first_seen)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (unit, _int(item.get("id")), 1 if item.get("on") else 0, _text(changed_utc), changed_ms,
         _float(item.get("off_for_s")), _flag(item.get("charging")), _float(item.get("battery_pct")),
         _int(item.get("missed")), _text(item.get("received_utc")), seen),
    )
    return cur.rowcount == 1


def _store_track_complete(db: sqlite3.Connection, item: Dict[str, Any], unit: str, epoch: str,
                          seen: str) -> Optional[bool]:
    """Keep the latest word that a tracker's saved track is all in."""
    received_ms = _utc_ms(item.get("received_utc"))
    if received_ms is None:
        return None
    held = db.execute("SELECT received_ms FROM tracker_track_in WHERE unit = ?", (unit,)).fetchone()
    if held is not None and held["received_ms"] is not None and received_ms <= held["received_ms"]:
        return False
    db.execute(
        "INSERT OR REPLACE INTO tracker_track_in (unit, through_utc, unsent, course_id, received_utc, received_ms,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (unit, _text(item.get("through_utc")), _int(item.get("unsent")), _int(item.get("course_id")),
         _text(item.get("received_utc")), received_ms, time.time()))
    return True


def _store_course_taken(db: sqlite3.Connection, item: Dict[str, Any], unit: str, epoch: str,
                        seen: str) -> Optional[bool]:
    """Keep the first word that a tracker holds a course it was told to hold.

    Once for each tracker, number and revision, as the gateway sends it once:
    a second delivery of the same item changes nothing. Taken after its group's
    start, it is a reason to doubt what the tracker then claims.
    """
    course_id, revision = _int(item.get("course_id")), _int(item.get("revision"))
    if course_id is None or revision is None:
        return None
    cur = db.execute(
        """
        INSERT OR IGNORE INTO course_taken
            (unit, course_id, revision, race_ref, grp, taken_utc, taken_ms, seen_in, link, received_utc, first_seen)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (unit, course_id, revision, _text(item.get("race_ref")), _text(item.get("group")),
         _text(item.get("taken_utc")), _utc_ms(item.get("taken_utc")), _text(item.get("seen_in")),
         _text(item.get("link")), _text(item.get("received_utc")), seen))
    _note_taken_in_race_units(db, item, unit, course_id, revision)
    return cur.rowcount == 1


def _note_taken_in_race_units(db: sqlite3.Connection, item: Dict[str, Any], unit: str,
                              course_id: int, revision: int) -> None:
    """Bring the race's per-tracker row up to date with a course taken.

    That row is otherwise only what the gateway said at the last PUT or GET,
    which can be half an hour old: without this the race sheet went on saying
    a tracker had not taken its course long after the feed said it had (the
    desk run of 16 December 2026). Only ever forwards, since the feed may hand
    an older take over after a newer one, and only for a tracker the gateway
    listed for the race. Taken means the group's newest course and revision.
    """
    ref, grp = _text(item.get("race_ref")), _text(item.get("group"))
    if not ref:
        return
    row = db.execute("SELECT grp, holds_course_id, holds_revision FROM race_course_units"
                     " WHERE race_ref = ? AND unit = ?", (ref, unit)).fetchone()
    if row is None:
        return
    grp = grp or row[0]
    held = (row[1], row[2]) if row[1] is not None and row[2] is not None else None
    if held is not None and (course_id, revision) < held:
        return
    newest = db.execute("SELECT course_id, revision FROM race_courses WHERE race_ref = ? AND grp = ?"
                        " ORDER BY course_id DESC, revision DESC LIMIT 1", (ref, grp)).fetchone()
    taken = 1 if newest is not None and (course_id, revision) == (newest[0], newest[1]) else 0
    db.execute("UPDATE race_course_units SET taken = ?, holds_course_id = ?, holds_revision = ?,"
               " holds_age_s = 0, link = COALESCE(?, link), heard_age_s = 0, recorded_at = ?"
               " WHERE race_ref = ? AND unit = ?",
               (taken, course_id, revision, _text(item.get("link")), time.time(), ref, unit))


def fix_positions(unit: str, cols: Any, rows: Any, link: Optional[str] = None) -> List[Dict[str, Any]]:
    """A feed fix item's, or a history reply's, rows as this app's positions.

    Read by the column names the gateway sends, since it may add columns after
    these. A row that is not a real place at a real time is left out: this is
    a stranger's server, and one bad row stored would be the boat's newest
    position. Battery is not here; it belongs to the tracker's status.
    """
    if not isinstance(cols, list) or not isinstance(rows, list):
        return []
    at = {str(name): i for i, name in enumerate(cols)}
    if not {"t", "lat", "lon"} <= set(at):
        return []

    def cell(row: List[Any], name: str) -> Any:
        i = at.get(name)
        return row[i] if i is not None and i < len(row) else None

    now = time.time()
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        t, lat, lon = _float(cell(row, "t")), _float(cell(row, "lat")), _float(cell(row, "lon"))
        if t is None or lat is None or lon is None:
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or t > now + track.FIX_FUTURE_TOLERANCE_S:
            continue
        sats = _int(cell(row, "sats"))
        out.append({
            "device_id": "", "unique_id": unit, "name": "",
            "lat": lat, "lon": lon,
            "speed_kn": _float(cell(row, "sog_kn")) or 0.0,
            "course_deg": _float(cell(row, "cog_deg")) or 0.0,
            "fix_time": t, "battery_pct": None,
            "altitude": _float(cell(row, "alt_m")), "accuracy": None,
            "hdop": _float(cell(row, "hdop")), "pdop": None,
            "sat": sats, "rssi": None, "valid": 1,
            # How these trackers are told apart, as the push marks them.
            "protocol": track.GATEWAY_PROTOCOL,
        })
    return out


def store_positions(positions: List[Dict[str, Any]]) -> int:
    """Store positions from the gateway into the track store. Returns how many were new.

    Late ones are taken, as from the push: a tracker back in phone signal sends
    what it saved, behind what it has sent since. One already stored is not
    stored again, so a position that comes by the push and again by the feed,
    or twice by the feed, is kept once. Raises sqlite3.Error with nothing kept
    in this call when the track store cannot be written.
    """
    if not positions:
        return 0
    stored = track.insert_positions(positions, busy_timeout_s=track.INGEST_BUSY_TIMEOUT_S, accept_late=True)
    if stored:
        with FEED_LOCK:
            FEED_STATE["fixes_stored"] += stored
            FEED_STATE["last_fix_stored_at"] = time.time()
    return stored


# The item types this app keeps. Any other is passed over and counted: the
# gateway will grow types before this app learns them, and a feed that stopped
# at the first one it did not know would stop for good. "fix" goes to the track
# store rather than here; see store_items.
_ITEM_STORES = {"claim": _store_claim, "status": _store_status, "charger": _store_charger,
                "track_complete": _store_track_complete, "course_taken": _store_course_taken}
# Types this app knows and does not keep.
_ITEM_TYPES_NOT_KEPT: frozenset = frozenset()


def store_items(items: Iterable[Any], epoch: str = "") -> Dict[str, int]:
    """Store one batch from the feed, in one transaction. Returns what became of it.

    Delivery is at least once, so every item is stored in a way that makes a
    second delivery change nothing. Items for a tracker that is not a gateway
    tracker here are counted and dropped, as the push endpoint drops their
    positions.

    Raises sqlite3.Error, with nothing stored, when this app's own list of
    gateway trackers cannot be read. "Could not be read" is not "there are
    none": taken as none, a whole batch would be dropped as other clubs' items
    and the cursor moved past it for good. The caller leaves the cursor where
    it is and the gateway sends the batch again.
    """
    counts = {"stored": 0, "repeated": 0, "unknown": 0, "not_kept": 0, "other_units": 0, "unreadable": 0,
              "fixes": 0}
    items = list(items)
    if not items:
        return counts
    enrolled = track.gateway_tracker_ids(strict=True)
    seen = _iso_utc()
    # Positions first, and into the track store, which is another database: the
    # two cannot share a transaction. If what follows fails, the cursor is not
    # moved, the batch comes again, and the positions already kept are kept
    # once, because one already stored is not stored again.
    positions: List[Dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict) and item.get("type") == "fix":
            unit = str(item.get("unit") or "")
            if unit not in enrolled:
                continue
            got = fix_positions(unit, item.get("cols"), item.get("fixes"), _text(item.get("link")))
            if not got and item.get("fixes"):
                counts["unreadable"] += 1
            positions.extend(got)
    counts["fixes"] = store_positions(positions)
    with _STORE_LOCK, _feed_db() as db:
        try:
            db.execute("BEGIN IMMEDIATE")
            for item in items:
                if not isinstance(item, dict):
                    counts["unreadable"] += 1
                    continue
                kind = str(item.get("type") or "")
                if kind == "fix":
                    if str(item.get("unit") or "") not in enrolled:
                        counts["other_units"] += 1
                    continue
                store = _ITEM_STORES.get(kind)
                if store is None:
                    counts["not_kept" if kind in _ITEM_TYPES_NOT_KEPT else "unknown"] += 1
                    continue
                unit = str(item.get("unit") or "")
                if unit not in enrolled:
                    counts["other_units"] += 1
                    continue
                # One item that cannot be stored is set aside by itself. A batch
                # that failed whole would be sent again whole, and fail again.
                db.execute("SAVEPOINT one_item")
                try:
                    stored = store(db, item, unit, epoch, seen)
                except (OverflowError, ValueError, TypeError, sqlite3.DataError, sqlite3.InterfaceError,
                        sqlite3.IntegrityError):
                    db.execute("ROLLBACK TO one_item")
                    stored = None
                db.execute("RELEASE one_item")
                counts["unreadable" if stored is None else "stored" if stored else "repeated"] += 1
            db.commit()
        except BaseException:
            db.rollback()
            raise
    with FEED_LOCK:
        FEED_STATE["unknown_items"] += counts["unknown"]
        FEED_STATE["not_kept_items"] += counts["not_kept"]
        FEED_STATE["other_unit_items"] += counts["other_units"]
        FEED_STATE["unreadable_items"] += counts["unreadable"]
    return counts


# ---------------------------------------------------------------------------
# The steps the worker takes. Each makes at most one call and returns, so the
# tests drive the same code the worker runs without a thread or a sleep.
# ---------------------------------------------------------------------------
def _names_by_number(said: Any) -> Dict[int, str]:
    """The gateway's own names for its kind or method numbers, from GET /."""
    out: Dict[int, str] = {}
    for number, name in (said.items() if isinstance(said, dict) else []):
        number = _int(number)
        if number is not None and name:
            out[number] = _one_line(name, 40)
    return out


def hello_step() -> float:
    """Ask the gateway who it is. Returns how long to wait before the next step.

    The one call that carries no installation id, so it works from a copy the
    gateway does not know and still says whether the address and token are right.
    """
    cfg = feed_config()
    if not _may_call(cfg):
        return IDLE_S
    try:
        reply = _call(cfg, "GET", "/", with_installation_id=False)
    except Exception as exc:
        return _failed(f"could not reach the gateway: {exc}")
    if not _reply_is_current(cfg, reply):
        return EMPTY_PAUSE_S
    if reply.status == 200:
        if not reply.body.get("contract"):
            # Any web server answers 200 to something. Only the club API says
            # which contract it speaks.
            return _failed(NOT_A_GATEWAY)
        body = reply.body
        club = body.get("club") if isinstance(body.get("club"), dict) else {}
        limits = body.get("limits") if isinstance(body.get("limits"), dict) else {}
        units = body.get("units") if isinstance(body.get("units"), list) else []
        built = body.get("items") if isinstance(body.get("items"), list) else []
        with FEED_LOCK:
            FEED_STATE["hello"] = {
                "contract": _one_line(body.get("contract"), 20),
                "club_name": _one_line(club.get("name") or club.get("id") or "", 80),
                "installation_bound": body.get("installation_bound"),
                "identify_max_s": _int(limits.get("identify_max_s")),
                "feed_wait_max_s": _float(limits.get("feed_wait_max_s")),
                # The trackers the gateway holds for this club, and the item
                # types it has built, as it lists them.
                "units": [_one_line(u.get("id"), 64) for u in units if isinstance(u, dict) and u.get("id")],
                "items": [_one_line(t, 40) for t in built if isinstance(t, str)],
                "kinds": _names_by_number(body.get("kinds")),
                "methods": _names_by_number(body.get("methods")),
            }
        _succeeded(reply)
        return 0.0
    if _stops_the_client(reply):
        return IDLE_S
    return _failed(reply.describe(), reply.retry_after_s())


def fleet_step(now: Optional[float] = None) -> bool:
    """Fetch the gateway's summary of each tracker and keep it. True if it was kept."""
    cfg = feed_config()
    if not _may_call(cfg):
        return False
    with FEED_LOCK:
        # Marked before the attempt, so that a gateway refusing this call is
        # asked again in a minute and not on every pass of the worker.
        FEED_STATE["last_fleet_at"] = time.time() if now is None else now
    try:
        reply = _call(cfg, "GET", "/fleet")
    except Exception as exc:
        _failed(f"could not reach the gateway: {exc}", channel=CHANNEL_FLEET)
        return False
    if not _reply_is_current(cfg, reply):
        return False
    if reply.status != 200:
        if not _stops_the_client(reply):
            _failed(reply.describe(), reply.retry_after_s(), channel=CHANNEL_FLEET)
        return False
    units = reply.body.get("units")
    if not isinstance(units, list):
        _failed(NOT_A_GATEWAY, channel=CHANNEL_FLEET)
        return False
    try:
        # Asked strictly. If this app's own list cannot be read, the summary
        # held is left as it is: emptied, every tracker would lose its health
        # until the next minute for no fault of the gateway's.
        enrolled = track.gateway_tracker_ids(strict=True)
        rows = [(str(u.get("id")), json.dumps(u), reply.received_at)
                for u in units if isinstance(u, dict) and str(u.get("id") or "") in enrolled]
        # The club's trackers not yet added here are offered on the Trackers
        # page, as the push offers the ones it hears. Without this a club that
        # only reads the feed, with no push, could never add a tracker at all.
        track.note_gateway_seen({_one_line(u.get("id"), 64): _one_line(u.get("name") or "", 80)
                                 for u in units if isinstance(u, dict) and u.get("id")
                                 and str(u.get("id")) not in enrolled})
        with _STORE_LOCK, _feed_db() as db:
            # Replaced whole. The reply is every tracker the club holds now, so one
            # that is not in it is no longer the club's and its row would only age.
            db.execute("DELETE FROM tracker_fleet")
            db.executemany("INSERT OR REPLACE INTO tracker_fleet (unit, fleet_json, fetched_at) VALUES (?, ?, ?)",
                           rows)
            db.commit()
    except sqlite3.Error as exc:
        _failed(f"the trackers' summary could not be stored yet ({exc})", channel=CHANNEL_FLEET)
        return False
    # Each tracker's modem IMEI (contract 1.4), so its SIM is matched without
    # anybody typing it. Its own failure: the summary above is already stored.
    try:
        track.adopt_gateway_imeis({str(u.get("id")): u.get("imei") for u in units
                                   if isinstance(u, dict) and str(u.get("id") or "") in enrolled})
    except sqlite3.Error:
        pass
    _succeeded(reply, channel=CHANNEL_FLEET)
    return True


EPOCH_NOTICE = ("The tracker gateway's record was restored or replaced. "
                "Its feed is being read again from the start.")
EXPIRED_NOTICE = ("The tracker gateway no longer keeps the feed back to where this app had read. "
                  "Reading restarted at the oldest it has; anything a tracker reported in between "
                  "was not received.")


def _cursor_refused(sent: Optional[str], replacement: Optional[str], notice: str, reply: Reply) -> float:
    """The gateway will not read on from the cursor it was sent. Returns how
    long to wait before reading again.

    At once only when that changes what the next call sends: a cursor was
    sent, and it has now been forgotten or replaced by a different one. A
    gateway that refuses a call that carried no cursor, or names the cursor it
    was just sent, will refuse the next call the same way, and calling again
    at once would be a tight loop against a gateway at fault. That is backed
    off like any other failure, and so is a second refusal within a few
    minutes of the first.
    """
    if not sent or replacement == sent:
        return _failed(reply.describe(), reply.retry_after_s())
    if replacement is None:
        _update_feed_row(epoch=None, cursor=None)
    else:
        _update_feed_row(cursor=replacement)
    _raise_notice(notice)
    now = time.time()
    with FEED_LOCK:
        last, FEED_STATE["last_reset_at"] = FEED_STATE["last_reset_at"], now
    if last is not None and now - last < RESET_AGAIN_S:
        return _failed(f"the gateway refused the feed's cursor again: {reply.describe()}", reply.retry_after_s())
    return 0.0


def feed_step(wait_s: float = FEED_WAIT_S) -> float:
    """Read the feed once and store what it holds. Returns how long to wait
    before reading again; 0 means at once.

    The order is the point. The items are committed, and only then is the cursor
    moved past them. If the app stops in between, the gateway sends the same
    items again and the keys in the store absorb them.
    """
    cfg = feed_config()
    if not _may_call(cfg):
        return IDLE_S
    held = _load_feed_row(cfg["url"])
    sent_cursor = str(held["cursor"]) if held.get("cursor") else None
    with FEED_LOCK:
        longest = (FEED_STATE["hello"] or {}).get("feed_wait_max_s")
    wait_s = max(0.0, min(wait_s, longest) if longest else wait_s)
    query: List[Tuple[str, str]] = []
    if sent_cursor:
        query.append(("after", sent_cursor))
    query.append(("wait", str(int(wait_s))))
    try:
        reply = _call(cfg, "GET", "/feed?" + urllib.parse.urlencode(query),
                      timeout=wait_s + FEED_TIMEOUT_MARGIN_S)
    except Exception as exc:
        return _failed(f"could not reach the gateway: {exc}")
    if not _reply_is_current(cfg, reply):
        return EMPTY_PAUSE_S

    if reply.status == 200:
        items = reply.body.get("items")
        epoch = reply.body.get("epoch")
        following = reply.body.get("next")
        # A feed reply has a list of items and says which epoch they are of.
        # Without both it is something else that answered 200, and nothing in
        # it may move the cursor or replace the epoch held.
        if (not isinstance(items, list) or not isinstance(epoch, str) or not epoch.strip() or len(epoch) > 64
                or not isinstance(following, (str, type(None))) or len(following or "") > 256):
            return _failed(NOT_A_GATEWAY)
        if sent_cursor and held.get("epoch") and epoch != held["epoch"]:
            # The gateway should have refused the cursor. It did not, and what it
            # sent is counted from somewhere this cursor never pointed to.
            _republish_courses()
            return _cursor_refused(sent_cursor, None, EPOCH_NOTICE, reply)
        try:
            store_items(items, epoch)
        except sqlite3.Error as exc:
            # Nothing was stored and the cursor stays where it is, so the same
            # items are asked for again.
            return _failed(f"what the gateway sent could not be stored yet ({exc})")
        following = following or sent_cursor
        _save_cursor(epoch, following)
        _succeeded(reply)
        detect_finishes_after(items)
        claims_after(items)
        moved_on = following != sent_cursor
        # Again at once only for a reply that carried something. "More to come"
        # beside nothing at all, with a new cursor each time, is a gateway at
        # fault, and believing it would be a call without pause for ever.
        if moved_on and items:
            return 0.0
        # Nothing new. A held call has already done the waiting; one answered
        # at once has not.
        return 0.0 if reply.received_at - reply.sent_at >= EMPTY_PAUSE_S else EMPTY_PAUSE_S

    if reply.status == 409 and reply.error_code == "epoch_changed":
        # The gateway's record is not the one the cursor was issued from: it was
        # restored from a backup, or replaced. Read the whole feed again. Nothing
        # is stored twice, because the keys do not use the gateway's row numbers.
        # A restored gateway has also lost the courses given since its backup,
        # so every race still being raced is published to it again.
        _republish_courses()
        return _cursor_refused(sent_cursor, None, EPOCH_NOTICE, reply)
    if reply.status == 410:
        # The cursor is older than the gateway keeps. Whatever fell between is
        # gone from the feed; start from the oldest it still has.
        oldest = reply.body.get("oldest")
        if oldest is None:
            oldest = reply._error().get("oldest")
        oldest = oldest if isinstance(oldest, str) and 0 < len(oldest) <= 256 else None
        return _cursor_refused(sent_cursor, oldest, EXPIRED_NOTICE, reply)
    if _stops_the_client(reply):
        return IDLE_S
    return _failed(reply.describe(), reply.retry_after_s())


def units_to_look_at(items: Iterable[Any], now: Optional[float] = None) -> set:
    """The trackers whose finish is worth looking for after this batch.

    One whose newest position in it is fresh, as the push does, so that the
    horn sounds on the fix that crossed the line; and one whose saved track is
    now all in, since a finish worked out from part of a track can be worked
    out better from the whole of it. A batch that is all old positions is left
    to the background sweep, as a late push is.
    """
    now = time.time() if now is None else now
    out = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        unit = str(item.get("unit") or "")
        if not unit:
            continue
        if item.get("type") == "track_complete":
            out.add(unit)
        elif item.get("type") == "fix":
            times = [p["fix_time"] for p in fix_positions(unit, item.get("cols"), item.get("fixes"))]
            if times and now - max(times) <= track.GPS_FINISH_HORN_MAX_LATE_S:
                out.add(unit)
    return out


def detect_finishes_after(items: Iterable[Any]) -> int:
    """Look for finishes for the trackers a stored batch concerns. Never raises:
    the feed must go on being read whatever finish detection makes of it."""
    try:
        units = units_to_look_at(items) & track.gateway_tracker_ids()
        return track.run_finish_detection(only_devices=units) if units else 0
    except Exception:
        return 0


def claims_after(items: Iterable[Any]) -> int:
    """Turn the finish claims in a stored batch into finishes, where they may
    be (core.gatewaycourses). Never raises, for the same reason as above: the
    feed must go on being read whatever is made of what it carried."""
    try:
        from core import gatewaycourses  # here: that module is built on this one
        return gatewaycourses.review_after_items(items)
    except Exception:
        return 0


def _republish_courses() -> None:
    """Mark every race whose course is with the gateway to be sent again."""
    try:
        with _STORE_LOCK, _feed_db() as db:
            db.execute("UPDATE race_publish SET republish = 1 WHERE state = 'live'")
            db.commit()
    except sqlite3.Error:
        pass


# ---------------------------------------------------------------------------
# History: what the feed did not give
# ---------------------------------------------------------------------------
def want_backfill(unique_id: str, days: float = BACKFILL_DAYS, now: Optional[float] = None) -> None:
    """Ask for a tracker's positions and claims of the last few days to be
    fetched from the gateway. Called when a tracker is added here: until then,
    what it sent was set aside. Never raises; the worker does the fetching."""
    now = time.time() if now is None else now
    try:
        with _STORE_LOCK, _feed_db() as db:
            db.execute("INSERT OR REPLACE INTO backfill_wanted (unit, from_s, asked_at) VALUES (?, ?, ?)",
                       (str(unique_id), int(now - days * 86400), now))
            db.commit()
    except sqlite3.Error:
        pass
    with FEED_LOCK:
        FEED_STATE["backfill_next_try_at"] = 0.0


def backfill_pending() -> List[Dict[str, Any]]:
    try:
        with _feed_db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM backfill_wanted ORDER BY asked_at")]
    except sqlite3.Error:
        return []


def _backfill_failed(message: str, wait_s: Optional[float] = None) -> bool:
    with FEED_LOCK:
        FEED_STATE["backfill_error"] = _one_line(message)
        FEED_STATE["backfill_next_try_at"] = time.time() + max(BACKFILL_RETRY_S, wait_s or 0.0)
    return False


def backfill_step(now: Optional[float] = None) -> bool:
    """Fetch one page of one tracker's history and store it. True if a page was stored.

    One call a pass, so a long history never holds up the feed. Positions
    first, then claims, each followed page by page through ``next_from``. A
    tracker the gateway no longer holds for this club is dropped from the list.
    Its failures wait a minute and touch nothing else: the feed has its own.
    """
    now = time.time() if now is None else now
    cfg = feed_config()
    if not _may_call(cfg):
        return False
    with FEED_LOCK:
        if now < FEED_STATE["backfill_next_try_at"]:
            return False
    pending = backfill_pending()
    if not pending:
        return False
    want = pending[0]
    unit = str(want["unit"])
    quoted = urllib.parse.quote(unit, safe="")
    doing_fixes = not want["fixes_done"]
    start = want["fixes_from" if doing_fixes else "claims_from"] or str(int(want["from_s"]))
    if doing_fixes:
        path = f"/units/{quoted}/fixes?" + urllib.parse.urlencode({"from": start, "limit": HISTORY_FIXES_LIMIT})
    else:
        path = "/claims?" + urllib.parse.urlencode({"from": start, "unit": unit, "limit": HISTORY_CLAIMS_LIMIT})
    try:
        reply = _call(cfg, "GET", path)
    except Exception as exc:
        return _backfill_failed(f"could not reach the gateway: {exc}")
    if not _reply_is_current(cfg, reply):
        return False
    if reply.status == 404:
        # Not this club's tracker at the gateway, or the gateway has no history
        # calls yet. Either way asking again will not change the answer.
        try:
            with _STORE_LOCK, _feed_db() as db:
                db.execute("DELETE FROM backfill_wanted WHERE unit = ?", (unit,))
                db.commit()
        except sqlite3.Error:
            pass
        return _backfill_failed(f"the gateway has no history for {unit}: {reply.describe()}", 0.0)
    if reply.status != 200:
        if _stops_the_client(reply):
            return False
        return _backfill_failed(reply.describe(), reply.retry_after_s())
    body = reply.body
    following = body.get("next_from") if body.get("more") else None
    following = str(following) if isinstance(following, (str, int, float)) and str(following) != start else None
    try:
        if doing_fixes:
            if not isinstance(body.get("fixes"), list):
                return _backfill_failed(NOT_A_GATEWAY)
            store_positions(fix_positions(unit, body.get("cols"), body.get("fixes")))
            change = {"fixes_from": following} if following else {"fixes_done": 1}
        else:
            if not isinstance(body.get("items"), list):
                return _backfill_failed(NOT_A_GATEWAY)
            store_items([i for i in body["items"] if isinstance(i, dict) and i.get("type", "claim") == "claim"
                         and str(i.get("unit") or unit) == unit], "")
            change = {"claims_from": following} if following else {"claims_done": 1}
        with _STORE_LOCK, _feed_db() as db:
            if change.get("claims_done"):
                db.execute("DELETE FROM backfill_wanted WHERE unit = ?", (unit,))
            else:
                columns = ", ".join(f"{k} = ?" for k in change)
                db.execute(f"UPDATE backfill_wanted SET {columns} WHERE unit = ?", (*change.values(), unit))
            db.commit()
    except sqlite3.Error as exc:
        return _backfill_failed(f"the history could not be stored yet ({exc})")
    with FEED_LOCK:
        FEED_STATE["backfill_error"] = ""
    if change.get("claims_done"):
        # The whole of it is in: a finish in it can be found now, and a finish
        # the tracker claimed while it was not yet added here can be judged.
        detect_finishes_after([{"type": "track_complete", "unit": unit}])
        claims_after([{"type": "track_complete", "unit": unit}])
    return True


def worker_step(now: Optional[float] = None, wait_s: float = FEED_WAIT_S) -> float:
    """One pass of the worker: at most one call of each kind. Returns how long
    to wait before the next pass. Does nothing while no gateway is set."""
    cfg = feed_config()
    if not _may_call(cfg):
        return IDLE_S
    now = time.time() if now is None else now
    with FEED_LOCK:
        next_try_at = FEED_STATE[CHANNEL_FEED]["next_try_at"]
        greeted = FEED_STATE["hello"] is not None
        fleet_due = (now - FEED_STATE["last_fleet_at"] >= FLEET_EVERY_S
                     and now >= FEED_STATE[CHANNEL_FLEET]["next_try_at"])
    if not greeted:
        if now < next_try_at:
            return min(IDLE_S, next_try_at - now)
        delay = hello_step()
        if delay:
            return delay
    if fleet_due:
        # Its failure is its own. The feed below is tried, or left alone, by
        # what the feed's own last call earned.
        fleet_step(now)
    # One page of a newly added tracker's history, if one is wanted.
    backfill_step(now)
    # One race's course sent, taken back or asked about, if one needs it; and
    # now and then the finish claims looked over again, which calls nothing.
    # Never allowed to stop the feed below, whatever a race's data holds.
    # Each in its own try, so that a fault in one never stops the other.
    from core import gatewaycourses  # here: that module is built on this one
    try:
        gatewaycourses.publish_step(now)
    except Exception as exc:
        # Said on the Settings line, and the courses left alone for a while.
        _failed(f"the races' courses could not be worked out ({exc})", channel=CHANNEL_COURSES)
    try:
        gatewaycourses.review_step(now)
    except Exception as exc:
        _failed(f"the trackers' finish claims could not be looked over ({exc})", channel=CHANNEL_COURSES)
    if not _may_call(cfg):
        return IDLE_S
    if now < next_try_at:
        return min(IDLE_S, next_try_at - now)
    return feed_step(wait_s)


def feed_background_loop() -> None:
    """Keep the feed read for as long as the app runs."""
    while True:
        try:
            delay = worker_step()
        except Exception as exc:
            # Nothing here may end the thread: the next claim is a finish.
            try:
                delay = _failed(f"gateway feed error: {exc}")
            except Exception:
                delay = BACKOFF_FIRST_S
        if delay > 0:
            time.sleep(min(BACKOFF_MAX_S, delay))


def start_gateway_feed_worker() -> None:
    """Start the gateway feed thread if it is not already running. It idles,
    calling nothing, for a club with no gateway set."""
    with FEED_LOCK:
        if FEED_STATE.get("started"):
            return
        FEED_STATE["started"] = True
    thread = threading.Thread(target=feed_background_loop, name="gateway-feed", daemon=True)
    thread.start()


# ---------------------------------------------------------------------------
# Identify: make one tracker flash, so it can be picked out of a box of them
# ---------------------------------------------------------------------------
def _minutes(seconds: float) -> str:
    whole = max(1, int(math.ceil(seconds / 60.0)))
    return "1 minute" if whole == 1 else f"{whole} minutes"


def identify(unique_id: str, on: bool = True, for_s: int = IDENTIFY_DEFAULT_S) -> Tuple[bool, str]:
    """Ask the gateway to make a tracker flash its light. Returns (ok, message).

    The gateway can only tell a tracker when the tracker next sends, so the
    message says how long that may be: half a minute racing, five ashore, ten on
    satellite.
    """
    unique_id = str(unique_id or "").strip()
    try:
        # Strictly: a race database locked for a moment is not "no trackers",
        # and saying "not a gateway tracker" then would be untrue.
        enrolled = track.gateway_tracker_ids(strict=True)
    except sqlite3.Error:
        return False, "The race database was busy for a moment. Nothing was sent; press it again."
    if unique_id not in enrolled:
        return False, f"'{_one_line(unique_id, 64)}' is not a gateway tracker here."
    cfg = feed_config()
    if not feed_configured(cfg):
        return False, "The gateway feed is not set up in Settings."
    _same_settings(cfg)
    refusal = address_refusal(cfg)
    if refusal:
        return False, refusal
    with FEED_LOCK:
        stopped = FEED_STATE["stopped"]
        longest = (FEED_STATE["hello"] or {}).get("identify_max_s") or IDENTIFY_MAX_S
    if stopped:
        return False, _stopped_text(stopped)
    body: Dict[str, Any] = {"on": bool(on)}
    if on:
        body["for_s"] = max(1, min(int(longest), _int(for_s) or IDENTIFY_DEFAULT_S))
    try:
        # A key of its own for each press, so that a request the network sends
        # twice is one request to the gateway. The installation id goes too:
        # the gateway refuses a call that changes anything without one.
        reply = _call(cfg, "POST", f"/units/{urllib.parse.quote(unique_id, safe='')}/identify", body=body,
                      headers={"Idempotency-Key": uuid.uuid4().hex})
    except Exception as exc:
        return False, f"Could not reach the gateway: {_one_line(exc)}"
    _note_clock(reply)
    if reply.status == 200 and not isinstance(reply.body.get("on"), bool):
        # A 200 from something that is not the club API: a web page at a wrong
        # address answers 200 to anything. Saying "asked to flash" on that would
        # put a request in the log that no gateway ever had.
        return False, NOT_A_GATEWAY[0].upper() + NOT_A_GATEWAY[1:] + "."
    if reply.status == 200:
        if not on:
            return True, f"{unique_id} asked to stop flashing."
        message = f"{unique_id} asked to flash for {_minutes(body['for_s'])}."
        within = _float(reply.body.get("expect_within_s"))
        if within is not None:
            message += f" It should start flashing within {_minutes(within)}."
        return True, message
    if _stops_the_client(reply, unknown_address_too=False):
        with FEED_LOCK:
            return False, _stopped_text(FEED_STATE["stopped"])
    if reply.status == 404:
        # One answer for an unknown tracker and for another club's, by design.
        return False, f"The gateway does not have '{unique_id}' as one of this club's trackers."
    if reply.status == 503:
        # Busy for a moment: nothing was changed, and it says when to ask again.
        wait = reply.retry_after_s()
        again = f"in {int(math.ceil(wait))} seconds" if wait and wait >= 2 else "in a moment"
        return False, f"The gateway is busy. Nothing was changed; try again {again}."
    if reply.status == 422 and reply.fields_text():
        return False, f"The gateway did not accept that: {reply.fields_text()}."
    return False, f"The gateway did not accept that: {reply.describe()}."


# ---------------------------------------------------------------------------
# The status line for the settings box
# ---------------------------------------------------------------------------
def _stopped_text(reason: str) -> str:
    if reason == STOP_INSTALLATION:
        return ("This copy of Race Officer is not the one the gateway knows, so the gateway will not answer it. "
                "If this PC has replaced the old one, ask the gateway's operator to accept it.")
    if reason == STOP_UNAUTHORIZED:
        return "The gateway does not accept this token."
    if reason == STOP_NOT_FOUND:
        return "Nothing at this address answers as a tracker gateway."
    return "The gateway refused."


def _clock_text(offset: Optional[float], whole: bool = False) -> str:
    if offset is None or abs(offset) <= CLOCK_WARN_S:
        return ""
    way = "ahead of" if offset > 0 else "behind"
    # A stamp cut to the whole second cannot support a tenth of one.
    amount = f"about {abs(offset):.0f} s" if whole else f"{abs(offset):.1f} s"
    return f" This PC's clock is {amount} {way} the gateway's: check the PC's time."


def _notice_text(row: Dict[str, Any], now: Optional[float] = None) -> str:
    """What the race officer was told about the feed, with when it happened,
    for a day. After that it is old news and the line goes back to being short."""
    age = _notice_age_s(row, now)
    if age is None or age >= NOTICE_KEPT_S:
        return ""
    raised = datetime.fromtimestamp(_utc_ms(row["notice_utc"]) / 1000.0)
    return f" At {raised:%H:%M} on {raised.day} {raised:%b}: {row['notice']}"


def feed_status_text() -> str:
    """One line on whether the gateway's feed is being read. Empty when no
    gateway is set: most clubs have none."""
    cfg = feed_config()
    if not cfg["url"] and not cfg["token"]:
        return ""
    if not feed_configured(cfg):
        return "Gateway feed: needs both the gateway address and the gateway token."
    _same_settings(cfg)
    refusal = address_refusal(cfg)
    if refusal:
        return f"Gateway feed: address refused. {refusal}"
    with FEED_LOCK:
        stopped = FEED_STATE["stopped"]
        feed, fleet = dict(FEED_STATE[CHANNEL_FEED]), dict(FEED_STATE[CHANNEL_FLEET])
    if stopped:
        return f"Gateway feed: stopped. {_stopped_text(stopped)} It will be tried again when the settings are saved with a change."
    notice = ""
    try:
        notice = _notice_text(_load_feed_row(cfg["url"]))
    except sqlite3.Error:
        pass
    history = _history_text()
    if feed["ok_at"] is None:
        return ("Gateway feed: never reached" + (f". Last error: {feed['error']}." if feed["error"] else " yet.")
                + history + notice)
    text = f"Gateway feed: working, last answered {track._fmt_age(max(0.0, time.time() - feed['ok_at']))}."
    if feed["error"] and feed["error_at"] and feed["error_at"] > feed["ok_at"]:
        text = (f"Gateway feed: last answered {track._fmt_age(max(0.0, time.time() - feed['ok_at']))}. "
                f"Since then: {feed['error']}.")
    if fleet["error"] and fleet["error_at"] and fleet["error_at"] > (fleet["ok_at"] or 0.0):
        text += f" The trackers' own summary was not fetched: {fleet['error']}."
    with FEED_LOCK:
        fixes, last_fix_at = FEED_STATE["fixes_stored"], FEED_STATE["last_fix_stored_at"]
    if fixes:
        # Said, so that whoever runs the gateway can see the feed carries
        # positions before taking the push away.
        text += (f" {fixes:,} position{'s' if fixes != 1 else ''} received through it since the app started,"
                 f" the last {track._fmt_age(max(0.0, time.time() - last_fix_at))}.")
    return text + history + _courses_text() + _clock_text(*_clock_reading()) + notice


def _courses_text() -> str:
    """What has gone wrong sending races' courses to the trackers, if anything."""
    try:
        from core import gatewaycourses  # here: that module is built on this one
        said = gatewaycourses.status_text()
    except Exception:
        return ""
    return f" {said}" if said else ""


def _history_text() -> str:
    """Which trackers' history is still being fetched, and why not, if it failed."""
    pending = backfill_pending()
    if not pending:
        return ""
    with FEED_LOCK:
        backfill_error = FEED_STATE["backfill_error"]
    text = (" Fetching the history of " + ", ".join(_one_line(p["unit"], 64) for p in pending[:3])
            + (" and others" if len(pending) > 3 else "") + ".")
    return text + (f" Last try: {backfill_error}." if backfill_error else "")


# ---------------------------------------------------------------------------
# Readers for the pages
# ---------------------------------------------------------------------------
def _is_silent(mode: Optional[str], link: Optional[str], heard_age_s: Optional[float]) -> bool:
    """Three of its own sending intervals with nothing heard."""
    if heard_age_s is None:
        return False
    interval = (SEND_INTERVAL_SATELLITE_S if link == "sat"
                else SEND_INTERVAL_RACE_S if mode == "race" else SEND_INTERVAL_STANDBY_S)
    return heard_age_s > SILENT_AFTER_INTERVALS * interval


def _aged(age_s: Any, since_s: float) -> Optional[float]:
    """An age the gateway measured when it replied, brought up to now. None
    stays None: the gateway sends null for a tracker it has never heard, and
    that must read as "never", not as 0 seconds ago."""
    age = _float(age_s)
    return None if age is None else max(0.0, age) + max(0.0, since_s)


def _link(said: Any, lte_mode: Any) -> Optional[str]:
    """The link as the gateway named it, or satellite when it named none and
    the tracker's radio mode says so."""
    if said:
        return _text(said)
    return "sat" if _int(lte_mode) == LTE_MODE_SATELLITE else None


def feed_is_read() -> bool:
    """True while there is a gateway set that this app may call and has not
    been told to stop calling."""
    cfg = feed_config()
    if not feed_configured(cfg) or address_refusal(cfg):
        return False
    _same_settings(cfg)
    with FEED_LOCK:
        return not FEED_STATE["stopped"]


def gateway_health(now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """What each gateway tracker last said about itself, keyed by unique id.

    From the gateway's own summary where there is one, since it carries an age
    for each part. A tracker on satellite refreshes only its battery and mode,
    and one age for the lot would call its firmware line fresh. Otherwise from
    the last status the feed delivered.

    Only while the feed is being read. What is stored says what a tracker had
    told the gateway when this app last asked. Once the asking has stopped, or
    the last answer is more than five minutes old, it is history, and a page
    that showed it as the tracker's state would be showing a stopped clock.
    """
    now = time.time() if now is None else now
    out: Dict[str, Dict[str, Any]] = {}
    if not feed_is_read():
        return out
    enrolled = track.gateway_tracker_ids()
    if not enrolled:
        return out
    with FEED_LOCK:
        feed_ok_at = FEED_STATE[CHANNEL_FEED]["ok_at"]
    with _feed_db() as db:
        fleet = db.execute("SELECT * FROM tracker_fleet").fetchall()
        statuses = db.execute("SELECT * FROM tracker_status").fetchall()
    for row in fleet:
        unit = str(row["unit"])
        since = now - float(row["fetched_at"])
        if unit not in enrolled or since > HEALTH_MAX_AGE_S:
            continue
        try:
            said = json.loads(row["fleet_json"])
        except ValueError:
            continue
        if not isinstance(said, dict):
            continue

        def part(name: str) -> Dict[str, Any]:
            # Any part is null when the gateway has nothing behind it.
            return said.get(name) if isinstance(said.get(name), dict) else {}

        heard, state, status, charger = part("heard"), part("state"), part("status"), part("charger")
        heard_age = _aged(heard.get("age_s"), since)
        link = _link(heard.get("link"), state.get("lte_mode"))
        out[unit] = {
            "battery_pct": _float(state.get("battery_pct")),
            "battery_age_s": _aged(state.get("age_s"), since),
            "mode": _text(state.get("mode")),
            "link": link,
            "firmware": _text(status.get("firmware")),
            "heard_age_s": heard_age,
            "course_held": status.get("course_held") if isinstance(status.get("course_held"), dict) else None,
            "unsent": _int(status.get("unsent")),
            "on_charger": None if charger.get("on") is None else bool(charger.get("on")),
            "silent": _is_silent(_text(state.get("mode")), link, heard_age),
        }
    # The last status the feed delivered is the latest there is only while the
    # feed is answering: a status stored an hour ago is still the tracker's
    # last word if the feed was read a minute ago and had nothing newer.
    statuses_current = feed_ok_at is not None and now - feed_ok_at <= HEALTH_MAX_AGE_S
    for row in statuses if statuses_current else []:
        unit = str(row["unit"])
        if unit not in enrolled or unit in out:
            continue
        t_ms, received_ms = row["t_ms"], _utc_ms(row["received_utc"])
        heard_age = None if received_ms is None and t_ms is None else max(
            0.0, now - (received_ms if received_ms is not None else t_ms) / 1000.0)
        link = _link(row["link"], row["lte_mode"])
        out[unit] = {
            "battery_pct": row["battery_pct"],
            "battery_age_s": None if t_ms is None else max(0.0, now - t_ms / 1000.0),
            "mode": row["mode"],
            "link": link,
            "firmware": row["firmware"],
            "heard_age_s": heard_age,
            "course_held": (None if row["course_id"] is None
                            else {"course_id": row["course_id"], "revision": row["revision"]}),
            "unsent": row["unsent"],
            "on_charger": None if row["charger_on"] is None else bool(row["charger_on"]),
            "silent": _is_silent(row["mode"], link, heard_age),
        }
    return out


def recent_claims(unit: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """The latest claims, newest first. Of one tracker, or of all of them."""
    limit = max(1, min(1000, int(limit)))
    with _feed_db() as db:
        if unit:
            rows = db.execute("SELECT * FROM tracker_events WHERE unit = ? ORDER BY t_ms DESC, id DESC LIMIT ?",
                              (str(unit), limit)).fetchall()
        else:
            rows = db.execute("SELECT * FROM tracker_events ORDER BY t_ms DESC, id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for row in rows:
        claim = dict(row)
        try:
            claim["conflicts"] = json.loads(claim.get("conflicts") or "[]")
        except ValueError:
            claim["conflicts"] = []
        out.append(claim)
    return out


def _named(number: Optional[int], names: Dict[int, str], sent_name: Optional[str], what: str) -> str:
    """A kind or a method by name. One this app has not been taught is shown
    under the gateway's own name for it, with its number so that it can be
    looked up rather than guessed at: the name the claim came with, or the one
    the gateway listed for that number when it was asked who it is."""
    if number is None:
        return "—"
    if number in names:
        return names[number]
    if not sent_name:
        with FEED_LOCK:
            sent_name = ((FEED_STATE["hello"] or {}).get(f"{what}s") or {}).get(number)
    return f"{sent_name} ({number})" if sent_name else f"{what} {number}"


def describe_claim(claim: Dict[str, Any]) -> Dict[str, str]:
    """A stored claim in the words the Trackers page uses."""
    kind, method = claim.get("kind"), claim.get("method")
    if kind == KIND_LINE:
        what = "crossed the finish line with marks to go (not a finish)"
    elif kind == KIND_START and method == METHOD_EARLY:
        what = "crossed early (not a start)"
    else:
        what = _named(kind, KIND_NAMES, claim.get("kind_name"), "kind")
    how = _named(method, METHOD_NAMES, claim.get("method_name"), "method")
    if method == METHOD_INFERRED and claim.get("mark_dist_m") is not None:
        how += f", {float(claim['mark_dist_m']):.0f} m from the mark"
    # Only a mark claim, and a line crossed with marks to go, are about a mark.
    mark = "—"
    if kind not in (KIND_START, KIND_FINISH):
        if claim.get("mark_code"):
            mark = str(claim["mark_code"])
        elif claim.get("mark_index") is not None:
            mark = f"no. {claim['mark_index']}"
    course = "—"
    if claim.get("course_id") is not None:
        course = str(claim["course_id"])
        if claim.get("revision") is not None:
            course += f" rev {claim['revision']}"
    # Cut to the tenth, not rounded, as every time in the app is cut.
    t_ms = int(claim["t_ms"])
    when = datetime.fromtimestamp(t_ms // 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return {"time": f"{when}.{(t_ms % 1000) // 100}", "unit": str(claim.get("unit") or ""),
            "what": what, "how": how, "mark": mark, "course": course}


def claims_for_page(limit: int = 30) -> List[Dict[str, str]]:
    """The latest claims of this club's gateway trackers, ready to show.
    Empty for a club with no gateway, without opening the feed's database."""
    if not feed_configured() or not track.gateway_tracker_ids():
        return []
    try:
        claims = recent_claims(limit=limit)
    except sqlite3.Error:
        return []
    # The race a claim was made in, by name, where the course was one this app
    # published. Looked up once for each race, not once for each claim.
    names: Dict[str, str] = {}
    try:
        from core import gatewaycourses  # here: that module is built on this one
        for ref in {c.get("race_ref") for c in claims if c.get("race_ref")}:
            names[ref] = gatewaycourses.race_name_for_ref(ref)
    except Exception:
        pass
    return [{**describe_claim(c), "race": names.get(c.get("race_ref") or "", "")} for c in claims]


def page_health(now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """Each gateway tracker's row for the Trackers page, keyed by unique id.

    ``summary`` is the line under "Last reported": its mode, its link, its
    firmware and whether it is on its charger. Empty for a club with no
    gateway, and while the feed is not being read.
    """
    if not feed_configured():
        return {}
    try:
        health = gateway_health(now)
    except sqlite3.Error:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for unit, h in health.items():
        parts = [h["mode"], LINK_TEXT.get(h["link"] or "", h["link"]),
                 f"firmware {h['firmware']}" if h["firmware"] else None,
                 "on charger" if h["on_charger"] else None,
                 # Three of its own sending intervals with nothing heard. No
                 # claim can come from it until it is heard again.
                 "silent: no claim to be expected" if h["silent"] else None]
        out[unit] = {**h, "summary": " · ".join(str(p) for p in parts if p)}
    return out


def apply_health_to_report(report: Dict[str, Dict[str, Any]],
                           health: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Put what the feed knows over track.tracker_report_status, in place.

    Each of the two is taken from whichever heard the tracker more lately. A
    tracker ashore on its charger tells the gateway its state long after it
    has stopped sending positions, so there the feed is the fresher. A tracker
    racing sends a position every few seconds and the summary is fetched once
    a minute, so there the position is, and "last reported 40 s ago" over a
    position five seconds old would be wrong. A row whose age came from the
    feed is marked ``heard_from_feed``, so the page does not call it a fix.
    """
    for unit, said in health.items():
        row = report.get(unit)
        if row is None:
            # No stored fix at all: the row a tracker that has never reported gets.
            row = report[unit] = {"age": None, "rag": "none", "text": "never", **track.battery_reading(None, None)}
        fix_age, heard_age, battery_age = row.get("age"), said["heard_age_s"], said["battery_age_s"]
        if heard_age is not None and (fix_age is None or heard_age < fix_age):
            row.update({"age": heard_age, "rag": track._rag(heard_age), "text": track._fmt_age(heard_age),
                        "heard_from_feed": True})
        if said["battery_pct"] is not None and (
                row.get("battery") is None or fix_age is None
                or (battery_age is not None and battery_age < fix_age)):
            reading = track.battery_reading(said["battery_pct"], battery_age)
            if not reading["battery_stale"]:
                # Not "with the last fix": this one came from the tracker's own
                # report, and there may be no fix at all.
                reading["battery_title"] = ("Reported by the tracker, " + track._fmt_age(battery_age)
                                            if battery_age is not None else
                                            "Reported by the tracker; the gateway did not say when")
            row.update(reading)
    return report


def tracker_report(health: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Dict[str, Any]]:
    """Each tracker's "last reported" and battery, as every page shows them.

    The one place that joins the newest stored position with what the feed
    knows. The Trackers page, its repaint, the dashboard's low-battery warning
    and the assistant's answer all read this, so that they cannot disagree
    about the same tracker. ``health`` is page_health() where the caller has
    already fetched it.
    """
    report = track.tracker_report_status()
    try:
        return apply_health_to_report(report, page_health() if health is None else health)
    except Exception:
        # A dashboard must open whatever the feed's store is doing.
        return report
