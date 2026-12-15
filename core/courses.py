"""Course geometry: mark expansion, leg building, length and recommendation.

Extracted from app.py. Reads the fixed-course and mark data from core.appstate
(so a backup restore that reloads that data is reflected here) and uses the pure
geometry helpers from core.timeutils. No Flask, request-context or database
access -- functions take race rows / course dicts as arguments.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import appstate, startfinish
from core.timeutils import angular_diff, bearing_deg, haversine_nm
from core.polars import (  # leg analysis needs the speed/sail model
    leg_side, point_of_sail, sail_for, target_speed_info_for,
)
from core.timeutils import angular_diff


def wind_in_range(twd: float, start: float, end: float) -> bool:
    """Return whether a wind direction falls inside a wrapped compass range."""
    twd = twd % 360
    start = start % 360
    end = end % 360
    if start <= end:
        return start <= twd <= end
    return twd >= start or twd <= end


def course_wind_score(course: Dict[str, Any], twd: float) -> float:
    """Score how well a fixed course's wind band matches the current wind."""
    rng = course["wind_range_deg"]
    if wind_in_range(twd, rng["from"], rng["to"]):
        return 0.0
    return angular_diff(twd, float(course["wind_bearing_deg"]))


def recommend_courses(twd: float, target_minutes: float, average_speed_kn: float) -> List[Dict[str, Any]]:
    """Rank fixed courses from the CHPSC course list for a given wind direction and target length."""
    target_nm = max(0.1, average_speed_kn * target_minutes / 60.0)
    rows = []
    for c in appstate.COURSES:
        wind_score = course_wind_score(c, twd)
        numeric_length = course_numeric_length(c)
        length_score = abs(numeric_length - target_nm)
        # Wind suitability dominates. Within a wind band, favour length match.
        score = wind_score * 10.0 + length_score
        rows.append({**c, "length_nm": round(numeric_length, 2), "wind_score": wind_score, "length_score": length_score, "target_nm": target_nm, "score": score})
    return sorted(rows, key=lambda r: (r["score"], r["length_score"]))


def is_waypoint(mark: str) -> bool:
    """Is this mark a waypoint rather than something boats round?

    A waypoint exists to bend a leg. Pwllheli's long courses run west past the
    Llyn peninsula, and a straight line from mark 2 to the Gwylan Islands crosses
    Mynytho, Llangian and Trwyn Cilan: the chart draws a course over land, the leg
    measures 10.9 nm against the 13.1 nm actually sailed, and a single bearing of
    243T stands in for a 211T reach followed by a 278T broad reach — so the polar
    projection is wrong for both halves of it.

    Boats are not asked to round a waypoint and it is not a mark: it stays off the
    course board, out of the announcement, out of the shortening options and out of
    the mark count. It is in the geometry only, and the course simply changes
    direction there.
    """
    return bool((appstate.MARKS.get(str(mark or "").strip().upper()) or {}).get("waypoint"))


