"""A weather model's wind over the public race chart, for the time of the race.

core/raceweather.py asks Open-Meteo for a small grid over the course, once per
race and model, and the page moves it with the replay clock. Tested with a
stand-in for the web, so nothing here goes near it:

* what is asked for: the right service, hours, units and model;
* what is made of the reply, holes and refusals included;
* that a hundred viewers are one request, and a dead weather site is not asked
  over and over by every one of them;
* the address the page calls, and the choices the page offers.
"""
from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse

import pytest

from core import appstate
from core import raceweather as rw
from tests.test_bold_chart import tracking
from tests.test_race_replay import _seed_race

COURSE = [(52.88, -4.40), (52.85, -4.45), (52.86, -4.36)]
START = 1_790_000_000.0 // 3600 * 3600 + 1800          # half past an hour
WINDOW = (START, START + 2 * 3600)
LATER = WINDOW[1] + 5 * 86400
MODEL = "ukmo_uk_deterministic_2km"


@pytest.fixture(autouse=True)
def forget(tmp_path, monkeypatch):
    monkeypatch.setattr(appstate, "RUNTIME_DIR", tmp_path / "runtime")
    rw._FAILED.clear()
    rw._BUSY.clear()
    yield
    rw._FAILED.clear()
    rw._BUSY.clear()


def _reply(change=None):
    """Open-Meteo's answer: one object per point, hours either side of the race."""
    times = [int(START - 1800 + h * 3600) for h in range(-4, 8)]
    points = []
    for n in range(rw.GRID_N ** 2):
        hourly = {"time": times, "wind_speed_10m": [10.0 + h for h in range(12)],
                  "wind_direction_10m": [225] * 12, "wind_gusts_10m": [18.0] * 12, "precipitation": [0.2] * 12,
                  "cloud_cover": [80] * 12, "pressure_msl": [1012.3] * 12, "temperature_2m": [14.0] * 12}
        if change:
            change(n, hourly)
        points.append({"hourly": hourly})
    return points


class Web:
    """Stands in for urlopen, and remembers what it was asked."""

    def __init__(self, body=None, error=None):
        self.body, self.error, self.urls = body, error, []

    def __call__(self, request, timeout=None):
        self.urls.append(request.full_url)
        if self.error:
            raise self.error
        return io.BytesIO(json.dumps(self.body).encode())


def _query(url):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}


class TestWhatIsAskedFor:
    def test_a_past_race_comes_from_the_archive_in_knots(self):
        web = Web(_reply())
        rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=web)
        assert web.urls[0].startswith(rw.ARCHIVE_URL)
        q = _query(web.urls[0])
        assert q["models"] == MODEL and q["wind_speed_unit"] == "kn" and q["timezone"] == "GMT"
        assert len(q["latitude"].split(",")) == len(q["longitude"].split(",")) == rw.GRID_N ** 2

    def test_a_race_being_sailed_comes_from_the_forecast(self):
        web = Web(_reply())
        rw.for_race(1, MODEL, COURSE, WINDOW, now=START + 600, opener=web)
        assert web.urls[0].startswith(rw.LIVE_URL)

    def test_the_grid_covers_the_course_with_room_round_it(self):
        for points in (COURSE, [(52.88, -4.40), (53.32, -6.05)]):        # round the bay; to Ireland
            lats, lons = rw.grid_around(points)
            assert lats == sorted(lats) and lons == sorted(lons)
            assert lats[0] < min(p[0] for p in points) and lats[-1] > max(p[0] for p in points)
            assert lons[0] < min(p[1] for p in points) and lons[-1] > max(p[1] for p in points)


class TestTheReply:
    def test_only_the_hours_of_the_race_are_kept(self):
        got = rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=Web(_reply()))
        assert got["times"][0] <= START and got["times"][-1] >= WINDOW[1]
        assert len(got["times"]) == 4
        assert len(got["tws"]) == 4 and all(len(hour) == rw.GRID_N ** 2 for hour in got["tws"])
        assert got["name"] == "Met Office UKV"

    def test_a_point_with_no_wind_takes_the_average_of_the_rest(self):
        """Averaged as wind, not as numbers: 350 and 010 make north."""
        def change(n, hourly):
            hourly["wind_direction_10m"] = [350 if n % 2 else 10] * 12
            if n == 0:
                hourly["wind_direction_10m"] = [350] * 12
            if n == 48:
                hourly["wind_speed_10m"] = [None] * 12
        got = rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=Web(_reply(change)))
        assert min(got["twd"][0][48], 360 - got["twd"][0][48]) < 2
        assert got["tws"][0][48] is not None

    def test_a_field_the_model_lacks_is_left_empty(self):
        got = rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER,
                          opener=Web(_reply(lambda n, h: h.pop("wind_gusts_10m"))))
        assert got["gust"][0] == [None] * rw.GRID_N ** 2 and got["tws"][0][0] is not None

    def test_no_wind_at_all_is_said_plainly(self):
        web = Web(_reply(lambda n, h: h.update(wind_speed_10m=[None] * 12)))
        with pytest.raises(rw.WeatherUnavailable, match="no weather for this race"):
            rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=web)

    @pytest.mark.parametrize("body", [{}, [], [1, 2], {"error": True}, "sorry"])
    def test_a_strange_reply_is_not_a_crash(self, body):
        with pytest.raises(rw.WeatherUnavailable):
            rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=Web(body))


