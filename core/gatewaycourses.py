"""The club API, slice 3: each race's course sent to its trackers, and the
trackers' own finish claims turned into finishes.

Built on core.gatewayfeed, whose worker calls the two steps here between its
own: ``publish_step`` makes at most one call to the gateway a pass, and
``review_step`` makes none. The contract is the tracker repository's
docs/CLUB-API.md, sections "Courses from a race" and "course_taken"; its example
replies are copied into tests/fixtures/club_api/.

**The course.** For every race from 24 hours before its first warning until it
is over, the document the gateway takes is built afresh from this app's own
model on each pass: the starts, the trackers in each, both lines and the marks.
Its hash is compared with the last one the gateway accepted and the document
is sent only when they differ. There are deliberately no hooks in the places a
race is changed. A postponement, a resumed start, a shortening and its undoing,
a mark or a line corrected, a start plan edited, a boat entered or retired and
a tracker moved to another boat all change the document, and so all reach the
trackers by the one route, including changes made by means nobody thought to
hook.

**The finish.** The owner's decisions (plans/isora-tracker-integration.md,
section 10) bind what a claim may do. The tracker's claim is the finish and
this app's own working from the track is the check. A time the race officer
pressed or typed is never replaced. Whether a claim is recorded at once or
offered for confirmation follows the race's own auto-confirm switch, as this
app's own GPS finishes do. Anything that gives a reason to doubt a finish is
highlighted for the race officer, and the finish still goes through: the
tracker captures the time, and whether the course was sailed is for the race
officer and the competitors to judge.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import gatewayfeed as feed
from core import horn, lines, track
from core.activitylog import log_activity
from core.classconfig import entry_class_labels_map, race_class_config, race_start_schedule, \
    start_for_class_from_schedule
from core.db import get_db, init_db, row_get
from core.races import get_entries, get_race, race_first_start_dt, race_first_warning_dt
from core.racesignals import normalise_postponement_kind
from core.timeutils import parse_dt

# ---------------------------------------------------------------------------
# What a tracker's course can hold, and the gateway's own limits
# ---------------------------------------------------------------------------
MAX_MARKS = 32
MAX_CODE_LEN = 3
MAX_GROUPS = 6
RACE_REF_SHAPE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

# When a race's course is with the gateway.
PUBLISH_AHEAD_S = 24 * 3600          # from a day before its first warning
TRACKING_WINDOW_DEFAULT_H = 36       # to this long after its last start with no time limit, unless Settings says otherwise
TIME_LIMIT_MARGIN_H = 1.0            # after a race's own time limit, before its trackers stop
TIME_LIMIT_MAX_H = 168.0             # a week: more than any race this is for
# A held course runs out 90 minutes after the last document that held it
# (CLUB-API.md, "Held"), so while a race is postponed it is sent again every
# half hour, changed or not. If the hut goes off, the trackers drop to standby
# by themselves within the hour and a half.
HELD_RESEND_S = 30 * 60
# A general recall is made within a minute or two of the start it recalls. One
# logged long after any start is not taken to recall it.
RECALL_WINDOW_S = 10 * 60
# A course refused for a reason the document does not decide (the gateway has
# no courses yet, or answered with something else) is tried again after this,
# doubling to an hour.
RACE_RETRY_FIRST_S = 300.0
RACE_RETRY_MAX_S = 3600.0
HISTORY_ASK_AGAIN_S = 600.0

# The claim and the checks on it.
TOLERANCE_S = 3.0                    # a claim and another finish further apart than this is a doubt
FIX_GAP_MAX_S = track.MARK_SEGMENT_MAX_GAP_S
SEG_GAP_MAX_MS = 10_000
OWN_WORKING_AFTER_S = 120.0          # how far past the claim this app's own working is carried
REVIEW_EVERY_S = 60.0
REVIEW_CLAIMS_DAYS = 3

# Finish sources. A finish this app or a tracker worked out may be replaced by a
# tracker's claim; anything else is a time somebody pressed, typed or imported.
FROM_A_TRACK = ("gps-auto", "gps-confirmed", "tracker")
TRACKER_SOURCE = "tracker"

# What each outcome is called where it is stored.
OUT_RECORDED, OUT_PROPOSED, OUT_HAND, OUT_KEPT = "recorded", "proposed", "hand-time", "kept"
OUT_SHOWN, OUT_AFTER_RESULTS, OUT_TRIAL = "shown", "after-results", "trial"
OUT_DISMISSED, OUT_CLEARED = "dismissed", "cleared"


# ---------------------------------------------------------------------------
# The marks as a tracker's course lists them
# (moved here from scripts/export_races_for_trackers.py, which still uses them)
# ---------------------------------------------------------------------------
def short_codes(codes: List[str]) -> List[str]:
    """Codes cut to what a tracker can hold, kept apart from one another.

    A code the tracker can already hold is left exactly as it is. A longer one
    is cut, and where that would make two different marks read the same, the
    last character is replaced by a digit. The same mark visited twice keeps the
    same code both times.
    """
    out: Dict[str, str] = {}
    taken = {c for c in codes if len(c) <= MAX_CODE_LEN}
    for code in codes:
        if code in out:
            continue
        if len(code) <= MAX_CODE_LEN:
            out[code] = code
            continue
        cut = code[:MAX_CODE_LEN]
        n = 1
        while cut in taken and n <= 9:
            cut = code[:MAX_CODE_LEN - 1] + str(n)
            n += 1
        taken.add(cut)
        out[code] = cut
    return [out[c] for c in codes]


def course_marks(marks: List[Dict[str, Any]], default_radius_m: int, gate_reach_m: int) -> List[Dict[str, Any]]:
    """The marks to be rounded, as a tracker's course lists them.

    Each is given the three figures Race Officer itself tests it with, so that
    a difference in what the two make of a track is a difference in their rules
    and not in what they were told. ``name`` is the mark's full code; the
    gateway ignores it (CLUB-API.md), and it is there for whoever reads the
    document back.
    """
    from core import rounding
    out: List[Dict[str, Any]] = []
    for m, code in zip(marks, short_codes([m["code"] for m in marks])):
        hand = m.get("side") if m.get("side") in ("port", "starboard") else None
        radius = int(m.get("radius_m") or default_radius_m)
        mark = {"code": code, "name": m["code"],
                "lat": round(float(m["lat"]), 7), "lon": round(float(m["lon"]), 7)}
        if m.get("via"):
            # A turning point: passed, either hand, by drawing level with it.
            mark.update({"rounding": "via", "radius_m": radius, "gate_reach_m": int(gate_reach_m)})
        elif hand:
            mark.update({"rounding": hand, "radius_m": radius, "gate_reach_m": int(gate_reach_m),
                         "wrong_side_m": int(round(rounding.undetermined_side_m(m.get("accuracy_m"), radius)))})
        else:
            # A real mark with no hand recorded. Race Officer has no gate for
            # it, only the radius and coming near and leaving. "via" would be
            # wrong: a tracker counts a waypoint from any distance off. A gate
            # of no length leaves the tracker the same two tests.
            mark.update({"rounding": "port", "radius_m": radius, "gate_reach_m": 0, "wrong_side_m": 0})
        out.append(mark)
    return out


def start_for_entry(schedule: List[Dict[str, Any]], label: Optional[str]) -> Optional[Dict[str, Any]]:
    """The start a boat is in, from its class label.

    A boat rated under two rules carries both classes in one label ("IRC2 /
    YTC"), which matches no start's class list as it stands, so each part is
    tried in turn.
    """
    parts = [p.strip() for p in str(label or "").split("/") if p.strip()]
    for part in parts:
        for start in schedule:
            classes = [str(c).strip().lower() for c in start.get("classes") or []]
            if part.lower() in classes:
                return start
    return start_for_class_from_schedule(schedule, label)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _pair(point: Tuple[float, float]) -> List[float]:
    return [round(float(point[0]), 7), round(float(point[1]), 7)]


def utc_text(local: Optional[datetime]) -> Optional[str]:
    """A wall-clock time as the app stores it, as UTC to the whole second.

    A time with no zone is the hut's own, and astimezone() reads it so. Written
    out with a Z stuck on instead, every summer race would be an hour out.
    """
    if local is None:
        return None
    return local.replace(microsecond=0).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(ms: Optional[float], tenths: bool = False) -> str:
    """A moment as the race sheet shows times: the hut's wall clock. Cut, not
    rounded, to the second or the tenth, as every time in the app is cut."""
    if ms is None:
        return "—"
    ms = int(ms)
    text = datetime.fromtimestamp(ms // 1000).strftime("%H:%M:%S")
    return f"{text}.{(ms % 1000) // 100}" if tenths else text


def _seconds(diff_s: float) -> str:
    return f"{diff_s:+.1f} s"


def _local_epoch(value: Any) -> Optional[float]:
    when = parse_dt(str(value or ""))
    return when.timestamp() if when else None


def tracking_window_h() -> float:
    cfg = horn.hardware_config()
    try:
        hours = float(cfg.get("gateway_tracking_window_h") or TRACKING_WINDOW_DEFAULT_H)
    except (TypeError, ValueError):
        hours = TRACKING_WINDOW_DEFAULT_H
    return max(1.0, min(48.0, hours))


def race_time_limit_h(race: Any) -> Optional[float]:
    """The race's own time limit in hours, or its series', or None.

    Set per race on its Course & start tab, or once for a whole series; the
    race's own wins. Nothing, zero or nonsense is None: no limit of its own.
    """
    def hours(value: Any) -> Optional[float]:
        try:
            h = float(value)
        except (TypeError, ValueError):
            return None
        return min(h, TIME_LIMIT_MAX_H) if h > 0 and h == h else None

    own = hours(row_get(race, "time_limit_h", None))
    if own is not None:
        return own
    series_id = row_get(race, "series_id", None)
    if not series_id:
        return None
    try:
        with get_db() as db:
            row = db.execute("SELECT time_limit_h FROM race_series WHERE id = ?", (series_id,)).fetchone()
    except sqlite3.Error:
        return None
    return hours(row[0]) if row else None


def tracking_hours(race: Any) -> float:
    """How long after its last start the race's trackers stay at race rates.

    Its time limit and an hour more, so that a boat still sailing at the limit
    is still tracked; with no time limit, the club's figure from Settings. It
    is a cut-off, not a keep-alive: each tracker stops ten minutes after its own
    finish whatever this says, so it only matters for a boat that never
    finishes. An offshore race must not lose its trackers mid-sea to a figure
    meant for a club race, which is why it is the race's own.
    """
    limit = race_time_limit_h(race)
    return limit + TIME_LIMIT_MARGIN_H if limit is not None else tracking_window_h()


def race_ref(race: Any) -> str:
    """The name a race's course goes under at the gateway: ``r<id>-<created>``.

    The id alone would not do. A backup restored over a database whose ids had
    been given out again would present another race under the same id, and the
    gateway would take that race's document as a change to this one. The time
    the race sheet was made, to the minute, tells the two apart.
    """
    created = parse_dt(str(row_get(race, "created_at", "") or ""))
    ref = f"r{int(race['id'])}" + (f"-{created:%Y%m%d%H%M}" if created else "")
    return ref if RACE_REF_SHAPE.match(ref) else f"r{int(race['id'])}"


def race_for_ref(ref: Any) -> Optional[Any]:
    """The race a reference names, if it is still this one. None otherwise."""
    match = re.match(r"^r(\d+)(?:-\d{12})?$", str(ref or ""))
    if not match:
        return None
    try:
        race = get_race(int(match.group(1)))
    except sqlite3.Error:
        return None
    return race if race is not None and race_ref(race) == str(ref) else None


def race_name_for_ref(ref: Any) -> str:
    race = race_for_ref(ref)
    return str(race["name"] or "") if race is not None else ""


def _contract_at_least(major: int, minor: int) -> bool:
    with feed.FEED_LOCK:
        contract = str((feed.FEED_STATE["hello"] or {}).get("contract") or "")
    match = re.match(r"^(\d+)\.(\d+)", contract)
    return bool(match) and (int(match.group(1)), int(match.group(2))) >= (major, minor)


def _speaks_courses() -> bool:
    """Whether the gateway has said it takes courses: contract 1.2 or later.
    An older gateway would answer each document 404, and there is no point
    asking it."""
    return _contract_at_least(1, 2)


# ---------------------------------------------------------------------------
# The state of a race, as the course sent for it depends on it
# ---------------------------------------------------------------------------
def _events(race_id: int, event_type: str) -> List[Any]:
    with get_db() as db:
        return db.execute("SELECT * FROM race_events WHERE race_id = ? AND event_type = ? ORDER BY id",
                          (race_id, event_type)).fetchall()


def race_abandoned(race: Any) -> bool:
    """Abandoned: the Abandon button pressed since the current first warning,
    or AP over A flying (no more racing today).

    "Since the current first warning", because a race sheet abandoned and then
    given a new start time is being sailed again, and its course is published
    afresh under new numbers, as the gateway does for a document after a DELETE.
    """
    if str(row_get(race, "postponed_at", "") or "").strip() and \
            normalise_postponement_kind(row_get(race, "postponement_kind", "") or "AP") == "AP_A":
        return True
    warning = race_first_warning_dt(race)
    for event in _events(int(race["id"]), "abandon"):
        when = parse_dt(str(event["event_time"] or ""))
        if when is not None and (warning is None or when >= warning):
            return True
    return False


def race_over(race: Any, entries: List[Any]) -> bool:
    """Over: it has entries and none is still RACING. Not race_ended_dt, which
    has an answer for a race with no entries at all."""
    return bool(entries) and all(str(e["status"] or "").upper() != "RACING" for e in entries)


def race_postponed_without_time(race: Any) -> bool:
    """AP is up and the race officer has not yet said when it comes down: every
    start is unknown. Once a time is given the new starts are known, though the
    flag is still up, and are sent at once."""
    return bool(str(row_get(race, "postponed_at", "") or "").strip()) and \
        not str(row_get(race, "postponement_ends_at", "") or "").strip()


def recalled_starts(race: Any, schedule: List[Dict[str, Any]]) -> Dict[int, str]:
    """The starts held by a general recall, by index, with the start time recalled.

    The app records a general recall only as a line in the race log, from the
    General Recall button: event type ``recall``, its label beginning "General
    recall", stamped when pressed and naming no start. So the start it recalls
    is the latest one at or before that moment, and only within a few minutes of
    it. The restart is not recorded as such either: the race officer sets a new
    time for the start.

    Which start a recall applied to is worked out once, the first time the
    recall is seen, and kept with that start's time then. Worked out again on
    every pass, an edit to the start plan made to re-run the recalled start
    would make an earlier start, already racing, the latest before the recall,
    and hold it for good. So only the start kept is held, and only while its
    time is still the one recalled: once the race officer sets it again, it is
    a new start and goes as such.
    """
    ref = race_ref(race)
    try:
        kept = {int(r["event_id"]): r for r in _rows("SELECT * FROM race_recalls WHERE race_ref = ?", (ref,))}
    except sqlite3.Error:
        kept = {}
    out: Dict[int, str] = {}
    for event in _events(int(race["id"]), "recall"):
        if not str(event["label"] or "").strip().lower().startswith("general recall"):
            continue
        event_id = int(event["id"])
        if event_id not in kept:
            # Normally kept when it was logged (freeze_recall). This is for a
            # recall logged some other way, and it works from the start horns
            # the race log shows before it, which a later edit of the plan does
            # not move.
            made = parse_dt(str(event["event_time"] or ""))
            index, at = _start_recalled(race, made, schedule, use_log=True)
            kept[event_id] = {"start_index": index, "start_time": at}
            _keep_recall(ref, event_id, index, at)
        recall = kept[event_id]
        if recall["start_index"] is None:
            continue
        now_at = next((str(s.get("time") or "") for s in schedule if int(s["index"]) == int(recall["start_index"])),
                      None)
        if now_at is not None and now_at == recall["start_time"]:
            out[int(recall["start_index"])] = now_at
    return out


def _start_recalled(race: Any, made: Optional[datetime], schedule: List[Dict[str, Any]],
                    use_log: bool = False) -> Tuple[Optional[int], Optional[str]]:
    """The start a general recall made at ``made`` applied to, and its time.

    From the schedule given, which at the moment of the recall is the schedule
    as it stood then. Afterwards (``use_log``) the race log is preferred:
    the latest start horn the start sequence logged within a few minutes before
    the recall names the start it recalled ("Start 2") and the time it was set
    for then, whatever the plan says now.
    """
    if made is None:
        return None, None
    if use_log:
        names = {str(s.get("name") or ""): int(s["index"]) for s in schedule}
        sounded = []
        for event in _events(int(race["id"]), "horn"):
            try:
                details = json.loads(event["details"] or "{}")
            except ValueError:
                continue
            when = parse_dt(str(event["event_time"] or ""))
            if (when is None or details.get("event_kind") != "horn" or feed._float(details.get("event_sec")) != 0.0
                    or when > made or (made - when).total_seconds() > RECALL_WINDOW_S):
                continue
            index = names.get(str(details.get("start_name") or ""))
            if index is not None and details.get("start_time"):
                sounded.append((when, index, str(details["start_time"])))
        if sounded:
            _when, index, at = max(sounded)
            return index, at
    before = [s for s in schedule if s.get("dt") and s["dt"] <= made
              and (made - s["dt"]).total_seconds() <= RECALL_WINDOW_S]
    start = max(before, key=lambda s: s["dt"]) if before else None
    return (int(start["index"]), str(start["time"])) if start else (None, None)


def _keep_recall(ref: str, event_id: int, index: Optional[int], at: Optional[str]) -> None:
    try:
        with feed._STORE_LOCK, feed._feed_db() as db:
            db.execute("INSERT OR IGNORE INTO race_recalls (race_ref, event_id, start_index, start_time)"
                       " VALUES (?, ?, ?, ?)", (ref, event_id, index, at))
            db.commit()
    except sqlite3.Error:
        pass


def freeze_recall(race_id: int, event_id: int) -> None:
    """Keep which start a General Recall applied to, and that start's time, at
    the moment it is logged, from the start plan as it stands then.

    Worked out later, when the course is next sent, the race officer may by
    then have set the recalled start again (the gateway out of reach, or the
    worker backing off), and the latest start before the recall would then be
    one already racing, held for good. Never raises: the race log line is the
    signal, and this must not stand in its way. Does nothing without a gateway.
    """
    try:
        if not feed.feed_configured():
            return
        race = get_race(int(race_id))
        if race is None:
            return
        with get_db() as db:
            event = db.execute("SELECT * FROM race_events WHERE id = ? AND race_id = ?",
                               (int(event_id), int(race_id))).fetchone()
        if event is None or not str(event["label"] or "").strip().lower().startswith("general recall"):
            return
        index, at = _start_recalled(race, parse_dt(str(event["event_time"] or "")), race_start_schedule(race))
        _keep_recall(race_ref(race), int(event_id), index, at)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------
def _start_line(race: Any) -> Optional[Tuple[Tuple[float, float], Tuple[float, float]]]:
    """The start line as detection is to use it: each end carried out by its
    own extension, as the finish line is (track.race_finish_line_for_detection).
    The gateway extends neither line, so this side must."""
    points = track.race_start_line_points(race)
    if points is None:
        return None
    seaward, shore = points
    line = lines.race_start_line(race)
    return (track._extend_away_from(shore, seaward, lines.end_extension_m(line, "seaward")),
            track._extend_away_from(seaward, shore, lines.end_extension_m(line, "shore")))


def race_units(race: Any, entries: List[Any]) -> Dict[str, Dict[str, Any]]:
    """Every gateway tracker in the race now, by unit: its entry, whether it is
    the entry's own tracker or a trial one, and the start it is in.

    The tracker each entry has **now** (tracker_assigned_for_entry), not the
    last one seen on the boat, which would name a tracker moved to another boat
    twice. Listed whatever the entry's status: a retired boat stays tracked.
    """
    gateway = track.gateway_tracker_ids()
    if not gateway:
        return {}
    schedule = race_start_schedule(race)
    labels = entry_class_labels_map(race_class_config(race), entries)
    out: Dict[str, Dict[str, Any]] = {}
    for e in entries:
        start = start_for_entry(schedule, labels.get(e["id"])) or (schedule[0] if schedule else None)
        index = int(start["index"]) if start else 1
        own = track.tracker_assigned_for_entry(e)
        trial = str(row_get(e, "trial_tracker_unique_id", "") or "").strip()
        for unit, role in ((own, "own"), (trial, "trial")):
            # A tracker is in one group at most, so the first entry to name it
            # keeps it.
            if unit and unit in gateway and unit not in out:
                out[unit] = {"entry_id": int(e["id"]), "role": role, "group": index}
    return out


def build_document(race: Any, entries: Optional[List[Any]] = None
                   ) -> Tuple[Optional[Dict[str, Any]], str, Dict[str, Any]]:
    """The document for this race, as CLUB-API.md "PUT .../course" sets it out.

    Returns (document, "", facts), or (None, why not, facts) when there is
    nothing that may be sent. ``facts`` holds what the document alone does not
    say and the publisher needs: which groups are held and why, and whether the
    course is shortened.
    """
    facts: Dict[str, Any] = {"held": {}, "shortened": None, "units": {}}
    if str(row_get(race, "race_type", "") or "").lower() == "pursuit":
        # Every boat has a start of its own, which one course a group cannot carry.
        return None, "a pursuit race, whose boats each have a start of their own", facts
    try:
        course_set = int(row_get(race, "course_set", 1) or 0)
    except (TypeError, ValueError):
        course_set = 0
    if not course_set:
        return None, "the course is not set yet", facts
    entries = get_entries(int(race["id"])) if entries is None else entries
    units = race_units(race, entries)
    if not units:
        return None, "no gateway tracker is entered", facts
    # Kept with the document, so that each claim can be tied to the entry its
    # tracker stood for when the course it claimed on was given.
    facts["units"] = units
    seq = track.course_rounding_sequence(race)
    if not seq:
        return None, "the course has no marks with a position", facts
    marks = seq[:-1]
    if len(marks) > MAX_MARKS:
        return None, f"the course has {len(marks)} marks and a tracker holds {MAX_MARKS}", facts
    start_line = _start_line(race)
    finish_line = track.race_finish_line_for_detection(race)
    if start_line is None or finish_line is None:
        return None, "its start or finish line has no position", facts
    schedule = race_start_schedule(race)
    if not schedule or not any(s.get("dt") for s in schedule):
        return None, "it has no start time", facts

    postponed = race_postponed_without_time(race)
    recalled = recalled_starts(race, schedule)
    starts: List[Dict[str, Any]] = []
    for start in schedule:
        index = int(start["index"])
        in_group = sorted(u for u, info in units.items() if info["group"] == index)
        if not in_group:
            # A start with no tracker in it has nothing to tell anybody.
            continue
        held = "postponed" if postponed else ("recalled" if index in recalled else "")
        if held:
            facts["held"][str(index)] = held
        starts.append({
            "group": str(index),
            # Null while the start is not known: the group is then held.
            "start_utc": None if held else utc_text(start.get("dt")),
            # The app sounds the start itself at the scheduled time, so the
            # start time is the signal; there is nothing further to say.
            "signalled_utc": None,
            "units": in_group,
        })
    if not starts:
        return None, "no gateway tracker is in any start", facts
    if len(starts) > MAX_GROUPS:
        return None, f"it has {len(starts)} starts with trackers in them and the gateway takes {MAX_GROUPS}", facts
    last_start = max(s["dt"] for s in schedule if s.get("dt"))
    shortened = row_get(race, "shortened_at_index", None)
    facts["shortened"] = None if shortened is None or str(shortened) == "" else str(shortened)
    cfg = track.track_config()
    doc = {
        "name": str(race["name"] or f"Race {race['id']}")[:80],
        "reason": "set",
        "end_utc": utc_text(last_start + timedelta(hours=tracking_hours(race))),
        "force": False,
        "starts": starts,
        # Each end as [lat, lon], "b" the seaward end, as detection is to use them.
        "start_line": {"a": _pair(start_line[1]), "b": _pair(start_line[0])},
        "finish_line": {"a": _pair(finish_line[1]), "b": _pair(finish_line[0])},
        "marks": course_marks(marks, cfg["rounding_radius_m"], cfg["gate_reach_m"]),
    }
    return doc, "", facts


def document_hash(doc: Dict[str, Any], units: Optional[Dict[str, Any]] = None) -> str:
    """The parts of a document the gateway acts on, hashed, and with ``units``
    (the facts build_document returns) which entry each tracker stands for.

    ``name`` and ``reason`` are for people and the record and change nothing a
    tracker holds, so a renamed race is not sent again for that alone. The
    pairs of tracker and entry are never sent, but they are hashed: a tracker
    moved from one boat to another in the same start leaves the document as it
    was, and without them the move would go unnoticed and the tracker's claims
    be given to the boat it left.
    """
    material = {k: v for k, v in doc.items() if k not in ("name", "reason", "force")}
    if units:
        material["entries"] = {u: [info.get("entry_id"), info.get("role")] for u, info in units.items()}
    return "sha256:" + hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":"))
                                      .encode("utf-8")).hexdigest()


def _reason(doc: Dict[str, Any], facts: Dict[str, Any], before: Optional[Dict[str, Any]]) -> str:
    """Why this document is being sent, in the gateway's words, for its record."""
    if not before or before.get("state") != "live" or not before.get("doc_json"):
        return "set"
    try:
        old_doc = json.loads(before["doc_json"])
        old_facts = json.loads(before.get("meta_json") or "{}")
    except ValueError:
        return "corrected"
    held_before = {s.get("group") for s in old_doc.get("starts", []) if s.get("start_utc") is None}
    held_now = set(facts.get("held") or {})
    if held_now - held_before:
        return "postponed" if "postponed" in facts["held"].values() else "recalled"
    if held_before - held_now:
        return "resumed"
    if facts.get("shortened") != old_facts.get("shortened"):
        return "unshortened" if facts.get("shortened") is None else "shortened"
    return "corrected"


# ---------------------------------------------------------------------------
# The store of what was sent and what the gateway said
# ---------------------------------------------------------------------------
def published(ref: str) -> Optional[Dict[str, Any]]:
    with feed._feed_db() as db:
        row = db.execute("SELECT * FROM race_publish WHERE race_ref = ?", (ref,)).fetchone()
    return dict(row) if row else None


def generation(ref: str) -> int:
    """The race's current sailing: begun again by a document sent after the
    gateway was told the race was over, which starts it afresh."""
    with feed._feed_db() as db:
        row = db.execute("SELECT generation FROM race_publish WHERE race_ref = ?", (ref,)).fetchone()
    return int(row["generation"] or 0) if row else 0


def course_history(ref: str, of_generation: Optional[int] = None) -> List[Dict[str, Any]]:
    """Every number and revision the race's groups were given in its current
    sailing (or the one asked for), oldest first. A number from an earlier
    sailing of the same race sheet counts for nothing now."""
    wanted = generation(ref) if of_generation is None else of_generation
    with feed._feed_db() as db:
        rows = db.execute("SELECT * FROM race_courses WHERE race_ref = ? AND generation = ?"
                          " ORDER BY grp, course_id, revision", (ref, wanted)).fetchall()
    return [dict(r) for r in rows]


def _save(ref: str, race_id: int, **values: Any) -> None:
    """Write some of a race's row, making it if need be."""
    with feed._STORE_LOCK, feed._feed_db() as db:
        # 'new' until the gateway accepts a document: a row made only to note a
        # refusal or a retry is no course the gateway holds.
        db.execute("INSERT OR IGNORE INTO race_publish (race_ref, race_id, state) VALUES (?, ?, 'new')",
                   (ref, race_id))
        if values:
            columns = ", ".join(f"{name} = ?" for name in values)
            db.execute(f"UPDATE race_publish SET {columns} WHERE race_ref = ?", (*values.values(), ref))
        db.commit()


def _history_rows(db: sqlite3.Connection, ref: str, rows: Iterable[Any], now: float,
                  reason: Optional[str] = None, of_generation: int = 0) -> None:
    """Keep each number and revision once. A PUT's reply carries no reason for
    each group, so the reason the document was sent with is kept beside it."""
    for g in rows:
        if not isinstance(g, dict):
            continue
        course_id, revision = feed._int(g.get("course_id")), feed._int(g.get("revision"))
        group = feed._text(g.get("group"))
        if course_id is None or revision is None or not group:
            continue
        db.execute(
            "INSERT OR IGNORE INTO race_courses (race_ref, grp, course_id, revision, state, change, in_force_from_utc,"
            " start_utc, reason, recorded_at, generation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ref, group, course_id, revision, feed._text(g.get("state")), feed._text(g.get("change")),
             feed._text(g.get("in_force_from_utc")), feed._text(g.get("start_utc")),
             feed._text(g.get("reason")) or reason, now, of_generation))


