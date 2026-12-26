"""The public competitor home page: Races / Wind / Live camera tabs.

The races tab lists the whole current year grouped into series, all rolled up,
the current one first, so a season stays scannable. The camera starts when its
tab is opened rather than behind a checkbox.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import app as ro


def _series(name):
    now = datetime.now().isoformat(timespec="seconds")
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO race_series (name, description, created_at, updated_at) VALUES (?, '', ?, ?)",
            (name, now, now),
        )
        db.commit()
        return int(cur.lastrowid)


def _race(name, *, series_id=None, when=None, racing=True, year=None):
    when = when or datetime.now() + timedelta(minutes=20)
    if year:
        when = when.replace(year=year)
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO races (name, class_name, course_no, start_time, series_id, rating_rule, notes, created_at)"
            " VALUES (?, 'IRC', ?, ?, ?, 'IRC_TCC', '', ?)",
            (name, ro.appstate.COURSES[0]["course_no"], when.isoformat(timespec="seconds"),
             series_id, when.isoformat(timespec="seconds")),
        )
        race_id = int(cur.lastrowid)
        db.execute(
            "INSERT INTO entries (race_id, boat_name, sail_no, status, finish_time) VALUES (?, 'Boat', 'GBR1', ?, ?)",
            (race_id, "RACING" if racing else "FINISHED",
             None if racing else when.isoformat(timespec="seconds")),
        )
        db.commit()
        return race_id


class TestHomeTabs:
    def test_three_tabs(self, client):
        html = client.get("/public/current").get_data(as_text=True)
        for tab in ('data-tab="htab-races"', 'data-tab="htab-wind"', 'data-tab="htab-camera"'):
            assert tab in html, tab
        assert 'class="tab-pane active" id="htab-races"' in html
        # The panels keep their ids inside the panes.
        for panel in ('id="competitorRacesPanel"', 'id="competitorWindPanel"', 'id="competitorCameraPanel"'):
            assert panel in html, panel

    def test_camera_needs_no_checkbox_and_is_not_hidden(self, client):
        html = client.get("/public/current").get_data(as_text=True)
        assert 'id="showPublicCamera"' not in html          # the checkbox is gone
        assert 'id="publicCameraWrap"' in html
        assert '<div class="live-video-frame-wrap" id="publicCameraWrap" hidden>' not in html

    def test_wind_plot_is_the_tall_variant(self, client):
        html = client.get("/public/current").get_data(as_text=True)
        assert 'class="wind-history-canvas tall"' in html

    def test_tall_canvas_has_css(self, client):
        css = client.get("/static/style.css").get_data(as_text=True)
        assert ".wind-history-canvas.tall" in css


def _groups(current_series_id):
    """public_year_race_groups builds public race URLs, so it needs a request context."""
    with ro.app.test_request_context("/public/current"):
        return ro.public_year_race_groups(ro.get_current_competitor_race(), current_series_id)


class TestYearRaceGroups:
    def test_groups_this_years_races_by_series(self, client):
        spring = _series("Spring Series")
        summer = _series("Summer Series")
        _race("Spring 1", series_id=spring, when=datetime.now() - timedelta(days=30), racing=False)
        _race("Summer 1", series_id=summer, when=datetime.now() + timedelta(minutes=20))
        html = client.get("/public/current").get_data(as_text=True)
        assert "Spring Series" in html and "Summer Series" in html
        assert f"Races in {datetime.now().year}" in html

    def test_every_series_is_rolled_up_and_the_current_one_is_first(self, client):
        """Peter, 26 December: the page opens with all the races rolled up, newest at the top."""
        oldest = _series("Spring Series")
        _race("Spring 1", series_id=oldest, when=datetime.now() - timedelta(days=90), racing=False)
        old = _series("Winter Series")
        current = _series("Autumn Series")
        _race("Winter 1", series_id=old, when=datetime.now() - timedelta(days=60), racing=False)
        _race("Autumn 1", series_id=current, when=datetime.now() + timedelta(minutes=20))
        assert [g["title"] for g in _groups(current)] == ["Autumn Series", "Winter Series", "Spring Series"]
        html = client.get("/public/current").get_data(as_text=True)
        folds = re.findall(r"<details class=\"subsection\"[^>]*>", html)
        assert len(folds) == 3 and not any(" open" in tag for tag in folds)

    def test_a_series_somebody_opened_survives_the_pages_own_reload(self, client):
        html = client.get("/public/current").get_data(as_text=True)
        kept = html.index("sessionStorage.setItem('roHomeOpen'")
        assert kept < html.index("window.location.replace(next.toString())")
        assert "sessionStorage.removeItem('roHomeOpen')" in html, "a fresh visit starts rolled up"

    def test_races_without_a_series_get_their_own_group(self, client):
        _race("One-off race", series_id=None)
        groups = _groups(None)
        titles = [g["title"] for g in groups]
        assert "Races not in a series" in titles

    def test_other_years_are_left_out(self, client):
        series = _series("This Year")
        _race("This year race", series_id=series)
        _race("Last year race", series_id=_series("Last Year"), when=datetime.now() - timedelta(days=30),
              racing=False, year=datetime.now().year - 1)
        groups = _groups(series)
        names = [card["race"]["name"] for group in groups for card in group["cards"]]
        assert "This year race" in names
        assert "Last year race" not in names

    def test_the_current_race_is_highlighted(self, client):
        series = _series("Live Series")
        race_id = _race("Live race", series_id=series)
        html = client.get("/public/current").get_data(as_text=True)
        assert "highlight-row" in html
        assert "Current race" in html
        assert f"/public/race/{race_id}" in html


def _years(html):
    """The year tabs in order, and the one that is open (all None when there are no tabs)."""
    strip = re.search(r'<nav class="race-years".*?</nav>', html, re.S)
    if not strip:
        return None, None
    tabs = re.findall(r"<a ([^>]*)>(\d{4})</a>", strip.group(0))
    return [int(y) for _, y in tabs], [int(y) for attrs, y in tabs if 'aria-current="page"' in attrs]


class _NewYear(datetime):
    """One minute into 2027."""
    @classmethod
    def now(cls, tz=None):
        return cls(2027, 1, 1, 0, 1)


class TestYearTabs:
    """Peter, 26 December: on 1 January every race would have vanished from the page."""

    def _season(self):
        winter = _series("Winter Series 2026")
        _race("Old race", series_id=_series("Autumn Series 2025"), when=datetime(2025, 9, 13, 10, 30), racing=False)
        _race("Boxing Day race", series_id=winter, when=datetime(2026, 12, 26, 11, 0), racing=False)
        return winter

    def test_one_year_of_racing_is_a_plain_heading(self, client):
        _race("Only race")
        html = client.get("/public/current").get_data(as_text=True)
        assert _years(html) == (None, None) and f"Races in {datetime.now().year}</h3>" in html

    def test_on_new_years_day_the_last_year_is_still_there(self, client, monkeypatch):
        self._season()
        monkeypatch.setattr(ro, "datetime", _NewYear)
        html = client.get("/public/current").get_data(as_text=True)
        assert _years(html) == ([2026, 2025], [2026])
        assert "Boxing Day race" in html and "Old race" not in html

    def test_the_new_year_opens_once_it_has_a_race_with_the_whole_winter_series(self, client, monkeypatch):
        winter = self._season()
        _race("January race", series_id=winter, when=datetime(2027, 1, 9, 11, 0))
        monkeypatch.setattr(ro, "datetime", _NewYear)
        for query, open_year in (("", 2027), ("?year=2026", 2026)):
            html = client.get("/public/current" + query).get_data(as_text=True)
            assert _years(html) == ([2027, 2026, 2025], [open_year])
            assert "Boxing Day race" in html and "January race" in html and "Old race" not in html

    def test_an_older_year_can_be_opened(self, client):
        self._season()
        html = client.get("/public/current?year=2025").get_data(as_text=True)
        assert _years(html)[1] == [2025]
        # The list only: the header still describes the current race.
        listed = html[html.index('id="competitorRacesPanel"'):html.index('id="htab-wind"')]
        assert "Old race" in listed and "Boxing Day race" not in listed

    def test_a_year_with_no_races_or_no_sense_opens_the_usual_one(self, client, monkeypatch):
        self._season()
        monkeypatch.setattr(ro, "datetime", _NewYear)
        for wrong in ("1999", "abc", "", "-1", "\u00b2", "9" * 5000):
            page = client.get("/public/current", query_string={"year": wrong})
            assert page.status_code == 200 and _years(page.get_data(as_text=True))[1] == [2026], wrong[:9]

    def test_a_next_year_race_made_early_does_not_take_over(self, client, monkeypatch):
        self._season()
        _race("Spring race", when=datetime(2027, 4, 3, 11, 0))

        class Today(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 26, 15, 0)
        monkeypatch.setattr(ro, "datetime", Today)
        assert _years(client.get("/public/current").get_data(as_text=True)) == ([2027, 2026, 2025], [2026])


class TestHomeHeaderInstruments:
    """The race-information header carries the wind dial and the countdown."""

    def test_wind_gauge_is_the_shared_dial(self, client):
        html = client.get("/public/current").get_data(as_text=True)
        assert 'id="publicWindGauge"' in html
        assert 'class="wind-gauge public-wind-gauge"' in html
        assert 'class="wind-dial"' in html            # same SVG as the dashboard
        assert "wind_gauge.js" in html                # driven by the shared script
        # It sits in the header, above the tabs.
        assert html.index('id="publicWindGauge"') < html.index('data-tab="htab-races"')

    def test_gauge_carries_the_server_rendered_wind(self, client):
        with ro.get_db() as db:
            db.execute(
                "INSERT INTO weather_samples (sample_time, sample_iso, twd, tws_kt, gust_kt, source, raw_json)"
                " VALUES (?, ?, 212.4, 11.4, 15.0, 'test', '{}')",
                (__import__("time").time(), datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
        html = client.get("/public/current").get_data(as_text=True)
        assert 'data-twd="212.4"' in html
        assert 'data-tws="11.4"' in html

    def test_gauge_does_not_publish_weather_station_messages(self, client):
        """Raw station errors belong on the Wind tab, not under the public dial."""
        html = client.get("/public/current").get_data(as_text=True)
        gauge = html[html.index('id="publicWindGauge"'):html.index('id="publicWindGaugeStatus"')]
        assert "data-status-target" not in gauge
        assert "Wind at the start hut" in html

    def test_countdown_shown_for_the_current_race(self, client):
        _race("Countdown race", when=datetime.now() + timedelta(minutes=12))
        html = client.get("/public/current").get_data(as_text=True)
        assert 'id="publicHomeCountdown"' in html
        assert 'data-race-finished="0"' in html
        assert "countdown.js" in html                 # shared formatter
        assert 'id="publicHomeCountdownTime"' in html

    def test_countdown_marks_a_finished_race(self, client):
        _race("Done race", when=datetime.now() - timedelta(hours=2), racing=False)
        html = client.get("/public/current").get_data(as_text=True)
        assert 'data-race-finished="1"' in html

    def test_no_countdown_without_a_race(self, client):
        html = client.get("/public/current").get_data(as_text=True)
        assert 'id="publicHomeCountdown"' not in html
        assert 'id="publicWindGauge"' in html          # the dial still shows

    def test_dial_filter_id_is_per_gauge(self, client):
        """Two dials on one page must not share the drop-shadow filter id."""
        html = client.get("/public/current").get_data(as_text=True)
        assert 'id="publicWindGaugeShadow"' in html
        assert 'url(#publicWindGaugeShadow)' in html
