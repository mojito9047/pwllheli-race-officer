"""Start and finish lines, and the cameras and weather stations sited on them.

A line is two ends. Each end is either a **mark** -- a laid buoy, so the line
follows it when the buoy is re-measured -- or a **point** with a position of its
own, for an end that is not a buoy at all: a bridge window, a flagstaff. Any line
can be a race's start line, its finish line, or both, and each race picks one of
each. One line is the club's usual start and one its usual finish (at most clubs
the same line).

A line can name the **camera** and the **weather station** located at it. That is
what lets the camera know which races it can see: a race that starts or finishes
at a line with no camera gets no clip for it, because footage of the wrong stretch
of water filed as evidence of a finish is worse than none.

**Positions keep their history.** A point end moved on the map is stamped the way
a re-measured mark is (core.marks), and a race already sailed resolves it as it
stood at the end of that race. Without that, correcting a line would quietly move
it under every race already scored.

Where it lives: ``data/start_finish.json``, as ``lines``, ``cameras`` and
``weather_stations``. Files written before the editor existed describe the same
thing in older shapes -- a ``start_line`` block, a ``finish_lines`` list, a
``bridge_window`` -- and those are read here exactly as they always were. The
first save from the editor rewrites them in this shape.
"""
from __future__ import annotations

import copy
import json
import math
import re
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core import appstate

# The keys older files describe lines with. Read on load; replaced on save.
LEGACY_LINE_KEYS = ("start_line", "finish_line", "finish_lines", "bridge_window")
# A start line within this of the default finish line, end for end, is that line:
# Pwllheli's and Liverpool's both are, a few centimetres apart in how the sailing
# instructions write the shore end.
FOLD_TOLERANCE_M = 25.0
# Synthesised for a file that predates the device lists: the one camera and the one
# station every club so far has had, sited at its usual start line, which is where
# the app has always behaved as though they were.
DEFAULT_CAMERA = {"key": "camera", "name": "Club camera"}
DEFAULT_STATION = {"key": "station", "name": "Club weather station"}
ENDS = ("seaward", "shore")
# How far past an end a finish crossing still counts, in metres. Per end, because
# what matters is what the end *is*: a buoy swings on its mooring, drags and gets
# re-laid, so a boat passing just outside where it is recorded has still crossed
# the line; a transit on the shore does not move. Left unset, an end on a mark
# gets DEFAULT_EXTENSION_M and an end on a fixed point gets none. A line between
# two buoys -- the club line between two laid marks -- therefore extends at both.
DEFAULT_EXTENSION_M = 150.0
EXTENSION_KEYS = {"seaward": "seaward_extension_m", "shore": "shore_extension_m"}
POSITION_HISTORY_LIMIT = 50

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_DMS = re.compile(r"(\d+)\s*[^\d\s]?\s*(\d+(?:\.\d+)?)\s*'?\s*([NSEW])", re.I)
_LOCK = threading.Lock()
_cache: Dict[str, Any] = {"source": None, "doc": None}


# ---------------------------------------------------------------- positions --

def dms(text: Any) -> Optional[float]:
    """One coordinate as the sailing instructions write it, to signed degrees."""
    m = _DMS.search(str(text or ""))
    if not m:
        return None
    deg, minutes, hemi = float(m.group(1)), float(m.group(2)), m.group(3).upper()
    value = deg + minutes / 60.0
    return -value if hemi in ("S", "W") else value


def position_from_text(text: Any) -> Optional[Tuple[float, float]]:
    """``52 52.9238'N 004 24.0609'W`` (either order) to (lat, lon)."""
    found = _DMS.findall(str(text or ""))
    lat = lon = None
    for deg, minutes, hemi in found:
        value = float(deg) + float(minutes) / 60.0
        hemi = hemi.upper()
        if hemi in ("N", "S"):
            lat = -value if hemi == "S" else value
        else:
            lon = -value if hemi == "W" else value
    return (lat, lon) if lat is not None and lon is not None else None


def _point(lat: Any, lon: Any) -> Optional[Tuple[float, float]]:
    try:
        return (float(lat), float(lon)) if lat is not None and lon is not None else None
    except (TypeError, ValueError):
        return None


