r"""DEVELOPMENT ONLY. Not for a production system.

The hut, on this PC: this checkout's Race Officer on http://127.0.0.1:5066,
running on a copy of the newest hut backup in HutData/, cleaned so that it
cannot act on anything real, with GPS tracking and the tracker gateway's feed
running. For trying the club's own trackers against the hut's real races,
boats and marks over winter.

    python scripts\gateway_e2e\run_hut_copy.py            start it (keeps the copy it has)
    python scripts\gateway_e2e\run_hut_copy.py --rebuild  unpack the newest backup again

* The copy lives in runtime/hut_copy/data (git-ignored) and is unpacked again
  whenever a newer backup appears in HutData/.
* Cleaned on unpacking: every setting whose name says it is a secret is blanked
  (tokens, keys, passwords), and the horn, the horn input, the camera, video,
  public uploads, the off-site backup, phone notifications, Traccar, Hologram
  and the hut-power serial ports are switched off. The phone-notification
  store, which holds real members' phones, is not copied at all.
* Its login accounts are the hut's own.
* The gateway it reads is set in runtime/hut_copy/gateway.json, if that file
  exists: {"url": "http://127.0.0.1:<port>", "token": "<club token>"}. With no
  such file it reads none. It has an installation id of its own, made the first
  time it calls a gateway, never the hut's.
* Only two background workers run: GPS tracking and the gateway feed.
* Flask's development server, 127.0.0.1 only, cookies' Secure flag off.
"""
import json
import os
import shutil
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
os.chdir(REPO)
sys.path.insert(0, str(REPO))

SANDBOX = REPO / "runtime" / "hut_copy"
DATA = SANDBOX / "data"
STAMP = SANDBOX / "restored_from.txt"
GATEWAY_FILE = SANDBOX / "gateway.json"
PORT = int(os.environ.get("RO_PORT", "5066"))

# Switched off or emptied on the copy: each would make it act outside itself.
SWITCHED_OFF = {
    "hardware_settings": {
        "traccar_base_url": "", "track_ingest_secret": "", "track_gateway_ingest_secret": "",
        "track_race_poll_enabled": "0", "hologram_enabled": "0",
        "horn_active": "0", "horn_input_enabled": "0", "serial_port": "",
        "vedirect_phoenix_port": "", "vedirect_smartshunt_port": "", "vedirect_smartsolar_port": "",
        "gateway_api_url": "", "gateway_api_token": "",
    },
    "app_settings": {
        "video_enabled": "0", "ptz_enabled": "0", "ptz_camera_url": "",
        "start_automation_horn_enabled": "0", "start_automation_audio_enabled": "0",
        "offsite_backup_enabled": "0", "push_enabled": "0",
        "video_public_provider": "off", "video_public_live_provider": "local",
    },
}
NOT_COPIED = {"push.db", "installation_id.txt"}


