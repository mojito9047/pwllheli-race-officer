r"""DEVELOPMENT ONLY. Writes a throwaway gateway configuration and a short course
in runtime/gateway_e2e/gateway/ (git-ignored), pointed at the sandboxed Race Officer that
run_ro.py starts. The gateway's own code is run from the tracker repository,
unchanged; nothing is written there.

    python scripts\gateway_e2e\setup_gateway.py
"""
import hashlib
import json
import secrets
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[2] / "runtime" / "gateway_e2e"     # the sandbox, git-ignored
GW = HERE / "gateway"
TRACKER_REPO = Path(r"C:\Users\pdunlop\Projects\ISORA Tracker")
UDP_PORT = 5693          # not 5683: a real gateway may be listening on this PC
CLUB_API_PORT = 8096     # not 8095, the club API's default, for the same reason
UI_PORT = 8091              # not 8090: a real gateway's web page may be on this PC

secrets_path = HERE / "secrets.json"
saved = json.loads(secrets_path.read_text(encoding="utf-8"))
# The club API's token, for Race Officer to read the feed with. The gateway is
# given only its SHA-256; the token itself stays beside the sandbox's other
# secrets, where run_ro.py reads it. Kept if it is already there, so that
# running this again does not lock out a Race Officer that is already running.
saved.setdefault("club_api_token", secrets.token_urlsafe(32))
# The gateway's own web page, on this PC only, for looking at what it holds.
saved.setdefault("gateway_ui_password", secrets.token_urlsafe(18))
saved["gateway_ui_url"] = f"http://127.0.0.1:{UI_PORT}/"
saved["club_api_url"] = f"http://127.0.0.1:{CLUB_API_PORT}"
secrets_path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
GW.mkdir(exist_ok=True)
config_path = GW / "gateway.json"
if config_path.exists():
    devices = json.loads(config_path.read_text(encoding="utf-8"))["devices"]
else:
    devices = [{"unit": n, "key": secrets.token_hex(16), "unique_id": f"ISORA{n}", "name": f"Sim boat {n}"}
               for n in (1, 2, 3)]
config = {
    "comment": "DEVELOPMENT ONLY: made by setup_gateway.py for the stage B run.",
    "listen": {"host": "127.0.0.1", "port": UDP_PORT},
    "database": "gateway.db",
    "events_csv": "events.csv",
    "log_level": "INFO",
    "devices": devices,
    # Units 1 and 3 go to Race Officer; unit 2 belongs to "another club".
    "sinks": [{"type": "ingest", "name": "pwllheli", "url": saved["ingest_url"],
               "token": saved["gateway_token"], "units": [1, 3]}],
    # The club API (the tracker repository's docs/CLUB-API.md): a process of its
    # own beside the gateway, which the gateway itself does not read. One club,
    # holding the same two units.
    "ui": {"host": "127.0.0.1", "port": UI_PORT, "password": saved["gateway_ui_password"]},
    "club_api": {"host": "127.0.0.1", "port": CLUB_API_PORT, "clubs": [
        {"id": "pwllheli", "name": "Pwllheli Sailing Club (sandbox)",
         "token_sha256": hashlib.sha256(saved["club_api_token"].encode("utf-8")).hexdigest(),
         "units": [1, 3]}]},
}
config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

now = int(time.time())
iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
course = json.loads((TRACKER_REPO / "server" / "examples" / "course_bench.json").read_text(encoding="utf-8"))
course.update({"course_id": 901, "revision": int(sys.argv[1]) if len(sys.argv) > 1 else 1,
               "start_time": iso(now - 12 * 3600), "end_time": iso(now + 12 * 3600)})
(GW / "course.json").write_text(json.dumps(course, indent=2), encoding="utf-8")
print(f"written {config_path}")
print(f"the gateway's web page will be at {saved['gateway_ui_url']}; its password is in {secrets_path}")
print(f"the club API will listen on {saved['club_api_url']}; its token is in {secrets_path}")
print(f"written {GW / 'course.json'} (start {course['start_time']})")