def _warnings_of(body: Dict[str, Any]) -> List[str]:
    """Every warning in a reply, the race's own and each group's, made fit to show."""
    said = [w for w in (body.get("warnings") or []) if w] if isinstance(body.get("warnings"), list) else []
    for g in body.get("groups") or []:
        if isinstance(g, dict) and isinstance(g.get("warnings"), list):
            said.extend(w for w in g["warnings"] if w)
    # The gateway repeats each group's warnings among the race's own, so one
    # copy of each is kept, in the order first said.
    out: List[str] = []
    for w in said:
        line = feed._one_line(w)
        if line not in out:
            out.append(line)
    return out[:10]


def store_put_reply(ref: str, race_id: int, doc: Dict[str, Any], doc_hash: str, facts: Dict[str, Any],
                    body: Dict[str, Any], now: Optional[float] = None) -> None:
    """Keep an accepted document, the reply to it, and the numbers it gave."""
    now = time.time() if now is None else now
    held = any(s.get("start_utc") is None for s in doc.get("starts", []))
    with feed._STORE_LOCK, feed._feed_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            held_row = db.execute("SELECT state, generation FROM race_publish WHERE race_ref = ?", (ref,)).fetchone()
            sailing = int(held_row["generation"] or 0) if held_row else 0
            if held_row is None or held_row["state"] != "live":
                # The first document, or the first since the gateway was told
                # the race was over: the gateway starts it afresh, and so does
                # the record of which numbers count.
                sailing += 1
            _history_rows(db, ref, body.get("groups") or [], now, feed._text(doc.get("reason")), sailing)
            units = facts.get("units") or {}
            for g in body.get("groups") or []:
                course_id = feed._int(g.get("course_id")) if isinstance(g, dict) else None
                revision = feed._int(g.get("revision")) if isinstance(g, dict) else None
                if course_id is None or revision is None:
                    continue
                sent = next((s for s in doc.get("starts", []) if s.get("group") == g.get("group")), {})
                for unit in sent.get("units") or []:
                    info = units.get(unit)
                    if not info:
                        continue
                    latest = db.execute(
                        "SELECT entry_id, role FROM course_units_held WHERE race_ref = ? AND generation = ?"
                        " AND course_id = ? AND revision = ? AND unit = ? ORDER BY in_force_ms DESC LIMIT 1",
                        (ref, sailing, course_id, revision, unit)).fetchone()
                    if latest is not None and (int(latest["entry_id"]), latest["role"]) == (
                            int(info["entry_id"]), str(info["role"])):
                        continue        # the same pairing, already on record
                    # From now on this tracker on this course is this entry's:
                    # a tracker moved within a race keeps its course number and
                    # revision, and only the time tells the two boats apart.
                    db.execute("INSERT OR IGNORE INTO course_units_held (race_ref, generation, grp, course_id,"
                               " revision, unit, entry_id, role, in_force_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (ref, sailing, str(g.get("group")), course_id, revision, unit,
                                int(info["entry_id"]), str(info["role"]), int(now * 1000)))
            # A tracker this document took from another race of the club: that
            # race must be sent again, and waits (see _held_by_earlier) until it
            # may have the tracker back.
            taken_from = {str(u.get("taken_from")) for g in body.get("groups") or [] if isinstance(g, dict)
                          for u in g.get("units") or [] if isinstance(u, dict) and u.get("taken_from")} - {ref}
            taken_by: Dict[str, List[str]] = {}
            for g in body.get("groups") or []:
                for u in (g.get("units") or []) if isinstance(g, dict) else []:
                    if isinstance(u, dict) and u.get("taken_from") and str(u["taken_from"]) != ref:
                        taken_by.setdefault(str(u["taken_from"]), []).append(feed._one_line(u.get("id"), 64))
            for other in taken_from:
                note = (f"{', '.join(sorted(taken_by.get(other, [])))} taken by {doc.get('name') or ref} "
                        f"at {_clock(now * 1000)[:5]}")
                db.execute("UPDATE race_publish SET republish = 1, taken_note = COALESCE(taken_note, ?)"
                           " WHERE race_ref = ? AND state = 'live'", (note, other))
            db.execute("DELETE FROM race_course_units WHERE race_ref = ?", (ref,))
            for g in body.get("groups") or []:
                if not isinstance(g, dict):
                    continue
                for u in g.get("units") or []:
                    if not isinstance(u, dict) or not u.get("id"):
                        continue
                    holds = u.get("holds") if isinstance(u.get("holds"), dict) else {}
                    db.execute(
                        "INSERT OR REPLACE INTO race_course_units (race_ref, unit, grp, taken, holds_course_id,"
                        " holds_revision, holds_age_s, link, heard_age_s, taken_from, recorded_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (ref, feed._one_line(u["id"], 64), feed._text(g.get("group")), feed._flag(u.get("taken")),
                         feed._int(holds.get("course_id")), feed._int(holds.get("revision")),
                         feed._float(u.get("holds_age_s")), feed._text(u.get("link")),
                         feed._float(u.get("heard_age_s")), feed._text(u.get("taken_from")), now))
            db.execute("INSERT OR IGNORE INTO race_publish (race_ref, race_id) VALUES (?, ?)", (ref, race_id))
            db.execute(
                "UPDATE race_publish SET race_id = ?, state = 'live', generation = ?, doc_hash = ?, gateway_hash = ?, doc_json = ?,"
                " meta_json = ?, reply_json = ?, warnings = ?, accepted_at = ?, held_sent_at = ?, republish = 0,"
                " refused_hash = NULL, refusal = NULL, refusal_fields = NULL, refused_at = NULL, error = NULL,"
                " next_try_at = 0, backoff_s = 0, deleted_reason = NULL, deleted_at = NULL, deleted_start = NULL,"
                " deleted_reply = NULL, taken_note = NULL WHERE race_ref = ?",
                (race_id, sailing, doc_hash, feed._text(body.get("doc_hash")), json.dumps(doc), json.dumps(facts),
                 json.dumps(body)[:200_000], json.dumps(_warnings_of(body)), now, now if held else None, ref))
            db.commit()
        except BaseException:
            db.rollback()
            raise