def metres_between(a: Optional[Tuple[float, float]], b: Optional[Tuple[float, float]]) -> float:
    if a is None or b is None:
        return math.inf
    mean = math.radians((a[0] + b[0]) / 2.0)
    dy = (a[0] - b[0]) * 111132.0
    dx = (a[1] - b[1]) * 111320.0 * math.cos(mean)
    return math.hypot(dx, dy)


# -------------------------------------------------------------- normalising --

def _config() -> Dict[str, Any]:
    cfg = appstate.START_FINISH
    return cfg if isinstance(cfg, dict) else {}


def _end(raw: Any) -> Optional[Dict[str, Any]]:
    """One end, as {"mark": code, ...} or {"lat":, "lon":, ...}; None if neither."""
    if not isinstance(raw, dict):
        return None
    end = {k: v for k, v in raw.items()}
    code = str(end.get("mark") or "").strip().upper()
    if code:
        end["mark"] = code
        for k in ("lat", "lon", "lat_text", "lon_text", "position_set_at",
                  "position_set_by", "position_source", "position_history"):
            end.pop(k, None)
        return end
    end.pop("mark", None)
    if _point(end.get("lat"), end.get("lon")) is None:
        return None
    end["lat"], end["lon"] = float(end["lat"]), float(end["lon"])
    return end


def _clean_key(text: Any, fallback: str) -> str:
    key = re.sub(r"[^a-z0-9_-]+", "_", str(text or "").strip().lower()).strip("_")[:40]
    return key if key and _KEY_RE.match(key) else fallback


def _line(raw: Dict[str, Any], fallback_key: str) -> Dict[str, Any]:
    line = {k: v for k, v in raw.items() if k != "default"}
    line["key"] = _clean_key(raw.get("key"), fallback_key)
    line["name"] = str(raw.get("name") or "").strip() or line["key"]
    line["description"] = str(raw.get("description") or "").strip()
    for which in ENDS:
        end = _end(raw.get(which))
        if end is None:
            line.pop(which, None)
        else:
            line[which] = end
    line["default_start"] = bool(raw.get("default_start"))
    line["default_finish"] = bool(raw.get("default_finish"))
    line["camera"] = str(raw.get("camera") or "").strip()
    line["weather_station"] = str(raw.get("weather_station") or "").strip()
    return line


def _devices(raw: Any) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key = _clean_key(item.get("key"), "")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({**item, "key": key, "name": str(item.get("name") or key).strip()})
    return out


