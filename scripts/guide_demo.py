r"""DEVELOPMENT ONLY. The app the guides are photographed from.

    python scripts/guide_demo.py                 build the demo and serve it
    python scripts/guide_demo.py --keep          serve the one already built
    python scripts/guide_demo.py --live 98       and have race 98 being sailed now

http://127.0.0.1:5075, user `admin`; the password is written beside the demo in
runtime/guide_demo/password.txt, and the capture scripts are run with

    RO_CAP_BASE=http://127.0.0.1:5075  RO_CAP_PASSWORD=<that>
    RO_CAP_DB=runtime/guide_demo/data/race_officer.db

Why it exists: the Settings pictures used to be taken from a working copy, and in
v1.000 to v1.025 the Reference Manual printed part of a real camera login and
real Cloudflare IDs. Here every credential is blanked and the fields that would
be empty are filled with made-up examples, the tracker numbers are made up, the
accounts are three invented ones, owners and notes are gone, and the last step
searches the finished databases for every value it replaced and refuses to start
if it finds one.

It is built from a copy of a hut backup (--from, default the hut sandbox's
runtime/hut_sim/data), so the racing in the pictures is real racing. The marks,
lines and courses are the ones in git, not whatever is in data/ today. No
background worker of the app is started: nothing records, polls or uploads.
"""
from __future__ import annotations

import argparse
import contextlib
import math
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
os.chdir(REPO)
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

DEMO = REPO / "runtime" / "guide_demo"
DATA = DEMO / "data"
PASSWORD_FILE = DEMO / "password.txt"
PORT = int(os.environ.get("RO_PORT", "5075"))

# What the Settings pictures show instead of the club's own. 192.0.2.x and
# example.org are reserved for documentation: they belong to nobody.
EXAMPLES = {
    "app_settings": {
        "video_enabled": "1", "video_source_type": "rtsp", "video_recording_mode": "copy",
        "video_rtsp_url": "rtsp://user:password@192.0.2.10:554/Streaming/Channels/101",
        "video_preview_rtsp_url": "rtsp://user:password@192.0.2.10:554/Streaming/Channels/102",
        "video_usb_source": "", "video_public_provider": "r2", "video_public_live_provider": "r2",
        "video_public_r2_account_id": "0123456789abcdef0123456789abcdef",
        "video_public_r2_access_key_id": "example-access-key",
        "video_public_r2_secret_access_key": "example-only",
        "video_public_r2_bucket": "club-race-videos", "video_public_r2_prefix": "race-videos",
        "video_public_r2_public_base_url": "https://assets.example.org",
        "public_live_stream_url": "https://live.example.org",
        "ptz_enabled": "1", "ptz_camera_url": "http://192.0.2.10", "ptz_username": "user",
        "ptz_password": "example-only",
        "weather_enabled": "1", "weather_source": "station",
        "weather_station_url": "http://192.0.2.20/wind.json",
        "offsite_backup_enabled": "1", "offsite_backup_bucket": "club-race-backups",
        "offsite_backup_passphrase": "example-only", "offsite_backup_prefix": "race-officer-backups",
        "offsite_backup_sections": "database,tracks,power_history,notifications,gateway_feed,marks_courses,polars_sailcharts,branding",
        "start_automation_horn_enabled": "1", "start_automation_audio_enabled": "1",
    },
    "hardware_settings": {
        "serial_port": "COM3", "vedirect_smartshunt_port": "COM4", "vedirect_smartsolar_port": "COM5",
        "vedirect_phoenix_port": "COM6", "power_sim_enabled": "0", "horn_active": "1", "horn_input_enabled": "1",
        "assistant_api_key": "example-only",
        "traccar_base_url": "https://trackers.example.org", "track_race_poll_enabled": "1", "server_public_base_url": "https://race.example.org",
        "assistant_base_url": "https://openrouter.ai/api/v1", "assistant_model": "anthropic/claude-sonnet-5",
    },
}
USERS = (("admin", "Race office admin", "admin"), ("raceofficer", "Duty race officer", "race_officer"),
         ("marklayer", "Mark layer", "mark_layer"))