def store_history(ref: str, body: Dict[str, Any], now: Optional[float] = None) -> int:
    """Keep the numbers a GET of the race's course lists. Returns how many were new."""
    now = time.time() if now is None else now
    with feed._STORE_LOCK, feed._feed_db() as db:
        before = db.total_changes
        held = db.execute("SELECT generation FROM race_publish WHERE race_ref = ?", (ref,)).fetchone()
        _history_rows(db, ref, body.get("history") or [], now, of_generation=int(held["generation"] or 0) if held else 0)
        db.commit()
        return db.total_changes - before


# ---------------------------------------------------------------------------
# Publishing: one call a pass at most
# ---------------------------------------------------------------------------
# Why a race's course is not being sent is noted each time the race is looked
# at, and believed for this long. A race that has left its window is no longer
# looked at, and its note then lapses rather than being shown for ever.
NOTE_KEPT_S = 600.0


def _note(race_id: int, text: str) -> None:
    with feed.FEED_LOCK:
        if text:
            feed.FEED_STATE["course_notes"][race_id] = (text, time.time())
        else:
            feed.FEED_STATE["course_notes"].pop(race_id, None)


def _notes() -> Dict[int, str]:
    """The notes still current, by race id."""
    now = time.time()
    with feed.FEED_LOCK:
        held = dict(feed.FEED_STATE["course_notes"])
    return {race_id: text for race_id, (text, at) in held.items() if now - at < NOTE_KEPT_S}


