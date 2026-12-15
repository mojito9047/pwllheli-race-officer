#!/usr/bin/env python3
"""Write recorded races out as a tracker would have been given them.

The club's own trackers work out for themselves when they start, round each mark
and finish, and claim it. Before one is trusted with a result, the question is
what it would have claimed aboard each boat last season: did it claim a finish
for every boat that finished, and if not, at which mark did it stop.

Answering that takes the tracker's own detection code, run on a PC over a real
boat's track on the course it raced. That code and the tool that runs it
(``server/tools/replay_race.py``) are in the tracker's repository, and its
``docs/REPLAY.md`` sets the race file this script writes: one JSON file a race.

    <out>/race_<id>.json   one race: its starts, its course, its boats and their tracks
    <out>/index.json       every race exported, and what was left out and why
    <out>/README.txt       what Race Officer adds to each race file

    python scripts/export_races_for_trackers.py --list
    python scripts/export_races_for_trackers.py --out runtime/tracker_export
    python scripts/export_races_for_trackers.py --race 96 --race 97
    python scripts/export_races_for_trackers.py --data-dir D:/hut-copy/data

**--data-dir** reads another data folder (an unpacked backup of the hut) in
place of this checkout's. The development databases are not the hut's, and a
race worked out against the wrong pair looks right until a boat comes out empty.
Give it a copy: opening a database brings its layout up to date.

Nothing is written to the races, and nothing leaves this PC. The export holds
boats' names and where they sailed, so keep it out of the repository;
``runtime/`` is ignored by git and left out of the release ZIP.

What the tracks are. Last season's trackers reported every 2 to 61 seconds; a
tracker of the club's own fixes once a second. So this tests the detection's
*logic* on real courses and real sailing, and puts a floor under its timing. It
does not show how accurate a tracker aboard would have been.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ROOT)

os.environ.setdefault("RO_INITIAL_ADMIN_PASSWORD", "export-only")

FORMAT_VERSION = 3
# What a tracker's course can hold. A course past either is exported anyway,
# with a warning, so that the limit is seen rather than worked round here.
MAX_MARKS = 32
MAX_CODE_LEN = 3
# How long after the last boat the course stays in force.
END_MARGIN = timedelta(minutes=30)
# A recorded finish with no crossing of the line this near it is one the track
# does not show. Wide enough for a horn pressed late and a fix a minute apart.
FINISH_SHOWN_WITHIN_S = 120

README = """Recorded races, as a tracker would have been given them
=========================================================

Written by scripts/export_races_for_trackers.py in the Race Officer repository,
for server/tools/replay_race.py in the tracker's. The race file is the one that
tool's docs/REPLAY.md sets out; read that for the fields it uses. All times are
UTC with a Z. Format version %(version)d.

    python server/tools/replay_race.py <this folder>/race_*.json --thin 30 --thin 200

What Race Officer adds, which the replay tool carries or ignores:

