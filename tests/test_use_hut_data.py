"""A developer's copy of the hut's data is cleaned before it is used.

scripts/use_hut_data.py (and scripts/gateway_e2e/run_hut_copy.py, which shares
its clean) must leave a copy that cannot act on anything of the club's. Until
16 December 2026 it blanked a list of names in app_settings only, and so left
the Traccar token, the gateway token, the Hologram key and the assistant key,
which live in hardware_settings, in place.
"""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "use_hut_data.py"


def _script():
    spec = importlib.util.spec_from_file_location("use_hut_data", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _hut_db(path: Path, hardware: dict, app: dict) -> Path:
    db = sqlite3.connect(path)
    for table, values in (("hardware_settings", hardware), ("app_settings", app)):
        db.execute(f"CREATE TABLE {table} (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
        db.executemany(f"INSERT INTO {table} VALUES (?, ?, '2026-12-15T21:34:56')", values.items())
    db.commit()
    db.close()
    return path


def _values(path: Path, table: str) -> dict:
    db = sqlite3.connect(path)
    try:
        return dict(db.execute(f"SELECT key, value FROM {table}"))
    finally:
        db.close()


def test_every_secret_in_both_tables_is_blanked(tmp_path):
    path = _hut_db(tmp_path / "race_officer.db",
                   {"traccar_token": "t", "gateway_api_token": "g", "hologram_api_key": "h",
                    "assistant_api_key": "a", "track_ingest_secret": "i", "track_gateway_ingest_secret": "j",
                    "serial_port": "COM3", "track_enabled": "1"},
                   {"ptz_password": "p", "offsite_backup_passphrase": "o",
                    "video_public_r2_secret_access_key": "s", "video_public_r2_access_key_id": "k",
                    "club_name": "Pwllheli Sailing Club"})
    _script().sanitise(path)
    hardware, app = _values(path, "hardware_settings"), _values(path, "app_settings")
    for key in ("traccar_token", "gateway_api_token", "hologram_api_key", "assistant_api_key",
                "track_ingest_secret", "track_gateway_ingest_secret"):
        assert hardware[key] == "", key
    for key in ("ptz_password", "offsite_backup_passphrase", "video_public_r2_secret_access_key",
                "video_public_r2_access_key_id"):
        assert app[key] == "", key
    assert hardware["track_enabled"] == "1" and app["club_name"] == "Pwllheli Sailing Club", "the rest is kept"


def test_everything_that_reaches_outside_is_switched_off(tmp_path):
    path = _hut_db(tmp_path / "race_officer.db",
                   {"horn_active": "1", "traccar_base_url": "https://traccar.example.org", "hologram_enabled": "1",
                    "gateway_api_url": "https://gateway.example.org", "serial_port": "COM3"},
                   {"video_enabled": "1", "push_enabled": "1", "ptz_enabled": "1", "offsite_backup_enabled": "1"})
    _script().sanitise(path)
    hardware, app = _values(path, "hardware_settings"), _values(path, "app_settings")
    assert (hardware["horn_active"], hardware["traccar_base_url"], hardware["hologram_enabled"],
            hardware["gateway_api_url"], hardware["serial_port"]) == ("0", "", "0", "", "")
    assert (app["video_enabled"], app["push_enabled"], app["ptz_enabled"], app["offsite_backup_enabled"]) == \
        ("0", "0", "0", "0")
    assert app["start_automation_horn_enabled"] == "0", "set even where the hut never had it"


def test_members_phones_and_the_hut_s_identity_are_never_copied():
    script = _script()
    assert "push.db" not in script.DATABASES and "installation_id.txt" not in script.DATABASES