def _candidates(now: float) -> List[Tuple[Any, Optional[Dict[str, Any]]]]:
    """Races whose course may need something sent, with what is stored of each.

    Every race in its publishing window, and every race whose course the gateway
    still holds whatever its window, so that one deleted or left over is taken
    back from the gateway. A race sheet deleted outright is listed with no race.
    """
    init_db()
    with get_db() as db:
        races = db.execute("SELECT * FROM races WHERE start_time IS NOT NULL AND TRIM(start_time) != ''"
                           " ORDER BY start_time DESC LIMIT 200").fetchall()
    with feed._feed_db() as db:
        stored = {r["race_ref"]: dict(r) for r in db.execute("SELECT * FROM race_publish")}
    out: List[Tuple[Any, Optional[Dict[str, Any]]]] = []
    seen = set()
    for race in races:
        ref = race_ref(race)
        row = stored.get(ref)
        warning = race_first_warning_dt(race)
        if warning is None:
            continue
        due_from = warning.timestamp() - PUBLISH_AHEAD_S
        # The last start is at most an hour or so after the first warning; the
        # window is worked out exactly once the document is built.
        due_to = warning.timestamp() + tracking_hours(race) * 3600.0 + 6 * 3600.0
        if (due_from <= now <= due_to) or (row and row["state"] == "live"):
            out.append((race, row))
            seen.add(ref)
    # The earliest first, so that of two races sharing trackers the one sailed
    # first has them first (see _held_by_earlier).
    out.sort(key=lambda pair: (str(pair[0]["start_time"] or ""), int(pair[0]["id"])))
    for ref, row in stored.items():
        if ref not in seen and row["state"] == "live":
            out.append((race_for_ref(ref), row))
    return out


def publish_step(now: Optional[float] = None) -> bool:
    """Send, take back or ask about one race's course, if one needs it. True if
    a call was made. Does nothing without a gateway that takes courses."""
    now = time.time() if now is None else now
    cfg = feed.feed_config()
    if not feed._may_call(cfg) or not _speaks_courses():
        return False
    with feed.FEED_LOCK:
        if now < feed.FEED_STATE[feed.CHANNEL_COURSES]["next_try_at"]:
            return False
    candidates = _candidates(now)
    for race, row in candidates:
        ref = row["race_ref"] if race is None else race_ref(race)
        if race is None:
            # The race sheet is gone. Its trackers are released.
            return _delete(cfg, ref, int(row["race_id"]), "over", "", now)
        try:
            made = _plan(cfg, race, ref, row, now, candidates)
        except Exception as exc:
            # One race whose data cannot be worked out is noted against that
            # race, and the others are still sent.
            _note(int(race["id"]), f"its course could not be worked out ({feed._one_line(exc)})")
            continue
        if made is not None:
            return made
    return _ask_history(cfg, now)


# A race whose first warning is this near takes its trackers from an earlier
# race whatever that race's state. Entries are made RACING, and a boat that
# never started is often left so; waiting for the earlier race to be over could
# keep the later race's course from its trackers until after it was sailed.
# Five minutes, not the thirty it was: a tracker still in a race is at race
# rates and takes a new course at its next message, within 30 s (the second
# desk run, 16 December 2026), and thirty minutes took the tracker off a boat
# still sailing when club races are half an hour apart.
TAKE_OVER_S = 5 * 60


def _claimed_finish(ref: str, units: List[str]) -> set:
    """The trackers of `units` that have claimed a finish in race `ref`."""
    if not units:
        return set()
    marks = ",".join("?" for _ in units)
    try:
        rows = _rows(f"SELECT DISTINCT unit FROM tracker_events WHERE race_ref = ? AND kind = 3"
                     f" AND unit IN ({marks})", (ref, *units))
    except sqlite3.Error:
        return set()
    return {r["unit"] for r in rows}


def _sharing(race: Any, doc: Dict[str, Any], candidates: List[Tuple[Any, Optional[Dict[str, Any]]]],
             now: float) -> Tuple[str, List[Tuple[Dict[str, Any], List[str]]]]:
    """Whether this race may be sent, given the other races its trackers are in.

    Returns (why it must wait, or "" if it need not; the earlier races it will
    take trackers from, with which). The gateway gives a tracker to the latest
    document naming it, so a later race sent early would take the trackers of
    an earlier race not yet finished. So:

    * a later race waits while the boat carrying a shared tracker in the earlier
      race is still RACING and the tracker has not claimed a finish in it (only
      that boat: another boat left RACING does not need the tracker; and a
      tracker that has claimed its finish is done with the race, though the
      race officer may not yet have confirmed it);
    * but once the later race's own first warning is under five minutes away
      it takes them anyway, and the earlier race's page says so;
    * and an earlier race does not take back a tracker a later race now holds
      by that rule.

    A race whose own data cannot be worked out is passed over: it must not hold
    up another.
    """
    mine = {u for s in doc["starts"] for u in s["units"]}
    key = (str(race["start_time"] or ""), int(race["id"]))
    warning = race_first_warning_dt(race)
    mine_due = warning is not None and warning.timestamp() - now < TAKE_OVER_S
    notes = _notes()
    waits: List[str] = []
    takes: List[Tuple[Dict[str, Any], List[str]]] = []
    for other, row in candidates:
        if other is None or not row or row["state"] != "live" or int(other["id"]) == int(race["id"]):
            continue
        try:
            if notes.get(int(other["id"]), "").startswith("its course could not"):
                continue
            sent = json.loads(row.get("doc_json") or "{}")
            shared = sorted(mine & {u for s in sent.get("starts", []) for u in s.get("units", [])})
            if not shared:
                continue
            if (str(other["start_time"] or ""), int(other["id"])) < key:
                if race_abandoned(other):
                    continue
                carried = (json.loads(row.get("meta_json") or "{}").get("units") or {})
                status = {int(e["id"]): str(e["status"] or "").upper() for e in get_entries(int(other["id"]))}
                finished = _claimed_finish(row["race_ref"], shared)
                still = [u for u in shared if u not in finished
                         and status.get(int((carried.get(u) or {}).get("entry_id") or 0)) == "RACING"]
                if not still:
                    continue
                if mine_due:
                    takes.append((row, still))
                else:
                    waits.append(f"{', '.join(still)} still racing in {other['name']}")
            else:
                later = race_first_warning_dt(other)
                if later is not None and later.timestamp() - now < TAKE_OVER_S:
                    waits.append(f"{', '.join(shared)} taken by {other['name']}, which starts next")
        except Exception:
            continue
    return "; ".join(waits), takes