# Series that are only somebody trying things out, and the word on one that is not.
DROP_SERIES = ("Test Series",)
# Names and addresses anybody can see: shown as examples too, but the copied races keep
# their links to the club's published videos.
PUBLIC_KEYS = ("video_public_r2_bucket", "video_public_r2_public_base_url", "video_public_r2_prefix", "public_live_stream_url",
               "server_public_base_url", "assistant_base_url", "assistant_model")


def copy_db(source: Path, target: Path) -> None:
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()


def build(source: Path) -> None:
    from use_hut_data import _secret, _set, sanitise
    from werkzeug.security import generate_password_hash
    if not (source / "race_officer.db").exists():
        raise SystemExit(f"No race_officer.db in {source}")
    if DEMO.exists():
        shutil.rmtree(DEMO)
    DATA.mkdir(parents=True)
    for name in ("race_officer.db", "track_positions.db", "power_history.db"):
        if (source / name).exists():
            copy_db(source / name, DATA / name)
    for folder in ("branding", "polars", "sailcharts"):
        if (source / folder).is_dir():
            shutil.copytree(source / folder, DATA / folder)
    for name in ("marks.json", "start_finish.json", "courses.json", "DefaultSailChart.txt"):
        found = subprocess.run(["git", "show", f"HEAD:data/{name}"], capture_output=True, cwd=REPO)
        if found.returncode == 0:
            (DATA / name).write_bytes(found.stdout)

    replaced = set()
    db = sqlite3.connect(DATA / "race_officer.db")
    now = datetime.now().isoformat(timespec="seconds")
    for table, values in EXAMPLES.items():
        for key, value in db.execute(f"SELECT key, value FROM {table}"):
            private = _secret(key) or key in values or key.endswith(("org_id", "account_id"))
            if private and key not in PUBLIC_KEYS and value and len(str(value)) >= 8 and value != values.get(key):
                replaced.add(str(value))
    db.commit()
    db.close()
    sanitise(DATA / "race_officer.db")

    db = sqlite3.connect(DATA / "race_officer.db")
    for table, values in EXAMPLES.items():
        for key, value in values.items():
            _set(db, table, key, value)
    _set(db, "hardware_settings", "hologram_org_id", "")

    # Trackers: a made-up number each, the same one everywhere it appears.
    tracks = sqlite3.connect(DATA / "track_positions.db")
    real = {str(r[0]) for r in db.execute("SELECT unique_id FROM trackers")}
    real |= {str(r[0]) for r in db.execute("SELECT imei FROM trackers WHERE imei IS NOT NULL AND imei <> ''")}
    real |= {str(r[0]) for r in tracks.execute("SELECT DISTINCT unique_id FROM track_positions")}
    db.execute("DELETE FROM trackers WHERE unique_id LIKE 'ISORA%'")
    for number, uid in enumerate(sorted(real), 1):
        # The first eight digits only say which model it is; the page names it from them.
        model = uid[:8] if len(uid) == 15 and uid.isdigit() else "35000000"
        fake = f"{model}{number:07d}"
        for table, column in (("trackers", "unique_id"), ("trackers", "imei"), ("entries", "tracker_unique_id"),
                              ("entries", "trial_tracker_unique_id")):
            db.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (fake, uid))
        tracks.execute("UPDATE track_positions SET unique_id = ?, name = NULL WHERE unique_id = ?", (fake, uid))
        db.execute("UPDATE trackers SET label = ? WHERE label = ?", (f"Tracker {number}", uid))
        if len(uid) >= 8:
            replaced.add(uid)

    # People.
    password = secrets.token_urlsafe(12)
    PASSWORD_FILE.write_text(password, encoding="utf-8")
    replaced |= {r[0] for r in db.execute("SELECT password_hash FROM users")}
    db.execute("DELETE FROM users")
    for username, display, role in USERS:
        db.execute("INSERT INTO users (username, password_hash, display_name, role, status, created_at, updated_at)"
                   " VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?)",
                   (username, generate_password_hash(password if username == "admin" else secrets.token_urlsafe(24)),
                    display, role, now, now))
    db.execute("UPDATE users SET can_race_remotely = 1 WHERE username = 'admin'")
    db.execute("UPDATE boats SET owner = '', notes = ''")
    db.execute("UPDATE races SET notes = ''")
    db.execute("UPDATE published_results SET published_by = 'admin'")
    db.execute("DELETE FROM assistant_commands")
    db.execute("UPDATE weather_samples SET source = ? WHERE source LIKE 'http%'",
               (EXAMPLES["app_settings"]["weather_station_url"],))

    # Series: no experiments, and one with no races yet for the Series page.
    db.execute("UPDATE race_series SET name = REPLACE(name, 'TEST - ', '')")
    db.execute("UPDATE race_series SET description = '' WHERE description LIKE '%test%'")
    for name in DROP_SERIES:
        for (sid,) in db.execute("SELECT id FROM race_series WHERE name = ?", (name,)).fetchall():
            for (rid,) in db.execute("SELECT id FROM races WHERE series_id = ?", (sid,)).fetchall():
                db.execute("DELETE FROM entries WHERE race_id = ?", (rid,))
                db.execute("DELETE FROM races WHERE id = ?", (rid,))
            db.execute("DELETE FROM race_series WHERE id = ?", (sid,))
    db.execute("INSERT INTO race_series (name, description, created_at, updated_at) VALUES ('Winter Series 2027', '', ?, ?)",
               (now, now))
    db.commit()
    tracks.commit()
    for handle in (db, tracks):
        handle.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        handle.execute("VACUUM")          # or a deleted value is still in the file
        handle.close()

    needles = [v.encode("utf-8") for v in replaced if v]
    for path in DATA.rglob("*"):
        if path.is_file() and path.suffix in (".db", ".json", ".txt", ".db-wal"):
            content = path.read_bytes()
            left = sum(1 for n in needles if n in content)
            if left:
                raise SystemExit(f"Refusing to start: {left} real value(s) still in {path.name}")
    print(f"built from {source}; {len(needles)} real values replaced and none left", flush=True)