def course_marks_only(course: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The course as the race officer and the competitors see it: no waypoints."""
    return [m for m in (course.get("marks") or [])
            if not is_waypoint(str(m.get("mark", "")))]


def mark_display_code(mark: str) -> str:
    """Return the label to show for a mark or compound-mark corner."""
    code = str(mark or "").strip().upper()
    return str(appstate.MARKS.get(code, {}).get("display") or code)


def compound_mark_components(mark: str, rounding: str) -> List[str]:
    """Return the geometry marks used for a course mark and rounding direction.

    Normal marks expand to themselves. Compound marks, such as Y and A,
    expand to their component corner marks in the order boats must round them.
    The parent mark is still retained in the course sequence for course-board
    display and audio announcements.
    """
    code = str(mark or "").strip().upper()
    md = appstate.MARKS.get(code) or {}
    rounding_key = "starboard" if str(rounding or "").lower().startswith("s") else "port"
    order = md.get("rounding_order") if isinstance(md.get("rounding_order"), dict) else {}
    selected = order.get(rounding_key)
    if selected:
        return [str(m).strip().upper() for m in selected if str(m).strip().upper() in appstate.MARKS]
    components = md.get("components") if isinstance(md.get("components"), list) else []
    components = [str(m).strip().upper() for m in components if str(m).strip().upper() in appstate.MARKS]
    if components:
        return list(reversed(components)) if rounding_key == "starboard" else components
    return [code]


def _line_end_point(code: str, display: str, rounding: str,
                    at: Optional[Tuple[float, float]]) -> Dict[str, Any]:
    """A course point that is the centre of a line rather than a mark. It carries
    its own position, because there is no mark to look it up by."""
    return {"mark": code, "display_mark": display, "rounding": rounding, "token": code,
            "parent_mark": code, "is_compound_component": False,
            "virtual": True, "lat": at[0], "lon": at[1]}


def point_position(point: Dict[str, Any], marks: Optional[Dict[str, Any]] = None
                   ) -> Optional[Tuple[float, float]]:
    """Where a course point is: its own position for a line centre, else its mark's."""
    if point.get("virtual"):
        return (float(point["lat"]), float(point["lon"]))
    row = (appstate.MARKS if marks is None else marks).get(str(point.get("mark") or "")) or {}
    if row.get("lat") is None or row.get("lon") is None:
        return None
    return (float(row["lat"]), float(row["lon"]))


def _usual_line_ends(course: Optional[Dict[str, Any]] = None
                     ) -> Tuple[Optional[Tuple[float, float]], Optional[Tuple[float, float]], List[str]]:
    """The ends of a course measured for no particular race: the lines a fixed
    course names in courses.json, else the club's usual ones."""
    from core import lines
    start_key, finish_key = lines.course_line_keys(course)
    start = lines.line_by_key(start_key) or lines.default_start_line()
    finish = lines.line_by_key(finish_key) or lines.default_finish_line()
    return (lines.line_centre(start), lines.line_centre(finish), lines.line_marks(finish))


def expand_course_points(course: Dict[str, Any], start_at_mark: Optional[str] = None) -> List[Dict[str, Any]]:
    """Expand a course sequence into physical points for geometry/charting.

    Compound parent marks remain in `course["marks"]` for course-board display,
    but this expanded list contains the actual corner coordinates used for leg
    lengths, TWA analysis and chart plotting.

    **Every course runs from the centre of its start line to the centre of its
    finish line.** The ends are a race's own (``start_point`` / ``finish_point``,
    stamped by course_for_race) or the club's usual lines. A course ending on a
    buoy that is part of its finish line -- every fixed course ends "Op" -- has
    that buoy replaced by the line's centre, because boats finish by crossing the
    line there, not by going round it; a course ending anywhere else gets a last
    leg to the line, exactly as a shortened course does. Either way the run in to
    the finish is counted, which for a passage race to a line between two points
    on a harbour wall is most of the race. ``start_at_mark`` is the old way of
    starting from a buoy, still honoured where nothing better is known.
    """
    points: List[Dict[str, Any]] = []
    usual_start, usual_finish, usual_marks = _usual_line_ends(course)
    start_at = course.get("start_point")
    start_at = tuple(start_at) if start_at else (None if start_at_mark else usual_start)
    if start_at:
        points.append(_line_end_point("START", "Start", "start", start_at))
    else:
        start_code = str(start_at_mark or course.get("start_mark") or startfinish.start_mark()).strip().upper()
        points.append({
            "mark": start_code,
            "display_mark": mark_display_code(start_code),
            "rounding": "start",
            "token": start_code,
            "parent_mark": start_code,
            "is_compound_component": False,
        })
    for item in course.get("marks", []):
        parent = str(item.get("mark", "")).strip().upper()
        if is_waypoint(parent):
            # In the geometry, and nowhere else. No rounding, so no port/starboard
            # colouring on the chart and nothing for the board to print.
            points.append({
                "mark": parent, "display_mark": mark_display_code(parent),
                "rounding": "via", "token": parent, "parent_mark": parent,
                "parent_display": mark_display_code(parent),
                "is_compound_component": False, "waypoint": True,
            })
            continue
        rounding = "starboard" if str(item.get("rounding", "port")).lower().startswith("s") else "port"
        token = str(item.get("token") or f"{parent}{rounding[0]}")
        components = compound_mark_components(parent, rounding)
        for comp in components:
            points.append({
                "mark": comp,
                "display_mark": mark_display_code(comp),
                "rounding": rounding,
                "token": token,
                "parent_mark": parent,
                "parent_display": mark_display_code(parent),
                "is_compound_component": comp != parent,
            })
    finish_at = course.get("finish_point")
    finish_at = tuple(finish_at) if finish_at else usual_finish
    on_line = course.get("finish_line_marks")
    on_line = list(on_line) if on_line is not None else usual_marks
    if finish_at:
        # The last mark, if it is one of the finish line's buoys, is the line.
        last = points[-1]["parent_mark"] if len(points) > 1 else ""
        if last and str(last).upper() in {str(m).upper() for m in on_line}:
            while len(points) > 1 and points[-1]["parent_mark"] == last:
                points.pop()
        points.append(_line_end_point("FINISH", "Finish", "finish", finish_at))
    return points


def course_ends_off_line(course: Dict[str, Any]) -> bool:
    """Whether a course's last mark is somewhere other than its finish line --
    so the board shows "→ Finish", as it does for a shortened course."""
    marks = course.get("lap_marks") or course.get("marks") or []
    if not marks:
        return False
    last = str((marks[-1].get("mark") if isinstance(marks[-1], dict) else marks[-1]) or "").upper()
    on_line = course.get("finish_line_marks")
    on_line = list(on_line) if on_line is not None else _usual_line_ends(course)[2]
    return last not in {str(m).upper() for m in on_line}


def selectable_mark_names() -> List[str]:
    """Return mark names that should appear on course-board/manual-course pickers."""
    return sorted([m for m, md in appstate.MARKS.items() if not md.get("hidden_from_picker")], key=mark_sort_key)


def course_length_nm(course: Dict[str, Any],
                    marks: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """Estimate a course length from its sequence of positioned marks."""
    legs = course_legs(course, marks=marks)
    distances = [leg.get("distance_nm") for leg in legs if leg.get("distance_nm") is not None]
    if not distances or len(distances) != len(legs):
        return None
    return sum(float(d) for d in distances)


def course_uses_compound_marks(course: Dict[str, Any]) -> bool:
    """Return whether a course contains parent compound marks."""
    return any((appstate.MARKS.get(str(m.get("mark", "")).strip().upper()) or {}).get("compound") for m in course.get("marks", []))


def course_numeric_length(course: Dict[str, Any]) -> float:
    """Return a numeric course length, recalculating compound-mark courses."""
    if course_uses_compound_marks(course):
        computed = course_length_nm(course)
        if computed is not None:
            return float(computed)
    try:
        return float(course.get("length_nm"))
    except Exception:
        computed = course_length_nm(course)
        return float(computed) if computed is not None else 999.0


def course_for_display(course: Dict[str, Any]) -> Dict[str, Any]:
    """Return a course copy with computed length when compound marks are present."""
    c = dict(course)
    if course_uses_compound_marks(c):
        length = course_length_nm(c)
        if length is not None:
            c["length_nm"] = round(length, 2)
    # What the course board, the competitor page and the clubhouse display print.
    # Computed here once: six templates render these chips, and asking each of them
    # to remember to leave the waypoints out is how five of them would not.
    c["board_marks"] = course_marks_only(c)
    return c


MAX_COURSE_LAPS = 9


def normalise_laps(value: Any) -> int:
    """How many times round, clamped to what a course board can say.

    One is "no multiplier" and is what everything that has never heard of laps
    gets. Nine is arbitrary but a board is a board: a race officer wanting ten
    laps is telling the fleet something a number on a board will not carry.
    """
    try:
        laps = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, min(MAX_COURSE_LAPS, laps))


def course_sequence_text(course: Dict[str, Any]) -> str:
    """Return a compact text version of a course mark sequence.

    Uses the display label rather than the JSON key, so a course to one corner of
    a compound mark reads ``Yap`` and not ``YAp``. The corners are keyed YA/YB
    because the keys are upper-case throughout, but Ya is what the sailing
    instructions call it and what belongs on the board.
    """
    # The lap, not the expansion: a course sailed twice reads "1p 2p 3p x2" and
    # not the six marks it becomes. That is what is chalked on the board, and
    # the board is what this text is.
    lap = course.get("lap_marks")
    marks = course_marks_only({"marks": lap} if lap else course)
    text = " ".join(f"{mark_display_code(m.get('mark',''))}{str(m.get('rounding',''))[:1].lower()}"
                    for m in marks)
    laps = normalise_laps(course.get("laps", 1))
    return f"{text} ×{laps}" if laps > 1 and text else text


def course_shorten_options(course: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Marks in the course sequence a shortened course could be called at.

    One option per rounding, in order: {index, code, display, label}. A mark that
    is rounded more than once is numbered so each rounding is a distinct choice.
    """
    marks = course.get("marks", []) or []
    opts = []
    for i, item in enumerate(marks):
        code = str(item.get("mark", "")).strip().upper()
        if not code or is_waypoint(code):
            # "Shorten the course at the turning point off Cilan" is not a thing a
            # race officer can say on the water, so it is not offered here. The index
            # is still the index into course["marks"], so shortening at a real mark
            # further on truncates the waypoints before it along with everything else.
            continue
        opts.append({"index": i, "code": code, "display": mark_display_code(code)})
    # On a lapped course, name the lap. "7 (rounding 3)" is a true description of
    # a twelve-rounding course and no use at all to somebody holding a radio: the
    # race officer is looking at a fleet on its second lap, not counting
    # roundings since the gun. Within the lap the mark is still numbered where it
    # is passed more than once, and where it is not the number is left off.
    lap_marks = course.get("lap_marks") or []
    laps = normalise_laps(course.get("laps", 1))
    lap_length = len(lap_marks) if laps > 1 and lap_marks else 0
    if lap_length:
        per_lap: Dict[str, int] = {}
        for item in lap_marks:
            code = str(item.get("mark", "")).strip().upper()
            if code and not is_waypoint(code):
                per_lap[code] = per_lap.get(code, 0) + 1
        within: Dict[str, int] = {}
        for o in opts:
            lap = o["index"] // lap_length + 1
            if lap != within.get("__lap__"):
                within = {"__lap__": lap}
            o["lap"] = lap
            if per_lap.get(o["code"], 0) > 1:
                within[o["code"]] = within.get(o["code"], 0) + 1
                o["label"] = f"{o['display']} (lap {lap}, rounding {within[o['code']]})"
            else:
                o["label"] = f"{o['display']} (lap {lap})"
        return opts
    counts: Dict[str, int] = {}
    for o in opts:
        counts[o["code"]] = counts.get(o["code"], 0) + 1
    running: Dict[str, int] = {}
    for o in opts:
        if counts[o["code"]] > 1:
            running[o["code"]] = running.get(o["code"], 0) + 1
            o["label"] = f"{o['display']} (rounding {running[o['code']]})"
        else:
            o["label"] = o["display"]
    return opts


def apply_course_shortening(course: Dict[str, Any], index: Any) -> Dict[str, Any]:
    """Return the course truncated so the final rounding is at `index` (0-based,
    inclusive); boats then proceed straight to the finish. An out-of-range or
    missing index returns the course unchanged."""
    marks = course.get("marks", []) or []
    try:
        i = int(index)
    except (TypeError, ValueError):
        return course
    if i < 0 or i >= len(marks):
        return course
    shortened = dict(course)
    shortened["marks"] = marks[: i + 1]
    shortened["shortened_at_index"] = i
    # The course board and the length are of the course, so they have to be of
    # the *shortened* course: a copied dict kept the full thirteen-mark board and
    # 10.3 nm beside the words "shortened at 4", which is the one place somebody
    # reads the course out from.
    shortened["board_marks"] = course_marks_only(shortened)
    # And a shortened course is not lapped any more. ``marks`` is already the
    # expansion, cut where the flag went up, so the lap count copied across with
    # the dict put "x2" after it: a course shortened at the second lap's mark 4
    # read "1p 4p 7p 1p 4p x2" on every board. The same copy kept a fixed
    # course's precomputed sequence text, which is the full course's.
    shortened["laps"] = 1
    shortened.pop("lap_marks", None)
    shortened.pop("sequence_text", None)
    length = course_length_nm(shortened)
    shortened["length_nm"] = round(length, 2) if length is not None else "—"
    return shortened


def course_from_sequence(sequence: Iterable[Dict[str, Any]], course_no: Any = "Made up course", wind_label: str = "Made up course", source: str = "manual", laps: Any = 1) -> Dict[str, Any]:
    """Build a temporary course object from a hand-entered mark sequence.

    ``laps`` is the number of times round, and it is **expanded here**. The
    hut's course board is small, so a race officer writes one lap and a x2
    rather than the whole sequence twice -- but nothing downstream should have
    to know that. The chart, the leg analysis, the rounding walk, the
    leaderboard, the spoken announcement and the 3D replay all read
    ``marks``, and ``marks`` is the course as it is sailed. ``lap_marks`` is
    what goes back on the board, and into the builder when it is reopened --
    seeding that from ``marks`` would double the course every time somebody
    looked at it.
    """
    marks: List[Dict[str, str]] = []
    for item in sequence:
        mark = str(item.get("mark", "")).strip().upper()
        rounding_raw = str(item.get("rounding", "port")).strip().lower()
        if mark not in appstate.MARKS:
            continue
        # A waypoint keeps "via". Folding it to port here is what put a red TCp
        # chip on the course board for a turning point nobody rounds: the stored
        # course was right, and this rebuilt it wrong on the way back out.
        if is_waypoint(mark):
            marks.append({"mark": mark, "rounding": "via", "token": f"via {mark}"})
            continue
        rounding = "starboard" if rounding_raw.startswith("s") else "port"
        marks.append({"mark": mark, "rounding": rounding, "token": f"{mark}{rounding[0]}"})
    laps = normalise_laps(laps)
    lap_marks = list(marks)
    course = {
        "course_no": course_no,
        "wind_label": wind_label,
        "wind_range_deg": {"from": 0, "to": 359},
        "marks": lap_marks * laps,
        "lap_marks": lap_marks,
        "laps": laps,
        "sequence_text": "",
        "length_nm": "—",
        "source": source,
    }
    length = course_length_nm(course) if marks else None
    course["length_nm"] = round(length, 2) if length is not None else "—"
    course["sequence_text"] = course_sequence_text(course)
    # The board shows one lap and the multiplier beside it, not six chips.
    course["board_marks"] = course_marks_only({"marks": lap_marks})
    return course


def custom_course_from_race(race: sqlite3.Row) -> Optional[Dict[str, Any]]:
    """Return the made-up course stored on a race, if one is active."""
    if race is None or "custom_course_json" not in race.keys():
        return None
    raw = (race["custom_course_json"] or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    sequence = data.get("marks") if isinstance(data, dict) else data
    if not isinstance(sequence, list):
        return None
    laps = data.get("laps", 1) if isinstance(data, dict) else 1
    course = course_from_sequence(sequence, course_no="Made up course", wind_label="Made up course",
                                  source="manual", laps=laps)
    return course if course.get("marks") else None


def course_for_race(race: sqlite3.Row) -> Dict[str, Any]:
    """Resolve the course currently active for a race.

    It carries the race's own start mark as ``start_mark``, because a race can
    start on a line other than the usual one (core.lines), and every measurement
    of its course -- the legs, the chart, the rounding walk GPS finishes depend
    on, the film -- has to begin there. Stamping it on the course rather than
    passing it to each of them means a path nobody remembered still gets it.
    """
    return with_race_line_ends(_course_for_race(race), race)


def with_line_ends(course: Dict[str, Any], start_line: Optional[Dict[str, Any]],
                   finish_line: Optional[Dict[str, Any]], marks_at: Optional[Dict[str, Any]] = None,
                   when: Any = None) -> Dict[str, Any]:
    """A copy of a course that starts and finishes on these lines.

    Stamps where it runs from and to -- the lines' centres -- and which buoys are
    on its finish line, which is all expand_course_points needs. Every place that
    measures a course for a particular race or line goes through here, so none of
    them can quietly measure to the usual line instead: the race page's live leg
    table once did, putting a passage to Dún Laoghaire at 5.76 nm.
    """
    from core import lines
    course = dict(course)
    mark = str(((start_line or {}).get("seaward") or {}).get("mark") or "").strip().upper()
    if mark:
        course["start_mark"] = mark
    start_at = lines.line_centre(start_line, marks_at, when)
    finish_at = lines.line_centre(finish_line, marks_at, when)
    if start_at:
        course["start_point"] = list(start_at)
    if finish_at:
        course["finish_point"] = list(finish_at)
    course["finish_line_marks"] = lines.line_marks(finish_line)
    # The board says "→ Finish" after a course that ends away from its line.
    course["ends_off_line"] = course_ends_off_line(course)
    # A made-up course's length was worked out when it was built, to the usual
    # line; measure it again to these. A fixed course keeps the length printed
    # on the club's course card.
    if course.get("source") == "manual" and course.get("marks"):
        length = course_length_nm(course, marks=marks_at)
        course["length_nm"] = round(length, 2) if length is not None else "—"
    return course


def race_line_ends(race: Any) -> Tuple[Any, Any, List[str]]:
    """(start centre, finish centre, finish line buoys) for this race, as sailed."""
    stamped = with_race_line_ends({"marks": []}, race)
    return (stamped.get("start_point"), stamped.get("finish_point"), stamped.get("finish_line_marks") or [])


def with_race_line_ends(course: Dict[str, Any], race: Any) -> Dict[str, Any]:
    """A course measured on this race's own lines, as they stood when it was
    sailed (a point end moved since keeps its old position)."""
    from core import lines, track
    return with_line_ends(course, lines.race_start_line(race), lines.race_finish_line(race),
                          track.race_marks(race), track.race_ended_dt(race))


def _course_for_race(race: sqlite3.Row) -> Dict[str, Any]:
    custom = custom_course_from_race(race)
    if custom:
        return custom
    try:
        fixed = appstate.COURSE_BY_NO.get(int(race["course_no"]))
    except (TypeError, ValueError, KeyError, IndexError):
        fixed = None
    if fixed is None:
        # A club with no fixed courses -- Liverpool sets every course on the day,
        # so its courses.json is empty -- still gives a new race course number 1,
        # and looking that up raised KeyError on the race sheet and on every
        # public page while the race was the current one. No course is what it
        # has, until one is made up; course_set still says nothing was chosen.
        return course_for_display(course_from_sequence(
            [], course_no="No course set", wind_label="No course set", source="none"))
    return course_for_display(fixed)


def mark_sort_key(mark: str) -> Tuple[int, Any]:
    """Sort mark labels in a race-office friendly order.

    A compound mark's corners sort immediately under it — Y, Ya, Yb — rather than
    alphabetically at the end of the list, where Aa and Ab would land nowhere near
    the A they belong to. The corners are pickable in their own right, so on the
    picker they need to read as what they are: the two halves of one mark.
    """
    text = str(mark)
    if text.isdigit():
        return (0, int(text))
    order = {"O": 100, "F": 101, "C": 102, "E": 103, "T": 104, "M": 105, "Y": 106, "A": 107}
    if text in order:
        return (1, order[text], 0, text)
    parent = str((appstate.MARKS.get(text) or {}).get("component_of") or "")
    if parent in order:
        return (1, order[parent], 1, text)      # 1 sorts the corners after the parent
    return (1, 999, 0, text)


def validate_course_sequence_json(raw: str) -> List[Dict[str, str]]:
    """Validate a manual-course JSON payload from the browser."""
    try:
        data = json.loads(raw or "[]")
    except Exception as exc:
        raise ValueError("Could not read the manual course sequence.") from exc
    if not isinstance(data, list):
        raise ValueError("Manual course sequence must be a list of marks.")
    sequence = []
    for item in data:
        if not isinstance(item, dict):
            continue
        mark = str(item.get("mark", "")).strip().upper()
        rounding = str(item.get("rounding", "port")).strip().lower()
        if mark not in appstate.MARKS:
            raise ValueError(f"Unknown mark: {mark}")
        if appstate.MARKS[mark].get("hidden_from_picker"):
            parent = appstate.MARKS[mark].get("component_of") or "its parent compound mark"
            raise ValueError(f"{mark_display_code(mark)} is a compound-mark corner. Add {parent} to the course instead.")
        if is_waypoint(mark):
            # Not port or starboard: boats pass it, and being told to leave a turning
            # point on a particular hand would be an instruction nobody could follow.
            sequence.append({"mark": mark, "rounding": "via"})
            continue
        sequence.append({"mark": mark, "rounding": "starboard" if rounding.startswith("s") else "port"})
    if not sequence:
        raise ValueError("Add at least one mark to the manual course.")
    return sequence


def course_legs(course: Dict[str, Any], start_at_mark: Optional[str] = None,
                marks: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    # Approximation: the start line's seaward mark stands in for the whole line
    # in the geometry, so the first leg is measured from that mark.
    """Build leg geometry for a fixed or made-up course.

    Compound marks are expanded here. For example Yp becomes Ya then Yb,
    while Ys becomes Yb then Ya. The original parent mark remains in
    `course["marks"]` for course-board display.

    ``marks`` overrides the current positions — pass ``track.race_marks(race)``
    to measure a past race's legs against the buoys it was actually sailed to.
    Correcting a dragged mark would otherwise rewrite the recorded length and
    bearings of every race that used it.
    """
    at = appstate.MARKS if marks is None else marks
    points = expand_course_points(course, start_at_mark=start_at_mark)
    legs = []
    for i in range(len(points) - 1):
        a = points[i]
        b = points[i + 1]
        pa, pb = point_position(a, at), point_position(b, at)
        ma = {"lat": pa[0], "lon": pa[1]} if pa else None
        mb = {"lat": pb[0], "lon": pb[1]} if pb else None
        leg = {
            "from": a["display_mark"],
            "to": b["display_mark"],
            "from_mark": a["mark"],
            "to_mark": b["mark"],
            "from_parent_mark": a.get("parent_mark"),
            "to_parent_mark": b.get("parent_mark"),
            "to_rounding": b.get("rounding", ""),
            "to_token": b.get("token", ""),
            "to_is_compound_component": b.get("is_compound_component", False),
            "distance_nm": None,
            "bearing_deg": None,
        }
        if ma and mb and ma.get("lat") is not None and mb.get("lat") is not None:
            leg["distance_nm"] = haversine_nm(ma["lat"], ma["lon"], mb["lat"], mb["lon"])
            leg["bearing_deg"] = bearing_deg(ma["lat"], ma["lon"], mb["lat"], mb["lon"])
        legs.append(leg)
    return legs


def number_words(n: int) -> str:
    """Convert small integer mark/course numbers to spoken words for audio announcements."""
    words = {
        0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
        10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen", 15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen",
        20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty", 90: "ninety",
    }
    if n in words:
        return words[n]
    if 20 < n < 100:
        return words[n // 10 * 10] + " " + words[n % 10]
    return str(n)


def spoken_mark(mark: str) -> str:
    """Convert a mark rounding token into a clear spoken VHF/audio phrase."""
    text = str(mark or "").strip().upper()
    # How Pwllheli's lettered marks are said on the VHF. Only for the mark each was
    # written for -- its name in marks.json contains it -- or another club's "C"
    # or "E" would be announced as the Causeway or Eurwyn.
    special = {"O": "outer distance mark", "F": "fairway", "C": "causeway", "E": "Eurwyn", "T": "Tom buoy", "M": "Madog fairway", "Y": "Gwylan Islands", "A": "mark A"}
    record = appstate.MARKS.get(text) or appstate.MARKS.get(str(mark or "").strip()) or {}
    name = str(record.get("name") or "").strip()
    if text in special and (special[text] == "mark A" or special[text].lower() in name.lower()):
        return special[text]
    if text.isdigit():
        return "mark " + number_words(int(text))
    # Any other club's lettered mark by its own name -- "Pluckington", not
    # "mark P L K" -- unless the name is only the code again.
    if name and name.upper() != text and not record.get("component_of") and not record.get("waypoint"):
        return name
    # A single corner of a compound mark. The board is happy with "Ya", but the
    # bare key read aloud is "mark why-ay", so name the feature and then the
    # corner: "Gwylan Islands corner Ya". Nobody on the water should have to work
    # out which rock that meant.
    parent = str((appstate.MARKS.get(text) or {}).get("component_of") or "")
    if parent:
        return f"{spoken_mark(parent)} corner {mark_display_code(text)}"
    return "mark " + text


def course_announcement_text(race: Dict[str, Any], course: Dict[str, Any]) -> str:
    """Build a clear spoken course announcement for central hut-PC audio.

    Keep each mark as its own short sentence.  Local speech engines tend to be
    more reliable if numeric marks are spoken as words, for example "mark two
    to port", rather than starting an utterance with a bare digit.
    """
    # A course nobody has chosen must not be announced over the VHF: the stored
    # course number is a fallback so the geometry has something to work with, and
    # reading it out would send the fleet round a course the race officer never
    # picked.
    try:
        if not int(race["course_set"] if "course_set" in race.keys() else 1):
            return ""
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    parts = []
    # The lap, and then how many times round -- "one, nine, five, times two" is
    # shorter on the radio than the same three marks read twice, and it is what
    # the board says. course_marks_only: a waypoint bends the leg, it is not
    # something to announce.
    laps = normalise_laps(course.get("laps", 1))
    lap = course.get("lap_marks")
    for m in course_marks_only({"marks": lap} if lap else course):
        mark = str(m.get("mark", "")).strip()
        rounding = str(m.get("rounding", "")).strip().lower()
        if not mark:
            continue
        name = spoken_mark(mark)
        if rounding.startswith("p"):
            parts.append(f"{name} to port")
        elif rounding.startswith("s"):
            parts.append(f"{name} to starboard")
        else:
            parts.append(name)
    course_no = race["course_no"] if hasattr(race, "keys") and "course_no" in race.keys() else course.get("course_no", "")
    if str(course.get("source", "")).lower() == "manual" or str(course.get("course_no", "")).lower() in ("manual", "made up course"):
        intro = "The course for the next race will be a made up course."
    else:
        try:
            intro = f"The course for the next race will be course {number_words(int(course_no))}."
        except Exception:
            intro = f"The course for the next race will be course {course_no}."
    if parts:
        said = intro + " " + ". ".join(parts) + "."
        if laps > 1:
            said += f" Times {number_words(laps)}."
        return said
    return intro


def analysed_leg(leg: Dict[str, Any], twd: float, tws: float, polar_rows: List[Dict[str, Any]],
                 sail_chart: Dict[str, Any]) -> Dict[str, Any]:
    """One leg's TWA, point of sail, sail, target speed and predicted time.

    The one place a leg is timed. `course_leg_analysis` calls it for every leg of
    a course, and the made-up course suggester below for every pair of marks it
    considers, so a suggested course and the same course analysed on the race
    sheet cannot come out at different times.
    """
    if leg["distance_nm"] is None or leg["bearing_deg"] is None:
        return {**leg, "twa": None, "side": "—", "point_of_sail": "—", "sail": "—",
                "sail_twa": None, "target": None, "leg_minutes": None}
    twa = angular_diff(float(leg["bearing_deg"]), twd)
    target = target_speed_info_for(twa, tws, polar_rows)
    leg_minutes = None
    if target and target.get("cmg", 0) > 0:
        leg_minutes = float(leg["distance_nm"]) / float(target["cmg"]) * 60.0
    # For VMG legs the boat is not actually sailing the leg TWA.
    # Upwind it sails at the polar minimum TWA and tacks; deep downwind it
    # sails at the best downwind VMG angle and gybes.  The sail chart must
    # therefore be looked up using the polar/sailed TWA, not the course-made
    # good leg TWA.  Otherwise a leg at, for example, 166° may show no sail
    # even though the target says to sail 139° where the chart has a valid
    # kite selection.
    sail_lookup_twa = float(target.get("polar_twa", twa)) if target else twa
    return {
        **leg,
        "twa": twa,
        "side": leg_side(float(leg["bearing_deg"]), twd),
        "point_of_sail": point_of_sail(twa),
        "sail": sail_for(sail_lookup_twa, tws, sail_chart),
        "sail_twa": sail_lookup_twa,
        "target": target,
        "leg_minutes": leg_minutes,
    }


def course_leg_analysis(course: Dict[str, Any], twd: float, tws: float, polar_rows: List[Dict[str, Any]], sail_chart: Dict[str, Any], marks: Optional[Dict[str, Any]] = None,
                        start_at_mark: Optional[str] = None) -> List[Dict[str, Any]]:
    """Analyse every leg for TWA, sail choice, target speed and predicted time."""
    return [analysed_leg(leg, twd, tws, polar_rows, sail_chart)
            for leg in course_legs(course, start_at_mark=start_at_mark, marks=marks)]


# ---------------------------------------------------------------------------
# Suggesting a made-up course
# ---------------------------------------------------------------------------
#
# The club's 67 fixed courses are drawn for sixteen wind bands, and a race
# officer on the water often wants something the sheet does not have: a proper
# windward-leeward in a breeze that sits between two bands, or an hour's racing
# when every course for the wind is two. The marks are all there, with their
# positions, and the app already times any leg on the polar -- so it can search
# the sequences a race officer would consider and time every one the same way
# the race sheet would.
#
# The shapes follow the club's own courses: they start from the line at its mark
# (O at Pwllheli, from data/start_finish.json), round everything to port, and
# finish back there.

COURSE_SHAPES = ("windward_leeward", "triangle", "reaching", "any")
# A made-up course keeps within this of the line. The Causeway is 11.5 nm off:
# a passage mark, not somewhere to send an evening race round and back.
MADE_UP_REACH_NM = 6.0
# Legs shorter than this bunch the fleet at the mark and are no race at all.
SHORTEST_LEG_NM = 0.3


def made_up_course_marks(start: Optional[str] = None, within_nm: float = MADE_UP_REACH_NM,
                         marks: Optional[Dict[str, Any]] = None) -> List[str]:
    """The marks a made-up course may use: every mark with a position of its
    own, within reach of the line -- not only the ones the fixed courses round.

    Waypoints are left out (nobody rounds them) and so are compound marks and
    their corners, whose rounding order depends on the hand and belongs on a
    course somebody drew deliberately.
    """
    at = appstate.MARKS if marks is None else marks
    start = start or startfinish.start_mark()
    origin = at.get(start) or {}
    if origin.get("lat") is None:
        return []
    usable = []
    for key, row in at.items():
        if key == start or row.get("lat") is None or row.get("lon") is None:
            continue
        if row.get("waypoint") or row.get("compound") or row.get("component_of"):
            continue
        if haversine_nm(origin["lat"], origin["lon"], row["lat"], row["lon"]) > within_nm:
            continue
        usable.append(key)
    return sorted(usable, key=mark_sort_key)


def _laps_to_try(shape: str, start: str, table: Dict[Tuple[str, str], Dict[str, Any]],
                 candidates: List[str]) -> List[List[str]]:
    """Every lap of this shape, each a list of marks ending back at the start."""
    def twa(a, b):
        leg = table.get((a, b)) or {}
        return leg.get("twa")

    laps: List[List[str]] = []
    if shape == "windward_leeward":
        # Between any two marks with one upwind of the other, not only back to
        # the line: in a northerly nothing within reach lies upwind of O, because
        # the land does, and "no windward-leeward is possible" was wrong -- 9 and
        # 4 make one. The course then finishes back at O.
        for leeward in [start] + candidates:
            for windward in candidates:
                beat = twa(leeward, windward) if windward != leeward else None
                if beat is not None and beat <= 30:
                    laps.append([windward, leeward])
    elif shape == "triangle":
        for windward in candidates:
            beat = twa(start, windward)
            if beat is None or beat > 45:
                continue
            for wing in candidates:
                reach = twa(windward, wing) if wing != windward else None
                if reach is not None and 50 <= reach <= 140:
                    laps.append([windward, wing, start])
    else:
        for a in candidates:
            laps.append([a, start])
            for b in candidates:
                if b == a:
                    continue
                laps.append([a, b, start])
                for c in candidates:
                    if c not in (a, b):
                        laps.append([a, b, c, start])
    return laps


def suggest_made_up_courses(twd: float, tws: float, target_minutes: float,
                            polar_rows: List[Dict[str, Any]], sail_chart: Dict[str, Any],
                            shape: str = "any", limit: int = 3, start: Optional[str] = None,
                            marks: Optional[Dict[str, Any]] = None,
                            ends: Optional[Tuple[Any, Any, List[str]]] = None) -> List[Dict[str, Any]]:
    """The made-up courses closest to `target_minutes` in this wind, best first.

    Every leg between every pair of usable marks is timed once with
    `analysed_leg`, and each candidate course is then the sum of its legs --
    thousands of courses in a fraction of a second, all on the same arithmetic
    the race sheet uses. Ranked on how near the time is to the target, then on
    the things a race officer would object to: a first leg that is not a beat
    (the club's courses start upwind), a leg too short to race, and sail changes.

    Each suggestion carries the full sequence, with the laps written out, which
    is what `set_custom_course` takes.
    """
    shape = shape if shape in COURSE_SHAPES else "any"
    at = appstate.MARKS if marks is None else marks
    start = start or startfinish.start_mark()
    candidates = made_up_course_marks(start, marks=at)
    if not candidates or target_minutes <= 0:
        return []
    points = [start] + candidates
    # Timed the way the race sheet will time the built course: from the centre of
    # the start line, and in to the centre of the finish line, a closing mark on
    # that line being the line itself (expand_course_points). Otherwise a
    # suggestion is a promise the race sheet then breaks by a minute or so.
    start_at, finish_at, on_line = ends if ends is not None else _usual_line_ends()
    on_line = {str(m).upper() for m in (on_line or [])}
    where = {code: (at[code]["lat"], at[code]["lon"]) for code in points}
    if start_at:
        where["START"] = tuple(start_at)
    if finish_at:
        where["FINISH"] = tuple(finish_at)
    table: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for a in where:
        for b in where:
            if a == b or b == "START" or a == "FINISH":
                continue
            (a_lat, a_lon), (b_lat, b_lon) = where[a], where[b]
            table[(a, b)] = analysed_leg({
                "from": mark_display_code(a), "to": mark_display_code(b),
                "from_mark": a, "to_mark": b,
                "distance_nm": haversine_nm(a_lat, a_lon, b_lat, b_lon),
                "bearing_deg": bearing_deg(a_lat, a_lon, b_lat, b_lon),
            }, twd, tws, polar_rows, sail_chart)

    fixed = {tuple((m.get("mark"), str(m.get("rounding", ""))[:1]) for m in c.get("marks") or []):
             c.get("course_no") for c in appstate.COURSES}
    found: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    for lap in _laps_to_try(shape, start, table, candidates):
        for laps in range(1, 7):
            sequence = lap * laps + ([] if lap[-1] == start else [start])
            legs, prev = [], ("START" if "START" in where else start)
            for i, mark in enumerate(sequence):
                last = i == len(sequence) - 1
                if last and "FINISH" in where and mark.upper() in on_line:
                    legs.append(table[(prev, "FINISH")])     # the closing mark is the line
                    prev = "FINISH"
                    continue
                legs.append(table[(prev, mark)])
                prev = mark
            if prev != "FINISH" and "FINISH" in where:
                legs.append(table[(prev, "FINISH")])         # a last leg in to the line
            if any(leg.get("leg_minutes") is None for leg in legs):
                break
            minutes = sum(float(leg["leg_minutes"]) for leg in legs)
            if minutes > target_minutes * 1.6:
                break                      # another lap only makes it longer
            if minutes < target_minutes * 0.5:
                continue
            first_twa = float(legs[0]["twa"])
            reaches = sum(1 for leg in legs if 55 <= float(leg["twa"]) <= 135)
            if shape == "reaching" and not reaches:
                continue
            sails = [leg.get("sail") for leg in legs if leg.get("sail") and leg.get("sail") != "—"]
            sail_changes = sum(1 for x, y in zip(sails, sails[1:]) if x != y)
            short = sum(1 for leg in legs if float(leg["distance_nm"]) < SHORTEST_LEG_NM)
            # Beyond three laps the legs are short and the fleet spends the race
            # rounding marks: allowed, but only when nothing longer fits.
            score = (abs(minutes - target_minutes) / target_minutes * 100.0
                     + max(0.0, first_twa - 45.0) * 0.6
                     + (first_twa * 0.3 if shape == "windward_leeward" else 0.0)
                     + sail_changes * 2.0 + short * 15.0 + max(0, laps - 3) * 6.0
                     # Asked for reaching, more of it is better -- up to a point:
                     # a course of nothing but reaches has no beat to start on.
                     - (min(reaches, 3) * 5.0 if shape == "reaching" else 0.0))
            key = tuple(sequence)
            if key in found and found[key]["score"] <= score:
                continue
            tokens = tuple((mark, "p") for mark in sequence)
            found[key] = {
                "lap": list(lap), "laps": laps,
                "sequence": [{"mark": mark, "rounding": "port"} for mark in sequence],
                "minutes": minutes,
                "length_nm": sum(float(leg["distance_nm"]) for leg in legs),
                "first_twa": first_twa, "sail_changes": sail_changes,
                "legs": legs, "score": score,
                "same_as_course": fixed.get(tokens),
            }
    ranked = sorted(found.values(), key=lambda item: (item["score"], item["minutes"]))
    chosen: List[Dict[str, Any]] = []
    for item in ranked:
        # Three variations on one windward mark are one suggestion, not three.
        if any(item["lap"] == other["lap"] for other in chosen):
            continue
        chosen.append(item)
        if len(chosen) >= limit:
            break
    return chosen
