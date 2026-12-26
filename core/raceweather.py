# Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE.
"""The weather over the course during a race, from a choice of weather models.

The hut's instrument says what the wind was at the hut. This is the other half:
what a forecasting centre's model had over the whole race area, hour by hour, so
the public chart can lay it over the boats and move it with the replay clock.

It comes from Open-Meteo, which serves the national weather services' models from
one address: its archive for a race already sailed, its forecast service for one
being sailed now. A small square grid is asked for, sized to the course.

* **It is a model, not a measurement**, and the page says which model. Two of
  them over the same race can be 30 degrees and 6 knots apart; that is why there
  is a choice, and why the hut's own reading stays on the chart beside it.
* **The hut asks, not the phones.** One reply per race and model is kept in
  ``runtime/cache/race_weather``: for good once the race is a day old, for half
  an hour before that. Fifty phones on one race are one request over the hut's 4G.
* **Nobody waits in a queue.** While one viewer's request is out, the others are
  told it is on its way (``Pending``) and ask again, so a slow weather site
  cannot tie up the web server's threads.
"""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core import appstate
from core.forecast import USER_AGENT

# What the viewer can choose, in the order offered: key -> name, and grid size.
# Open-Meteo's own names for them; every one covers Wales with all the fields below.
MODELS: Dict[str, Tuple[str, str]] = {
    "ukmo_uk_deterministic_2km": ("Met Office UKV", "2 km"),
    "meteofrance_arome_france": ("Météo-France AROME", "2.5 km"),
    "dmi_harmonie_arome_europe": ("DMI HARMONIE", "2 km"),
    "icon_eu": ("DWD ICON-EU", "7 km"),
    "ecmwf_ifs": ("ECMWF IFS", "9 km"),
    "gfs_seamless": ("NOAA GFS", "13 km"),
}
FIELDS = {"wind_speed_10m": "tws", "wind_direction_10m": "twd", "wind_gusts_10m": "gust",
          "precipitation": "rain", "cloud_cover": "cloud", "pressure_msl": "pressure",
          "temperature_2m": "temp"}

GRID_N = 7                      # 7 x 7 points: 49 of the free service's 10,000 a day
MIN_SPAN_M = 18_000.0           # the smallest square asked for, side to side
SPAN_OF_COURSE = 1.8            # and how much bigger than the course otherwise
CACHE_LIVE_S = 30 * 60
SETTLED_AFTER_S = 24 * 3600     # by then the models' last runs for the day are in
RETRY_AFTER_S = 120             # how long a failure is remembered before asking again
TIMEOUT_S = 10.0
MAX_BYTES = 3_000_000
ARCHIVE_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
LIVE_URL = "https://api.open-meteo.com/v1/forecast"

_LOCK = threading.Lock()
_BUSY: set = set()
_FAILED: Dict[str, Tuple[float, str]] = {}


class WeatherUnavailable(Exception):
    """No weather to show, with the reason in words fit for the page."""


class Pending(Exception):
    """Another viewer's request for the same weather is already out."""


def model_choices() -> List[Dict[str, str]]:
    return [{"key": key, "name": name, "grid": grid} for key, (name, grid) in MODELS.items()]


def grid_around(points: List[Tuple[float, float]]) -> Tuple[List[float], List[float]]:
    """The grid's latitudes (south to north) and longitudes (west to east).

    Rounded, so a mark re-measured by a few metres does not make a new grid and a
    new request.
    """
    lat0 = round((min(p[0] for p in points) + max(p[0] for p in points)) / 2, 2)
    lon0 = round((min(p[1] for p in points) + max(p[1] for p in points)) / 2, 2)
    m_lon = 111_320.0 * max(0.2, math.cos(math.radians(lat0)))
    tall = (max(p[0] for p in points) - min(p[0] for p in points)) * 111_320.0
    wide = (max(p[1] for p in points) - min(p[1] for p in points)) * m_lon
    span = max(MIN_SPAN_M, math.ceil(max(tall, wide) * SPAN_OF_COURSE / 1000.0) * 1000.0)
    steps = [(i / (GRID_N - 1) - 0.5) * span for i in range(GRID_N)]
    return ([round(lat0 + s / 111_320.0, 4) for s in steps],
            [round(lon0 + s / m_lon, 4) for s in steps])


def request_url(model: str, lats: List[float], lons: List[float],
                start_ts: float, end_ts: float, now: float) -> str:
    points = [(lat, lon) for lat in lats for lon in lons]
    day = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    query = urllib.parse.urlencode({
        "latitude": ",".join(f"{p[0]:.4f}" for p in points),
        "longitude": ",".join(f"{p[1]:.4f}" for p in points),
        "hourly": ",".join(FIELDS), "models": model,
        "start_date": day(start_ts - 3600), "end_date": day(end_ts + 3600),
        "wind_speed_unit": "kn", "timeformat": "unixtime", "timezone": "GMT",
    }, safe=",")
    return f"{ARCHIVE_URL if now - end_ts > SETTLED_AFTER_S else LIVE_URL}?{query}"


