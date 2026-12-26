"""The bold look of the public pages (static/public_bold.css).

What would quietly break it: a rule that reaches the race office, the race chart
losing its own look to the page's, and a boat marked first that is not.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "public_bold.css").read_text(encoding="utf-8")
TEMPLATES = ROOT / "templates"
PUBLIC = ["bar_display.html", "competitor_race.html", "competitors_home.html"]


def _text(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def test_only_the_public_pages_link_it():
    users = sorted(p.relative_to(TEMPLATES).as_posix() for p in TEMPLATES.rglob("*.html")
                   if "public_bold.css" in p.read_text(encoding="utf-8"))
    assert users == PUBLIC


def test_every_rule_is_under_a_public_page():
    plain = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    selectors = [s.strip() for group in re.findall(r"([^{}]+)\{", plain)
                 if not group.strip().startswith("@") for s in group.split(",")]
    assert len(selectors) > 80
    assert [s for s in selectors if not re.match(r"\.(public|bar)-page\b", s)] == []


def test_it_follows_the_theme_and_the_chart_follows_it():
    for name in PUBLIC:
        page = _text(name)
        assert page.index("partials/theme_links.html") < page.index("public_bold.css")
    race = _text("competitor_race.html")
    assert race.index("public_bold.css") < race.index("chart_bold.css")


def test_the_place_is_marked_from_the_rank_not_the_row():
    """A race with nobody ranked yet must not show its first row as the winner."""
    from jinja2 import Environment
    cell = re.search(r'<td data-label="Rank".*?</td>', _text("competitor_race.html")).group(0)
    draw = Environment().from_string(cell).render
    assert 'class="place first"><span>1<' in draw(row={"rank": 1})
    assert 'class="place podium"><span>3<' in draw(row={"rank": 3})
    assert 'class="place"><span>4<' in draw(row={"rank": 4})
    assert 'class="place"><span>—<' in draw(row={"rank": None})


def test_the_phone_status_bar_matches_the_header(client):
    page = client.get("/public/current").get_data(as_text=True)
    manifest = client.get("/public/app.webmanifest").get_json(force=True)
    assert f'name="theme-color" content="{manifest["theme_color"]}"' in page
    assert "--night: #07111d;" in CSS and manifest["theme_color"] == "#07111d"


def test_a_clubs_own_banner_keeps_a_white_header():
    """Uploaded banners are drawn for white (Settings asks for one that is)."""
    assert ".public-page > header:has(.public-club-banner) { background: #fff; }" in CSS
    assert 'class="public-club-banner"' in _text("_public_club_brand.html")
