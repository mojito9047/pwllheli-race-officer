"""An old wind reading is never given as the wind now.

Seen on 2026-10-29: the hut PC was away from the hut and could not reach the
weather station, and the public gauge showed 341 deg at 8.9 kt -- the last sample
in the backup it had been restored from, six days old. Every consumer took the
newest stored row however old it was, and the 24-hour purge only runs when a
new sample arrives, so a station that stopped left its last reading standing for
ever. The course recommender, the leg analysis, the live leaderboard and the
Virtual Race Officer would all have worked from it on a race day without saying.

Now a station reading is the wind now for WIND_STALE_S after it was taken, and
after that every page, analysis and reply has no wind, and says when the station
last answered. Wind typed into Settings is always current: someone chose it.
"""
from __future__ import annotations

import time
from datetime import datetime

import pytest

import app as ro
from core import weather_store

STATION_URL = "http://192.168.1.200/get_livedata_info?"


def _insert_sample(age_s: float, twd: float = 341.0, tws: float = 8.9) -> float:
    taken = time.time() - age_s
    with ro.get_db() as db:
        db.execute(
            "INSERT INTO weather_samples (sample_time, sample_iso, twd, tws_kt, gust_kt, source, raw_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (taken, datetime.fromtimestamp(taken).isoformat(timespec="seconds"), twd, tws, 9.9,
             STATION_URL, "{}"),
        )
        db.commit()
    return taken


@pytest.fixture()
def station_down(client, monkeypatch):
    """The poller's last word: the station timed out, as on 29 October."""
    monkeypatch.setitem(weather_store.WEATHER_POLLER_STATE, "last_status",
                        {"ok": False, "enabled": True, "source": "station",
                         "message": "Could not read weather station: timed out"})
    return client


class TestTheWindNow:
    def test_a_fresh_reading_is_the_wind_now(self, station_down):
        _insert_sample(30)
        assert ro.current_wind_sample(ro.weather_runtime_status())["twd"] == 341.0

    def test_a_six_day_old_one_is_not(self, station_down):
        _insert_sample(6 * 24 * 3600)
        assert ro.current_wind_sample(ro.weather_runtime_status()) is None

    def test_the_limit_is_five_minutes(self):
        now = time.time()
        assert weather_store.wind_sample_is_current({"t": now - 299, "source": "x"}, now)
        assert not weather_store.wind_sample_is_current({"t": now - 301, "source": "x"}, now)

    def test_wind_typed_into_settings_is_always_current(self):
        assert weather_store.wind_sample_is_current({"t": 0, "source": "manual"})

    def test_the_status_says_when_the_station_last_answered(self, station_down):
        _insert_sample(6 * 24 * 3600)
        status = ro.weather_runtime_status()
        assert status["stale"] is True and status["ok"] is False
        assert status["message"].startswith("No live wind reading: the weather station last answered at")
        assert "sample" not in status
        assert status["latest"]["twd"] == 341.0  # kept, for saying when


class TestTheWeatherApi:
    def test_current_is_null_once_the_station_stops(self, station_down):
        taken = _insert_sample(6 * 24 * 3600)
        data = station_down.get("/api/weather/current").get_json()
        assert data["current"] is None
        assert data["stale"] is True
        assert data["age_s"] == pytest.approx(6 * 24 * 3600, abs=60)
        assert data["last_reading_iso"] == datetime.fromtimestamp(taken).isoformat(timespec="seconds")
        assert data["message"].startswith("No live wind reading")

    def test_and_the_history_feed_agrees(self, station_down):
        _insert_sample(6 * 24 * 3600)
        data = station_down.get("/api/weather/history?minutes=10").get_json()
        assert data["current"] is None and data["stale"] is True

    def test_a_fresh_reading_is_given_with_no_lan_address(self, station_down):
        _insert_sample(10)
        for url in ("/api/weather/current", "/api/weather/history"):
            data = station_down.get(url).get_json()
            assert data["current"]["twd"] == 341.0 and data["stale"] is False
            assert data["current"]["source"] == "station"
            assert "192.168" not in station_down.get(url).get_data(as_text=True)


class TestNothingWorksFromAnOldReading:
    def test_the_public_home_page_shows_no_wind(self, station_down):
        _insert_sample(6 * 24 * 3600)
        with ro.app.test_request_context("/"):
            ctx = ro.public_competitor_home_context()
        assert ctx["latest_wind"] is None
        assert ctx["weather_status"]["message"].startswith("No live wind reading")

    def test_the_live_leaderboard_model_gets_no_wind(self, station_down):
        _insert_sample(6 * 24 * 3600)
        assert weather_store.current_wind_sample() is None

    def test_the_vro_plans_on_nothing_and_says_why(self, station_down):
        from routes import assistant, assistant_reads
        _insert_sample(6 * 24 * 3600)
        assert assistant._wind_now() is None
        twd, tws, said = assistant_reads._wind({})
        assert twd is None and tws is None
        assert said.startswith("the weather station, which has not answered for")

    def test_but_still_reports_the_last_reading_as_old(self, station_down):
        from routes import assistant
        _insert_sample(6 * 24 * 3600)
        reading = assistant._wind_reading()
        assert reading["twd"] == 341.0 and reading["age_s"] > assistant.WIND_STALE_S

    def test_a_fresh_reading_is_still_planned_on(self, station_down):
        from routes import assistant, assistant_reads
        _insert_sample(20, twd=200.0, tws=12.0)
        assert assistant._wind_now() == (200.0, 12.0)
        assert assistant_reads._wind({}) == (200.0, 12.0, "the wind now")
