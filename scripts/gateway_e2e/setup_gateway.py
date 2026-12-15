r"""DEVELOPMENT ONLY. Writes a throwaway gateway configuration and a short course
in runtime/gateway_e2e/gateway/ (git-ignored), pointed at the sandboxed Race Officer that
run_ro.py starts. The gateway's own code is run from the tracker repository,
unchanged; nothing is written there.

    python scripts\gateway_e2e\setup_gateway.py
"""
import json
import secrets
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[2] / "runtime" / "gateway_e2e"     # the sandbox, git-ignored
GW = HERE / "gateway"
TRACKER_REPO = Path(r"C:\Users\pdunlop\Projects\ISORA Tracker")
UDP_PORT = 5693          # not 5683: a real gateway may be listening on this PC

saved = json.loads((HERE / "secrets.json").read_text(encoding="utf-8"))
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
}
config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

now = int(time.time())
iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
course = json.loads((TRACKER_REPO / "server" / "examples" / "course_bench.json").read_text(encoding="utf-8"))
course.update({"course_id": 901, "revision": int(sys.argv[1]) if len(sys.argv) > 1 else 1,
               "start_time": iso(now - 12 * 3600), "end_time": iso(now + 12 * 3600)})
(GW / "course.json").write_text(json.dumps(course, indent=2), encoding="utf-8")
print(f"written {config_path}")
print(f"written {GW / 'course.json'} (start {course['start_time']})")