def seed_activity_log() -> None:
    """A few lines of the kind the page is for: the real log is never copied."""
    from core.activitylog import settings_change_summary
    changed = settings_change_summary({"video_buffer_minutes": "20", "weather_poll_seconds": "10"},
                                      {"video_buffer_minutes": "30", "weather_poll_seconds": "5"})
    lines = (("09:02:11", "admin", "login", "role=admin"),
             ("09:05:40", "admin", "settings saved", changed),
             ("09:31:57", "marklayer", "login", "role=mark_layer"),
             ("09:48:22", "marklayer", "mark position set", "code=2 lat=52.87331 lon=-4.42640 accuracy=4.8"),
             ("10:03:09", "marklayer", "mark position set", "code=8 lat=52.86672 lon=-4.41158 accuracy=5.2"))
    (DATA / "logs").mkdir(exist_ok=True)
    day = datetime.now().date().isoformat()
    (DATA / "logs" / f"activity-{day}.log").write_text(
        "".join(f"{day} {when} | user={who} | {what} | {detail}\n" for when, who, what, detail in lines), encoding="utf-8")


def stage_low_batteries() -> None:
    """Two trackers in the marina, on boats that are not racing, wanting a charge."""
    db = sqlite3.connect(DATA / "race_officer.db")
    tracks = sqlite3.connect(DATA / "track_positions.db")
    spare = db.execute("SELECT id, unique_id FROM trackers WHERE boat_id IS NULL ORDER BY label LIMIT 2").fetchall()
    boats = db.execute("SELECT id FROM boats WHERE boat_name IN ('BOJANGLES', 'JACKPOT') ORDER BY boat_name").fetchall()
    now = time.time()
    for (tracker, uid), (boat,), percent, lat in zip(spare, boats, (8.0, 19.0), (52.8862, 52.8856)):
        db.execute("UPDATE trackers SET boat_id = ? WHERE id = ?", (boat, tracker))
        tracks.execute("INSERT INTO track_positions (unique_id, boat_id, lat, lon, speed_kn, fix_time, server_time,"
                       " battery_pct, valid) VALUES (?, ?, ?, -4.4035, 0, ?, ?, ?, 1)", (uid, boat, lat, now - 40, now - 38, percent))
    db.commit()
    tracks.commit()