def _plan(cfg: Dict[str, str], race: Any, ref: str, row: Optional[Dict[str, Any]], now: float,
          candidates: Optional[List[Tuple[Any, Optional[Dict[str, Any]]]]] = None) -> Optional[bool]:
    """What, if anything, to send for one race. None when it needs nothing."""
    race_id = int(race["id"])
    live = bool(row and row["state"] == "live")
    if row and row["state"] == "deleted" and row.get("deleted_start") == str(race["start_time"] or ""):
        # Taken back from the gateway already, and the start has not been set
        # again since. Sent afresh, it would start the race over under new
        # numbers, which is right for a race re-sailed and wrong for one that
        # has a boat put back to RACING to correct a mistake.
        return None
    if race_abandoned(race):
        _note(race_id, "")
        return _delete(cfg, ref, race_id, "abandoned", str(race["start_time"] or ""), now) if live else None
    entries = get_entries(race_id)
    schedule = race_start_schedule(race)
    starts = [s["dt"] for s in schedule if s.get("dt")]
    window_end = (max(starts) + timedelta(hours=tracking_hours(race))).timestamp() if starts else None
    if race_over(race, entries) or (window_end is not None and now > window_end):
        _note(race_id, "")
        # "over", the day's last race too: since contract 1.3 the gateway keeps
        # the trackers at race rates for its between-races time, so each sends
        # the end of its track after its finish and the next race's course
        # reaches it in seconds; then they drop to standby by themselves.
        # "day_over" parks at once, which cut the desk run's track short.
        return _delete(cfg, ref, race_id, "over", str(race["start_time"] or ""), now) if live else None
    warning = race_first_warning_dt(race)
    if warning is None or now < warning.timestamp() - PUBLISH_AHEAD_S:
        return None
    if row and now < float(row.get("next_try_at") or 0.0):
        return None
    doc, why, facts = build_document(race, entries)
    if doc is None:
        _note(race_id, why)
        return None
    _note(race_id, "")
    doc_hash = document_hash(doc, facts.get("units"))
    forced = bool(row and row.get("force_hash") == doc_hash)
    if row and row.get("refused_hash") == doc_hash and not forced:
        # The gateway refused this very document. Sent again it would be
        # refused again; a change to the race is what it is waiting for, or
        # the race officer's word to send it anyway (force_course).
        return None
    if forced:
        doc["force"] = True
    held = any(s["start_utc"] is None for s in doc["starts"])
    due = (not live or row.get("doc_hash") != doc_hash or bool(row.get("republish"))
           or (held and now - float(row.get("held_sent_at") or 0.0) >= HELD_RESEND_S))
    if not due:
        return None
    waiting, takes = _sharing(race, doc, candidates or [], now)
    if waiting:
        _note(race_id, f"waiting: {waiting}")
        return None
    doc["reason"] = _reason(doc, facts, row)
    return _put(cfg, race, ref, doc, doc_hash, facts, row, now, takes)


FORCE_PROBLEM = '"force" is true'


def needs_force(row: Optional[Dict[str, Any]]) -> bool:
    """Whether the gateway's refusal of the race's document was only that
    marks were added, removed or reordered after a start (contract: refused
    unless "force" is true), so that the race officer may send it anyway."""
    if not row or not row.get("refused_hash") or row.get("force_hash") == row.get("refused_hash"):
        return False
    try:
        fields = json.loads(row.get("refusal_fields") or "[]")
    except ValueError:
        return False
    return bool(fields) and all(isinstance(f, dict) and f.get("path") == "marks"
                                and FORCE_PROBLEM in str(f.get("problem") or "") for f in fields)


def force_course(race: Any, actor: str = "system") -> bool:
    """The race officer's word to send a race's refused document anyway.

    Only for a refusal that was only about marks changed after the start. The
    next pass sends that same document with "force": a new revision, after
    which a boat's next mark may point at another mark, so it is asked, never
    done by itself. A further change to the race makes a new document, which
    is sent without force and may be refused again."""
    ref = race_ref(race)
    row = published(ref)
    if not needs_force(row):
        return False
    _save(ref, int(race["id"]), force_hash=row["refused_hash"], next_try_at=0, backoff_s=0)
    try:
        log_activity("course sent anyway after the start", f"race #{race['id']}", user=actor)
    except Exception:
        pass
    return True


def _race_retry(ref: str, race_id: int, row: Optional[Dict[str, Any]], message: str, now: float,
                wait_s: Optional[float] = None) -> None:
    backoff = float((row or {}).get("backoff_s") or 0.0)
    backoff = min(RACE_RETRY_MAX_S, backoff * 2.0) if backoff else RACE_RETRY_FIRST_S
    _save(ref, race_id, error=feed._one_line(message), backoff_s=backoff,
          next_try_at=now + (backoff if wait_s is None else max(wait_s, 1.0)))


def _put(cfg: Dict[str, str], race: Any, ref: str, doc: Dict[str, Any], doc_hash: str, facts: Dict[str, Any],
         row: Optional[Dict[str, Any]], now: float,
         takes: Optional[List[Tuple[Dict[str, Any], List[str]]]] = None) -> bool:
    race_id = int(race["id"])
    try:
        reply = feed._call(cfg, "PUT", f"/races/{urllib.parse.quote(ref, safe='')}/course", body=doc,
                           headers={"Idempotency-Key": uuid.uuid4().hex})
    except Exception as exc:
        feed._failed(f"could not reach the gateway: {exc}", channel=feed.CHANNEL_COURSES)
        return True
    if not feed._reply_is_current(cfg, reply):
        return True
    if reply.status == 200:
        if not isinstance(reply.body.get("groups"), list):
            feed._failed(feed.NOT_A_GATEWAY, channel=feed.CHANNEL_COURSES)
            return True
        try:
            store_put_reply(ref, race_id, doc, doc_hash, facts, reply.body, now)
        except sqlite3.Error as exc:
            # Not kept, so it is sent again next time, and the gateway answers
            # a document it already has as unchanged.
            feed._failed(f"the gateway's answer could not be stored yet ({exc})", channel=feed.CHANNEL_COURSES)
            return True
        feed._succeeded(reply, channel=feed.CHANNEL_COURSES)
        for taken_row, units in takes or []:
            # Said on the earlier race's page, which would otherwise go on
            # reading as if its trackers still held its course.
            _save(taken_row["race_ref"], int(taken_row["race_id"]),
                  taken_note=(f"{', '.join(units)} taken by {race['name']} at {_clock(now * 1000)[:5]}: "
                              "its first warning was less than 5 minutes away"))
        try:
            log_activity("course sent to the trackers",
                         f"race #{race_id} {doc['reason']}: " + ", ".join(
                             f"start {g.get('group')} course {g.get('course_id')} rev {g.get('revision')}"
                             f" ({g.get('state')})" for g in reply.body["groups"] if isinstance(g, dict)))
        except Exception:
            pass
        return True
    if reply.status == 422:
        # This race's document is wrong, and nothing else is: shown on its
        # page and in Settings, and not sent again until it changes.
        fields = reply.body.get("error", {}).get("fields") if isinstance(reply.body.get("error"), dict) else None
        _save(ref, race_id, refused_hash=doc_hash, refused_at=now,
              refusal=reply.fields_text() or reply.error_message or reply.describe(),
              refusal_fields=json.dumps(fields if isinstance(fields, list) else [])[:20_000])
        feed._succeeded(reply, channel=feed.CHANNEL_COURSES)
        return True
    if feed._stops_the_client(reply, unknown_address_too=False):
        return True
    if reply.status == 404:
        # A good token and no such address: a gateway without courses, though
        # it said otherwise. Asked again for this race in a while.
        _race_retry(ref, race_id, row, reply.describe(), now)
        return True
    feed._failed(reply.describe(), reply.retry_after_s(), channel=feed.CHANNEL_COURSES)
    return True


def _delete(cfg: Dict[str, str], ref: str, race_id: int, reason: str, start: str, now: float) -> bool:
    """Take a race's course back from the gateway.

    Since contract 1.3, "over" and "abandoned" give its trackers the club's
    between-races course, at race rates until the gateway's between-races time
    runs out (the reply's "holding" and "holding_until_utc"); "day_over", which
    this app does not send, parks them at once ("parked")."""
    try:
        reply = feed._call(cfg, "DELETE", f"/races/{urllib.parse.quote(ref, safe='')}/course?reason={reason}")
    except Exception as exc:
        feed._failed(f"could not reach the gateway: {exc}", channel=feed.CHANNEL_COURSES)
        return True
    if not feed._reply_is_current(cfg, reply):
        return True
    if reply.status in (200, 404):
        # 404: the gateway has no course for it (never accepted, or restored
        # from before it was). Nothing is left there to take back.
        _save(ref, race_id, state="deleted", deleted_reason=reason, deleted_at=now, deleted_start=start,
              deleted_reply=json.dumps(reply.body)[:20_000] if reply.status == 200 else None,
              republish=0, next_try_at=0, backoff_s=0, error=None)
        feed._succeeded(reply, channel=feed.CHANNEL_COURSES)
        try:
            log_activity("course taken back from the trackers", f"race #{race_id} ({reason})")
        except Exception:
            pass
        return True
    if feed._stops_the_client(reply, unknown_address_too=False):
        return True
    feed._failed(reply.describe(), reply.retry_after_s(), channel=feed.CHANNEL_COURSES)
    return True


def _ask_history(cfg: Dict[str, str], now: float) -> bool:
    """Ask the gateway for one race's course history, if a claim named a number
    this app has no record of: a database restored from before it was given."""
    with feed.FEED_LOCK:
        wanted = sorted(feed.FEED_STATE["history_wanted"])
        if not wanted:
            return False
        ref = wanted[0]
        feed.FEED_STATE["history_wanted"].discard(ref)
        feed.FEED_STATE["history_asked"][ref] = now
    try:
        reply = feed._call(cfg, "GET", f"/races/{urllib.parse.quote(ref, safe='')}/course")
    except Exception as exc:
        feed._failed(f"could not reach the gateway: {exc}", channel=feed.CHANNEL_COURSES)
        return True
    if not feed._reply_is_current(cfg, reply):
        return True
    if reply.status == 200 and isinstance(reply.body.get("history"), list):
        try:
            if store_history(ref, reply.body, now):
                race = race_for_ref(ref)
                if race is not None:
                    review_race(race, now)
        except sqlite3.Error:
            pass
        feed._succeeded(reply, channel=feed.CHANNEL_COURSES)
        return True
    if not feed._stops_the_client(reply, unknown_address_too=False) and reply.status != 404:
        feed._failed(reply.describe(), reply.retry_after_s(), channel=feed.CHANNEL_COURSES)
    return True


def _want_history(ref: str, now: float) -> None:
    with feed.FEED_LOCK:
        asked = feed.FEED_STATE["history_asked"].get(ref)
        if asked is None or now - asked >= HISTORY_ASK_AGAIN_S:
            feed.FEED_STATE["history_wanted"].add(ref)


# ---------------------------------------------------------------------------
# A finish from a claim
# ---------------------------------------------------------------------------
def results_confirmed(race: Any) -> bool:
    """Whether the race's results have been confirmed.

    In this app that is publishing the series: the published sheet says its
    results are provisional until confirmed by the race officer, and publishing
    is the act that puts them out as the result. Nothing new is invented for it.

    A series is published between races as well as after them, so a publish
    counts for this race only once the race is over (no entry still RACING) and
    only if it was made after the race's last recorded finish. Published while
    the race was being sailed, it said nothing about this race's finishes.
    """
    series_id = row_get(race, "series_id", None)
    if not series_id:
        return False
    entries = get_entries(int(race["id"]))
    if not race_over(race, entries):
        return False
    try:
        from core.resultspublish import latest_published
        latest = latest_published(int(series_id))
    except Exception:
        return False
    if latest is None:
        return False
    published_at = parse_dt(str(row_get(latest, "published_at", "") or ""))
    first = race_first_start_dt(race)
    finishes = [parse_dt(str(e["finish_time"])) for e in entries if e["finish_time"]]
    last = max([f for f in finishes if f is not None] + ([first] if first else []), default=None)
    return bool(published_at and last and published_at > last)


