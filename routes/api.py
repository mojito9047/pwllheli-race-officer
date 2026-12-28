"""JSON API routes (weather, power, courses, marks, hardware, leg analysis, race events).

Split out of app.py into the routes/ package. Registered on the shared Flask
``app`` by importing this module near the end of app.py; endpoint names and the
``/x`` + ``/admin/x`` decorators are unchanged. The app object and every helper
used are read off the running app module (see routes.app_module) rather than
``from app import ...`` so it works whether app.py was started with ``python
app.py`` (module ``__main__``) or imported.
"""
import sqlite3

from core import redact
from routes import app_module

_app = app_module()
app = _app.app
APP_VERSION = _app.APP_VERSION
analyse_course_with_wind = _app.analyse_course_with_wind
appstate = _app.appstate
from core import lines, replay3d
from core.courses import with_line_ends, with_race_line_ends
course_from_sequence = _app.course_from_sequence
current_race_course_payload = _app.current_race_course_payload
event_for_json = _app.event_for_json
fetch_weather_station_sample = _app.fetch_weather_station_sample
get_current_competitor_race = _app.get_current_competitor_race
get_events_after = _app.get_events_after
get_race = _app.get_race
hardware_config = _app.hardware_config
int_in_range = _app.int_in_range
json = _app.json
jsonify = _app.jsonify
latest_weather_sample = _app.latest_weather_sample
current_wind_sample = _app.current_wind_sample
last_wind_reading = _app.last_wind_reading
public_wind_sample = _app.public_wind_sample
leg_analysis_json = _app.leg_analysis_json
parse_float = _app.parse_float
power_history = _app.power_history
power_runtime_status = _app.power_runtime_status
track_runtime_status = _app.track_runtime_status
ingest_forwarded_positions = _app.ingest_forwarded_positions
track_config = _app.track_config
tracker_report_status = _app.tracker_report_status
tracker_markers = _app.tracker_markers
unregistered_gateway_trackers = _app.unregistered_gateway_trackers
unregistered_traccar_devices = _app.unregistered_traccar_devices
list_trackers = _app.list_trackers
latest_positions = _app.latest_positions
effective_tracker_for_entry = _app.effective_tracker_for_entry
race_leaderboard = _app.race_leaderboard
race_track_history = _app.race_track_history
get_entries = _app.get_entries
read_manual_horn_input = _app.read_manual_horn_input
request = _app.request
secrets = _app.secrets
resolve_polar_path = _app.resolve_polar_path
time = _app.time
validate_course_sequence_json = _app.validate_course_sequence_json
weather_config = _app.weather_config
weather_history = _app.weather_history

# "Out there now" for the dashboard map. An hour is the same window the Trackers
# page calls reporting, so the two pages cannot disagree about who is out.
DASHBOARD_TRACKER_MAX_AGE_S = 3600
weather_runtime_status = _app.weather_runtime_status


def _wind_now_fields(status):
    """`current` is the wind now or null -- never an old reading passed off as
    current. `last_reading_iso` and `age_s` say when the station last answered,
    and `stale` that it has stopped. Sources are named, not addressed: the
    station's is its LAN URL."""
    last = last_wind_reading(status)
    current = current_wind_sample(status)
    return {
        "current": public_wind_sample(current),
        "stale": bool(last) and current is None,
        "age_s": _app.wind_sample_age_s(last),
        "last_reading_iso": (last or {}).get("iso"),
    }


def _wind_message(status):
    """The status line: says the station has stopped, whichever path read it."""
    last = last_wind_reading(status)
    if last and current_wind_sample(status) is None:
        return _app.stale_wind_message(last)
    return status.get("message")


