"""Run the dev box against a copy of the hut's data, without becoming a second hut.

Copying `race_officer.db` across is the only way to try things on real races
with real tracks and real video. But both settings tables (hardware_settings
and app_settings) come with it, and they are how the app knows the club's
Cloudflare keys, the camera password, the off-site backup passphrase and the
tracker gateway's token. Started with those in place, a dev box is not a
dev box: the backup scheduler writes to the club's real bucket, the publisher
uploads to it, and the PTZ code can move the camera on the hut roof.

So this swaps the databases in and immediately blanks every setting whose name
marks it as a secret, in both tables, and switches off everything that reaches
out. What is left is a full copy of the racing -- boats, tracks, finishes,
clips, results -- and an app that cannot touch anything belonging to the club.

    python scripts/use_hut_data.py --from C:\\path\\to\\hut-copy
    python scripts/use_hut_data.py --restore

The dev database is kept, not overwritten: it is the source of truth for every
screenshot in the guides (race 1, "R1 - 13th Sept", is what the capture scripts
photograph), and losing it would quietly change every picture in the manuals
next time they are rebuilt.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DATA = REPO / "data"
# push.db is never copied: it holds real members' phones, and a dev box with it
# could send them notifications. Nor is installation_id.txt, the hut's identity
# to the tracker gateway.
DATABASES = ("race_officer.db", "track_positions.db", "power_history.db")
KEPT_SUFFIX = ".devcopy"

# Every setting whose name says it is a secret is blanked on the copy (the rule
# the activity log uses to keep them out of its lines: password, secret,
# passphrase, token, access_key, api_key), in both settings tables. Not only for
# privacy: with these present the dev box can act on the club's own services --
# call the club's gateway as the hut, Traccar, Hologram, the club's buckets.
# A list of names was tried first and missed the ones kept in hardware_settings.
SETTINGS_TABLES = ("hardware_settings", "app_settings")

# Switched off or emptied on the copy. Each of these makes the app do something
# outside itself -- sound a horn, drive a camera, upload a file, pull a stream,
# poll a tracker service, send phones a notification, open a serial port.
SWITCHED_OFF = {
    "hardware_settings": {
        "traccar_base_url": "", "track_race_poll_enabled": "0", "hologram_enabled": "0",
        "monogoto_enabled": "0",
        "horn_active": "0", "horn_input_enabled": "0", "serial_port": "",
        "vedirect_phoenix_port": "", "vedirect_smartshunt_port": "", "vedirect_smartsolar_port": "",
        "gateway_api_url": "",
    },
    "app_settings": {
        "video_enabled": "0", "ptz_enabled": "0", "ptz_camera_url": "",
        "start_automation_horn_enabled": "0", "start_automation_audio_enabled": "0",
        "offsite_backup_enabled": "0", "push_enabled": "0",
        "video_public_provider": "off", "video_public_live_provider": "local",
        "track_ingest_enabled": "0",
    },
}


def kept_path(name: str) -> Path:
    return DATA / (name + KEPT_SUFFIX)


def _secret(name: str) -> bool:
    sys.path.insert(0, str(REPO))
    from core.activitylog import is_secret_setting
    return is_secret_setting(name)


def _set(db: sqlite3.Connection, table: str, key: str, value: str) -> None:
    columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    if "updated_at" in columns:
        # updated_at is NOT NULL, so an insert that omits it fails -- and a
        # key the hut never set is exactly the case that needs inserting.
        db.execute(f"INSERT INTO {table} (key, value, updated_at) VALUES (?, ?, ?)"
                   " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                   " updated_at = excluded.updated_at",
                   (key, value, datetime.now().isoformat(timespec="seconds")))
    else:
        db.execute(f"INSERT INTO {table} (key, value) VALUES (?, ?)"
                   " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def sanitise(db_path: Path) -> None:
    """Blank every secret and switch off everything outbound, in both settings
    tables. Refuses, rather than leave the copy half-cleaned, if any secret is
    still set afterwards. Also used by scripts/gateway_e2e/run_hut_copy.py."""
    if not db_path.exists():
        return
    db = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in SETTINGS_TABLES:
            if table not in tables:
                continue
            for (key,) in db.execute(f"SELECT key FROM {table}").fetchall():
                if _secret(key):
                    db.execute(f"UPDATE {table} SET value = '' WHERE key = ?", (key,))
            for key, value in SWITCHED_OFF[table].items():
                _set(db, table, key, value)
        db.commit()
        left = [f"{table}.{key}" for table in SETTINGS_TABLES if table in tables
                for key, value in db.execute(f"SELECT key, value FROM {table}") if _secret(key) and value]
        if left:
            raise SystemExit("Refusing to continue: these are still set: " + ", ".join(left))
    finally:
        db.close()


def ensure_nothing_is_holding_them(names) -> None:
    """Refuse before touching anything if the app still has a database open.

    Windows will not rename a file another process holds, so a swap attempted
    with the app running fails partway -- and partway through swapping the
    databases is the worst place to stop. Renaming each file to itself is the
    honest test: it is exactly the operation that would fail later.
    """
    for name in names:
        live = DATA / name
        if not live.exists():
            continue
        probe = live.with_suffix(live.suffix + ".probe")
        try:
            os.replace(live, probe)
            os.replace(probe, live)
        except OSError:
            raise SystemExit(
                f"{name} is open by something else. Stop the app -- and any preview "
                "server or database browser -- then run this again. "
                "Nothing has been changed.")


def install(source: Path) -> None:
    source = Path(source)
    if not (source / "race_officer.db").exists():
        raise SystemExit(f"No race_officer.db in {source}")
    DATA.mkdir(parents=True, exist_ok=True)
    ensure_nothing_is_holding_them(DATABASES)
    for name in DATABASES:
        live, kept = DATA / name, kept_path(name)
        if live.exists() and not kept.exists():
            shutil.move(str(live), str(kept))
            print(f"kept your own {name} as {kept.name}")
        incoming = source / name
        if incoming.exists():
            shutil.copy2(incoming, live)
            print(f"copied in {name} ({live.stat().st_size // 1024} KB)")
    sanitise(DATA / "race_officer.db")
    print("\ncredentials blanked; recording, horns, audio, uploads, ingest, Traccar, Hologram,"
          " Monogoto, the gateway and phone notifications switched off")
    print("run:  python scripts/use_hut_data.py --restore   to put your own data back")


def restore() -> None:
    ensure_nothing_is_holding_them(DATABASES)
    found = False
    for name in DATABASES:
        live, kept = DATA / name, kept_path(name)
        if kept.exists():
            if live.exists():
                live.unlink()
            shutil.move(str(kept), str(live))
            print(f"restored your own {name}")
            found = True
    if not found:
        print("nothing to restore: no .devcopy files in data/")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from", dest="source", help="folder holding the hut's .db files")
    ap.add_argument("--restore", action="store_true", help="put the dev databases back")
    args = ap.parse_args()
    if args.restore:
        restore()
    elif args.source:
        install(args.source)
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    main()
