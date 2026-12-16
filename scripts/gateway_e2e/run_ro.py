r"""DEVELOPMENT ONLY. Not for a production system.

Race Officer on http://127.0.0.1:5071 with an EMPTY sandbox of its own, for
running the tracker gateway against it on this PC (stage B of
plans/isora-tracker-integration.md). Nothing here touches data/ or the hut.

    python scripts\gateway_e2e\run_ro.py            start it (keeps the sandbox)
    python scripts\gateway_e2e\run_ro.py --fresh    empty the sandbox first

* Fresh databases; the checkout's courses, marks and lines are copied in.
* GPS tracking is switched on and a gateway token generated. The token and the
  first-run admin password are written to runtime/gateway_e2e/secrets.json,
  which setup_gateway.py reads. Both exist only for this sandbox.
* The gateway's club API is set as this sandbox's tracker gateway: its address
  on this PC and a token of its own, in the same file. setup_gateway.py puts
  the token's SHA-256 in the gateway's configuration.
* Two background workers are started and no others: the tracking one, because
  a late batch is left for it to find finishes in, and the gateway feed's.
* Flask's development server, 127.0.0.1 only, cookies' Secure flag off.
"""
import json
import os
import secrets
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
os.chdir(REPO)
sys.path.insert(0, str(REPO))

SANDBOX = REPO / "runtime" / "gateway_e2e"
DATA = SANDBOX / "data"
SECRETS = SANDBOX / "secrets.json"
PORT = int(os.environ.get("RO_PORT", "5071"))
CLUB_API_PORT = 8096     # not 8095, the club API's default: a real one may be listening on this PC

if "--fresh" in sys.argv and DATA.exists():
    shutil.rmtree(DATA)
if not DATA.exists():
    DATA.mkdir(parents=True)
    for item in (REPO / "data").iterdir():
        # Not the installation id: the sandbox makes one of its own, so that the
        # throwaway gateway never learns the name this PC has on a real one.
        if item.is_file() and item.suffix in (".json", ".txt") and item.name != "installation_id.txt":
            shutil.copy2(item, DATA / item.name)
saved = json.loads(SECRETS.read_text(encoding="utf-8")) if SECRETS.exists() else {}
saved.setdefault("gateway_token", secrets.token_urlsafe(24))
saved.setdefault("admin_password", secrets.token_urlsafe(12))
saved["ingest_url"] = f"http://127.0.0.1:{PORT}/api/track/ingest"
# The other direction. Made here if setup_gateway.py has not made them yet, so
# that the two scripts can be run in either order and agree.
saved.setdefault("club_api_token", secrets.token_urlsafe(32))
saved.setdefault("club_api_url", f"http://127.0.0.1:{CLUB_API_PORT}")
SECRETS.write_text(json.dumps(saved, indent=2), encoding="utf-8")

os.environ["RO_COOKIE_SECURE"] = "0"
os.environ["RO_INITIAL_ADMIN_PASSWORD"] = saved["admin_password"]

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
notify.PUSH_DB_PATH = DATA / "push.db"
notify.PUSH_DB_INITIALIZED = False
# The feed's own store. Left alone it would be the checkout's data/gateway_feed.db.
gatewayfeed.GATEWAY_FEED_DB_PATH = DATA / "gateway_feed.db"
gatewayfeed.GATEWAY_FEED_DB_INITIALIZED = False
db.DB_INITIALIZED = False
db.DATA_LAYOUT_MIGRATED = False
settings.APP_SETTINGS_CACHE_VALUES = None
ro.reload_course_mark_data()

before = ro.app.before_request_funcs.get(None, [])
ro.app.before_request_funcs[None] = [f for f in before
                                     if f.__name__ != "ensure_background_tasks_running"]
with ro.app.app_context():
    ro._init_db_uncached()
    horn.save_hardware_config({**horn.hardware_config(), "track_enabled": True,
                               "track_gateway_ingest_secret": saved["gateway_token"],
                               "gateway_api_url": saved["club_api_url"],
                               "gateway_api_token": saved["club_api_token"],
                               "track_ingest_secret": "", "traccar_base_url": "", "traccar_token": "",
                               "track_sim_enabled": False})
track.start_track_monitor_worker()
gatewayfeed.start_gateway_feed_worker()

ro.app.config["TEMPLATES_AUTO_RELOAD"] = True
ro.app.jinja_env.auto_reload = True
print("DEVELOPMENT ONLY: an empty sandbox for the tracker gateway to push to.", flush=True)
print(f"reading the gateway's club API at {saved['club_api_url']}", flush=True)
print(f"http://127.0.0.1:{PORT}/trackers", flush=True)
ro.app.run(host="127.0.0.1", port=PORT, use_reloader=False, threaded=True)