def _rows(sql: str, args: Tuple[Any, ...]) -> List[Dict[str, Any]]:
    with feed._feed_db() as db:
        return [dict(r) for r in db.execute(sql, args)]


def _conflicts(claim: Dict[str, Any]) -> List[int]:
    try:
        said = json.loads(claim.get("conflicts") or "[]")
    except ValueError:
        return []
    return [c for c in said if isinstance(c, int)] if isinstance(said, list) else []


def _own_working(race: Any, entry: Any, claim: Dict[str, Any], start_s: Optional[float]
                 ) -> Tuple[Optional[float], List[Dict[str, Any]]]:
    """This app's own finish from the entry's track, worked out apart from its
    detection: run_finish_detection looks only at RACING entries and is held
    back by a pending proposal, and this check must be made whatever the entry
    holds. Carried to two minutes past the claim, so that a crossing a moment
    after it is still found. Returns (its finish time or None, the fixes)."""
    claim_s = claim["t_ms"] / 1000.0
    since = start_s if start_s is not None else claim_s - 12 * 3600.0
    fixes = track.positions_for_entry_since(entry, since, claim_s + OWN_WORKING_AFTER_S)
    line = track.race_finish_line_for_detection(race)
    seq = track.course_rounding_sequence(race)
    if not fixes or line is None or not seq:
        return None, fixes
    cfg = track.track_config()
    progress = track.boat_course_progress(
        fixes, seq, line[0], line[1], track._course_ref_point(race), cfg["rounding_radius_m"],
        since, track.MIN_FINISH_ELAPSED_S, override=track.entry_next_mark_override(entry),
        gate_reach_m=cfg["gate_reach_m"], as_of_ts=claim_s + OWN_WORKING_AFTER_S)
    return (float(progress["finish_time"]) if progress.get("finished") else None), fixes


def doubts(race: Any, entry: Any, claim: Dict[str, Any], ctx: Dict[str, Any]) -> List[str]:
    """Every reason to look again at a finish resting on this claim, in words.

    None of them holds a finish back. Each is put in front of the race officer
    before the results are confirmed.
    """
    out: List[str] = []
    unit, course_id = claim["unit"], claim.get("course_id")
    claim_s = claim["t_ms"] / 1000.0
    # A mark the tracker did not see rounded and took as passed.
    for mark in ctx["marks"]:
        if mark["unit"] == unit and mark.get("course_id") == course_id and mark.get("method") == feed.METHOD_INFERRED:
            name = mark.get("mark_code") or (f"no. {mark['mark_index']}" if mark.get("mark_index") is not None else "a mark")
            near = f", came within {float(mark['mark_dist_m']):.0f} m" if mark.get("mark_dist_m") is not None else ""
            out.append(f"mark {name} inferred, not seen rounded{near}")
    # This app's own working from the track.
    start_ms = feed._utc_ms(claim.get("start_utc"))
    if start_ms is not None:
        start_s: Optional[float] = start_ms / 1000.0
    else:
        # A claim on a course set by hand says no start; the race's own first
        # start is the nearest this app has.
        first = race_first_start_dt(race)
        start_s = first.timestamp() if first else None
    own, fixes = _own_working(race, entry, claim, start_s)
    if own is None:
        out.append("Race Officer's own working from the track finds no finish")
    elif abs(own - claim_s) > TOLERANCE_S:
        out.append(f"Race Officer's own working puts the finish at {_clock(own * 1000)} "
                   f"({_seconds(own - claim_s)} from the claim)")
    # The fixes either side of the claim.
    before = [f["t"] for f in fixes if f["t"] <= claim_s]
    after = [f["t"] for f in fixes if f["t"] > claim_s]
    seg_gap = claim.get("seg_gap_ms")
    if seg_gap is not None and seg_gap > SEG_GAP_MAX_MS:
        out.append(f"the tracker worked the claim out across a gap of {seg_gap / 1000.0:.0f} s in its fixes")
    elif not before or not after:
        out.append("the fixes around the claim are not yet received")
    elif after[0] - before[-1] > FIX_GAP_MAX_S:
        out.append(f"a gap of {after[0] - before[-1]:.0f} s in the fixes at the claim")
    if track.entry_next_mark_override(entry) is not None:
        out.append("the next mark was moved on by hand")
    # The revision claimed against.
    revisions = [h for h in ctx["history"] if h["grp"] == claim.get("grp") and h["course_id"] == course_id]
    newest = max(revisions, key=lambda h: h["revision"]) if revisions else None
    if newest is not None and claim.get("revision") is not None and newest["revision"] > claim["revision"]:
        issued = feed._utc_ms(newest.get("in_force_from_utc"))
        why = f" ({newest['reason']})" if newest.get("reason") else ""
        out.append(f"claimed on revision {claim['revision']}; revision {newest['revision']}{why} was issued"
                   + (f" at {_clock(issued)}" if issued is not None else ""))
    # The course taken after the start.
    taken = [t for t in ctx["taken"] if t["unit"] == unit and t["course_id"] == course_id and t.get("taken_ms")]
    start_ms = feed._utc_ms(claim.get("start_utc"))
    if taken and start_ms is not None:
        first = min(t["taken_ms"] for t in taken)
        if first > start_ms:
            out.append(f"the tracker took the course at {_clock(first)}, after its start")
    # A time the race officer pressed or typed.
    if _is_hand(entry):
        hand = _local_epoch(entry["finish_time"])
        if hand is not None and abs(hand - claim_s) > TOLERANCE_S:
            out.append(f"the hand time is {_seconds(hand - claim_s)} from the claim")
    if _conflicts(claim) or any(_conflicts(c) for c in ctx["finishes"].get(unit, [])):
        times = ", ".join(_clock(c["t_ms"]) for c in ctx["finishes"].get(unit, []))
        out.append(f"the tracker claimed more than one finish ({times})")
    if claim.get("method") is not None and claim["method"] not in feed.METHOD_NAMES:
        out.append(f"claimed by a method this app does not know ({claim['method']})")
    return out


def _is_hand(entry: Any) -> bool:
    """A finish somebody pressed, typed or brought in: anything not worked out
    from a track."""
    source = str(row_get(entry, "finish_source", "") or "")
    return bool(row_get(entry, "finish_time", "")) and str(row_get(entry, "status", "") or "").upper() == "FINISHED" \
        and source not in FROM_A_TRACK


def _proposals(race_id: int, entry_id: int) -> List[Dict[str, Any]]:
    with get_db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM finish_proposals WHERE race_id = ? AND entry_id = ?"
                                            " ORDER BY id", (race_id, entry_id))]


def _record(race: Any, entry: Any, claim: Dict[str, Any], iso: str, now: float) -> str:
    """Record or offer the finish, as the race's auto-confirm switch says. Returns the outcome."""
    race_id, entry_id = int(race["id"]), int(entry["id"])
    auto = bool(row_get(race, "gps_auto_confirm", 0))
    proposals = _proposals(race_id, entry_id)
    mine = [p for p in proposals if p["source"] == TRACKER_SOURCE and p["detected_time"] == iso]
    racing = str(entry["status"] or "").upper() == "RACING"
    if auto:
        if racing and any(p["status"] == "confirmed" for p in mine):
            # Recorded from this claim before, and taken off by the race officer
            # since. Their undo stands.
            return OUT_CLEARED
        # The horn only for a boat crossing now, and once: a claim that arrives
        # late (a tracker back in signal) is still a finish, and a finish being
        # replaced has already had its horn. Which of the two this is, is
        # decided by the write itself, not by the entry as read before: the
        # app's own detection may have recorded the crossing, with its horn,
        # since then. So first the write over a boat still RACING, with the
        # horn; and only if that found none, the write over a finish worked
        # out from a track, silently.
        fresh = now - claim["t_ms"] / 1000.0 <= track.GPS_FINISH_HORN_MAX_LATE_S
        written = track.record_gps_finish(race_id, entry_id, iso, TRACKER_SOURCE,
                                          fire_horn=bool(track.track_config()["finish_horn"] and fresh),
                                          only_over=())
        if not written:
            written = track.record_gps_finish(race_id, entry_id, iso, TRACKER_SOURCE, fire_horn=False,
                                              only_over=FROM_A_TRACK)
        if not written:
            return OUT_HAND
        with get_db() as db:
            # This app's own detection may have a crossing waiting for the race
            # officer. The claim has settled it.
            db.execute("UPDATE finish_proposals SET status = 'superseded' WHERE race_id = ? AND entry_id = ?"
                       " AND status = 'pending'", (race_id, entry_id))
            # A confirmed proposal, as auto-confirm writes for its own finishes,
            # so the review has the provenance.
            db.execute("INSERT INTO finish_proposals (race_id, entry_id, detected_time, lat, lon, source, status,"
                       " created_at) VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?)",
                       (race_id, entry_id, iso, claim.get("lat"), claim.get("lon"), TRACKER_SOURCE,
                        datetime.now().isoformat(timespec="seconds")))
            db.commit()
        return OUT_RECORDED
    if racing and any(p["status"] == "confirmed" for p in mine):
        # Confirmed from this claim before, and taken off by the race officer
        # since. As under auto-confirm, their undo stands.
        return OUT_CLEARED
    if any(p["status"] == "dismissed" for p in mine):
        return OUT_DISMISSED            # the race officer said no to this one
    if any(p["status"] == "pending" for p in mine):
        return OUT_PROPOSED
    with get_db() as db:
        # One proposal for an entry at a time, and the claim's is the one to
        # put to the race officer. A pending one from this app's own detection
        # gives way to it (its time is still in the reasons, if it differs);
        # a pending one from an earlier claim is moved to this claim's time.
        db.execute("UPDATE finish_proposals SET status = 'superseded' WHERE race_id = ? AND entry_id = ?"
                   " AND status = 'pending'", (race_id, entry_id))
        db.execute("INSERT INTO finish_proposals (race_id, entry_id, detected_time, lat, lon, source, status,"
                   " created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                   (race_id, entry_id, iso, claim.get("lat"), claim.get("lon"), TRACKER_SOURCE,
                    datetime.now().isoformat(timespec="seconds")))
        db.commit()
    return OUT_PROPOSED