def stage_live(race_id: int, minutes_in: float) -> list:
    """Move one sailed race to now, part way round. Returns the fixes still to come."""
    db = sqlite3.connect(DATA / "race_officer.db")
    start = datetime.fromisoformat(db.execute("SELECT start_time FROM races WHERE id = ?", (race_id,)).fetchone()[0])
    new = (datetime.now() - timedelta(minutes=minutes_in)).replace(microsecond=0)
    shift = new.timestamp() - start.timestamp()      # not new - start: one is summer time, the other winter
    tracks = sqlite3.connect(DATA / "track_positions.db")
    columns = [r[1] for r in tracks.execute("PRAGMA table_info(track_positions)") if r[1] != "id"]
    rows = tracks.execute(f"SELECT {', '.join(columns)} FROM track_positions WHERE fix_time BETWEEN ? AND ? ORDER BY fix_time",
                          (start.timestamp() - 600, start.timestamp() + 4 * 3600)).fetchall()
    fix, server, uid, boat = (columns.index(c) for c in ("fix_time", "server_time", "unique_id", "boat_id"))
    pairs: dict = {}
    for row in rows:
        if row[boat] is not None:
            pairs.setdefault(row[uid], Counter())[row[boat]] += 1
    db.execute("UPDATE trackers SET boat_id = NULL")
    for unique_id, boats in pairs.items():
        db.execute("UPDATE trackers SET boat_id = ? WHERE unique_id = ?", (boats.most_common(1)[0][0], unique_id))
    db.execute("UPDATE races SET start_time = ? WHERE id = ?", (new.isoformat(), race_id))
    db.execute("UPDATE entries SET status = 'RACING', finish_time = NULL WHERE race_id = ? AND finish_time <> ''", (race_id,))
    db.execute("DELETE FROM finish_proposals WHERE race_id = ?", (race_id,))
    for event, when in db.execute("SELECT id, event_time FROM race_events WHERE race_id = ?", (race_id,)).fetchall():
        moved_to = datetime.fromisoformat(when) + timedelta(seconds=shift)
        if moved_to > datetime.now():
            db.execute("DELETE FROM race_events WHERE id = ?", (event,))
        else:
            db.execute("UPDATE race_events SET event_time = ? WHERE id = ?", (moved_to.isoformat(timespec="seconds"), event))
    db.commit()
    db.close()
    moved = []
    for row in rows:
        row = list(row)
        row[fix] += shift
        row[server] = (row[server] or row[fix] - shift) + shift
        moved.append(tuple(row))
    sql = f"INSERT INTO track_positions ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"
    now = time.time()
    tracks.executemany(sql, [r for r in moved if r[fix] <= now])
    tracks.commit()
    tracks.close()
    return [(r[fix], sql, r) for r in moved if r[fix] > now]


def hut_power(when: float | None = None) -> dict:
    """A bright winter day on the hut's three Victron units, by the clock alone."""
    when = when or time.time()
    clock = datetime.fromtimestamp(when)
    hour = clock.hour + clock.minute / 60 + clock.second / 3600
    sun = math.sin((hour - 8.5) / 7.5 * math.pi) if 8.5 < hour < 16 else 0.0
    if 8.5 <= hour < 14:
        soc = 88 + 11 * math.sin((hour - 8.5) / 5.5 * math.pi / 2)
    else:                                   # full at two, then down through the night
        soc = 99 - 11 * ((hour - 14) % 24) / 18.5
    pv = 210 * sun * (1 if hour < 13 else max(0.35, 1 - (hour - 13) * 0.4))
    load = 26 + 2.5 * math.sin(when / 340) + 1.5 * math.sin(when / 71)
    volts = round(12.95 + (soc - 88) * 0.02 + 0.55 * sun, 2)
    amps = pv / volts - load / volts
    state = "Off" if pv < 5 else "Bulk" if soc < 96 else "Absorption"
    return {
        "battery": {"v": volts, "i": round(amps, 2), "soc": round(soc, 1), "p": round(volts * amps, 1), "ce": None,
                    "ttg": -1 if amps >= 0 else round((soc - 10) / 100 * 400 / -amps * 60)},
        "solar": {"v": volts, "i": round(pv / volts, 2), "pv_v": round(volts * 2.6, 1) if sun else 0.0, "pv_w": round(pv, 1),
                  "state": state, "yield_wh": round(780 * min(1, max(0, (hour - 8.5) / 7.5))), "err": 0},
        "charger": {"v": volts, "i": 0.0, "state": "Off", "err": 0}}


