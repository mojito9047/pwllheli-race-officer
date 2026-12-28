"""Saved keys and passwords stay on the hut, and Settings belongs to administrators.

Three rules, each tested from the outside, by signing in and asking:

* No page and no JSON answer carries a saved key, token or password, whoever
  is signed in. The Settings form shows such a field empty and keeps the saved
  value when it comes back blank.
* Nothing a race officer can send changes a setting, and a backup (which holds
  every account and every saved key) is an administrator's to download.
* A sign-in ends when its account is removed or made inactive, or its password
  is changed.

The first two are swept across every address the app has, so a page or an
action added later is covered without anyone remembering to list it.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as ro  # noqa: E402
from core import redact  # noqa: E402
from core import video  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

ADMIN_PW = "testadminpass"
USER_PW = "pw123456"
TOKEN = "test-csrf-token"

# One recognisable value per secret. None of them may ever come back.
HARDWARE_SECRETS = {
    "traccar_token": "KEEPOUT-traccar",
    "track_ingest_secret": "KEEPOUT-ingest",
    "track_gateway_ingest_secret": "KEEPOUT-gwpush",
    "gateway_api_token": "KEEPOUT-gwfeed",
    "hologram_api_key": "KEEPOUT-hologram",
    "monogoto_password": "KEEPOUT-monogoto",
    "assistant_api_key": "KEEPOUT-assistant",
}
APP_SECRETS = {
    "video_public_r2_secret_access_key": "KEEPOUT-r2secret",
    "ptz_password": "KEEPOUT-ptz",
    "offsite_backup_passphrase": "KEEPOUT-passphrase-123456",
}
CAMERA_PASSWORD = "KEEPOUT-camera"
SETTINGS_FORM = {
    **HARDWARE_SECRETS, **APP_SECRETS,
    "video_enabled": "0",
    "video_source_type": "rtsp",
    "video_rtsp_url": f"rtsp://admin:{CAMERA_PASSWORD}@192.0.2.10:554/Streaming/Channels/101",
    "video_preview_rtsp_url": f"rtsp://admin:{CAMERA_PASSWORD}@192.0.2.10:554/Streaming/Channels/102",
    "ptz_username": "admin",
    "ptz_camera_url": "http://192.0.2.10",
    "monogoto_username": "club@example.org",
    "traccar_base_url": "https://race.example.org/traccar",
    "gateway_api_url": "https://gateway.example.org",
    "video_ffmpeg_path": "ffmpeg",
}
EVERY_SECRET = [*HARDWARE_SECRETS.values(), *APP_SECRETS.values(), CAMERA_PASSWORD]


# --------------------------------------------------------------------------- helpers

def seed_user(username: str, role: str = "race_officer", password: str = USER_PW, **flags) -> int:
    now = "2026-12-28T09:00:00"
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO users (username, password_hash, display_name, role, status, can_set_marks,"
            " can_race_remotely, created_at, updated_at) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)",
            (username, generate_password_hash(password), username.title(), role,
             int(flags.get("can_set_marks", 0)), int(flags.get("can_race_remotely", 0)), now, now))
        db.commit()
        return int(cur.lastrowid)


def login(client, username: str, password: str = USER_PW):
    with client.session_transaction() as sess:
        sess["_csrf_token"] = TOKEN
    return client.post("/login", data={"_csrf_token": TOKEN, "username": username, "password": password})


def post(client, url: str, data: dict | None = None, **kwargs):
    with client.session_transaction() as sess:
        sess["_csrf_token"] = TOKEN
    form = dict(data or {})
    form["_csrf_token"] = TOKEN
    return client.post(url, data=form, **kwargs)


def signed_in(client) -> bool:
    """Does this browser still reach a race-office page?"""
    return client.get("/admin/races").status_code == 200


def settings_tables() -> dict:
    with ro.get_db() as db:
        return {table: {row["key"]: row["value"] for row in db.execute(f"SELECT key, value FROM {table}")}
                for table in ("app_settings", "hardware_settings")}


def saved(table: str, key: str) -> str:
    return settings_tables()[table].get(key, "")


def make_race() -> int:
    warning = datetime.now() + timedelta(minutes=30)
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO races (name, class_name, course_no, start_time, rating_rule, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("Keys Test", "", 1, warning.isoformat(timespec="seconds"), "DUAL", "",
             datetime.now().isoformat(timespec="seconds")))
        db.commit()
        return int(cur.lastrowid)


def address_for(rule, race_id: int) -> str:
    """A real address for a route, with something plausible in each blank."""
    values = {}
    for name in rule.arguments:
        converter = type(rule._converters[name]).__name__
        if name == "race_id":
            values[name] = race_id
        elif converter == "IntegerConverter":
            values[name] = 1
        elif name == "code":
            values[name] = "0"
        elif name == "slug":
            values[name] = "race-officer-guide"
        elif name == "preset_kind":
            values[name] = "idle"
        else:
            values[name] = "x"
    return rule.build(values, append_unknown=False)[1]


def rules_with(method: str):
    for rule in ro.app.url_map.iter_rules():
        if method in rule.methods and rule.endpoint != "static":
            yield rule


@pytest.fixture()
def configured(client, monkeypatch):
    """An installation with every key saved, by an administrator, through the form."""
    # Test buttons and status reads must not go looking for the made-up camera.
    monkeypatch.setattr(video, "list_usb_video_sources", lambda *a, **k: [])
    monkeypatch.setattr(ro, "list_usb_video_sources", lambda *a, **k: [], raising=False)
    login(client, "admin", ADMIN_PW)
    response = post(client, "/admin/settings/save", SETTINGS_FORM)
    assert response.status_code == 302
    for key, value in HARDWARE_SECRETS.items():
        assert saved("hardware_settings", key) == value, key
    for key, value in APP_SECRETS.items():
        assert saved("app_settings", key) == value, key
    assert CAMERA_PASSWORD in saved("app_settings", "video_rtsp_url")
    # The recorder's status quotes the stream address in its command and log.
    quoted = {"command": f"ffmpeg -i {SETTINGS_FORM['video_rtsp_url']} out.mp4",
              "log_tail": f"Input #0, rtsp, from '{SETTINGS_FORM['video_rtsp_url']}':"}
    real_status = video.video_runtime_status
    monkeypatch.setattr(video, "video_runtime_status", lambda: {**real_status(), **quoted})
    for module in (ro, sys.modules.get("routes.media"), sys.modules.get("routes.settings")):
        if module is not None and hasattr(module, "video_runtime_status"):
            monkeypatch.setattr(module, "video_runtime_status", lambda: {**real_status(), **quoted})
    yield client


# --------------------------------------------------------------------------- nothing is sent back

class TestNoSavedKeyReachesABrowser:
    @pytest.mark.parametrize("who", ["admin", "officer"])
    def test_no_page_or_answer_carries_one(self, configured, who):
        client = configured
        race_id = make_race()
        if who == "officer":
            seed_user("officer", can_set_marks=1, can_race_remotely=1)
            client.get("/logout")
            login(client, "officer")
        seen = 0
        for rule in rules_with("GET"):
            if rule.endpoint in ("logout", "admin_logout"):
                continue
            url = address_for(rule, race_id)
            response = client.get(url)
            if response.status_code != 200 or response.direct_passthrough:
                continue
            body = response.get_data().decode("utf-8", "replace")     # pictures come back too
            seen += 1
            for secret in EVERY_SECRET:
                assert secret not in body, f"{url} sent back a saved key or password to {who}"
        assert seen > 30, "the sweep should have read most of the app"

    def test_the_settings_page_says_saved_instead(self, configured):
        html = configured.get("/admin/settings").get_data(as_text=True)
        assert html.count("Saved — leave blank to keep") >= len(HARDWARE_SECRETS) + len(APP_SECRETS)
        assert 'name="traccar_token_clear"' in html
        assert "rtsp://admin:***@192.0.2.10:554/Streaming/Channels/101" in html

    def test_the_status_answers_keep_what_pages_use(self, configured):
        hardware = configured.get("/admin/api/hardware/status").get_json()
        assert hardware["config"]["traccar_token"] == ""
        assert hardware["config"]["traccar_token_set"] is True
        assert "horn_duration_ms" in hardware["config"]
        status = configured.get("/admin/api/video/status").get_json()
        assert "message" in status
        assert status["config"]["video_rtsp_url"].startswith("rtsp://admin:***@")
        assert "***" in status["command"] and "***" in status["log_tail"]

    def test_every_secret_looking_setting_is_listed(self, client):
        """A new key or password setting has to be added to core.redact.SECRET_KEYS."""
        login(client, "admin", ADMIN_PW)
        post(client, "/admin/settings/save", SETTINGS_FORM)
        names = set(ro.hardware_config()) | set(ro.video_config()) | set(ro.offsite_config())
        looks_secret = {n for n in names
                        if any(word in n for word in ("password", "secret", "token", "api_key", "passphrase"))
                        and not n.endswith(("_set", "_clear", "_enabled"))}
        assert looks_secret <= redact.SECRET_KEYS, sorted(looks_secret - redact.SECRET_KEYS)


# --------------------------------------------------------------------------- the form keeps what it does not show

class TestTheFormKeepsWhatItDoesNotShow:
    def test_blank_fields_keep_every_saved_key(self, configured):
        form = {**SETTINGS_FORM, **{k: "" for k in (*HARDWARE_SECRETS, *APP_SECRETS)},
                "video_rtsp_url": "rtsp://admin:***@192.0.2.10:554/Streaming/Channels/101",
                "video_preview_rtsp_url": "rtsp://admin:***@192.0.2.10:554/Streaming/Channels/102"}
        post(configured, "/admin/settings/save", form)
        for key, value in HARDWARE_SECRETS.items():
            assert saved("hardware_settings", key) == value, key
        for key, value in APP_SECRETS.items():
            assert saved("app_settings", key) == value, key
        assert saved("app_settings", "video_rtsp_url") == SETTINGS_FORM["video_rtsp_url"]
        assert saved("app_settings", "video_preview_rtsp_url") == SETTINGS_FORM["video_preview_rtsp_url"]

    def test_a_typed_value_replaces_the_saved_one(self, configured):
        form = {**SETTINGS_FORM, **{k: "" for k in HARDWARE_SECRETS}, "traccar_token": "a-new-token",
                "video_rtsp_url": "rtsp://admin:new-camera-pw@192.0.2.10:554/Streaming/Channels/101"}
        post(configured, "/admin/settings/save", form)
        assert saved("hardware_settings", "traccar_token") == "a-new-token"
        assert saved("hardware_settings", "hologram_api_key") == HARDWARE_SECRETS["hologram_api_key"]
        assert "new-camera-pw" in saved("app_settings", "video_rtsp_url")

    def test_the_tick_box_clears_one(self, configured):
        form = {**SETTINGS_FORM, **{k: "" for k in HARDWARE_SECRETS}, "track_ingest_secret_clear": "1"}
        post(configured, "/admin/settings/save", form)
        assert saved("hardware_settings", "track_ingest_secret") == ""
        assert saved("hardware_settings", "traccar_token") == HARDWARE_SECRETS["traccar_token"]

    def test_a_changed_address_keeps_the_masked_password(self, configured):
        form = {**SETTINGS_FORM, **{k: "" for k in HARDWARE_SECRETS},
                "video_rtsp_url": "rtsp://admin:***@192.0.2.99:554/Streaming/Channels/101"}
        post(configured, "/admin/settings/save", form)
        assert saved("app_settings", "video_rtsp_url") == (
            f"rtsp://admin:{CAMERA_PASSWORD}@192.0.2.99:554/Streaming/Channels/101")


class TestMasking:
    @pytest.mark.parametrize("text, expected", [
        ("rtsp://admin:secret@192.0.2.10:554/Streaming/Channels/101", "rtsp://admin:***@192.0.2.10:554/Streaming/Channels/101"),
        ("rtsp://admin:p@ss@cam/1", "rtsp://admin:***@cam/1"),
        ("ffmpeg -i rtsp://u:pw@cam/1 -c copy out.mp4", "ffmpeg -i rtsp://u:***@cam/1 -c copy out.mp4"),
        ("http://192.0.2.10:8080/path@x", "http://192.0.2.10:8080/path@x"),
        ("https://example.org/a?b=c:d@e", "https://example.org/a?b=c:d@e"),
        ("rtsp://cam/Streaming/Channels/101", "rtsp://cam/Streaming/Channels/101"),
        ("no address here", "no address here"),
        ("", ""),
    ])
    def test_address_passwords(self, text, expected):
        assert redact.mask_url_passwords(text) == expected

    def test_restore_puts_the_saved_password_back(self):
        saved_url = "rtsp://admin:real@cam/1"
        assert redact.restore_url_password("rtsp://admin:***@cam/2", saved_url) == "rtsp://admin:real@cam/2"
        assert redact.restore_url_password("rtsp://admin:typed@cam/2", saved_url) == "rtsp://admin:typed@cam/2"
        assert redact.restore_url_password("rtsp://cam/2", saved_url) == "rtsp://cam/2"
        assert redact.restore_url_password("rtsp://admin:***@cam/2", "rtsp://cam/1") == "rtsp://admin:***@cam/2"
        assert redact.restore_url_password("", saved_url) == ""

    def test_for_display_blanks_named_secrets_at_any_depth(self):
        shown = redact.for_display({"traccar_token": "abc", "config": {"ptz_password": "x", "n": 3},
                                    "items": [{"assistant_api_key": ""}], "url": "rtsp://u:p@h/1"})
        assert shown == {"traccar_token": "", "traccar_token_set": True,
                         "config": {"ptz_password": "", "ptz_password_set": True, "n": 3},
                         "items": [{"assistant_api_key": "", "assistant_api_key_set": False}],
                         "url": "rtsp://u:***@h/1"}


# --------------------------------------------------------------------------- settings are an administrator's

class TestOnlyAnAdministratorChangesSettings:
    def test_nothing_a_race_officer_sends_changes_a_setting(self, configured, monkeypatch):
        """Every action in the app, sent by a race officer with a full Settings form."""
        client = configured
        race_id = make_race()
        seed_user("officer", can_set_marks=1, can_race_remotely=1)
        client.get("/logout")
        login(client, "officer")
        # Nothing here should reach a horn, a camera, a tracker or a language model.
        for name in ("trigger_horn", "speak_text", "send_tracker_command"):
            if hasattr(ro, name):
                monkeypatch.setattr(ro, name, lambda *a, **k: {"ok": False, "message": "not in tests"})
        before = settings_tables()
        tried = 0
        hostile = {**SETTINGS_FORM, "video_ffmpeg_path": "C:\\other\\program.exe", "traccar_token": "changed",
                   "traccar_base_url": "https://elsewhere.example", "weather_source": "manual"}
        for rule in rules_with("POST"):
            if rule.endpoint in ("login", "public_push_subscribe", "public_push_unsubscribe", "api_track_ingest",
                                 # Each of these does its real work on the race named, which
                                 # is what a race officer is for; none of them reads the form above.
                                 "assistant_command", "assistant_command_confirm", "race_horn", "race_render_3d"):
                continue
            url = address_for(rule, race_id)
            try:
                post(client, url, hostile)
            except Exception:
                pass           # an action that falls over has not saved anything either
            tried += 1
            assert settings_tables() == before, f"a race officer changed settings through {url}"
        assert tried > 60

    @pytest.mark.parametrize("url", ["/admin/hardware/save", "/hardware/save", "/admin/settings/save",
                                     "/admin/settings/video/start_photo_test"])
    def test_the_settings_form_is_refused_at_every_address(self, configured, url):
        client = configured
        seed_user("officer")
        client.get("/logout")
        login(client, "officer")
        before = settings_tables()
        response = post(client, url, {**SETTINGS_FORM, "video_ffmpeg_path": "C:\\other\\program.exe"})
        assert response.status_code == 302
        assert settings_tables() == before

    def test_an_administrator_still_saves_at_the_older_address(self, configured):
        post(configured, "/admin/hardware/save", {**SETTINGS_FORM, "traccar_base_url": "https://new.example.org/traccar"})
        assert saved("hardware_settings", "traccar_base_url") == "https://new.example.org/traccar"

    def test_a_backup_is_an_administrators_to_download(self, configured):
        client = configured
        ok = post(client, "/admin/backup/download", {"sections": ["database"]})
        assert ok.status_code == 200 and ok.mimetype == "application/zip"
        ok.close()
        seed_user("officer")
        client.get("/logout")
        login(client, "officer")
        refused = post(client, "/admin/backup/download", {"sections": ["database"]})
        assert refused.status_code == 302
        assert refused.mimetype != "application/zip"
        page = client.get("/admin/backup").get_data(as_text=True)
        assert "Download backup ZIP" not in page
        assert "only an administrator can download one" in page


class TestTheFfmpegPathIsFfmpeg:
    @pytest.mark.parametrize("path", ["ffmpeg", "ffmpeg.exe", "C:\\ffmpeg\\bin\\ffmpeg.exe",
                                      "C:/Program Files/ffmpeg/bin/FFMPEG.EXE", "/usr/bin/ffmpeg"])
    def test_accepted(self, path):
        assert video.ffmpeg_path_refusal(path) is None
        assert video.safe_ffmpeg_path(path) == path

    @pytest.mark.parametrize("path", ["\\\\server\\share\\ffmpeg.exe", "//server/share/ffmpeg",
                                      "http://example.org/ffmpeg.exe", "powershell.exe",
                                      "C:\\Windows\\System32\\cmd.exe", "C:\\tools\\ffmpeg.bat"])
    def test_refused(self, path):
        assert video.ffmpeg_path_refusal(path)
        assert video.safe_ffmpeg_path(path) == "ffmpeg"

    def test_a_refused_path_leaves_the_saved_one_and_says_so(self, configured):
        post(configured, "/admin/settings/save", {**SETTINGS_FORM, "video_ffmpeg_path": "C:\\ffmpeg\\bin\\ffmpeg.exe"})
        response = post(configured, "/admin/settings/save",
                        {**SETTINGS_FORM, "video_ffmpeg_path": "\\\\server\\share\\ffmpeg.exe"},
                        follow_redirects=True)
        assert saved("app_settings", "video_ffmpeg_path") == "C:\\ffmpeg\\bin\\ffmpeg.exe"
        assert "The FFmpeg path was left as it was" in response.get_data(as_text=True)

    def test_a_path_saved_before_the_rule_is_not_run(self, client):
        with ro.get_db() as db:
            db.execute("INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES"
                       " ('video_ffmpeg_path', ?, '2026-12-28T09:00:00')", ("\\\\server\\share\\tool.exe",))
            db.commit()
        assert video.video_config()["video_ffmpeg_path"] == "ffmpeg"


# --------------------------------------------------------------------------- a sign-in ends with its account

class TestASignInEndsWithItsAccount:
    def _two_browsers(self, client, username: str, password: str = USER_PW):
        login(client, username, password)
        other = ro.app.test_client()
        login(other, username, password)
        assert signed_in(client) and signed_in(other)
        return other

    def test_made_inactive(self, client):
        user_id = seed_user("leaver", role="admin")
        login(client, "leaver")
        assert signed_in(client)
        with ro.get_db() as db:
            db.execute("UPDATE users SET status = 'INACTIVE' WHERE id = ?", (user_id,))
            db.commit()
        assert not signed_in(client)
        # And it was an administrator: nothing an administrator may do is left either.
        post(client, "/admin/settings/users/add", {"username": "ghost", "password": "pw-12345678", "role": "admin"})
        assert not any(u["username"] == "ghost" for u in ro.list_users())

    def test_removed(self, client):
        user_id = seed_user("leaver")
        login(client, "leaver")
        with ro.get_db() as db:
            db.execute("DELETE FROM users WHERE id = ?", (user_id,))
            db.commit()
        assert not signed_in(client)
        assert client.get("/admin/api/power/status").status_code == 401

    def test_an_administrator_sets_a_new_password(self, client):
        user_id = seed_user("officer")
        officer = ro.app.test_client()
        login(officer, "officer")
        assert signed_in(officer)
        login(client, "admin", ADMIN_PW)
        post(client, f"/admin/settings/users/{user_id}/password",
             {"password": "a-new-password", "role": "race_officer", "status": "ACTIVE"})
        assert not signed_in(officer)
        assert signed_in(client)
        login(officer, "officer", "a-new-password")
        assert signed_in(officer)

    def test_an_edit_that_leaves_the_password_alone_signs_nobody_out(self, client):
        user_id = seed_user("officer")
        officer = ro.app.test_client()
        login(officer, "officer")
        login(client, "admin", ADMIN_PW)
        post(client, f"/admin/settings/users/{user_id}/password",
             {"password": "", "display_name": "Duty Officer", "role": "race_officer", "status": "ACTIVE",
              "can_race_remotely": "1"})
        assert signed_in(officer)

    def test_changing_your_own_password_keeps_this_browser_only(self, client):
        seed_user("officer")
        other = self._two_browsers(client, "officer")
        response = post(client, "/admin/account", {"current_password": USER_PW, "new_password": "brand-new-pw",
                                                   "confirm_password": "brand-new-pw"})
        assert response.status_code == 302
        assert signed_in(client)
        assert not signed_in(other)

    def test_an_administrator_changing_their_own_stays_signed_in(self, client):
        login(client, "admin", ADMIN_PW)
        admin = next(u for u in ro.list_users() if u["username"] == "admin")
        other = ro.app.test_client()
        login(other, "admin", ADMIN_PW)
        post(client, f"/admin/settings/users/{admin['id']}/password",
             {"password": "another-admin-pw", "role": "admin", "status": "ACTIVE"})
        assert signed_in(client)
        assert not signed_in(other)

    def test_the_cookie_holds_no_password_hash(self, client):
        login(client, "admin", ADMIN_PW)
        admin = next(u for u in ro.list_users() if u["username"] == "admin")
        with client.session_transaction() as sess:
            stamp = sess[ro.SESSION_PASSWORD_STAMP_KEY]
        stored = ro.get_user(int(admin["id"]))["password_hash"]
        assert stamp and stamp not in stored and stored not in stamp