def _end_point_now(end: Optional[Dict[str, Any]], marks: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    if not end:
        return None
    if end.get("mark"):
        row = marks.get(end["mark"]) or {}
        return _point(row.get("lat"), row.get("lon"))
    return _point(end.get("lat"), end.get("lon"))


def _from_legacy(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Lines from a file written before ``lines`` existed, read as they always were.

    The finish lines come straight across. The start line was described on its
    own, by a seaward mark and a shore position; if that is the default finish
    line, end for end, it is the same line and is marked as the usual start too;
    otherwise it is a line of its own. A file with no finish lines finishes on its
    start line, which is what finish_line_points always did.
    """
    finish = []
    for i, raw in enumerate(cfg.get("finish_lines") or []):
        if isinstance(raw, dict):
            line = _line(raw, f"line{i + 1}")
            line["_legacy_default"] = bool(raw.get("default"))
            finish.append(line)
    default_finish = next((l for l in finish if l["_legacy_default"]), finish[0] if finish else None)
    for line in finish:
        line["default_finish"] = line is default_finish
        line.pop("_legacy_default", None)

    start_cfg = cfg.get("start_line") if isinstance(cfg.get("start_line"), dict) else {}
    start_mark = str(start_cfg.get("seaward_end_mark") or "").strip().upper()
    start_shore = position_from_text(start_cfg.get("shore_end_position"))

    if not start_mark and start_shore is None and default_finish is not None:
        default_finish["default_start"] = True
        return finish

    # Fill what the start block does not say from the default finish line, then
    # from the oldest block of all.
    seaward = {"mark": start_mark} if start_mark else None
    if seaward is None and default_finish is not None:
        seaward = copy.deepcopy(default_finish.get("seaward"))
    shore = None
    if start_shore is not None:
        shore = {"lat": start_shore[0], "lon": start_shore[1]}
    elif default_finish is not None and default_finish.get("shore"):
        shore = copy.deepcopy(default_finish["shore"])
    else:
        legacy = cfg.get("bridge_window") if isinstance(cfg.get("bridge_window"), dict) else {}
        point = _point(legacy.get("lat"), legacy.get("lon"))
        if point is not None:
            shore = {"lat": point[0], "lon": point[1],
                     "label": str(legacy.get("description") or "").split("/")[0].strip() or "Shore end"}

    if default_finish is not None and seaward is not None:
        same_seaward = (seaward.get("mark") and seaward.get("mark") == (default_finish.get("seaward") or {}).get("mark"))
        if not seaward.get("mark"):
            same_seaward = metres_between(_point(seaward.get("lat"), seaward.get("lon")),
                                          _end_point_now(default_finish.get("seaward"), {})) <= FOLD_TOLERANCE_M
        shore_here = _point(shore.get("lat"), shore.get("lon")) if shore and not shore.get("mark") else None
        shore_there = _end_point_now(default_finish.get("shore"), appstate.MARKS or {})
        same_shore = (shore is not None and (
            (shore.get("mark") and shore.get("mark") == (default_finish.get("shore") or {}).get("mark"))
            or metres_between(shore_here, shore_there) <= FOLD_TOLERANCE_M))
        if same_seaward and same_shore:
            default_finish["default_start"] = True
            if start_cfg.get("description") and not default_finish.get("start_description"):
                default_finish["start_description"] = str(start_cfg["description"]).strip()
            return finish

    # A file that names no start mark gets a line with no seaward end, which draws
    # nothing and measures nothing -- not Pwllheli's O, which is what it fell back
    # to before, and which another club's water does not have.
    start = {
        "key": "start", "name": "Start line",
        "description": str(start_cfg.get("description") or "").strip(),
        "default_start": True, "default_finish": default_finish is None,
        "camera": "", "weather_station": "",
    }
    if seaward is not None:
        start["seaward"] = seaward
    if shore is not None:
        if start_cfg.get("shore_end") and not shore.get("label"):
            shore["label"] = str(start_cfg["shore_end"]).split(" - ")[0].strip()
        start["shore"] = shore
    while any(l["key"] == start["key"] for l in finish):
        start["key"] += "_"
    return [start] + finish


def _normalise(cfg: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(cfg.get("lines"), list):
        lines = [_line(raw, f"line{i + 1}") for i, raw in enumerate(cfg["lines"]) if isinstance(raw, dict)]
        legacy = False
    else:
        lines = _from_legacy(cfg)
        legacy = True
    # A file with no device list at all -- every file before the editor, or one
    # written by hand -- gets the one camera and station there have always been,
    # at the usual start. Read as "no camera anywhere" instead, it would quietly
    # stop every start and finish video. An empty list is a deliberate choice and
    # is kept.
    missing_cameras = "cameras" not in cfg
    missing_stations = "weather_stations" not in cfg
    cameras = [dict(DEFAULT_CAMERA)] if missing_cameras else _devices(cfg.get("cameras"))
    stations = [dict(DEFAULT_STATION)] if missing_stations else _devices(cfg.get("weather_stations"))

    # Keys unique; exactly one usual start and one usual finish when there are lines.
    seen: set = set()
    for line in lines:
        while line["key"] in seen:
            line["key"] += "_"
        seen.add(line["key"])
    for flag in ("default_start", "default_finish"):
        flagged = [l for l in lines if l.get(flag)]
        for extra in flagged[1:]:
            extra[flag] = False
        if lines and not flagged:
            lines[0][flag] = True

    camera_keys = {c["key"] for c in cameras}
    station_keys = {s["key"] for s in stations}
    start = next((l for l in lines if l.get("default_start")), None)
    if start is not None and missing_cameras:
        start["camera"] = DEFAULT_CAMERA["key"]
    if start is not None and missing_stations:
        start["weather_station"] = DEFAULT_STATION["key"]
    for line in lines:
        if line.get("camera") not in camera_keys:
            line["camera"] = ""
        if line.get("weather_station") not in station_keys:
            line["weather_station"] = ""
    return {"lines": lines, "cameras": cameras, "weather_stations": stations, "legacy": legacy}


def document() -> Dict[str, Any]:
    """The lines, cameras and stations, normalised. Recomputed when the file changes."""
    cfg = _config()
    with _LOCK:
        if _cache["source"] is not cfg:
            _cache["doc"] = _normalise(cfg)
            _cache["source"] = cfg
        return _cache["doc"]


# ----------------------------------------------------------------- reading --

def all_lines() -> List[Dict[str, Any]]:
    return list(document()["lines"])


def cameras() -> List[Dict[str, Any]]:
    return list(document()["cameras"])


def weather_stations() -> List[Dict[str, Any]]:
    return list(document()["weather_stations"])


def line_by_key(key: Any) -> Optional[Dict[str, Any]]:
    key = str(key or "").strip()
    for line in document()["lines"]:
        if line["key"] == key:
            return line
    return None


def _default(flag: str) -> Optional[Dict[str, Any]]:
    for line in document()["lines"]:
        if line.get(flag):
            return line
    return None


def default_start_line() -> Optional[Dict[str, Any]]:
    return _default("default_start")


def default_finish_line() -> Optional[Dict[str, Any]]:
    return _default("default_finish")


def default_start_key() -> str:
    line = default_start_line()
    return line["key"] if line else ""


def default_finish_key() -> str:
    line = default_finish_line()
    return line["key"] if line else ""


def _race_value(race: Any, column: str) -> str:
    try:
        return str((race[column] if race is not None else "") or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""


def _fixed_course_keys(race: Any) -> Optional[Tuple[str, str]]:
    """The lines of the fixed course a race not yet started is on, or None.

    A fixed course is fixed, lines and all, so until the gun its lines are the
    race's whatever is stored. A made-up course has its lines chosen with it, and
    a race already started keeps the ones it was sailed on -- so for both of
    those the stored choice stands.
    """
    if race is None:
        return None
    start = _race_value(race, "start_time")
    if start and start <= datetime.now().isoformat(timespec="seconds"):
        return None
    try:
        from core.courses import custom_course_from_race
        if custom_course_from_race(race):
            return None
        course = (appstate.COURSE_BY_NO or {}).get(int(race["course_no"]))
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return course_line_keys(course) if course else None


def race_start_line_key(race: Any) -> str:
    """The start line this race uses (see _fixed_course_keys for which choice)."""
    fixed = _fixed_course_keys(race)
    key = fixed[0] if fixed is not None else _race_value(race, "start_line_key")
    return key if line_by_key(key) else default_start_key()


def race_finish_line_key(race: Any) -> str:
    fixed = _fixed_course_keys(race)
    key = fixed[1] if fixed is not None else _race_value(race, "finish_line_key")
    return key if line_by_key(key) else default_finish_key()


def race_start_line(race: Any) -> Optional[Dict[str, Any]]:
    return line_by_key(race_start_line_key(race))


def race_finish_line(race: Any) -> Optional[Dict[str, Any]]:
    return line_by_key(race_finish_line_key(race))


def end_point(end: Any, marks_at: Optional[Dict[str, Any]] = None,
              when: Any = None) -> Optional[Tuple[float, float]]:
    """Where one end of a line is: its mark (from ``marks_at``), or its own
    position as it stood at ``when``."""
    if not isinstance(end, dict):
        return None
    code = str(end.get("mark") or "").strip()
    if code:
        row = (appstate.MARKS if marks_at is None else marks_at).get(code) or {}
        return _point(row.get("lat"), row.get("lon"))
    if when is None:
        return _point(end.get("lat"), end.get("lon"))
    from core import marks as _marks
    return _marks.position_at(end, when)


def line_points(line: Optional[Dict[str, Any]], marks_at: Optional[Dict[str, Any]] = None,
                when: Any = None) -> Optional[Tuple[Tuple[float, float], Tuple[float, float]]]:
    """((lat, lon) seaward end, (lat, lon) shore end), or None if either is unknown."""
    if not line:
        return None
    seaward = end_point(line.get("seaward"), marks_at, when)
    shore = end_point(line.get("shore"), marks_at, when)
    if seaward is None or shore is None:
        return None
    return (seaward, shore)


def end_extension_m(line: Optional[Dict[str, Any]], which: str) -> float:
    """How far past this end of the line a finish still counts, in metres."""
    if not line:
        return 0.0
    raw = line.get(EXTENSION_KEYS[which])
    if raw is not None and raw != "":
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            pass
    return DEFAULT_EXTENSION_M if (line.get(which) or {}).get("mark") else 0.0


def end_label(line: Optional[Dict[str, Any]], which: str, short: bool = False) -> str:
    end = (line or {}).get(which) or {}
    if short and end.get("short_label"):
        return str(end["short_label"])
    if end.get("label"):
        return str(end["label"])
    if end.get("mark"):
        row = (appstate.MARKS or {}).get(end["mark"]) or {}
        return str(row.get("name") or end["mark"])
    return "Shore end" if which == "shore" else "Seaward end"


# ------------------------------------------------------------- courses --

def course_line_keys(course: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """The (start, finish) line keys a fixed course is sailed on.

    A fixed course is fixed, lines and all: courses.json may name ``start_line``
    and ``finish_line``, and a course that names neither is sailed on the club's
    usual lines. "" means the usual line, so a course naming none follows the
    usual line if that is ever changed, as a race that never chose one does.
    """
    course = course or {}
    start = str(course.get("start_line") or "").strip()
    finish = str(course.get("finish_line") or "").strip()
    return (start if line_by_key(start) else "", finish if line_by_key(finish) else "")


def line_marks(line: Optional[Dict[str, Any]]) -> List[str]:
    """The codes of the marks at the ends of a line, seaward end first."""
    return [str((line or {}).get(w, {}).get("mark") or "") for w in ENDS
            if ((line or {}).get(w) or {}).get("mark")]


def line_centre(line: Optional[Dict[str, Any]], marks_at: Optional[Dict[str, Any]] = None,
                when: Any = None) -> Optional[Tuple[float, float]]:
    """The middle of a line: where every course starts and finishes.

    A course is measured from the centre of its start line to the centre of its
    finish line, not from a buoy at one end. That works the same for a line with
    a buoy at each end, one at one end, or none at all -- a finish between two
    points on a harbour wall -- and it is where a fleet actually crosses.
    """
    points = line_points(line, marks_at, when)
    if points is None:
        return None
    (a_lat, a_lon), (b_lat, b_lon) = points
    return ((a_lat + b_lat) / 2.0, (a_lon + b_lon) / 2.0)


# ------------------------------------------------------- cameras and wind --

def camera_for(line: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    key = (line or {}).get("camera") or ""
    return next((c for c in document()["cameras"] if c["key"] == key), None) if key else None


def station_for(line: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    key = (line or {}).get("weather_station") or ""
    return next((s for s in document()["weather_stations"] if s["key"] == key), None) if key else None


def race_camera_at_start(race: Any) -> Optional[Dict[str, Any]]:
    """The camera that can see this race's start, or None."""
    return camera_for(race_start_line(race))


def race_camera_at_finish(race: Any) -> Optional[Dict[str, Any]]:
    """The camera that can see this race's finish, or None."""
    return camera_for(race_finish_line(race))


def line_with_camera() -> Optional[Dict[str, Any]]:
    """The first line with a camera on it -- where the camera is pointed today."""
    return next((l for l in document()["lines"] if l.get("camera")), None)


def no_camera_reason(race: Any, moment: str) -> str:
    """Why this race gets no clip for ``moment`` ("start" or "finish"), or ""."""
    line = race_start_line(race) if moment == "start" else race_finish_line(race)
    if line is None or camera_for(line) is not None:
        return ""
    return f"No camera at the {line['name']}."


# ------------------------------------------------------------------ saving --

def _path():
    return appstate.DATA_DIR / "start_finish.json"


def _stamp(end: Dict[str, Any], latf: float, lonf: float, by: str) -> None:
    """A new position on a point end, keeping the one it replaces."""
    from core import marks as _marks
    previous = None
    if end.get("lat") is not None and end.get("lon") is not None:
        previous = {"lat": end["lat"], "lon": end["lon"],
                    "set_at": end.get("position_set_at"), "set_by": end.get("position_set_by"),
                    "source": end.get("position_source")}
    end["lat"], end["lon"] = latf, lonf
    end["lat_text"] = _marks.format_lat_text(latf)
    end["lon_text"] = _marks.format_lon_text(lonf)
    end["position_set_at"] = datetime.now().isoformat(timespec="seconds")
    end["position_set_by"] = (by or "").strip() or "unknown"
    end["position_source"] = "map"
    if previous is not None:
        history = list(end.get("position_history") or [])
        history.insert(0, previous)
        end["position_history"] = history[:POSITION_HISTORY_LIMIT]


def validate_end(raw: Any, marks: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """An end from the editor: a mark that exists, or a position in range."""
    if not isinstance(raw, dict):
        return None, "Each end needs a mark or a position."
    marks = appstate.MARKS if marks is None else marks
    code = str(raw.get("mark") or "").strip().upper()
    label = str(raw.get("label") or "").strip()[:80]
    short = str(raw.get("short_label") or "").strip()[:24]
    if code:
        if code not in (marks or {}):
            return None, f"There is no mark {code}."
        end = {"mark": code}
    else:
        point = _point(raw.get("lat"), raw.get("lon"))
        if point is None or not (-90 <= point[0] <= 90 and -180 <= point[1] <= 180):
            return None, "A point end needs a latitude and longitude."
        end = {"lat": round(point[0], 7), "lon": round(point[1], 7)}
    if label:
        end["label"] = label
    if short:
        end["short_label"] = short
    return end, ""


def save_lines(edited: List[Dict[str, Any]], *, by: str = "",
               cameras_list: Optional[List[Dict[str, Any]]] = None,
               stations_list: Optional[List[Dict[str, Any]]] = None) -> Tuple[bool, str]:
    """Replace the lines with ``edited`` and write the file.

    A point end that moved is stamped, so races already sailed keep the position
    they were sailed to. A line that is renamed keeps its key, and so every race
    that chose it. Everything else in the file -- VHF channel, time limits, notes --
    is kept; the older line blocks are replaced by ``lines``.
    """
    doc = document()
    old = {l["key"]: l for l in doc["lines"]}
    cams = _devices(cameras_list) if cameras_list is not None else doc["cameras"]
    stns = _devices(stations_list) if stations_list is not None else doc["weather_stations"]
    camera_keys = {c["key"] for c in cams}
    station_keys = {s["key"] for s in stns}

    out: List[Dict[str, Any]] = []
    seen: set = set()
    for i, raw in enumerate(edited):
        if not isinstance(raw, dict):
            return False, "Malformed line."
        name = str(raw.get("name") or "").strip()[:80]
        if not name:
            return False, "Every line needs a name."
        given = str(raw.get("key") or "").strip()
        key = _clean_key(given or name, f"line{i + 1}")
        if given and given in old:
            # An existing line: its key is what races refer to, so it never moves.
            if key in seen:
                return False, f"Two lines share the key {key}."
        else:
            # A new line takes its key from its name, made unique: two lines
            # added and left as "New line" are not an error worth a message.
            base, n = key, 2
            while key in seen or key in old:
                key, n = f"{base}_{n}", n + 1
        seen.add(key)
        previous = old.get(key, {})
        line = {k: v for k, v in previous.items() if k not in ENDS}
        line.update({"key": key, "name": name,
                     "description": str(raw.get("description") or "").strip()[:600]})
        for which in ENDS:
            end, err = validate_end(raw.get(which))
            if end is None:
                return False, f"{name}: {which} end — {err}"
            before = previous.get(which) or {}
            if "mark" in end:
                kept = end
            elif before.get("mark") or before.get("lat") is None:
                kept = dict(end)
                kept["position_set_at"] = datetime.now().isoformat(timespec="seconds")
                kept["position_set_by"] = (by or "").strip() or "unknown"
                kept["position_source"] = "map"
            else:
                kept = copy.deepcopy(before)
                for k in ("label", "short_label"):
                    kept.pop(k, None)
                kept.update({k: v for k, v in end.items() if k in ("label", "short_label")})
                if metres_between((before["lat"], before["lon"]), (end["lat"], end["lon"])) > 0.05:
                    _stamp(kept, end["lat"], end["lon"], by)
            line[which] = kept
        # Sent blank, an end goes back to its default; not sent, it keeps its own.
        for which, ext_key in EXTENSION_KEYS.items():
            if ext_key not in raw:
                continue
            value = raw.get(ext_key)
            if value is None or str(value).strip() == "":
                line.pop(ext_key, None)
                continue
            try:
                ext = float(value)
            except (TypeError, ValueError):
                return False, f"{name}: the extension past the {which} end must be a number of metres."
            line[ext_key] = max(0, min(1000, round(ext)))
        line["default_start"] = bool(raw.get("default_start"))
        line["default_finish"] = bool(raw.get("default_finish"))
        cam = str(raw.get("camera") or "").strip()
        stn = str(raw.get("weather_station") or "").strip()
        line["camera"] = cam if cam in camera_keys else ""
        line["weather_station"] = stn if stn in station_keys else ""
        out.append(line)

    if not out:
        return False, "Keep at least one line: every race starts and finishes on one."
    for flag, what in (("default_start", "start"), ("default_finish", "finish")):
        flagged = [l for l in out if l[flag]]
        if len(flagged) != 1:
            return False, f"Choose exactly one line as the usual {what}."
    for device_key, word in (("camera", "camera"), ("weather_station", "weather station")):
        by_device: Dict[str, List[str]] = {}
        for l in out:
            if l[device_key]:
                by_device.setdefault(l[device_key], []).append(l["name"])
        clash = next((names for names in by_device.values() if len(names) > 1), None)
        if clash:
            return False, (f"A {word} can only be at one line, and this one is set on "
                           f"{' and '.join(clash)}.")

    # A line races have been sailed on keeps its shape. Moving a point end is
    # fine -- it is stamped, and they keep the old position -- but changing which
    # mark an end is, or swapping a mark for a point, would move the line under
    # them with nothing recording where it was. So that becomes a new line.
    new_keys = {l["key"] for l in out}
    for key, before in old.items():
        sailed = races_sailed_on(key)
        if not sailed:
            continue
        if key not in new_keys:
            return False, (f"{before['name']} is already used by {_count(sailed)}, so it "
                           "cannot be deleted. Stop using it as the usual line instead.")
        after = next(l for l in out if l["key"] == key)
        for which in ENDS:
            b, a = before.get(which) or {}, after.get(which) or {}
            if (b.get("mark") or "") != (a.get("mark") or ""):
                return False, (f"{before['name']} is already used by {_count(sailed)}, so its "
                               f"{which} end cannot change from {b.get('mark') or 'a point'} to "
                               f"{a.get('mark') or 'a point'}. Add a new line for the new "
                               "layout; moving a point end is fine.")

    cfg = {k: v for k, v in _config().items() if k not in LEGACY_LINE_KEYS}
    cfg["lines"] = out
    cfg["cameras"] = cams
    cfg["weather_stations"] = stns
    _write(cfg)
    return True, f"Saved {len(out)} line{'s' if len(out) != 1 else ''}."


def _count(ids: List[int]) -> str:
    return f"{len(ids)} race{'s' if len(ids) != 1 else ''}"


def races_sailed_on(key: str) -> List[int]:
    """Ids of races already started that use this line, as start or finish.

    A race that never chose a line uses the usual one, so it counts against
    whichever line is the default. Best effort: never raises.
    """
    key = str(key or "").strip()
    if not key:
        return []
    start_default = key == default_start_key()
    finish_default = key == default_finish_key()
    now = datetime.now().isoformat(timespec="seconds")
    try:
        from core.db import get_db, init_db
        init_db()
        with get_db() as db:
            rows = db.execute(
                "SELECT id, COALESCE(start_line_key, '') AS s, COALESCE(finish_line_key, '') AS f"
                " FROM races WHERE start_time IS NOT NULL AND start_time != '' AND start_time <= ?",
                (now,)).fetchall()
    except Exception:
        return []
    hits = []
    for row in rows:
        s, f = str(row["s"] or ""), str(row["f"] or "")
        if s == key or f == key or (not s and start_default) or (not f and finish_default):
            hits.append(int(row["id"]))
    return hits


def _write(cfg: Dict[str, Any]) -> None:
    path = _path()
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=True, indent=2)
        f.write("\n")
    tmp.replace(path)
    appstate.START_FINISH = cfg