def a_week_of_power(power) -> None:
    """The history behind that day, in place of the copy's own last week."""
    now = time.time()
    with contextlib.closing(power.get_power_db()) as db:
        db.execute("DELETE FROM power_samples WHERE sample_time > ?", (now - 7 * 86400,))
        for n in range(7 * 1440, 0, -1):
            when = now - n * 60
            row = {f"{unit}_{key}": value for unit, values in hut_power(when).items() for key, value in values.items()}
            row = {key: row[key] for key in power._EMPTY_READING}
            row.update(sample_time=when, sample_iso=datetime.fromtimestamp(when).isoformat(timespec="seconds"))
            db.execute(f"INSERT INTO power_samples ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        db.commit()


def keep_fresh(to_come: list) -> None:
    """Wind and fixes arriving as they would, so nothing reads as stale."""
    def loop(path, table, stamp, iso, minutes):
        db = sqlite3.connect(DATA / path, timeout=30)
        columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})") if r[1] != "id"]
        last = db.execute(f"SELECT max({stamp}) FROM {table}").fetchone()[0]
        if table == "weather_samples":       # the last hour and a half of ordinary racing wind
            hours = db.execute("SELECT max(sample_time) FROM weather_samples GROUP BY CAST(sample_time / 5400 AS INT)"
                               " HAVING min(tws_kt) > 7 AND max(tws_kt) < 17 AND count(*) > 200 ORDER BY 1 DESC").fetchone()
            last = hours[0] if hours else last
        rows = db.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE {stamp} BETWEEN ? AND ? ORDER BY {stamp}",
                          (last - minutes * 60, last)).fetchall()
        sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"
        at, sent = columns.index(stamp), columns.index(iso)

        def put(row, when):
            row = list(row)
            row[at], row[sent] = when, datetime.fromtimestamp(when).isoformat(timespec="seconds")
            db.execute(sql, row)
        begun = time.time()
        for row in rows:
            put(row, row[at] + begun - last)
        db.commit()
        i = 0
        while True:
            time.sleep(5)
            put(rows[i % len(rows)], time.time())
            db.commit()
            i += 1

    def fixes():
        db = sqlite3.connect(DATA / "track_positions.db", timeout=30)
        for when, sql, row in to_come:
            time.sleep(max(0.0, when - time.time()))
            db.execute(sql, row)
            db.commit()

    threading.Thread(target=loop, args=("race_officer.db", "weather_samples", "sample_time", "sample_iso", 90), daemon=True).start()
    if to_come:
        threading.Thread(target=fixes, daemon=True).start()