def _first_claim(claims: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The claim taken as the finish, of several for the same thing.

    conflicts_with lists only EARLIER claims of the same finish, so the first
    made is the one that names none of the others. Times are no guide: a track
    saved out of signal is claimed against afterwards, and a later claim can
    carry an earlier time. Within one epoch the gateway's numbers rise in the
    order claims were made, which settles anything left.
    """
    ids = {c.get("claim_id") for c in claims if c.get("claim_id") is not None}
    clean = [c for c in claims if not (set(_conflicts(c)) & ids)] or claims
    if len({c.get("epoch") for c in clean}) == 1:
        return min(clean, key=lambda c: (c.get("claim_id") is None, c.get("claim_id") or 0, c["t_ms"]))
    return min(clean, key=lambda c: c["t_ms"])


def _judge(race: Any, entry: Any, claims: List[Dict[str, Any]], ctx: Dict[str, Any],
           now: float) -> Tuple[Dict[str, Any], str, str, List[str]]:
    """What to do with the finish claims an entry's own tracker made on courses
    it was given for this race. Returns (the claim taken, outcome, a note in
    words, reasons for doubt)."""
    claim = _first_claim(claims)
    reasons = doubts(race, entry, claim, ctx)
    when = _clock(claim["t_ms"], True)
    status = str(entry["status"] or "").upper()
    iso = datetime.fromtimestamp(claim["t_ms"] // 1000).isoformat(timespec="seconds")
    if not bool(row_get(race, "gps_finish_enabled", 0)):
        return claim, OUT_SHOWN, f"claimed a finish at {when}; GPS finishes are off for this race", reasons
    if status == "FINISHED" and _is_hand(entry):
        return claim, OUT_HAND, f"claimed a finish at {when}; the hand time is kept", reasons
    if status not in ("RACING", "FINISHED"):
        return claim, OUT_KEPT, f"claimed a finish at {when}; entry is {status}", reasons
    if status == "FINISHED" and str(entry["finish_time"] or "") == iso and \
            str(row_get(entry, "finish_source", "") or "") == TRACKER_SOURCE:
        return claim, OUT_RECORDED, f"finish recorded from the tracker's claim at {when}", reasons
    if status == "FINISHED" and str(entry["finish_time"] or "") == iso and \
            not bool(row_get(race, "gps_auto_confirm", 0)):
        # Race Officer's own working found the same second, and somebody
        # confirmed it. Offering it again would be asking twice.
        return claim, OUT_RECORDED, f"the tracker's claim at {when} agrees with the finish recorded", reasons
    if results_confirmed(race):
        # The results are out. A claim that arrives now is kept, and the race
        # officer told, and the entry is left as it was published.
        return claim, OUT_AFTER_RESULTS, (f"claimed a finish at {when} after the results were published; "
                                          "nothing was changed"), reasons
    outcome = _record(race, entry, claim, iso, now)
    notes = {OUT_RECORDED: f"finish recorded from the tracker's claim at {when}",
             OUT_PROPOSED: f"finish claimed at {when}, waiting for confirmation",
             OUT_DISMISSED: f"finish claimed at {when}, dismissed",
             OUT_CLEARED: f"finish claimed at {when}, recorded and then cleared by hand",
             OUT_HAND: f"claimed a finish at {when}; the hand time is kept"}
    return claim, outcome, notes[outcome], reasons


def _context(ref: str, now: float) -> Dict[str, Any]:
    sailing = generation(ref)
    claims = _rows("SELECT * FROM tracker_events WHERE race_ref = ? ORDER BY t_ms, id", (ref,))
    finishes: Dict[str, List[Dict[str, Any]]] = {}
    for c in claims:
        if c["kind"] == feed.KIND_FINISH:
            finishes.setdefault(c["unit"], []).append(c)
    units = sorted({c["unit"] for c in claims})
    taken = _rows("SELECT * FROM course_taken WHERE unit IN (%s)" % ",".join("?" for _ in units), tuple(units)) \
        if units else []
    mapping: Dict[Tuple[Any, Any, str], List[Dict[str, Any]]] = {}
    for r in _rows("SELECT * FROM course_units_held WHERE race_ref = ? AND generation = ? ORDER BY in_force_ms",
                   (ref, sailing)):
        mapping.setdefault((r["course_id"], r["revision"], r["unit"]), []).append(r)
    # Every number the race was ever given, in any sailing: one from an earlier
    # sailing is known, and not worth asking the gateway about.
    known = {r["course_id"] for r in _rows("SELECT DISTINCT course_id FROM race_courses WHERE race_ref = ?", (ref,))}
    history = course_history(ref, sailing)
    # Each group's start now: the start of the newest number it was given.
    starts: Dict[str, Optional[int]] = {}
    for h in sorted(history, key=lambda h: (h["course_id"], h["revision"])):
        starts[h["grp"]] = feed._utc_ms(h.get("start_utc"))
    return {"history": history, "finishes": finishes, "taken": taken, "mapping": mapping, "starts": starts,
            "known": known,
            "marks": [c for c in claims if c["kind"] == feed.KIND_MARK]}


def _attributed(ctx: Dict[str, Any], ref: str, now: float) -> Dict[Tuple[int, str], List[Dict[str, Any]]]:
    """Each finish claim, by the entry and role its tracker stood for in the
    course number and revision it claimed on, at the claim's own time
    (course_units_held), not by the boat that carries the tracker today. A
    tracker moved after the race leaves its claims where they were made; one
    moved during it gives each claim to the boat it was aboard. A claim whose tracker stood for nobody
    in that course (another race's, one this app has no record of, an earlier
    sailing of this race sheet) is evidence only, and tied to no entry. So is a
    finish claimed before its group's current start: a claim from before a
    restart is not a finish of the race being sailed."""
    out: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
    for unit, claims in ctx["finishes"].items():
        for c in claims:
            held = ctx["mapping"].get((c.get("course_id"), c.get("revision"), unit)) or []
            # The pairing in force at the claim's own time. A claim from before
            # the first pairing on record (clocks a moment apart) takes the first.
            in_force = [m for m in held if m["in_force_ms"] <= c["t_ms"]]
            mapped = in_force[-1] if in_force else (held[0] if held else None)
            if mapped is None:
                if c.get("course_id") not in ctx["known"]:
                    # A number with no record here: perhaps given before this
                    # database was restored. The gateway is asked its history.
                    _want_history(ref, now)
                continue
            start_ms = ctx["starts"].get(mapped["grp"])
            if start_ms is not None and c["t_ms"] < start_ms:
                continue
            out.setdefault((int(mapped["entry_id"]), str(mapped["role"])), []).append(c)
    return out


def _inputs(race: Any, entry: Any, claims: List[Dict[str, Any]], ctx: Dict[str, Any]) -> str:
    """Everything a verdict on an entry rests on, hashed, so that it is worked
    out again only when one of them has changed. The review runs in the feed's
    thread every minute, and a full working of a long track is not cheap."""
    unit = claims[0]["unit"]
    # The newest fix the working reads, not the boat's newest: a finished boat
    # sailing home reports every few seconds, and none of it bears on the claim.
    newest = (track._latest_fix_for("boat_id", int(entry["boat_id"]),
                                    before_ts=_first_claim(claims)["t_ms"] / 1000.0 + OWN_WORKING_AFTER_S)
              if entry["boat_id"] else None)
    material = {
        "claims": [(c["id"], c["t_ms"], c.get("revision"), c.get("conflicts")) for c in claims],
        "history": [(h["grp"], h["course_id"], h["revision"]) for h in ctx["history"]],
        "newest_fix": newest["t"] if newest else None,
        "entry": {k: entry[k] for k in entry.keys()},
        "race": [row_get(race, k, None) for k in ("gps_finish_enabled", "gps_auto_confirm", "start_time",
                                                  "series_id", "shortened_at_index", "course_set")],
        "proposals": [(p["id"], p["status"], p["source"], p["detected_time"])
                      for p in _proposals(int(race["id"]), int(entry["id"]))],
        "taken": sorted((t["course_id"], t["revision"], t.get("taken_ms")) for t in ctx["taken"]
                        if t["unit"] == unit),
        "marks": sorted((m["id"], m.get("method")) for m in ctx["marks"] if m["unit"] == unit),
        "confirmed": results_confirmed(race),
        # The marks and the lines the working walks: a mark corrected changes
        # whether the track shows the course sailed.
        "course": _course_material(race),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _course_material(race: Any) -> str:
    """The course this app's own working walks for a race, hashed."""
    seq = [(m.get("code"), m.get("lat"), m.get("lon"), m.get("side"), m.get("radius_m"))
           for m in track.course_rounding_sequence(race)]
    return hashlib.sha256(json.dumps([seq, track.race_finish_line_for_detection(race)], default=str)
                          .encode("utf-8")).hexdigest()


def _supersede_tracker_proposals(race_id: int, entry_id: int) -> None:
    """Close any tracker proposal still waiting for this entry: what it offered
    no longer stands (a hand time entered, the boat retired, the results out)."""
    with get_db() as db:
        db.execute("UPDATE finish_proposals SET status = 'superseded' WHERE race_id = ? AND entry_id = ?"
                   " AND source = ? AND status = 'pending'", (race_id, entry_id, TRACKER_SOURCE))
        db.commit()


def review_race(race: Any, now: Optional[float] = None) -> int:
    """Look over every finish claim tied to this race, and record, offer or
    keep each as the rules say. Returns how many entries were changed or
    offered. Raises only on a database error reading the claims.

    A claim is tied to the entry its tracker stood for in the course it claimed
    on (see _attributed). A claim from an entry's trial tracker is never
    recorded; it is shown beside the finish with the difference. Only finish
    claims (kind 3) are looked at: a line crossed with marks to go (kind 4) is
    not a finish, and an early start (method 6) is not a start.
    """
    now = time.time() if now is None else now
    ref = race_ref(race)
    ctx = _context(ref, now)
    race_id = int(race["id"])
    entries = {int(e["id"]): e for e in get_entries(race_id)}
    held = {(int(r["entry_id"]), r["role"]): r for r in
            _rows("SELECT * FROM finish_claims WHERE race_ref = ?", (ref,))}
    changed = 0
    kept_keys = set()
    for (entry_id, role), claims in sorted(_attributed(ctx, ref, now).items()):
        entry = entries.get(entry_id)
        if entry is None:
            continue
        kept_keys.add((entry_id, role))
        claim = _first_claim(claims)
        try:
            inputs = _inputs(race, entry, claims, ctx)
            if held.get((entry_id, role), {}).get("inputs") == inputs:
                continue                # nothing it rests on has changed
            if role == "trial":
                finish_s = _local_epoch(entry["finish_time"]) if entry["finish_time"] else None
                diff = f" ({_seconds(claim['t_ms'] / 1000.0 - finish_s)} from the finish)" if finish_s else ""
                outcome, note, reasons = OUT_TRIAL, (f"trial tracker {claim['unit']} claims "
                                                     f"{_clock(claim['t_ms'], True)}{diff}; not recorded"), []
            else:
                before = (entry["finish_time"], entry["status"], entry["finish_source"])
                claim, outcome, note, reasons = _judge(race, entry, claims, ctx, now)
                if outcome not in (OUT_RECORDED, OUT_PROPOSED):
                    _supersede_tracker_proposals(race_id, entry_id)
                entry = next((e for e in get_entries(race_id) if int(e["id"]) == entry_id), entry)
                if (entry["finish_time"], entry["status"], entry["finish_source"]) != before:
                    changed += 1
                    # Worked out again against what the entry now holds, only
                    # when something was written.
                    reasons = doubts(race, entry, claim, ctx)
                elif outcome == OUT_PROPOSED:
                    changed += 1
                # What it rests on now, after anything this pass wrote.
                inputs = _inputs(race, entry, claims, ctx)
        except Exception as exc:
            # One entry that cannot be judged is noted against that entry, and
            # the others are still judged.
            outcome, note, reasons, inputs = "error", f"could not be judged ({feed._one_line(exc)})", [], None
        with feed._STORE_LOCK, feed._feed_db() as db:
            db.execute(
                "INSERT OR REPLACE INTO finish_claims (race_ref, entry_id, role, race_id, unit, event_id, t_ms,"
                " outcome, note, reasons, updated_at, inputs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ref, entry_id, role, race_id, claim["unit"], claim["id"], claim["t_ms"], outcome, note,
                 json.dumps(reasons), now, inputs))
            db.commit()
    # A finding no longer tied to a claim (the entry deleted, the race sheet
    # sailed again) is dropped.
    with feed._STORE_LOCK, feed._feed_db() as db:
        for row in db.execute("SELECT entry_id, role FROM finish_claims WHERE race_ref = ?", (ref,)).fetchall():
            if (int(row["entry_id"]), row["role"]) not in kept_keys:
                db.execute("DELETE FROM finish_claims WHERE race_ref = ? AND entry_id = ? AND role = ?",
                           (ref, row["entry_id"], row["role"]))
        db.commit()
    return changed