def _set(db: sqlite3.Connection, table: str, key: str, value: str) -> None:
    columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    if "updated_at" in columns:
        db.execute(f"INSERT INTO {table} (key, value, updated_at) VALUES (?, ?, ?)"
                   " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                   (key, value, datetime.now().isoformat(timespec="seconds")))
    else:
        db.execute(f"INSERT INTO {table} (key, value) VALUES (?, ?)"
                   " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def clean(db_path: Path) -> None:
    """Blank every secret and switch off everything that reaches outside."""
    from core import activitylog
    db = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in ("hardware_settings", "app_settings"):
            if table not in tables:
                continue
            for (key,) in db.execute(f"SELECT key FROM {table}").fetchall():
                if activitylog.is_secret_setting(key):
                    db.execute(f"UPDATE {table} SET value = '' WHERE key = ?", (key,))
            for key, value in SWITCHED_OFF[table].items():
                _set(db, table, key, value)
        db.commit()
        left = []
        for table in ("hardware_settings", "app_settings"):
            if table in tables:
                left += [k for k, v in db.execute(f"SELECT key, value FROM {table}")
                         if activitylog.is_secret_setting(k) and v]
        if left:
            raise SystemExit("Refusing to start: still set on the copy: " + ", ".join(left))
    finally:
        db.close()


backups = sorted((REPO / "HutData").glob("pwllheli-race-officer-backup-*.zip"), key=lambda p: p.name)
if not backups:
    sys.exit("No hut backup ZIP in HutData/.")
newest = backups[-1]
have = STAMP.read_text(encoding="utf-8").strip() if STAMP.exists() else ""
if "--rebuild" in sys.argv or have != newest.name or not (DATA / "race_officer.db").exists():
    if DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(parents=True)
    root = SANDBOX.resolve()
    with zipfile.ZipFile(newest) as archive:
        for name in archive.namelist():
            if not name.startswith("data/") or name.endswith("/") or Path(name).name in NOT_COPIED:
                continue
            target = (SANDBOX / name).resolve()
            if root not in target.parents:      # never write outside the sandbox
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(name))
    for item in (REPO / "data").iterdir():
        if item.is_file() and item.suffix == ".txt" and item.name not in NOT_COPIED \
                and not (DATA / item.name).exists():
            shutil.copy2(item, DATA / item.name)
    clean(DATA / "race_officer.db")
    STAMP.write_text(newest.name, encoding="utf-8")
    print(f"unpacked and cleaned {newest.name}", flush=True)

os.environ["RO_COOKIE_SECURE"] = "0"

from core import appstate  # noqa: E402

appstate.DATA_DIR = DATA
for attr, parts in {"POLARS_DIR": ("polars",), "SAIL_CHARTS_DIR": ("sailcharts",),
                    "VIDEO_CLIPS_DIR": ("video_clips",), "LEGACY_VIDEO_CLIPS_DIR": ("video", "clips"),
                    "BRANDING_DIR": ("branding",), "BRANDING_MANIFEST_PATH": ("branding", "sponsor_logos.json"),
                    "SAIL_CHART_PATH": ("DefaultSailChart.txt",)}.items():
    setattr(appstate, attr, DATA.joinpath(*parts))
appstate.DB_PATH = DATA / "race_officer.db"
appstate.RUNTIME_DIR = SANDBOX / "runtime"
appstate.VIDEO_RUNTIME_DIR = appstate.RUNTIME_DIR / "video"

import app as ro  # noqa: E402
from core import db, gatewayfeed, horn, notify, power, settings, track  # noqa: E402

track.TRACK_DB_PATH = DATA / "track_positions.db"
track.TRACK_DB_INITIALIZED = False
power.POWER_DB_PATH = DATA / "power_history.db"
power.POWER_DB_INITIALIZED = False
notify.PUSH_DB_PATH = SANDBOX / "push_unused.db"
notify.PUSH_DB_INITIALIZED = False
gatewayfeed.GATEWAY_FEED_DB_PATH = DATA / "gateway_feed.db"
gatewayfeed.GATEWAY_FEED_DB_INITIALIZED = False
db.DB_INITIALIZED = False
db.DATA_LAYOUT_MIGRATED = False
settings.APP_SETTINGS_CACHE_VALUES = None
ro.reload_course_mark_data()

before = ro.app.before_request_funcs.get(None, [])
ro.app.before_request_funcs[None] = [f for f in before if f.__name__ != "ensure_background_tasks_running"]

with ro.app.app_context():
    ro._init_db_uncached()
    gateway = {}
    if GATEWAY_FILE.exists():
        gateway = json.loads(GATEWAY_FILE.read_text(encoding="utf-8"))
    horn.save_hardware_config({**horn.hardware_config(),
                               "gateway_api_url": str(gateway.get("url") or ""),
                               "gateway_api_token": str(gateway.get("token") or "")})
track.start_track_monitor_worker()
gatewayfeed.start_gateway_feed_worker()

ro.app.config["TEMPLATES_AUTO_RELOAD"] = True
ro.app.jinja_env.auto_reload = True
print("DEVELOPMENT ONLY: a cleaned copy of the hut's data on Flask's development server.", flush=True)
print(f"data from {newest.name} in {DATA}", flush=True)
print("gateway: " + (gateway.get("url") or "none set (runtime/hut_copy/gateway.json)"), flush=True)
print(f"http://127.0.0.1:{PORT}/admin", flush=True)
ro.app.run(host="127.0.0.1", port=PORT, use_reloader=False, threaded=True)
