"""A race's time limit, and a series' default for its races.

It sets how long after the last start the club's own trackers stay at race
rates (core.gatewaycourses.tracking_hours, tested in test_gateway_courses.py).
The owner asked for it on 16 December 2026, so that an offshore race to Ireland
does not drop its trackers to standby mid-race at a figure meant for a club
race; the club's own figure in Settings, now 36 hours by default, stays for a
race with none.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import app as ro
from core import gatewaycourses, horn
from core.raceadmin import parse_time_limit_h


def _race(series_id=None):
    later = (datetime.now() + timedelta(hours=2)).replace(microsecond=0).isoformat(timespec="seconds")
    with ro.app.app_context():
        with ro.get_db() as db:
            cur = db.execute("INSERT INTO races (name, course_no, start_time, rating_rule, notes, created_at,"
                             " series_id) VALUES ('ISORA 1', 1, ?, 'DUAL', '', ?, ?)",
                             (later, later, series_id))
            db.commit()
            return int(cur.lastrowid)


def _value(table, row_id):
    with ro.app.app_context():
        with ro.get_db() as db:
            return db.execute(f"SELECT time_limit_h FROM {table} WHERE id = ?", (row_id,)).fetchone()[0]


class TestTyped:
    def test_hours(self):
        assert parse_time_limit_h("36") == (36.0, "")
        assert parse_time_limit_h(" 7,5 ") == (7.5, "")

    def test_blank_or_nought_is_none_of_its_own(self):
        assert parse_time_limit_h("") == (None, "")
        assert parse_time_limit_h("0") == (None, "")

    def test_nonsense_is_refused(self):
        for typed in ("abc", "-2", "500", "nan"):
            hours, why = parse_time_limit_h(typed)
            assert hours is None and why, typed


class TestTheRace:
    def test_saved_from_the_course_and_start_tab(self, logged_in_client, csrf_post):
        race_id = _race()
        csrf_post(f"/race/{race_id}/update", {"name": "ISORA 1", "course_no": "1", "time_limit_h": "50"})
        assert _value("races", race_id) == 50.0
        csrf_post(f"/race/{race_id}/update", {"name": "ISORA 1", "course_no": "1", "time_limit_h": ""})
        assert _value("races", race_id) is None

    def test_a_form_without_the_box_leaves_it_alone(self, logged_in_client, csrf_post):
        race_id = _race()
        csrf_post(f"/race/{race_id}/update", {"name": "ISORA 1", "course_no": "1", "time_limit_h": "50"})
        csrf_post(f"/race/{race_id}/update", {"name": "ISORA 1", "course_no": "1"})
        assert _value("races", race_id) == 50.0

    def test_nonsense_saves_nothing(self, logged_in_client, csrf_post):
        race_id = _race()
        csrf_post(f"/race/{race_id}/update", {"name": "Renamed", "course_no": "1", "time_limit_h": "lots"})
        assert _value("races", race_id) is None
        with ro.app.app_context():
            assert ro.get_race(race_id)["name"] == "ISORA 1"

    def test_the_tab_shows_the_box_and_the_series_default(self, logged_in_client):
        with ro.app.app_context():
            with ro.get_db() as db:
                series_id = db.execute("INSERT INTO race_series (name, created_at, updated_at, time_limit_h)"
                                       " VALUES ('ISORA 2027', '', '', 20)").lastrowid
                db.commit()
        page = logged_in_client.get(f"/admin/race/{_race(series_id)}").get_data(as_text=True)
        assert 'name="time_limit_h"' in page and "Blank uses the series' 20 h" in page


class TestTheSeries:
    def test_set_when_the_series_is_made_and_changed_later(self, logged_in_client, csrf_post):
        csrf_post("/admin/series/new", {"name": "ISORA 2027", "time_limit_h": "30"})
        with ro.app.app_context():
            with ro.get_db() as db:
                series_id = db.execute("SELECT id FROM race_series WHERE name = 'ISORA 2027'").fetchone()[0]
        assert _value("race_series", series_id) == 30.0
        csrf_post(f"/admin/series/{series_id}", {"name": "ISORA 2027", "time_limit_h": "40"})
        assert _value("race_series", series_id) == 40.0
        page = logged_in_client.get(f"/admin/series/{series_id}").get_data(as_text=True)
        assert 'name="time_limit_h"' in page and 'value="40"' in page

    def test_its_races_follow_it_unless_they_have_their_own(self, client):
        with ro.app.app_context():
            with ro.get_db() as db:
                series_id = db.execute("INSERT INTO race_series (name, created_at, updated_at, time_limit_h)"
                                       " VALUES ('ISORA 2027', '', '', 20)").lastrowid
                db.commit()
            race_id = _race(series_id)
            assert gatewaycourses.tracking_hours(ro.get_race(race_id)) == 21.0
            with ro.get_db() as db:
                db.execute("UPDATE races SET time_limit_h = 3 WHERE id = ?", (race_id,))
                db.commit()
            assert gatewaycourses.tracking_hours(ro.get_race(race_id)) == 4.0


class TestTheClubFigure:
    def test_thirty_six_hours_by_default(self, client):
        with ro.app.app_context():
            assert int(horn.hardware_config()["gateway_tracking_window_h"]) == 36
            assert gatewaycourses.tracking_hours(ro.get_race(_race())) == 36.0
