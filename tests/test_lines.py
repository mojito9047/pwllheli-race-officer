"""Start and finish lines, edited on a map, and the camera and weather station on them.

The lines used to live in a hand-edited start_finish.json: one fixed start line,
a list of finish lines a race could choose from, and a ``bridge_window`` block the
camera was implicitly at. They are now edited on the Marks & lines page, any line
can be a race's start or its finish, and the camera and weather station are sited
at a line -- which is what tells the camera which races it can see.

Three things here are worth more than the editor itself, because getting them
wrong is silent:

* every older shape of the file still reads exactly as it did;
* editing a line never moves it under a race already sailed;
* a race at a line with no camera gets no clip filed as evidence of a finish it
  cannot show.
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app as ro  # noqa: E402
from core import appstate, bardisplay, lines, track  # noqa: E402

BRIDGE = (52.882063333333335, -4.401015)
PLAS_HELI = (52.888933333333334, -4.403833333333333)


def real_file():
    return json.loads((Path(__file__).resolve().parent.parent / "data" / "start_finish.json")
                      .read_text(encoding="utf-8"))


def make_race(minutes_ago=120, start_line_key="", finish_line_key="", name="Line test"):
    start = datetime.now() - timedelta(minutes=minutes_ago)
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO races (name, class_name, course_no, start_time, rating_rule, notes,"
            " created_at, course_set, start_line_key, finish_line_key)"
            " VALUES (?, '', 1, ?, 'DUAL', '', ?, 1, ?, ?)",
            (name, start.isoformat(timespec="seconds"), datetime.now().isoformat(timespec="seconds"),
             start_line_key, finish_line_key))
        db.commit()
        return int(cur.lastrowid)


def race(race_id):
    with ro.get_db() as db:
        return db.execute("SELECT * FROM races WHERE id = ?", (race_id,)).fetchone()


def editable(doc=None):
    """The lines as the editor would post them back."""
    out = []
    for line in copy.deepcopy((doc or lines.document())["lines"]):
        for which in lines.ENDS:
            end = line.get(which) or {}
            end.pop("position_history", None)
        out.append(line)
    return out


class TestEveryOlderFileReadsAsItDid:
    def test_pwllheli_is_one_line_used_for_both(self):
        doc = lines.document()
        club = lines.default_start_line()
        assert club["key"] == "psc" and club is lines.default_finish_line()
        assert [l["key"] for l in doc["lines"]] == ["psc", "isora_plas_heli"]

    def test_the_camera_and_weather_station_are_at_the_usual_start(self):
        """Where the app has always behaved as though they were."""
        club = lines.default_start_line()
        assert club["camera"] and club["weather_station"]
        assert not lines.line_by_key("isora_plas_heli")["camera"]

    def test_the_points_are_unchanged(self):
        seaward, shore = lines.line_points(lines.default_start_line())
        assert shore == BRIDGE
        assert seaward == (appstate.MARKS["O"]["lat"], appstate.MARKS["O"]["lon"])

    def test_a_start_line_that_is_not_the_finish_line_stays_its_own(self, monkeypatch):
        cfg = real_file()
        cfg["start_line"] = {"seaward_end_mark": "F", "shore_end_position": "52 53.0000'N 004 24.0000'W"}
        monkeypatch.setattr(appstate, "START_FINISH", cfg)
        start = lines.default_start_line()
        assert start["key"] == "start" and start["seaward"]["mark"] == "F"
        assert lines.default_finish_line()["key"] == "psc"
        assert start["camera"], "the camera follows the usual start, as it always did"


class TestSaving:
    def test_it_writes_lines_and_drops_the_older_blocks(self, client):
        ok, msg = lines.save_lines(editable(), by="test")
        assert ok, msg
        saved = json.loads((appstate.DATA_DIR / "start_finish.json").read_text(encoding="utf-8"))
        assert "lines" in saved and "cameras" in saved and "weather_stations" in saved
        assert not any(k in saved for k in lines.LEGACY_LINE_KEYS)

    def test_and_keeps_everything_else_in_the_file(self, client):
        before = real_file()
        lines.save_lines(editable(), by="test")
        saved = json.loads((appstate.DATA_DIR / "start_finish.json").read_text(encoding="utf-8"))
        assert saved["vhf_channel"] == before["vhf_channel"]
        assert saved["notes"] == before["notes"]

    def test_a_saved_file_reads_back_the_same(self, client):
        lines.save_lines(editable(), by="test")
        assert lines.document()["legacy"] is False
        assert lines.line_points(lines.default_start_line())[1] == BRIDGE
        assert lines.default_start_line()["camera"]

    def test_exactly_one_usual_finish(self, client):
        edited = editable()
        for line in edited:
            line["default_finish"] = True
        ok, msg = lines.save_lines(edited, by="test")
        assert not ok and "usual finish" in msg

    def test_a_camera_is_at_one_line(self, client):
        edited = editable()
        for line in edited:
            line["camera"] = lines.cameras()[0]["key"]
        ok, msg = lines.save_lines(edited, by="test")
        assert not ok and "only be at one line" in msg

    def test_an_end_on_a_mark_that_does_not_exist_is_refused(self, client):
        edited = editable()
        edited[1]["seaward"] = {"mark": "NOPE"}
        ok, msg = lines.save_lines(edited, by="test")
        assert not ok and "NOPE" in msg


class TestALineNeverMovesUnderARaceAlreadySailed:
    def move_shore(self, key, point):
        edited = editable()
        line = next(l for l in edited if l["key"] == key)
        line["shore"] = dict(line["shore"], lat=point[0], lon=point[1])
        return lines.save_lines(edited, by="test")

    def test_moving_a_point_end_keeps_the_old_one_for_past_races(self, client):
        sailed = make_race(minutes_ago=600, finish_line_key="psc")
        before = track.race_finish_line_points(race(sailed))
        ok, msg = self.move_shore("psc", (BRIDGE[0] + 0.001, BRIDGE[1]))
        assert ok, msg
        assert track.race_finish_line_points(race(sailed)) == before

    def test_while_a_race_still_to_come_gets_the_new_one(self, client):
        upcoming = make_race(minutes_ago=-120, finish_line_key="psc")
        ok, _ = self.move_shore("psc", (BRIDGE[0] + 0.001, BRIDGE[1]))
        assert ok
        assert track.race_finish_line_points(race(upcoming))[1] == pytest.approx((BRIDGE[0] + 0.001, BRIDGE[1]))

    def test_an_end_cannot_be_swapped_for_another_mark_once_raced_on(self, client):
        make_race(minutes_ago=600)            # uses the usual line
        edited = editable()
        edited[0]["seaward"] = {"mark": "F"}
        ok, msg = lines.save_lines(edited, by="test")
        assert not ok and "Add a new line" in msg

    def test_but_can_before_it_has_been(self, client):
        edited = editable()
        edited[1]["seaward"] = {"mark": "O"}  # the ISORA line, never raced on here
        ok, msg = lines.save_lines(edited, by="test")
        assert ok, msg

    def test_a_line_raced_on_cannot_be_deleted(self, client):
        make_race(minutes_ago=600, finish_line_key="isora_plas_heli")
        ok, msg = lines.save_lines([l for l in editable() if l["key"] != "isora_plas_heli"], by="test")
        assert not ok and "cannot be deleted" in msg

    def test_changing_the_usual_line_pins_races_already_sailed(self, client, logged_in_client):
        sailed = make_race(minutes_ago=600)
        upcoming = make_race(minutes_ago=-600)
        edited = editable()
        for line in edited:
            line["default_start"] = line["default_finish"] = line["key"] == "isora_plas_heli"
        resp = logged_in_client.post("/admin/lines/save", json={"lines": edited},
                                     headers={"X-CSRFToken": csrf(logged_in_client)})
        assert resp.get_json()["ok"], resp.get_json()
        assert race(sailed)["finish_line_key"] == "psc" and race(sailed)["start_line_key"] == "psc"
        assert not race(upcoming)["finish_line_key"], "a race still to come follows the usual line"
        assert lines.race_finish_line_key(race(upcoming)) == "isora_plas_heli"


def csrf(client):
    token = "test-csrf-token"
    with client.session_transaction() as sess:
        sess["_csrf_token"] = token
    return token


class TestACameraOnlyFilmsWhereItIs:
    def test_a_race_finishing_where_there_is_no_camera_gets_no_finish_clip(self, client):
        from core import video
        rid = make_race(finish_line_key="isora_plas_heli")
        assert video.schedule_video_clip(rid, "finish", datetime.now().isoformat(timespec="seconds")) is None

    def test_it_still_gets_its_start_clip_if_it_starts_at_the_camera(self, client):
        from core import video
        rid = make_race(finish_line_key="isora_plas_heli")
        assert video.camera_cannot_see(rid, "start") == ""
        assert "Plas Heli" in video.camera_cannot_see(rid, "finish")

    def test_a_race_starting_where_there_is_no_camera_gets_no_start_clip(self, client):
        from core import video
        rid = make_race(start_line_key="isora_plas_heli")
        assert video.schedule_video_clip(rid, "start", datetime.now().isoformat(timespec="seconds")) is None

    def test_a_horn_pressed_on_the_console_is_not_judged(self, client):
        """The race officer asked for that one."""
        from core import video
        rid = make_race(start_line_key="isora_plas_heli", finish_line_key="isora_plas_heli")
        assert video.camera_cannot_see(rid, "manual_horn") == ""

    def test_the_camera_does_not_move_for_a_race_it_cannot_see(self, client):
        from core import video
        rid = make_race(minutes_ago=1, start_line_key="isora_plas_heli", finish_line_key="isora_plas_heli")
        assert video.race_needs_recording_camera_preset(race(rid), cfg={"ptz_pre_start_seconds": 30}) is False

    def test_the_bar_does_not_cut_to_a_finish_the_camera_cannot_see(self):
        rows = [{"finished": True, "finish_epoch": 1000.0, "boat_name": "Mojito"}]
        assert bardisplay.video_window(None, rows, 1010.0)["reason"] == "finished"
        assert bardisplay.video_window(None, rows, 1010.0, finish_visible=False)["show"] is False

    def test_the_race_sheet_says_why(self, client, logged_in_client):
        rid = make_race(finish_line_key="isora_plas_heli")
        page = logged_in_client.get(f"/admin/race/{rid}").get_data(as_text=True)
        assert "No camera at the ISORA" in page


class TestEachRaceHasItsOwnStartLine:
    def test_a_race_starts_on_the_usual_line_until_it_chooses(self, client):
        assert lines.race_start_line_key(race(make_race())) == "psc"

    def test_its_choice_is_kept(self, client):
        assert lines.race_start_line_key(race(make_race(start_line_key="isora_plas_heli"))) == "isora_plas_heli"

    def test_a_line_that_no_longer_exists_falls_back(self, client):
        assert lines.race_start_line_key(race(make_race(start_line_key="gone"))) == "psc"

    def test_saving_settings_without_the_picker_leaves_it_alone(self, client):
        from core.raceadmin import RaceSettings, update_race_settings
        rid = make_race(start_line_key="isora_plas_heli")
        with ro.get_db() as db:
            update_race_settings(db, race(rid), RaceSettings(
                name="Renamed", start_time=race(rid)["start_time"], finish_line_key="psc",
                course_no=int(race(rid)["course_no"])), actor="test")
        assert race(rid)["start_line_key"] == "isora_plas_heli"

    def test_the_race_sheet_offers_it(self, client, logged_in_client):
        rid = make_race(minutes_ago=-60)
        page = logged_in_client.get(f"/admin/race/{rid}").get_data(as_text=True)
        assert 'name="start_line_key"' in page


class TestTheMarksAndLinesPage:
    def test_it_has_a_tab_for_each(self, logged_in_client):
        page = logged_in_client.get("/admin/marks").get_data(as_text=True)
        assert 'data-tab="tab-marks"' in page and 'data-tab="tab-lines"' in page
        assert 'id="marksLinesData"' in page and "marks_editor.js" in page

    def test_the_map_is_given_the_lines_and_devices(self, logged_in_client):
        page = logged_in_client.get("/admin/marks").get_data(as_text=True)
        blob = page.split('id="marksLinesData">', 1)[1].split("</script>", 1)[0]
        data = json.loads(blob)
        assert {l["key"] for l in data["lines"]} == {"psc", "isora_plas_heli"}
        assert data["cameras"] and data["weather_stations"]
        assert "position_history" not in json.dumps(data["lines"])

    def test_only_an_admin_can_save_lines(self, client):
        resp = client.post("/admin/lines/save", json={"lines": editable()},
                           headers={"X-CSRFToken": csrf(client)})
        assert resp.status_code in (302, 401, 403)

    def test_a_mark_dragged_on_the_map_says_so_in_its_history(self, client, logged_in_client):
        o = appstate.MARKS["O"]
        resp = logged_in_client.post("/admin/marks/O/position",
                                     json={"lat": o["lat"] + 0.0001, "lon": o["lon"], "source": "map"},
                                     headers={"X-CSRFToken": csrf(logged_in_client)})
        assert resp.get_json()["ok"], resp.get_json()
        assert appstate.MARKS["O"]["position_source"] == "map"

    def test_a_mark_on_any_line_cannot_be_deleted(self, client):
        """Not only the start line's seaward mark, which was all it used to check."""
        from core import marks
        assert marks.mark_delete_block("TP") is None
        edited = editable()
        edited[1]["seaward"] = {"mark": "TP"}
        assert lines.save_lines(edited, by="test")[0]
        assert "ISORA" in (marks.mark_delete_block("TP") or "")