race_<id>.json
    "starts"        "start_utc" is the time the start was DUE: the first warning
                    plus five minutes, plus the start's place in the plan. Race
                    Officer records no start for a boat, so nothing here says
                    when the gun really went or when a boat crossed. A fleet
                    that crosses a few seconds before this time reads to a
                    tracker as over early. So a start claim cannot be scored
                    against this data, and a late or missing one says nothing
                    about the finish. "start_crossing_minus_gun_s" on each boat
                    shows how the track sits against the time given.
    "start_line"    the true ends. End "a" is the shore end and "b" the seaward
                    end, on both lines.
    "finish_line"   has each end carried out by its extension already, as Race
                    Officer tests crossings.
    "marks"         the course as it was sailed. In a shortened race these are
                    the marks of the shortened course, as if it had been set
                    that way before the start; "race_officer.shortened" says so.
                    "wrong_side_m" is Race Officer's own figure for the short
                    arm of the gate. A mark with no required hand is written
                    "port" with a gate of no length, which leaves the radius
                    and the come-near-and-leave test, as Race Officer applies
                    to it. "name" is the mark's full code where "code" had to
                    be cut to three characters.
    "boats"         every entry, tracked or not; one never tracked has an empty
                    "track". "group" is which start it was in.

      Which boats to expect a finish from: exactly those with a "finish_utc".
      A boat with a track and no recorded finish (status DNC or DNS) may still
      have sailed the course, and a claim for it is not a false claim.

        "finish_how"   how the recorded finish was come by (below).
        "status"       FINISHED, RACING, RETIRED, DNC, DNS, DNF and the like.
        "crossing_minus_finish_s"
                    where the recorded track crosses the finish line nearest to
                    the recorded finish, less the recorded finish, in seconds.
                    A large figure, or null, means the track does not show the
                    finish that was recorded: the tracker had stopped or frozen,
                    the boat finished on another line, or the time was entered
                    wrongly. No detection could claim that finish from that
                    track, so set those boats aside before counting.
        "finish_shown_by_track"   true where that figure is within %(shown)d s.
        "fix_gap_at_finish_s"     the time between the two fixes either side of
                    the recorded finish: a hole in the track shows here.
        "race_officer_unaided"
                    what Race Officer's own detection makes of the same track
                    on the same course with no help: "marks" rounded of
                    "of", "finished", "finish_utc", and "stopped_at" (the mark
                    it could not get past). This is the fair comparison for a
                    tracker's claims. Where both stop at the same mark, the
                    track does not show that mark being rounded, usually because
                    the mark is recorded in the wrong place.
        "mark_correction"
                    set where the race officer moved the boat on by hand during
                    the race ("next_mark_index", "at_utc"). Race Officer's own
                    detection could not carry that boat round the course, so no
                    claim should be expected past that mark.
        "start_crossing_minus_gun_s"
                    where the track crosses the start line nearest the time the
                    start was due, less that time. Negative is before it.
        "trackers"  the devices the fixes came from. More than one means two
                    tracks are interleaved in "track"; the race's warnings say so.
        "fixes", "usual_interval_s", "sail_no", "class".
    "race_officer"  the race as Race Officer holds it: the true line ends and
                    the extension at each, the marks as it walks them ("side",
                    "via", "radius_m", "neighbourhood_m"), the point the course
                    ends at, and "warnings" to read before trusting the race.
                    "neighbourhood_m" is Race Officer's figure. A tracker also
                    caps the first mark's by half the leg from the middle of the
                    start line, so the two can differ there.

index.json
    "races": one line per race written; "skipped": races left out, and why.
    "local_zone_is_uk": times in the database are the hut's wall clock and are
    converted with the zone of the PC the export ran on. False means every time
    in the export is suspect.

The tracks
    Each runs from the first warning signal (five minutes before the first
    start) to half an hour after the last recorded finish, or to the next
    race's first warning if that is sooner.
    Speed is in knots and course in degrees true; neither affects detection.
    The usual spacing is 2 s to 61 s by tracker, with holes of several minutes.
    Give the fixes as recorded. Filling them in to one a second changes no
    finish; it only changes which test a mark is taken by.
    A tracker of the club's own fixes once a second, so times worked out from
    these are a floor on what it would have done, not a measure of it.

finish_how, as recorded:
    manual-now       the race officer pressed Finish as the boat crossed
    manual           a time typed in by the race officer
    gps-auto         worked out from the track and recorded without confirmation
    gps-confirmed    worked out from the track and confirmed by the race officer
    sailwave-import  brought in from a results file
    race-log-event-N a time rebuilt afterwards from the race's own log
    (empty)          no finish recorded
