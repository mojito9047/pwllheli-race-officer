"""The polar estimate is timed on the course and in the wind the race was sailed in.

A made-up course is stored under course number 1, and the leg model looked the
number up in the fixed courses, so every made-up course was timed as fixed course
1. A shortened course was timed at its full length, and an old race in the wind of
whenever it was looked at.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta

import app as ro
import core.track as track


def _race(course_no=1, custom=None, shortened=None, hours_ago=5.0):
    warning = datetime.now() - timedelta(hours=hours_ago)
    iso = warning.isoformat(timespec="seconds")
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO races (name, course_no, start_time, created_at, custom_course_json,"
            " shortened_at_index, course_set) VALUES ('Polar course', ?, ?, ?, ?, ?, 1)",
            (course_no, iso, iso, json.dumps(custom) if custom else "", shortened))
        db.commit()
        race_id = int(cur.lastrowid)
    return ro.get_race(race_id)


def _made_up():
    from core.courses import course_from_sequence
    return course_from_sequence([{"mark": "2", "rounding": "P"}, {"mark": "6", "rounding": "P"},
                                 {"mark": "O", "rounding": "P"}])


def _wind(rows):
    with ro.get_db() as db:
        db.execute("DELETE FROM weather_samples")
        for t, twd, tws in rows:
            db.execute("INSERT INTO weather_samples (sample_time, sample_iso, twd, tws_kt, gust_kt,"
                       " source, raw_json) VALUES (?,?,?,?,?,'test','{}')",
                       (t, datetime.fromtimestamp(t).isoformat(timespec="seconds"), twd, tws, tws))
        db.commit()


class TestTheLegsAreTheRacesOwn:
    def test_a_made_up_course_is_not_timed_as_fixed_course_1(self, client):
        race = _race(custom=_made_up())
        model = track.race_leg_model(race, 220.0, 10.0)
        fixed = track.race_leg_model(_race(), 220.0, 10.0)
        assert model and fixed
        assert len(model) == len(track.course_rounding_sequence(race))
        assert [m["distance_nm"] for m in model] != [m["distance_nm"] for m in fixed]

    def test_a_shortened_course_stops_where_it_was_shortened(self, client):
        race = _race(shortened=1)
        model = track.race_leg_model(race, 220.0, 10.0)
        assert model and len(model) == len(track.course_rounding_sequence(race))
        assert len(model) < len(track.race_leg_model(_race(), 220.0, 10.0))


class TestTheWindIsTheRacesOwn:
    def test_it_averages_up_to_the_moment_and_no_further(self, client):
        start = time.time() - 5 * 3600
        _wind([(start + 10, 350.0, 8.0), (start + 20, 10.0, 12.0), (start + 5000, 180.0, 30.0)])
        wind = track.RaceWindSoFar(start, start + 6000)
        assert wind.at(start) == (None, None)
        assert wind.at(start + 60) == (0.0, 10.0)      # either side of north, not south
        assert wind.at(start + 5500) != (0.0, 10.0)

    def test_an_old_race_with_no_wind_kept_does_not_borrow_todays(self, client, monkeypatch):
        import core.weather_store as ws
        _wind([])
        monkeypatch.setattr(ws, "current_wind_sample", lambda status=None: {"twd": 90.0, "tws": 15.0})
        now = time.time()
        assert track.RaceWindSoFar(now - 9000, now - 5000).at(now - 6000) == (None, None)
        assert track.RaceWindSoFar(now - 900, now).at(now) == (90.0, 15.0)

    def test_the_board_uses_it(self, client, monkeypatch):
        """Every model the board asks for is in the race's wind, not the wind now."""
        import core.weather_store as ws
        race = _race()
        gun = datetime.fromisoformat(race["start_time"]).timestamp() + 300
        _wind([(gun + i * 60, 220.0, 10.0) for i in range(60)])
        monkeypatch.setattr(ws, "current_wind_sample", lambda status=None: {"twd": 90.0, "tws": 25.0})
        asked = []
        real = track.race_leg_model
        monkeypatch.setattr(track, "race_leg_model",
                            lambda r, twd, tws: asked.append((twd, tws)) or real(r, twd, tws))
        boards = track.race_leaderboard_series(int(race["id"]), gun, gun + 3000, step_s=60.0)
        assert boards["polar_available"] is True
        assert set(asked) == {(220.0, 10.0)}
        assert len(asked) == 1, "one model serves every snapshot in the same wind"