class TestTheRaceChartShowsItsOwnLines:
    """The chart draws its start line from the shore point to the start mark, and
    with no separate finish line finishes on that start line. So a race starting
    elsewhere needs both overriding, and its usual finish then has to be sent as
    a separate line -- otherwise the chart would finish it on its start line."""

    def test_a_usual_race_sends_nothing_extra(self, client):
        out = track.race_chart_line(race(make_race()))
        assert "start_finish_mark" not in out and out["line_seaward_lat"] == ""

    def test_a_race_starting_elsewhere_draws_that_start(self, client):
        out = track.race_chart_line(race(make_race(start_line_key="isora_plas_heli")))
        assert out["start_finish_mark"] == "F"
        assert (out["bridge_window_lat"], out["bridge_window_lon"]) == pytest.approx(PLAS_HELI)

    def test_and_its_usual_finish_as_a_line_of_its_own(self, client):
        out = track.race_chart_line(race(make_race(start_line_key="isora_plas_heli")))
        assert (out["line_shore_lat"], out["line_shore_lon"]) == pytest.approx(BRIDGE)

    def test_a_race_finishing_elsewhere_is_drawn_as_before(self, client):
        out = track.race_chart_line(race(make_race(finish_line_key="isora_plas_heli")))
        assert "start_finish_mark" not in out
        assert (out["line_shore_lat"], out["line_shore_lon"]) == pytest.approx(PLAS_HELI)

    def test_the_legs_are_measured_from_its_own_start(self, client, logged_in_client):
        rid = make_race(minutes_ago=-60, start_line_key="isora_plas_heli")
        page = logged_in_client.get(f"/admin/race/{rid}").get_data(as_text=True)
        assert 'data-start-finish-mark="F"' in page
        assert "using F as start/finish reference" in page


