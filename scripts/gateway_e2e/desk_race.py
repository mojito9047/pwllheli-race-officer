r"""DEVELOPMENT ONLY. Makes a desk-run race in the hut copy (run_hut_copy.py).

    python scripts\gateway_e2e\desk_race.py ISORA2 --course 15 --start-in 20

Creates (or reuses) a boat "Desk test <unit>", gives it the tracker, and
creates a race with that one boat entered, GPS finishes and auto-confirm on,
on the fixed course given, whose first (and only) start is the given number of
minutes from now. The hut copy's gateway worker then publishes the race's
course to the gateway on its own. Writes only to runtime/hut_copy/data.
"""
import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
os.chdir(REPO)
sys.path.insert(0, str(REPO))
DATA = REPO / "runtime" / "hut_copy" / "data"

ap = argparse.ArgumentParser()
ap.add_argument("unit")
ap.add_argument("--course", type=int, default=15)
ap.add_argument("--start-in", type=float, default=20.0, help="minutes from now to the start (the gun)")
args = ap.parse_args()
if not (DATA / "race_officer.db").exists():
    sys.exit("No hut copy: run scripts/gateway_e2e/run_hut_copy.py first.")

from core import appstate  # noqa: E402

appstate.DATA_DIR = DATA
appstate.DB_PATH = DATA / "race_officer.db"
appstate.RUNTIME_DIR = REPO / "runtime" / "hut_copy" / "runtime"
import app as ro  # noqa: E402
from core import db as coredb, entrysync, raceadmin, track  # noqa: E402

track.TRACK_DB_PATH = DATA / "track_positions.db"
track.TRACK_DB_INITIALIZED = False
coredb.DB_INITIALIZED = False
ro.reload_course_mark_data()

with ro.app.app_context():
    db = coredb.get_db()
    unit = args.unit.strip()
    tracker = db.execute("SELECT * FROM trackers WHERE unique_id = ?", (unit,)).fetchone()
    if not tracker or str(tracker["source"]) != track.TRACKER_SOURCE_GATEWAY:
        sys.exit(f"{unit} is not a gateway tracker in the hut copy.")
    name = f"Desk test {unit}"
    boat = db.execute("SELECT * FROM boats WHERE boat_name = ?", (name,)).fetchone()
    if not boat:
        now = datetime.now().isoformat(timespec="seconds")
        db.execute("INSERT INTO boats (boat_name, sail_no, status, irc_rating, ytc_rating, notes,"
                   " created_at, updated_at) VALUES (?, ?, 'ACTIVE', 1.0, 1.0, ?, ?, ?)",
                   (name, f"DESK{unit[-1:]}", "Development only: the desk run.", now, now))
        boat = db.execute("SELECT * FROM boats WHERE boat_name = ?", (name,)).fetchone()
    db.execute("UPDATE trackers SET boat_id = ? WHERE unique_id = ?", (int(boat["id"]), unit))
    db.commit()

    gun = (datetime.now() + timedelta(minutes=args.start_in)).replace(microsecond=0)
    warning = gun - timedelta(minutes=5)
    made = raceadmin.create_race(db, raceadmin.RaceSpec(
        name=f"Desk run {unit} {gun:%d %b %H:%M}", gps_finish_enabled=True, gps_auto_confirm=True),
        actor="desk_race")
    race = db.execute("SELECT * FROM races WHERE id = ?", (made.race_id,)).fetchone()
    entrysync.add_boat_database_entry_to_race(db, race, boat)
    db.commit()
    race = db.execute("SELECT * FROM races WHERE id = ?", (made.race_id,)).fetchone()
    raceadmin.update_race_settings(db, race, raceadmin.RaceSettings(
        start_time=warning.strftime("%Y-%m-%d %H:%M:%S"), course_no=args.course), actor="desk_race")
    race = db.execute("SELECT * FROM races WHERE id = ?", (made.race_id,)).fetchone()
    from core import gatewaycourses
    print(f"race {made.race_id} '{race['name']}', race_ref {gatewaycourses.race_ref(race)}")
    print(f"course {args.course}, warning {warning:%H:%M:%S}, gun {gun:%H:%M:%S} local")