def serve(to_come: list) -> None:
    os.environ["RO_COOKIE_SECURE"] = "0"
    from core import appstate
    for attr, value in list(vars(appstate).items()):
        for old, new in ((appstate.BASE_DIR / "data", DATA), (appstate.BASE_DIR / "runtime", DEMO / "runtime")):
            if isinstance(value, Path) and (value == old or old in value.parents):
                setattr(appstate, attr, new / value.relative_to(old))
    import app as ro
    from core import (audio, db, horn, notify, offsite, power, replay3d, settings, startsequence, track, versions, video,
                      weather_store)
    track.TRACK_DB_PATH, track.TRACK_DB_INITIALIZED = DATA / "track_positions.db", False
    power.POWER_DB_PATH, power.POWER_DB_INITIALIZED = DATA / "power_history.db", False
    notify.PUSH_DB_PATH, notify.PUSH_DB_INITIALIZED = DATA / "push.db", False
    db.DB_INITIALIZED = db.DATA_LAYOUT_MIGRATED = False
    settings.APP_SETTINGS_CACHE_VALUES = None
    ro.reload_course_mark_data()
    before = ro.app.before_request_funcs.get(None, [])
    ro.app.before_request_funcs[None] = [f for f in before if f.__name__ != "ensure_background_tasks_running"]
    # The versions card as it reads when everything is up to date.
    now, mine = time.time(), appstate.APP_VERSION
    versions.VERSIONS_STATE.update(
        started=True, github={"tag": f"v{mine}", "version": mine, "published_at": datetime.now().date().isoformat(), "checked_at": now,
                              "url": f"https://github.com/{versions.RELEASES_REPO}/releases/tag/v{mine}"},
        relay={"ok": True, "matched": ["file"] * 9, "differ": [], "missing": []}, traccar={"version": "6.7"},
        renderer={"seen": True, "up": True, "release": mine, "updated_at": now}, local_checked_at=now)
    # No worker runs, so the lines that say how each is getting on are written here
    # as they read when all is well.
    stamp = datetime.now().isoformat(timespec="seconds")
    ok = {"ok": True, "enabled": True, "updated_at": stamp}
    weather_store.WEATHER_POLLER_STATE.update(started=True, last_status={**ok, "message": "Weather station sample recorded."})
    track.TRACK_MONITOR_STATE.update(started=True, last_status={**ok, "message": "Tracking 5 device(s).", "devices": []})
    audio.AUDIO_RUNTIME_STATE.update(started=True, last_status={**ok, "message": "Central audio worker is running."})
    startsequence.START_SEQUENCE_STATE.update(started=True, last_status={**ok, "message": "Central start scheduler is running."})
    video.VIDEO_RUNTIME_STATE.update(last_status={**ok, "message": "Recording rolling video buffer."})
    video.PUBLIC_LIVE_R2_STATE.update(started=True, last_status={**ok, "message": "Public live image uploaded to R2."})
    video.PTZ_RUNTIME_STATE.update(last_status={**ok, "message": "Camera preset 2 selected for idle view using digest."})
    offsite.save_offsite_status({"ok": True, "message": "Off-site backup uploaded and checked.", "size_bytes": 41_200_000,
                                 "last_success_at": (datetime.now() - timedelta(hours=11)).isoformat(timespec="seconds")})
    # The devices those pages read: a serial port, three Victron units, a camera
    # and a render machine that are not here.
    horn.open_serial_for_horn_io = lambda cfg, timeout=0.05: contextlib.nullcontext()
    horn.read_prolog_horn_feedback = lambda ser: {"cts": False, "dcd": True}
    read = power.collect_reading

    def three_units(cfg=None):
        reading, devices, raw = read({**(cfg or power.power_config()), "sim_enabled": True, "smartshunt_port": "",
                                      "smartsolar_port": "", "phoenix_port": ""})
        return reading, {name: {**unit, "source": "serial"} for name, unit in devices.items()}, raw
    power.simulate_reading, power.collect_reading = hut_power, three_units
    power.init_power_db()
    a_week_of_power(power)
    video.start_video_background_recorder = lambda *a, **k: None
    video.video_process_is_running = video.video_preview_process_is_running = lambda: True
    video.recent_video_segments = lambda **k: [Path(f"segment_{n:03d}.mp4") for n in range(60)]
    replay3d.dashboard_status = lambda race_id=None, now=None: {
        "configured": True, "ok": True, "renderer_up": True, "state": "", "message": "Ready. No render has been asked for.",
        "heartbeat": {"updated_at": time.time(), "release": mine}}
    power.start_power_monitor_worker()
    ro.app.config.update(TEMPLATES_AUTO_RELOAD=True, SEND_FILE_MAX_AGE_DEFAULT=0)
    keep_fresh(to_come)
    print(f"DEVELOPMENT ONLY: http://127.0.0.1:{PORT}/admin  password in {PASSWORD_FILE}", flush=True)
    ro.app.run(host="127.0.0.1", port=PORT, use_reloader=False, threaded=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="source", default=str(REPO / "runtime" / "hut_sim" / "data"))
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--live", type=int, metavar="RACE")
    parser.add_argument("--minutes-in", type=float, default=50)
    options = parser.parse_args()
    if not (options.keep and (DATA / "race_officer.db").exists()):
        build(Path(options.source))
        seed_activity_log()
    coming = stage_live(options.live, options.minutes_in) if options.live else []
    if not options.keep:
        stage_low_batteries()
    serve(coming)
