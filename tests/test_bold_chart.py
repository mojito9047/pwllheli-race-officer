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
        shore = SCENE[SCENE.index("function shoreOf("):SCENE.index("function inland(")]
        assert "tracks.forEach" in shore and "ctx.stroke()" in shore, "a track is always painted as water"
        assert re.search(r"const land = h > 0\.7 && !\(h < LOW_M && \(sailed\.has", SCENE)

    def test_the_coastline_is_the_charts(self):
        """Peter, 26 December: the beach and the harbour spit were under water in 3D,
        because the heights cannot tell them from the sea beside them."""
        assert "chartUrl: mapRoot.querySelector('.course-map').dataset.baseTileUrl" in REPLAY
        assert "material.alphaMap = new THREE.CanvasTexture(shore.canvas)" in SCENE

    def test_the_marks_are_drawn_as_the_club_describes_them(self):
        """Peter, 27 December: the marks did not look like the ones at Pwllheli. The kinds
        come from Marks & lines, so another club's marks look like its own."""
        assert "markLook(p.meta && p.meta.buoy, p.meta && p.meta.top_mark)" in SCENE
        look = SCENE[SCENE.index("export function markLook"):SCENE.index("export function markGeometry")]
        assert "if (/component of/.test(top)) return null;" in look, "no buoy on the corner of an island"
        for kind in ("cardinal", "striped", "cone", "barrel", "can"):
            assert f"'{kind}'" in look
        assert "!all.trim()) look.top = 'ball'" in look, "a mark nobody described is the usual one"
        buoys = SCENE[SCENE.index("course.route.forEach(p =>"):SCENE.index("const cut = ")]
        assert "material" not in buoys.lower(), "the rounding side is the label's colour, not the buoy's"

    def test_marks_keep_their_size_beside_the_boats_and_shrink_with_distance(self):
        """Peter, 27 December: every mark was drawn as tall as the next, near or far."""
        assert "const size = enlarged(far) * (b.selected ? 1.3 : 1);" in SCENE
        assert "size = enlarged(far);\n      m.g.scale.setScalar(size)" in SCENE
        assert "clamp(middle, far * 0.55, far * 2)" in SCENE and "MARK_PX" not in SCENE

    def test_the_imagery_and_the_heights_are_credited(self):
        for source in ("OpenStreetMap contributors", "Sentinel-2 cloudless", "EOX", "Copernicus", "Tilezen"):
            assert source in SCENE

    def test_a_page_with_tracking_off_has_none_of_it(self, client, monkeypatch):
        page = _page(client, monkeypatch, on=False)
        assert "importmap" not in page and "chart_bold.css" not in page and "replay-3d" not in page


class TestWhereTheClockOpens:
    """Peter, 26 December 2026: a finished race opens at its warning signal, a live one live."""

    ADOPT = REPLAY[REPLAY.index("function adopt(payload)"):REPLAY.index("function restoreChoices()")]

    def test_finished_at_the_warning_signal_and_live_at_the_latest(self):
        assert "const replay = over && !wasLive();" in self.ADOPT
        assert "clock = replay ? data.start : data.end;" in self.ADOPT
        assert "atLive = !replay;" in self.ADOPT

    def test_the_window_it_opens_on_starts_at_the_warning_signal(self, client):
        race_id, _ids, gun = _seed_race(client)
        with ro.get_db() as db:
            start, _end = track.race_track_window(db.execute("SELECT * FROM races WHERE id=?", (race_id,)).fetchone())
        assert abs(start - (gun - 300)) < 1

    def test_the_boats_are_there_when_it_opens(self):
        """The first report after the warning signal is seconds later, never on it."""
        assert "t < fixes[0][0] - FIRST_FIX_LEAD_S" in REPLAY


class TestAPausedJump:
    def test_the_chart_looks_again_after_a_jump_it_was_too_soon_to_follow(self):
        """Paused, a jump along the timeline draws once. Within a second of the last
        move it was passed over, and the boats stayed off the chart."""
        assert "{ lookAgain(followHoldUntil - nowMs); return; }" in REPLAY
        assert "{ lookAgain(groupHoldUntil - nowMs); return; }" in REPLAY
        again = REPLAY[REPLAY.index("function lookAgain("):]
        assert "if (data && !playing) drawFrame();" in again[:300]


class TestTheOpenLeaderboard:
    """Peter, 26 December 2026: it covered the width of the chart with nothing in most of it."""

    def test_on_a_wide_screen_it_is_the_size_of_its_contents(self):
        assert re.search(r"\.replay-sheet \{ right: auto;", BOLD)

    def test_the_boats_are_kept_clear_of_it_in_both_views(self):
        assert REPLAY.count("const over = coveredPart();") == 2 and "covered: coveredPart" in REPLAY
        assert "over.left + over.right" in SCENE and "(over.right - over.left) / 2" in SCENE
