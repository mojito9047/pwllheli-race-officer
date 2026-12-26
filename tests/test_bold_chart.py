"""The public race chart's bold look and its 3D view.

Drawn in the browser, so what is held here is what would quietly break it or
quietly cost somebody else: the look stays on the competitor page, 3D costs
nothing until it is asked for, and the credits the map data asks for stay up.
"""
from __future__ import annotations

import pathlib
import re

import app as ro
from core import track
from tests.test_race_replay import _seed_race

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
SCENE = (STATIC / "race_scene3d.js").read_text(encoding="utf-8")
REPLAY = (STATIC / "race_replay.js").read_text(encoding="utf-8")
BOLD = (STATIC / "chart_bold.css").read_text(encoding="utf-8")


def tracking(monkeypatch, on=True):
    cfg = {**track.track_config(), "enabled": on}
    monkeypatch.setattr(track, "track_config", lambda: cfg)
    monkeypatch.setattr(ro, "track_config", lambda: cfg)


def _page(client, monkeypatch, on=True):
    tracking(monkeypatch, on)
    race_id, _ids, _gun = _seed_race(client)
    return client.get(f"/public/race/{race_id}").get_data(as_text=True)


class TestTheLookStaysOnTheCompetitorPage:
    def test_no_other_page_asks_for_it(self):
        users = [p.name for p in (ROOT / "templates").rglob("*.html")
                 if "chart_bold.css" in p.read_text(encoding="utf-8") or 'data-look="bold"' in p.read_text(encoding="utf-8")]
        assert users == ["competitor_race.html"]

    def test_every_rule_is_the_charts_own(self):
        """Nothing in the file can restyle the page round the chart."""
        plain = re.sub(r"/\*.*?\*/", "", BOLD, flags=re.S)
        selectors = [s.strip() for group in re.findall(r"([^{}]+)\{", plain) for s in group.split(",")
                     if not s.strip().startswith("@")]
        ours = re.compile(r"chart-bold|scene3d|chart-tools|chart-weather|chart-order|replay-|ptab-chart|course-map-boat")
        assert [s for s in selectors if s and not ours.search(s)] == []


class TestThreeD:
    def test_nothing_is_downloaded_until_it_is_pressed(self, client, monkeypatch):
        page = _page(client, monkeypatch)
        assert 'class="replay-3d"' in page and 'data-scene-url="/static/race_scene3d.js' in page
        assert not re.search(r"<script[^>]+src=[^>]*(three|race_scene3d)", page)
        assert "import(panel.dataset.sceneUrl)" in REPLAY

    def test_the_library_is_one_fixed_version(self, client, monkeypatch):
        versions = set(re.findall(r"three@([\w.]+)/", _page(client, monkeypatch)))
        assert len(versions) == 1 and re.fullmatch(r"\d+\.\d+\.\d+", versions.pop())

    def test_a_device_without_it_keeps_the_flat_chart(self):
        body = REPLAY[REPLAY.index("async function setScene"):REPLAY.index("sceneBtn.addEventListener")]
        assert "catch" in body and "sceneEl.hidden = true" in body

    def test_the_sea_off_the_beach_is_not_drawn_as_land(self):
        """Peter, 26 December: the tracks vanished in a strip along the shore. The
        heights put that water 1 to 3 m above the sea, so it was drawn over them."""
        assert "sailed: " in REPLAY and "looksWet(" in SCENE
        assert re.search(r"const land = h > 0\.7 && !\(h < LOW_M && \(sailed\.has", SCENE)

    def test_the_imagery_and_the_heights_are_credited(self):
        for source in ("Sentinel-2 cloudless", "EOX", "Copernicus", "Tilezen"):
            assert source in SCENE

    def test_a_page_with_tracking_off_has_none_of_it(self, client, monkeypatch):
        page = _page(client, monkeypatch, on=False)
        assert "importmap" not in page and "chart_bold.css" not in page and "replay-3d" not in page