@app.route("/api/weather/current")
def api_weather_current():
    """Return the latest hut wind sample as JSON."""
    force = request.args.get("force") in ("1", "true", "yes")
    status = fetch_weather_station_sample(force=True) if force else weather_runtime_status()
    return jsonify({
        "ok": bool(status.get("ok")),
        "enabled": status.get("enabled"),
        "message": _wind_message(status),
        **_wind_now_fields(status),
        "config": {"source": weather_config().get("weather_source"), "enabled": weather_config().get("weather_enabled"), "poll_seconds": weather_config().get("weather_poll_seconds"), "manual_twd": weather_config().get("weather_manual_twd"), "manual_tws": weather_config().get("weather_manual_tws")},
    })


@app.route("/api/weather/history")
def api_weather_history():
    """Return recent hut wind history for browser charts."""
    minutes = request.args.get("minutes", 10, type=int)
    status = weather_runtime_status()
    return jsonify({
        "ok": True,
        "enabled": weather_config().get("weather_enabled"),
        "message": _wind_message(status),
        "server_now": time.time(),
        "minutes": int_in_range(minutes, 10, 1, 360),
        **_wind_now_fields(status),
        "samples": [public_wind_sample(s) for s in weather_history(minutes)],
    })


@app.route("/api/power/status")
@app.route("/admin/api/power/status")
def api_power_status():
    """Return the current hut power (Victron VE.Direct) status as JSON."""
    status = power_runtime_status()
    status["server_now"] = time.time()
    response = jsonify(status)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/replay3d/status")
@app.route("/admin/api/replay3d/status")
def api_replay3d_status():
    """How the 3D replay render is getting on, for the dashboard card.

    Served from a short-lived memo inside ``status_snapshot`` rather than read
    fresh: the answer lives in the bucket, this is polled every few seconds by
    every open dashboard, and what it describes moves twice a minute at most.
    """
    race_id = request.args.get("race_id", type=int)
    status = dict(replay3d.status_snapshot(race_id))
    status["server_now"] = time.time()
    response = jsonify(status)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/power/history")
@app.route("/admin/api/power/history")
def api_power_history():
    """Return recent hut power samples for the history chart."""
    minutes = request.args.get("minutes", 360, type=int)
    minutes = int_in_range(minutes, 360, 1, 60 * 24 * 30)
    return jsonify({
        "ok": True,
        "server_now": time.time(),
        "minutes": minutes,
        "samples": power_history(minutes),
    })


@app.route("/api/track/status")
@app.route("/admin/api/track/status")
def api_track_status():
    """Return the current GPS-tracking poller status as JSON (RO-only)."""
    status = track_runtime_status()
    status["server_now"] = time.time()
    response = jsonify(status)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/dashboard/trackers")