class TestNothingIsPwllhelisByDefault:
    """No line, start mark or finish mark is written into the code."""

    def test_a_file_naming_no_start_mark_has_none(self, monkeypatch):
        monkeypatch.setattr(appstate, "START_FINISH", {"bridge_window": {"lat": 1.0, "lon": 2.0}})
        from core import startfinish
        assert startfinish.start_mark() == ""
        assert lines.line_points(lines.default_start_line()) is None

    def test_the_chart_has_no_start_mark_to_fall_back_on(self):
        js = (Path(__file__).resolve().parent.parent / "static" / "course_map.js").read_text(encoding="utf-8")
        assert "const MARK_START = '';" in js

    def test_the_editor_examples_are_not_pwllhelis(self):
        js = (Path(__file__).resolve().parent.parent / "static" / "marks_editor.js").read_text(encoding="utf-8")
        assert "CHPSC" not in js and "mark O" not in js

    def test_a_race_course_is_walked_from_its_own_start(self, client):
        """The rounding walk GPS finishes depend on: the first mark's gate takes its
        direction from the leg out of the start, so the start must be the race's."""
        rid = make_race(start_line_key="isora_plas_heli")
        from core.courses import course_for_race, expand_course_points
        assert expand_course_points(course_for_race(race(rid)))[0]["mark"] == "F"
        assert expand_course_points(course_for_race(race(make_race())))[0]["mark"] == "O"