"""


def _use_data_dir(data_dir: Path) -> None:
    """Point the app at another data folder before anything opens a database."""
    from core import appstate
    import core.track as track
    data_dir = data_dir.resolve()
    if not (data_dir / "race_officer.db").exists():
        sys.exit(f"No race_officer.db in {data_dir}")
    appstate.DATA_DIR = data_dir
    appstate.DB_PATH = data_dir / "race_officer.db"
    for name, parts in (("POLARS_DIR", ("polars",)), ("SAIL_CHARTS_DIR", ("sailcharts",)),
                        ("VIDEO_CLIPS_DIR", ("video_clips",)), ("BRANDING_DIR", ("branding",)),
                        ("BRANDING_MANIFEST_PATH", ("branding", "sponsor_logos.json")),
                        ("SAIL_CHART_PATH", ("DefaultSailChart.txt",))):
        if hasattr(appstate, name):
            setattr(appstate, name, data_dir.joinpath(*parts))
    track.TRACK_DB_PATH = data_dir / "track_positions.db"
    track.TRACK_DB_INITIALIZED = False


def utc_iso(value: Any) -> Optional[str]:
    """A local wall-clock time (as the app stores them) or an epoch, as UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
    else:
        if not isinstance(value, datetime):
            try:
                value = datetime.fromisoformat(str(value))
            except ValueError:
                return None
        # A time with no zone is the hut's local time; astimezone() reads it so.
        dt = value.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt.microsecond < 1000 else (
        dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z")


def _pair(point: Tuple[float, float]) -> List[float]:
    return [round(float(point[0]), 7), round(float(point[1]), 7)]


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
    and not in what they were told.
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
    """The start a boat was in, from its class label.

    A boat rated under two rules carries both classes in one label ("IRC2 /
    YTC"), which matches no start's class list as it stands, so each part is
    tried in turn.
    """
    from core import classconfig
    parts = [p.strip() for p in str(label or "").split("/") if p.strip()]
    for part in parts:
        for start in schedule:
            classes = [str(c).strip().lower() for c in start.get("classes") or []]
            if part.lower() in classes:
                return start
    return classconfig.start_for_class_from_schedule(schedule, label)


def local_zone_is_uk() -> bool:
    """Whether this PC keeps the hut's clock: an hour ahead of UTC in August, level in December."""
    summer = datetime(2026, 8, 8, 12, 0).astimezone().utcoffset()
    winter = datetime(2026, 12, 8, 12, 0).astimezone().utcoffset()
    return summer == timedelta(hours=1) and winter == timedelta(0)


def fix_gap_at(fixes: List[Dict[str, Any]], ts: float) -> Optional[float]:
    """Seconds between the two fixes either side of ``ts``; None outside the track."""
    before = [f["t"] for f in fixes if f["t"] <= ts]
    after = [f["t"] for f in fixes if f["t"] > ts]
    if not before or not after:
        return None
    return round(after[0] - before[-1], 1)


def unaided_result(track: Any, race: Any, fixes: List[Dict[str, Any]], seq: List[Dict[str, Any]],
                   line: Any, start_ts: float, as_of_ts: float, cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What Race Officer's own detection makes of this track, with no help.

    The same walk a finish is detected by, without the race officer's next-mark
    correction. It is what a tracker's claims should be set against: where this
    stops at a mark too, the track does not show that mark being rounded, and a
    tracker that stops there has not got anything wrong.
    """
    after_start = [f for f in fixes if f["t"] >= start_ts]
    if not after_start:
        return None
    try:
        progress = track.boat_course_progress(
            after_start, seq, line[0], line[1], track._course_ref_point(race), cfg["rounding_radius_m"],
            start_ts, track.MIN_FINISH_ELAPSED_S, override=None, gate_reach_m=cfg["gate_reach_m"],
            as_of_ts=as_of_ts)
    except Exception:
        return None
    # The walk counts the finish point with the marks; a course lists it apart.
    n_marks = sum(1 for m in seq[:-1] if not m.get("via"))
    return {"marks": min(int(progress["rounded"]), n_marks), "of": n_marks, "finished": bool(progress["finished"]),
            "finish_utc": utc_iso(progress["finish_time"]) if progress["finished"] else None,
            "stopped_at": None if progress["finished"] else (progress["next_mark"] or "the finish line")}


def nearest_line_crossing(fixes: List[Dict[str, Any]], end_a: Tuple[float, float],
                          end_b: Tuple[float, float], near_ts: float) -> Optional[float]:
    """When the track crosses the line from ``end_a`` to ``end_b``, nearest ``near_ts``.

    Either way across: this says whether the track reaches the line at all
    around the recorded finish, not whether a finish should be claimed. Worked
    in metres on a flat sheet, which is exact enough over the length of a line.
    """
    lat0 = math.radians(end_a[0])

    def xy(lat: float, lon: float) -> Tuple[float, float]:
        return (lon * math.cos(lat0) * 111320.0, lat * 110540.0)

    def turn(u: Tuple[float, float], v: Tuple[float, float], w: Tuple[float, float]) -> float:
        return (v[0] - u[0]) * (w[1] - u[1]) - (v[1] - u[1]) * (w[0] - u[0])

    a, b = xy(*end_a), xy(*end_b)
    best: Optional[float] = None
    for f1, f2 in zip(fixes, fixes[1:]):
        p, q = xy(f1["lat"], f1["lon"]), xy(f2["lat"], f2["lon"])
        d1, d2, d3, d4 = turn(a, b, p), turn(a, b, q), turn(p, q, a), turn(p, q, b)
        if (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0) and d1 != d2:
            t = f1["t"] + (d1 / (d1 - d2)) * (f2["t"] - f1["t"])
            if best is None or abs(t - near_ts) < abs(best - near_ts):
                best = t
    return best


def _trackers_in_track(track: Any, entry: Any, since_ts: float, until_ts: float) -> List[str]:
    """The devices a boat's fixes in this window came from, as they were recorded."""
    loaner = track._entry_loaner(entry)
    if loaner:
        return [loaner]
    if not entry["boat_id"]:
        return []
    try:
        with track.get_track_db() as db:
            rows = db.execute("SELECT DISTINCT unique_id FROM track_positions WHERE boat_id = ?"
                              " AND fix_time >= ? AND fix_time <= ? ORDER BY unique_id",
                              (int(entry["boat_id"]), since_ts, until_ts)).fetchall()
    except Exception:
        return []
    return [str(r["unique_id"]) for r in rows]


def _is_iso(value: Any) -> bool:
    try:
        datetime.fromisoformat(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _median(values: List[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0


def build_race(ro: Any, track: Any, race: Any, not_after_ts: Optional[float] = None
               ) -> Tuple[Optional[Dict[str, Any]], str]:
    """One race as a race file. Returns (document or None, reason if left out).

    ``not_after_ts`` is the next race's first warning: a boat's track is read by
    boat, so without a stop it would run on into the race after.
    """
    from core import classconfig
    race_id = int(race["id"])
    window = track.race_track_window(race)
    if not window:
        return None, "no start time"
    seq = track.course_rounding_sequence(race)
    if len(seq) < 1:
        return None, "no course was set"
    start_line = track.race_start_line_points(race)
    finish_true = track.race_finish_line_points(race)
    finish_line = track.race_finish_line_for_detection(race)
    if not start_line or not finish_true or not finish_line:
        return None, "its start or finish line has no position"

    entries = ro.get_entries(race_id)
    # The window ends two minutes after the last RECORDED finish, which suits a
    # replay to be watched. Here it would cut off a boat that crossed later than
    # its time says, or one with no recorded finish that sailed the course.
    track_end = window[1] + END_MARGIN.total_seconds()
    if not_after_ts is not None:
        # Never short of the window itself: where the next race was started
        # before this one's last boat was home, this race's finishes still count.
        track_end = min(track_end, max(not_after_ts, window[1]))
    tracks: Dict[int, List[Dict[str, Any]]] = {}
    for e in entries:
        fixes = track.positions_for_entry_since(e, window[0], track_end)
        if fixes:
            tracks[int(e["id"])] = fixes
    if not tracks:
        return None, "no boat has a recorded track"

    warnings: List[str] = []
    cfg = track.track_config()
    # The sequence ends at the finish: the centre of the finish line, reached by
    # crossing it and never rounded. Everything before it is a mark.
    marks = seq[:-1]
    if len(marks) > MAX_MARKS:
        warnings.append(f"{len(marks)} marks; a tracker holds {MAX_MARKS}, so it could not be given this course.")
    long_codes = sorted({m["code"] for m in marks if len(m["code"]) > MAX_CODE_LEN})
    if long_codes:
        warnings.append("Mark codes cut to %d characters for the tracker: %s (the full code is each mark's \"name\")."
                        % (MAX_CODE_LEN, ", ".join(long_codes)))
    no_hand = sorted({m["code"] for m in marks if not m.get("via") and m.get("side") not in ("port", "starboard")})
    if no_hand:
        warnings.append("No required hand recorded for: %s. Written as \"via\" (pass either side)."
                        % ", ".join(no_hand))

    schedule = classconfig.race_start_schedule(race)
    labels = classconfig.entry_class_labels_map(classconfig.race_class_config(race), entries)
    groups: Dict[int, Dict[str, Any]] = {}
    boat_group: Dict[int, int] = {}
    for e in entries:
        start = start_for_entry(schedule, labels.get(e["id"]))
        if not start or not start.get("dt"):
            continue
        index = int(start["index"])
        groups.setdefault(index, start)
        boat_group[int(e["id"])] = index
    if not groups:
        return None, "no start time could be worked out for any entry"
    if "pursuit_duration_min" in race.keys() and race["pursuit_duration_min"]:
        warnings.append("A pursuit race: each boat has a start of its own, which one course cannot carry. "
                        "Exported on the first start.")

    boats: List[Dict[str, Any]] = []
    two_devices: List[str] = []
    corrected: List[str] = []
    for e in entries:
        entry_id = int(e["id"])
        fixes = tracks.get(entry_id) or []
        times = [f["t"] for f in fixes]
        finish_ts = None
        if e["finish_time"]:
            try:
                finish_ts = datetime.fromisoformat(str(e["finish_time"])).timestamp()
            except ValueError:
                finish_ts = None
        crossing = (nearest_line_crossing(fixes, finish_line[0], finish_line[1], finish_ts)
                    if finish_ts is not None and fixes else None)
        apart = round(crossing - finish_ts, 1) if crossing is not None else None
        group = boat_group.get(entry_id)
        gun_ts = groups[group]["dt"].timestamp() if group in groups else None
        start_cross = (nearest_line_crossing(fixes, start_line[0], start_line[1], gun_ts)
                       if gun_ts is not None and fixes else None)
        correction = track.entry_next_mark_override(e)
        devices = _trackers_in_track(track, e, window[0], track_end) if fixes else []
        if len(devices) > 1:
            two_devices.append(e["boat_name"] or f"entry {entry_id}")
        if correction:
            corrected.append(e["boat_name"] or f"entry {entry_id}")
        boats.append({
            "id": f"entry-{entry_id}",
            "name": e["boat_name"] or "",
            "group": str(group) if group is not None else None,
            "finish_utc": utc_iso(e["finish_time"]) if finish_ts is not None else None,
            "finish_how": (e["finish_source"] or "") if "finish_source" in e.keys() else "",
            "status": e["status"] or "",
            "sail_no": e["sail_no"] or "",
            "class": labels.get(e["id"]) or "",
            "trackers": devices,
            "fixes": len(fixes),
            "usual_interval_s": _median([b - a for a, b in zip(times, times[1:]) if b > a]),
            "crossing_minus_finish_s": apart,
            "finish_shown_by_track": (apart is not None and abs(apart) <= FINISH_SHOWN_WITHIN_S
                                      ) if (finish_ts is not None and fixes) else None,
            "fix_gap_at_finish_s": fix_gap_at(fixes, finish_ts) if (finish_ts is not None and fixes) else None,
            "start_crossing_minus_gun_s": round(start_cross - gun_ts, 1) if start_cross is not None else None,
            "mark_correction": ({"next_mark_index": correction["idx"], "at_utc": utc_iso(correction["t"])}
                                if correction else None),
            "race_officer_unaided": (unaided_result(track, race, fixes, seq, finish_line, gun_ts, track_end, cfg)
                                     if (fixes and gun_ts is not None) else None),
            "track": [[round(f["t"], 3), round(f["lat"], 7), round(f["lon"], 7),
                       None if f.get("speed_kn") is None else round(f["speed_kn"], 2),
                       None if f.get("course_deg") is None else round(f["course_deg"], 1)] for f in fixes],
        })
    off = [b["name"] for b in boats if b["finish_shown_by_track"] is False]
    if off:
        warnings.append("The recorded track does not show the recorded finish (no crossing of the finish line "
                        "within %d s of it) for: %s." % (FINISH_SHOWN_WITHIN_S, ", ".join(off)))

    if corrected:
        warnings.append("The race officer moved these boats on to their next mark by hand, so Race Officer's own "
                        "detection could not carry them round and no claim is expected past that mark: "
                        + ", ".join(corrected) + ".")
    if two_devices:
        warnings.append("Fixes from more than one tracker are interleaved in the track of: "
                        + ", ".join(two_devices) + ".")
    sailed_unfinished = [b["name"] for b in boats if b["track"] and not b["finish_utc"]]
    if sailed_unfinished:
        warnings.append("A track and no recorded finish (a claim for one of these is not a false claim): "
                        + ", ".join(sailed_unfinished) + ".")
    early = [b for b in boats if b["start_crossing_minus_gun_s"] is not None
             and -120 <= b["start_crossing_minus_gun_s"] < 0]
    tracked_n = sum(1 for b in boats if b["track"])
    if tracked_n and len(early) * 2 > tracked_n:
        warnings.append("Most tracked boats cross the start line in the two minutes before the start was due, "
                        "so the time given is probably late and a tracker would read them as over early.")
    shortened = race["shortened_at_index"] if "shortened_at_index" in race.keys() else None
    doc = {
        "race_ref": f"race-{race_id}",
        "name": race["name"] or "",
        "starts": [{"group": str(index), "start_utc": utc_iso(groups[index]["dt"]),
                    "name": groups[index].get("name") or f"Start {index}",
                    "classes": groups[index].get("classes") or []} for index in sorted(groups)],
        "end_utc": utc_iso(track_end),
        # (seaward, shore) as the app holds a line; the tracker's "b" is seaward.
        "start_line": {"a": _pair(start_line[1]), "b": _pair(start_line[0])},
        "finish_line": {"a": _pair(finish_line[1]), "b": _pair(finish_line[0])},
        "marks": course_marks(marks, cfg["rounding_radius_m"], cfg["gate_reach_m"]),
        "boats": boats,
        "race_officer": {
            "format_version": FORMAT_VERSION,
            "race_id": race_id,
            "course_no": race["course_no"],
            "shortened": shortened is not None and str(shortened) != "",
            "first_warning_utc": utc_iso(race["start_time"]),
            "window_utc": [utc_iso(window[0]), utc_iso(window[1])],
            "tracks_end_utc": utc_iso(track_end),
            "start_line": {"seaward": _pair(start_line[0]), "shore": _pair(start_line[1])},
            "finish_line": {"seaward": _pair(finish_true[0]), "shore": _pair(finish_true[1])},
            "finish_extension_m": {"seaward": float(track.race_finish_line_extension_m(race, "seaward")),
                                   "shore": float(track.race_finish_line_extension_m(race, "shore"))},
            "finish_point": [seq[-1]["lat"], seq[-1]["lon"]],
            "gate_reach_m": cfg["gate_reach_m"],
            "marks": [{"index": i, "code": m["code"], "parent": m.get("parent"), "lat": m["lat"], "lon": m["lon"],
                       "side": m.get("side"), "via": bool(m.get("via")),
                       "radius_m": m.get("radius_m") or cfg["rounding_radius_m"],
                       "neighbourhood_m": m.get("neighbourhood_m")} for i, m in enumerate(marks)],
            "warnings": warnings,
        },
    }
    return doc, ""


def index_line(doc: Dict[str, Any], file_name: str) -> Dict[str, Any]:
    boats = doc["boats"]
    finished_tracked = [b for b in boats if b["finish_utc"] and b["track"]]
    return {"race_id": doc["race_officer"]["race_id"], "name": doc["name"],
            "first_warning_utc": doc["race_officer"]["first_warning_utc"], "file": file_name,
            "starts": len(doc["starts"]), "marks": len(doc["marks"]), "boats": len(boats),
            "tracked": sum(1 for b in boats if b["track"]),
            "finished": sum(1 for b in boats if b["finish_utc"]),
            "finished_and_tracked": len(finished_tracked),
            "finish_shown_by_track": sum(1 for b in finished_tracked if b["finish_shown_by_track"]),
            "warnings": len(doc["race_officer"]["warnings"])}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Export recorded races for the tracker's own detection to be run over.")
    parser.add_argument("--data-dir", help="read this data folder (a copy of the hut's) instead of the checkout's")
    parser.add_argument("--out", default=os.path.join(_ROOT, "runtime", "tracker_export"),
                        help="folder to write (default: runtime/tracker_export)")
    parser.add_argument("--race", type=int, action="append", help="a race id; repeat for more (default: every race)")
    parser.add_argument("--since", help="only races whose first warning is on or after this date (YYYY-MM-DD)")
    parser.add_argument("--list", action="store_true", help="list the races and what each has, and write nothing")
    args = parser.parse_args(argv)

    if args.data_dir:
        _use_data_dir(Path(args.data_dir))
    import app as ro
    import core.track as track
    if args.data_dir:
        # The courses, marks and lines were read at import from the checkout.
        ro.reload_course_mark_data()
    with ro.app.app_context():
        ro.init_db()
        with ro.get_db() as db:
            races = db.execute("SELECT * FROM races ORDER BY start_time, id").fetchall()
        if args.race:
            wanted = set(args.race)
            races = [r for r in races if int(r["id"]) in wanted]
            missing = wanted - {int(r["id"]) for r in races}
            if missing:
                print("Not found: race " + ", ".join(str(m) for m in sorted(missing)), file=sys.stderr)
        if args.since:
            races = [r for r in races if str(r["start_time"] or "") >= args.since]

        out_dir = Path(args.out)
        if not args.list:
            out_dir.mkdir(parents=True, exist_ok=True)
        exported: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        # Every race's first warning, so a track stops where the next race begins.
        with ro.get_db() as db:
            warnings_at = sorted(
                datetime.fromisoformat(str(r["start_time"])).timestamp()
                for r in db.execute("SELECT start_time FROM races WHERE start_time IS NOT NULL AND start_time != ''")
                if _is_iso(r["start_time"]))
        uk = local_zone_is_uk()
        if not uk:
            print("WARNING: this PC is not on UK time. The database holds the hut's wall clock, and it is "
                  "converted with this PC's zone, so every time in the export is suspect.", file=sys.stderr)
        for race in races:
            try:
                this_warning = datetime.fromisoformat(str(race["start_time"])).timestamp()
                following = next((t for t in warnings_at if t > this_warning), None)
            except (TypeError, ValueError):
                following = None
            try:
                doc, reason = build_race(ro, track, race, following)
            except Exception as exc:        # one bad race must not lose the rest
                doc, reason = None, f"could not be exported: {exc.__class__.__name__}: {exc}"
            if not doc:
                skipped.append({"race_id": int(race["id"]), "name": race["name"] or "",
                                "first_warning": race["start_time"], "reason": reason})
                continue
            file_name = f"race_{int(race['id'])}.json"
            if not args.list:
                (out_dir / file_name).write_text(json.dumps(doc, separators=(",", ":")) + "\n", encoding="utf-8")
            exported.append(index_line(doc, file_name))

        print(f"{'Race':>5}  {'First warning (UTC)':<21} {'Starts':>6} {'Marks':>5} {'Boats':>5} "
              f"{'Tracked':>7} {'Finished':>8} {'Shown':>5}  Name")
        for r in exported:
            print(f"{r['race_id']:>5}  {r['first_warning_utc'] or '':<21} {r['starts']:>6} {r['marks']:>5} "
                  f"{r['boats']:>5} {r['tracked']:>7} {r['finished']:>8} {r['finish_shown_by_track']:>5}  {r['name']}"
                  + (f"  [{r['warnings']} warning(s)]" if r["warnings"] else ""))
        print("\nFinished: boats with a recorded finish. Shown: of those with a track, how many tracks"
              "\ncross the finish line within %d s of the recorded time." % FINISH_SHOWN_WITHIN_S)
        print(f"\n{len(exported)} race(s) with a track; {len(skipped)} left out"
              + ("." if not skipped else ":"))
        reasons: Dict[str, int] = {}
        for s in skipped:
            reasons[s["reason"]] = reasons.get(s["reason"], 0) + 1
        for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
            print(f"  {count:>4}  {reason}")
        if args.list:
            return 0
        (out_dir / "index.json").write_text(json.dumps(
            {"format_version": FORMAT_VERSION, "written_utc": utc_iso(datetime.now()),
             "local_zone_is_uk": uk,
             "races": exported, "skipped": skipped}, indent=2) + "\n", encoding="utf-8")
        (out_dir / "README.txt").write_text(
            README % {"version": FORMAT_VERSION, "shown": FINISH_SHOWN_WITHIN_S}, encoding="utf-8")
        print(f"\nWritten to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