def _refs_for_units(units: Iterable[str]) -> set:
    units = list(units)
    if not units:
        return set()
    marks = ",".join("?" for _ in units)
    refs = {r["race_ref"] for r in _rows(f"SELECT DISTINCT race_ref FROM race_course_units WHERE unit IN ({marks})",
                                         tuple(units))}
    refs |= {r["race_ref"] for r in _rows(f"SELECT DISTINCT race_ref FROM tracker_events WHERE unit IN ({marks})"
                                          " AND kind = ? AND race_ref IS NOT NULL", (*units, feed.KIND_FINISH))}
    return refs


def review_after_items(items: Iterable[Any], now: Optional[float] = None) -> int:
    """Review the races a stored batch concerns: those its claims and courses
    taken name, and those of any tracker whose saved track is now all in, since
    the check on a claim is best made against the whole of it."""
    now = time.time() if now is None else now
    refs, units = set(), set()
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("type") in ("claim", "course_taken") and item.get("race_ref"):
            refs.add(str(item["race_ref"]))
        elif item.get("type") == "track_complete" and item.get("unit"):
            units.add(str(item["unit"]))
    refs |= _refs_for_units(units)
    changed = 0
    for ref in sorted(refs):
        race = race_for_ref(ref)
        if race is not None:
            try:
                changed += review_race(race, now)
            except sqlite3.Error:
                continue
    return changed


def review_step(now: Optional[float] = None) -> int:
    """Once a minute, look over every race with a finish claim of the last few
    days again. A hand time typed, a next mark moved, a revision issued or a
    late batch of fixes all change the reasons for doubt, and none of them
    comes by the feed."""
    now = time.time() if now is None else now
    with feed.FEED_LOCK:
        if now - feed.FEED_STATE["last_review_at"] < REVIEW_EVERY_S:
            return 0
        feed.FEED_STATE["last_review_at"] = now
    if not feed.feed_configured():
        return 0
    since = int((now - REVIEW_CLAIMS_DAYS * 86400) * 1000)
    refs = [r["race_ref"] for r in _rows("SELECT DISTINCT race_ref FROM tracker_events WHERE kind = ?"
                                         " AND race_ref IS NOT NULL AND t_ms >= ?", (feed.KIND_FINISH, since))]
    changed = 0
    for ref in refs:
        race = race_for_ref(ref)
        if race is not None:
            try:
                changed += review_race(race, now)
            except sqlite3.Error:
                continue
    return changed


# ---------------------------------------------------------------------------
# What the pages show
# ---------------------------------------------------------------------------
def _course_state(unit_row: Optional[Dict[str, Any]], current: Dict[str, Dict[str, Any]]) -> str:
    if not unit_row:
        return ""
    if unit_row.get("taken"):
        return "holds the current course"
    if unit_row.get("link") == "sat":
        held = unit_row.get("holds_course_id")
        return f"on satellite, holds course {held}" if held is not None else "on satellite, holds no course"
    since = feed._utc_ms((current.get(unit_row.get("grp") or "") or {}).get("in_force_from_utc"))
    return f"not yet taken since {_clock(since)[:5]}" if since is not None else "not yet taken"


def _released_to(row: Dict[str, Any]) -> str:
    """What the gateway said it did with a released race's trackers.

    The time is from this race's own answer: a later race's release moves the
    shared between-races course on, so a tracker may stay at race rates longer.
    """
    try:
        reply = json.loads(row.get("deleted_reply") or "{}")
    except ValueError:
        return ""
    if not isinstance(reply, dict):
        return ""
    if reply.get("holding"):
        until = feed._utc_ms(reply.get("holding_until_utc"))
        if until is not None and until <= time.time() * 1000:
            return " They are back in standby."
        return (f" They stay at race rates for the next race until {_clock(until)[:5]}." if until is not None
                else " They stay at race rates for the next race.")
    if reply.get("parked"):
        return " They are back in standby."
    return ""


def _sent_and_started(race: Any, row: Optional[Dict[str, Any]]) -> bool:
    """Whether the trackers hold the race's course and a start has gone: then
    a new start time or start plan gives them a new course number, and each
    starts again from the start line, forgetting the marks it has rounded."""
    if not row or row.get("state") != "live":
        return False
    try:
        starts = [s["dt"] for s in race_start_schedule(race) if s.get("dt")]
    except Exception:
        return False
    return bool(starts) and min(starts).timestamp() <= time.time()


def race_view(race: Any, entries: List[Any]) -> Optional[Dict[str, Any]]:
    """What the race sheet shows of the trackers' course and claims.

    None, and nothing new on the page, for a club with no gateway or a race with
    no gateway tracker entered.
    """
    if not feed.feed_configured():
        return None
    try:
        units = race_units(race, entries)
        ref = race_ref(race)
        row = published(ref)
        findings = _rows("SELECT * FROM finish_claims WHERE race_ref = ?", (ref,))
        unit_rows = {r["unit"]: r for r in _rows("SELECT * FROM race_course_units WHERE race_ref = ?", (ref,))}
        history = course_history(ref)
    except sqlite3.Error:
        return None
    if not units and not findings:
        return None
    current: Dict[str, Dict[str, Any]] = {}
    for h in history:
        if (h["course_id"], h["revision"]) >= (current.get(h["grp"], {}).get("course_id", -1),
                                               current.get(h["grp"], {}).get("revision", -1)):
            current[h["grp"]] = h
    view: Dict[str, Any] = {"line": "", "refusal": "", "warnings": [], "entries": {}, "notices": [],
                            "force_needed": needs_force(row), "sent_and_started": _sent_and_started(race, row)}
    why = _notes().get(int(race["id"]), "")
    if row and row["state"] == "live" and row.get("taken_note"):
        # Its trackers are with a later race now; "course sent" would mislead.
        view["line"] = f"Trackers taken by a later race: {row['taken_note']}."
    elif why.startswith("waiting"):
        view["line"] = f"Course not sent to the trackers yet, {why}."
    elif row and row["state"] == "deleted":
        view["line"] = ("The trackers were released: the race was "
                        f"{'abandoned' if row['deleted_reason'] == 'abandoned' else 'over'}."
                        + _released_to(row))
    elif row and row.get("accepted_at"):
        try:
            sent = json.loads(row.get("reply_json") or "{}").get("groups") or []
        except ValueError:
            sent = []
        parts = []
        for g in sent:
            if isinstance(g, dict):
                part = f"start {g.get('group')}: course {g.get('course_id')} revision {g.get('revision')}"
                parts.append(part + (", held" if g.get("state") == "held" else ""))
        view["line"] = (f"Course sent to the trackers at {_clock(float(row['accepted_at']) * 1000)[:5]}"
                        + (f" ({'; '.join(parts)})" if parts else "") + ".")
        view["warnings"] = json.loads(row.get("warnings") or "[]")
    else:
        view["line"] = f"Not sent to the trackers: {why}." if why else "Not yet sent to the trackers."
    if row and row.get("refusal"):
        view["refusal"] = (f"The gateway refused the course at {_clock(float(row['refused_at'] or 0) * 1000)[:5]}: "
                           f"{row['refusal']}")
    elif row and row.get("error") and row["state"] != "deleted":
        view["refusal"] = f"The course could not be sent: {row['error']}"
    by_entry: Dict[int, Dict[str, Any]] = {}
    for unit, info in units.items():
        by_entry.setdefault(info["entry_id"], {})["course" if info["role"] == "own" else "trial_course"] = \
            _course_state(unit_rows.get(unit), current) if row and row["state"] == "live" else ""
    entry_by_id = {int(e["id"]): e for e in entries}
    for f in findings:
        entry = entry_by_id.get(int(f["entry_id"]))
        here = by_entry.setdefault(int(f["entry_id"]), {})
        if f["role"] == "trial":
            here["trial"] = f["note"]
            continue
        here["claim_time"] = _clock(f["t_ms"], True)
        finish_s = _local_epoch(entry["finish_time"]) if entry is not None and entry["finish_time"] else None
        # No difference is given where the finish is the claim's own second:
        # the finish was recorded from it, cut to the second as every time is.
        same = finish_s is not None and int(finish_s) == int(f["t_ms"]) // 1000
        here["diff"] = _seconds(f["t_ms"] / 1000.0 - finish_s) if finish_s is not None and not same else ""
        here["note"] = f["note"]
        here["outcome"] = f["outcome"]
        try:
            here["check"] = json.loads(f["reasons"] or "[]")
        except ValueError:
            here["check"] = []
        if f["outcome"] == OUT_AFTER_RESULTS and entry is not None:
            view["notices"].append(f"{entry['boat_name']}: {f['note']}.")
    view["entries"] = by_entry
    return view


def status_text() -> str:
    """What has gone wrong sending courses, for the Settings line. Empty when
    nothing has."""
    with feed.FEED_LOCK:
        channel = dict(feed.FEED_STATE[feed.CHANNEL_COURSES])
    notes = _notes()
    said: List[str] = []
    if channel["error"] and channel["error_at"] and channel["error_at"] > (channel["ok_at"] or 0.0):
        said.append(f"Courses could not be sent to the trackers: {channel['error']}.")
    try:
        rows = _rows("SELECT race_id, refusal, error FROM race_publish WHERE state != 'deleted'"
                     " AND (refusal IS NOT NULL OR error IS NOT NULL) ORDER BY race_id DESC LIMIT 3", ())
    except sqlite3.Error:
        rows = []
    for r in rows:
        race = get_race(int(r["race_id"]))
        name = str(race["name"]) if race is not None else f"race {r['race_id']}"
        if r["refusal"]:
            said.append(f"The gateway refused the course for {name}: {r['refusal']}.")
        else:
            said.append(f"The course for {name} could not be sent: {r['error']}.")
    for race_id, why in sorted(notes.items()):
        if (why.startswith(("a pursuit race", "waiting", "its course could not")) or "a tracker holds" in why
                or "the gateway takes" in why):
            race = get_race(int(race_id))
            name = str(race["name"]) if race is not None else f"race {race_id}"
            said.append(f"{name}'s course is not sent to the trackers: {why}.")
    return " ".join(said)