@app.route("/admin/api/dashboard/trackers")
def api_dashboard_trackers():
    """Trackers that have reported within the last hour, for the dashboard map.

    Deliberately not the Trackers page's endpoint: that one asks Traccar for the
    devices it has not adopted yet, which is a network call out of the hut, and
    the dashboard polls in the background on every race-office screen.
    """
    response = jsonify({
        "ok": True,
        "server_now": time.time(),
        "markers": tracker_markers(max_age_s=DASHBOARD_TRACKER_MAX_AGE_S),
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/track/ingest", methods=["POST"])
def api_track_ingest():
    """Accept positions pushed by Traccar's forwarder (relay -> hut app), or by
    the club's own tracker gateway.

    Polling costs up to a poll interval before a fix is seen, which delays the
    automatic horn and what competitors are shown. Traccar posts each fix here
    as it decodes it instead, and finish detection runs on receipt.

    Authenticated by a shared secret in the X-RO-Track-Token header (set the
    same value in Settings and in the relay's forward.header), or by the
    gateway's own token. With neither secret configured the endpoint stays
    closed. Kept deliberately terse: it answers a
    machine, and Traccar retries any non-2xx reply.
    """
    cfg = track_config()
    secret = cfg.get("ingest_secret") or ""
    gateway_secret = cfg.get("gateway_ingest_secret") or ""
    if not secret and not gateway_secret:
        return jsonify({"ok": False, "message": "Position ingest is not configured."}), 503
    supplied = str(request.headers.get("X-RO-Track-Token", "") or "")
    # Two tokens, one for each pusher. The relay's is tried first, so a gateway
    # token set to the same value is simply the relay's: the tighter rules below
    # apply only to a token that is the gateway's alone. Both are compared
    # whatever the first says, so the time taken does not tell them apart.
    is_relay = bool(secret) and secrets.compare_digest(supplied.encode(), str(secret).encode())
    is_gateway = bool(gateway_secret) and secrets.compare_digest(supplied.encode(), str(gateway_secret).encode())
    if not supplied or not (is_relay or is_gateway):
        return jsonify({"ok": False, "message": "Bad or missing ingest token."}), 401
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify({"ok": False, "message": "Expected a JSON body."}), 400
    try:
        result = ingest_forwarded_positions(payload, source="" if is_relay else "gateway")
    except sqlite3.OperationalError as exc:
        # The database is busy. Waiting longer would hold one of the server's
        # request threads for every push in the queue; the relay resends a
        # refused push a second later, so say so and let it.
        response = jsonify({"ok": False, "message": f"Busy, send it again: {exc}"})
        response.headers["Retry-After"] = "1"
        response.headers["Cache-Control"] = "no-store"
        return response, 503
    response = jsonify({"ok": True, **result})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/trackers/status")
@app.route("/admin/api/trackers/status")
def api_trackers_status():
    """Per-tracker last-reported RAG + the reporting count, for live-updating the
    Trackers page without a refresh (RO-only)."""
    # Through the same helper as the Trackers page when it is first drawn, so
    # that a repaint does not put a gateway tracker's battery back to the one
    # off its newest fix.
    report = _app.gatewayfeed.tracker_report()
    trackers = list_trackers()
    reporting = sum(1 for t in trackers if (report.get(t["unique_id"]) or {}).get("rag") in ("green", "amber"))
    st = track_runtime_status()
    response = jsonify({
        "ok": True,
        "server_now": time.time(),
        "enabled": st.get("enabled"),
        "sim": st.get("sim"),
        # Everything the Trackers page repaints from. The battery travels with the age
        # because it came off the same fix, and because sending only some of these once
        # left the page reading `undefined` and blanking a column that had a value in it.
        "report": {uid: {"rag": r["rag"], "text": r["text"],
                         "battery": r["battery"], "battery_rag": r["battery_rag"],
                         "battery_text": r["battery_text"], "battery_stale": r["battery_stale"],
                         "battery_title": r["battery_title"]}
                   for uid, r in report.items()},
        "reporting": reporting,
        # True when any tracker's "last reported" came from what it told its
        # gateway rather than from a position, so the count is not called fixes.
        "heard_from_feed": any(r.get("heard_from_feed") for r in report.values()),
        "total": len(trackers),
        # How many devices Traccar or the gateway has seen that are not adopted yet, so the page
        # can say "a new tracker appeared" without a manual refresh.
        "available": len(unregistered_traccar_devices()[0]) + len(unregistered_gateway_trackers()),
        "markers": tracker_markers(),
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/race/<int:race_id>/positions")
@app.route("/admin/api/race/<int:race_id>/positions")
def api_race_positions(race_id):
    """Return live positions + the ordered course-progress leaderboard (RO-only).

    Both the map and the leaderboard are driven from the same rows, so loaner vs
    boat-linked track resolution stays consistent.
    """
    race = get_race(race_id)
    if not race:
        return jsonify({"ok": False, "error": "race not found", "boats": [], "leaderboard": []}), 404
    at_ts = request.args.get("at", type=float)      # replay: the fleet as it stood then
    board = race_leaderboard(race_id, at_ts=at_ts)
    boats = [b for b in board if b.get("lat") is not None and b.get("lon") is not None]
    response = jsonify({"ok": True, "server_now": time.time(), "at": at_ts,
                        "boats": boats, "leaderboard": board})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/race/<int:race_id>/track")
@app.route("/admin/api/race/<int:race_id>/track")
def api_race_track(race_id):
    """Return every tracked boat's recorded fixes for a race (RO-only).

    The whole race in one response: the replay viewer scrubs locally rather than
    asking the server for each frame. Cacheable — a finished race's track never
    changes — but left uncached here because a race in progress is still growing.
    """
    race = get_race(race_id)
    if not race:
        return jsonify({"ok": False, "error": "race not found", "boats": []}), 404
    since = request.args.get("since", type=float)   # only what is new
    stored = request.args.get("stored", type=int)   # the reply's own cursor, sent back
    board = request.args.get("board", type=float)   # newest board snapshot the viewer has
    wind = request.args.get("wind", type=float)     # newest wind reading the viewer has
    history = race_track_history(race_id, since_ts=since, stored_id=stored,
                                 board_since=board, wind_since=wind)
    response = jsonify({"ok": True, "server_now": time.time(), **history})
    response.headers["Cache-Control"] = "no-store"
    return response


def _measured_for(course, race_id=None, start_line_key=None, finish_line_key=None):
    """The course measured on the right lines, and the marks to measure it with.

    A race's own lines and marks as it was sailed, when the caller says which race;
    else the lines the caller names (the course builder, before anything is
    saved); else the club's usual ones. Without this the race page's live leg
    table measured every course to the usual finish line -- a passage race to Dún
    Laoghaire came out at 5.76 nm, while the chart beside it drew the real leg.
    """
    race = get_race(int(race_id)) if race_id else None
    if race is not None and start_line_key is None and finish_line_key is None:
        from core import track
        return with_race_line_ends(course, race), track.race_marks(race)
    start = lines.line_by_key(start_line_key) if start_line_key else None
    finish = lines.line_by_key(finish_line_key) if finish_line_key else None
    if race is not None:
        start = start or lines.race_start_line(race)
        finish = finish or lines.race_finish_line(race)
    if start is None and finish is None:
        return course, None
    return with_line_ends(course, start or lines.default_start_line(),
                          finish or lines.default_finish_line()), None


@app.route("/api/course/<int:course_no>/leg_analysis")
def api_course_leg_analysis(course_no: int):
    """Return live leg analysis for a fixed course (for a race, if one is named)."""
    course = appstate.COURSE_BY_NO.get(int(course_no))
    if not course:
        return jsonify({"ok": False, "message": "Unknown course number."}), 404
    course, race_marks_at = _measured_for(course, request.args.get("race_id", type=int))
    use_live = request.args.get("use_live") in ("1", "true", "yes", "on")
    latest_wind = None
    twd = request.args.get("twd", type=float)
    tws = request.args.get("tws", type=float)
    if use_live:
        status = weather_runtime_status()
        latest_wind = current_wind_sample(status)
        if latest_wind:
            if latest_wind.get("twd") is not None:
                twd = float(latest_wind["twd"])
            if latest_wind.get("tws") is not None:
                tws = float(latest_wind["tws"])
    # When no wind is available, return geometry with the wind-derived cells blank.
    polar_path = resolve_polar_path(request.args.get("polar_file"))
    analysis = analyse_course_with_wind(course, twd, tws, polar_path, marks=race_marks_at)
    payload = {
        "ok": True,
        "course_no": course_no,
        "wind": {"twd": twd, "tws": tws, "latest": latest_wind},
        **leg_analysis_json(analysis),
    }
    return jsonify(payload)


@app.route("/api/custom_leg_analysis", methods=["POST"])
def api_custom_leg_analysis():
    """Return live leg analysis for a made-up course sequence."""
    payload = request.get_json(silent=True) or {}
    try:
        sequence = validate_course_sequence_json(json.dumps(payload.get("marks", [])))
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    course = course_from_sequence(sequence, course_no="Made up course", wind_label="Made up course", source="manual")
    # On the race's lines, or on the lines the builder has picked but not saved.
    race_id = payload.get("race_id")
    course, race_marks_at = _measured_for(
        course, int(race_id) if str(race_id or "").isdigit() else None,
        str(payload["start_line_key"]) if payload.get("start_line_key") else None,
        str(payload["finish_line_key"]) if payload.get("finish_line_key") else None)
    use_live = bool(payload.get("use_live", True))
    latest_wind = None
    twd = parse_float(payload.get("twd"))
    tws = parse_float(payload.get("tws"))
    if use_live:
        status = weather_runtime_status()
        latest_wind = current_wind_sample(status)
        if latest_wind:
            if latest_wind.get("twd") is not None:
                twd = float(latest_wind["twd"])
            if latest_wind.get("tws") is not None:
                tws = float(latest_wind["tws"])
    polar_path = resolve_polar_path(payload.get("polar_file"))
    analysis = analyse_course_with_wind(course, twd, tws, polar_path, marks=race_marks_at)
    return jsonify({
        "ok": True,
        "course_no": "Made up course",
        "sequence_text": course.get("sequence_text"),
        "length_nm": course.get("length_nm"),
        "wind": {"twd": twd, "tws": tws, "latest": latest_wind},
        **leg_analysis_json(analysis),
    })


@app.route("/api/race/<int:race_id>/events")
@app.route("/admin/api/race/<int:race_id>/events")
def api_race_events(race_id: int):
    """Return live race-log events newer than the event id already shown."""
    race = get_race(race_id)
    if not race:
        return jsonify({"ok": False, "error": "Race not found"}), 404
    after_id = request.args.get("after_id", 0, type=int) or 0
    limit = request.args.get("limit", 30, type=int) or 30
    rows = get_events_after(race_id, after_id=after_id, limit=limit)
    return jsonify({"ok": True, "events": [event_for_json(row) for row in rows]})


@app.route("/api/hardware/status")
@app.route("/admin/api/hardware/status")
def api_hardware_status():
    """Return horn output configuration status."""
    cfg = hardware_config()
    # Without the saved keys: this is read by pages, and they are not needed there.
    return {"configured": bool(cfg["serial_port"]), "config": redact.for_display(cfg)}


@app.route("/api/hardware/input_status")
@app.route("/admin/api/hardware/input_status")
def api_hardware_input_status():
    """Return the current manual horn input state as JSON only.

    Settings/start-console JavaScript polls this endpoint frequently.  Keep the
    response explicit JSON so a login/error page or unexpected exception is not
    exposed to the browser as a JSON parsing SyntaxError.
    """
    try:
        race_id = request.args.get("race_id", type=int)
        log_edges = request.args.get("log", "0").lower() in ("1", "true", "yes", "on")
        payload = read_manual_horn_input(race_id=race_id, log_edges=log_edges)
    except Exception as exc:  # pragma: no cover - defensive JSON API boundary
        payload = {"ok": False, "enabled": False, "configured": False, "message": f"Manual horn input status error: {exc}"}
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/current_race_course")
def api_current_race_course():
    """Return the current race course and mark geometry for external displays.

    This is public and read-only. It exposes the same race/course/mark data that
    competitors can already see, but in a single JSON payload that the Mojito
    range-and-bearing app can import directly.
    """
    race = get_current_competitor_race()
    if not race:
        return jsonify({
            "ok": False,
            "app": "Pwllheli Race Officer",
            "version": APP_VERSION,
            "message": "No current race is available.",
        }), 404
    return jsonify(current_race_course_payload(race))


@app.route("/api/courses")
def api_courses():
    """Return fixed courses as JSON."""
    return appstate.COURSES_DATA


@app.route("/api/marks")
def api_marks():
    """Return racing mark definitions as JSON."""
    return appstate.MARKS_DATA