def read_reply(body: Any, start_ts: float, end_ts: float) -> Dict[str, Any]:
    """Open-Meteo's one-object-per-point reply as fields of ``[hour][point]``.

    Only the hours either side of the race are kept. A point the model has no
    wind for takes the average of the ones it has, so the chart has no holes.
    """
    points = body if isinstance(body, list) else [body]
    if len(points) != GRID_N * GRID_N or not all(isinstance(p, dict) for p in points):
        raise WeatherUnavailable("The weather service sent something unexpected.")
    times = (points[0].get("hourly") or {}).get("time") or []
    keep = [i for i, t in enumerate(times) if start_ts - 3600 <= t <= end_ts + 3600]
    out: Dict[str, Any] = {"times": [times[i] for i in keep]}
    for theirs, ours in FIELDS.items():
        hours = []
        for i in keep:
            row = []
            for p in points:
                series = (p.get("hourly") or {}).get(theirs) or []
                value = series[i] if i < len(series) else None
                row.append(None if value is None else round(float(value), 1))
            hours.append(row)
        out[ours] = hours
    whole = [k for k in range(len(keep))
             if any(s is not None and d is not None for s, d in zip(out["tws"][k], out["twd"][k]))]
    if not whole:
        raise WeatherUnavailable("This model has no weather for this race.")
    for name in ["times", *FIELDS.values()]:
        out[name] = [out[name][k] for k in whole]
    for speeds, dirs in zip(out["tws"], out["twd"]):
        pairs = [(s, d) for s, d in zip(speeds, dirs) if s is not None and d is not None]
        if len(pairs) == len(speeds):
            continue
        u = sum(s * math.sin(math.radians(d)) for s, d in pairs) / len(pairs)
        v = sum(s * math.cos(math.radians(d)) for s, d in pairs) / len(pairs)
        for n, (s, d) in enumerate(zip(speeds, dirs)):
            if s is None or d is None:
                speeds[n] = round(math.hypot(u, v), 1)
                dirs[n] = round(math.degrees(math.atan2(u, v)) % 360, 1)
    return out


def _cache_path(race_id: int, model: str) -> Path:
    return appstate.RUNTIME_DIR / "cache" / "race_weather" / f"{int(race_id)}_{model}.json"


def _from_cache(path: Path, want: Dict[str, Any], now: float) -> Optional[Dict[str, Any]]:
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(kept, dict) or any(kept.get(k) != want[k] for k in ("lats", "lons")):
        return None                                  # the course has moved since
    if not kept.get("times") or kept["asked_start"] > want["asked_start"]:
        return None
    if kept.get("settled"):
        return kept if kept["asked_end"] >= want["asked_end"] else None
    return kept if now - float(kept.get("fetched_at") or 0) < CACHE_LIVE_S else None


def _ask(url: str, opener=None) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT_S) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 400:      # its way of saying the model does not reach here, or then
            raise WeatherUnavailable("This model has no weather for this race.") from exc
        raise WeatherUnavailable("The weather service is not answering just now.") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise WeatherUnavailable("The weather service is not answering just now.") from exc
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise WeatherUnavailable("The weather service sent something unexpected.") from exc


def for_race(race_id: int, model: str, points: List[Tuple[float, float]],
             window: Tuple[float, float], now: Optional[float] = None, opener=None) -> Dict[str, Any]:
    """The weather over ``points`` (the course) for a race's replay window.

    Raises WeatherUnavailable with the reason, or Pending while another request
    for the same thing is out.
    """
    if model not in MODELS:
        raise WeatherUnavailable("That weather model is not one of the choices.")
    if not points:
        raise WeatherUnavailable("This race has no course to show the weather over.")
    now = time.time() if now is None else now
    start_ts, end_ts = window
    lats, lons = grid_around(points)
    want = {"lats": lats, "lons": lons, "asked_start": start_ts, "asked_end": end_ts}
    path = _cache_path(race_id, model)
    kept = _from_cache(path, want, now)
    if kept:
        return kept
    key = f"{int(race_id)}:{model}"
    with _LOCK:
        failed = _FAILED.get(key)
        if failed and now - failed[0] < RETRY_AFTER_S:
            raise WeatherUnavailable(failed[1])
        if key in _BUSY:
            raise Pending()
        _BUSY.add(key)
    try:
        fields = read_reply(_ask(request_url(model, lats, lons, start_ts, end_ts, now), opener),
                            start_ts, end_ts)
        name, grid = MODELS[model]
        out = {**want, "model": model, "name": name, "grid": grid, "fetched_at": now,
               "settled": now - end_ts > SETTLED_AFTER_S, **fields}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
            part.replace(path)
        except OSError:
            pass                                     # a full disk costs a re-fetch, not the chart
        with _LOCK:
            _FAILED.pop(key, None)
        return out
    except WeatherUnavailable as exc:
        with _LOCK:
            _FAILED[key] = (now, str(exc))
        raise
    finally:
        with _LOCK:
            _BUSY.discard(key)


def course_points(race: Any) -> List[Tuple[float, float]]:
    """Where a race goes: its marks and its lines, as (lat, lon)."""
    from core.courses import course_for_race, expand_course_points
    from core.track import race_marks
    marks_at = race_marks(race)
    out = []
    for p in expand_course_points(course_for_race(race)):
        rec = p if p.get("virtual") else (marks_at.get(p["mark"]) or {})
        if rec.get("lat") is not None and rec.get("lon") is not None:
            out.append((float(rec["lat"]), float(rec["lon"])))
    return out