class TestTheHutAsksOnce:
    def test_a_race_already_sailed_is_asked_for_once_for_good(self):
        web = Web(_reply())
        rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=web)
        rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER + 90 * 86400, opener=web)
        assert len(web.urls) == 1

    def test_each_model_and_each_race_is_its_own(self):
        web = Web(_reply())
        rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=web)
        rw.for_race(1, "icon_eu", COURSE, WINDOW, now=LATER, opener=web)
        rw.for_race(2, MODEL, COURSE, WINDOW, now=LATER, opener=web)
        assert len(web.urls) == 3

    def test_a_race_being_sailed_is_asked_again_after_half_an_hour(self):
        web = Web(_reply())
        for later in (0, 60, rw.CACHE_LIVE_S + 60):
            rw.for_race(1, MODEL, COURSE, WINDOW, now=START + later, opener=web)
        assert len(web.urls) == 2

    def test_a_course_moved_since_is_asked_for_again(self):
        web = Web(_reply())
        rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=web)
        rw.for_race(1, MODEL, [(p[0] + 0.3, p[1]) for p in COURSE], WINDOW, now=LATER, opener=web)
        assert len(web.urls) == 2

    def test_a_dead_weather_site_is_left_alone_for_a_while(self):
        web = Web(error=urllib.error.URLError("no route"))
        for later in (0, 5, rw.RETRY_AFTER_S + 1):
            with pytest.raises(rw.WeatherUnavailable, match="not answering"):
                rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER + later, opener=web)
        assert len(web.urls) == 2

    def test_nobody_queues_behind_somebody_elses_request(self):
        asked, answer = threading.Event(), threading.Event()

        def slow(request, timeout=None):
            asked.set()
            answer.wait(10)
            return io.BytesIO(json.dumps(_reply()).encode())

        got = []
        first = threading.Thread(target=lambda: got.append(
            rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=slow)))
        first.start()
        assert asked.wait(10)
        with pytest.raises(rw.Pending):
            rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=slow)
        answer.set()
        first.join(10)
        assert got and rw.for_race(1, MODEL, COURSE, WINDOW, now=LATER, opener=Web(error=OSError())) == got[0]

    def test_a_model_not_on_the_list_is_never_asked_for(self):
        web = Web(_reply())
        for name in ("", "../../x", "somebody_elses_model"):
            with pytest.raises(rw.WeatherUnavailable):
                rw.for_race(1, name, COURSE, WINDOW, now=LATER, opener=web)
        assert web.urls == []


class TestTheAddress:
    def _url(self, race_id, model=MODEL):
        return f"/public/race/{race_id}/weather?model={model}"

    def test_the_public_can_read_it_without_signing_in(self, client, monkeypatch):
        race_id, _ids, _gun = _seed_race(client)
        seen = {}

        def stand_in(rid, model, points, window):
            seen.update(race=rid, model=model, points=points, window=window)
            return {"settled": True, "times": [1]}

        monkeypatch.setattr(rw, "for_race", stand_in)
        with client.session_transaction() as session:
            session.clear()
        res = client.get(self._url(race_id))
        assert res.status_code == 200 and res.get_json()["ok"] is True
        assert "max-age=86400" in res.headers["Cache-Control"]
        assert seen["race"] == race_id and seen["model"] == MODEL and len(seen["points"]) >= 2
        assert seen["window"][0] < seen["window"][1]

    def test_weather_on_its_way_says_ask_again(self, client, monkeypatch):
        race_id, _ids, _gun = _seed_race(client)

        def busy(*_args):
            raise rw.Pending()
        monkeypatch.setattr(rw, "for_race", busy)
        res = client.get(self._url(race_id))
        assert res.status_code == 202 and res.get_json()["pending"] is True

    def test_an_unknown_model_or_race_is_refused_in_words(self, client):
        race_id, _ids, _gun = _seed_race(client)
        body = client.get(self._url(race_id, "nonsense")).get_json()
        assert body["ok"] is False and body["message"]
        assert client.get(self._url(999999)).status_code == 404

    def test_the_page_offers_every_model_and_opens_with_none(self, client, monkeypatch):
        tracking(monkeypatch)
        race_id, _ids, _gun = _seed_race(client)
        page = client.get(f"/public/race/{race_id}").get_data(as_text=True)
        assert f'data-weather-url="/public/race/{race_id}/weather' in page
        for m in rw.model_choices():
            assert f'<option value="{m["key"]}">{m["name"]} ({m["grid"]})</option>' in page
        assert '<option value="" selected>Weather off</option>' in page
        assert "open-meteo.com" in page                    # its licence asks to be named