class TestTheDeviceListsAndNewLines:
    def test_a_file_with_lines_but_no_camera_list_keeps_its_camera(self, monkeypatch):
        """Read as "no camera anywhere", every start and finish video would stop."""
        cfg = {"lines": [{"key": "a", "name": "A", "seaward": {"mark": "O"},
                          "shore": {"lat": BRIDGE[0], "lon": BRIDGE[1]}}]}
        monkeypatch.setattr(appstate, "START_FINISH", cfg)
        assert lines.default_start_line()["camera"] and lines.default_start_line()["weather_station"]

    def test_but_an_empty_one_means_none(self, monkeypatch):
        cfg = {"lines": [{"key": "a", "name": "A", "seaward": {"mark": "O"},
                          "shore": {"lat": BRIDGE[0], "lon": BRIDGE[1]}}],
               "cameras": [], "weather_stations": []}
        monkeypatch.setattr(appstate, "START_FINISH", cfg)
        assert not lines.default_start_line()["camera"]

    def test_two_new_lines_with_the_same_name_both_save(self, client):
        edited = editable()
        for _ in range(2):
            edited.append({"key": "", "name": "New line", "seaward": {"lat": 52.88, "lon": -4.39},
                           "shore": {"lat": 52.881, "lon": -4.391}})
        ok, msg = lines.save_lines(edited, by="test")
        assert ok, msg
        keys = [l["key"] for l in lines.all_lines()]
        assert len(keys) == len(set(keys)) == 4
