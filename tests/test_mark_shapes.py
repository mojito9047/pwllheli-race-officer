"""What each race mark looks like, in the 3D race view and the 3D replay films alike.

Both read static/mark_shapes.js; the films' reader is Python, so it is the one tested here.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("mark_shapes", ROOT / "scripts" / "replay3d" / "mark_shapes.py")
mark_shapes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mark_shapes)
CLUB = json.loads((ROOT / "data" / "marks.json").read_text(encoding="utf-8"))["marks"]


def _look(buoy="", top="", name=""):
    return mark_shapes.look({"name": name, "buoy": buoy, "top_mark": top})


@pytest.mark.parametrize("code, shape, top", [
    ("1", "barrel", "ball"), ("8", "barrel", "ball"), ("O", "outfall", None), ("F", "fairway", None),
    ("M", "fairway", None), ("C", "west", None), ("E", "can", "x"), ("T", "can", None)])
def test_the_clubs_own_marks(code, shape, top):
    look = mark_shapes.look(CLUB[code])
    assert (look["shape"], look["top"]) == (shape, top)


def test_no_buoy_on_the_corner_of_an_island():
    assert all(mark_shapes.look(CLUB[code]) is None for code in ("YA", "YB", "AA", "AB"))


@pytest.mark.parametrize("buoy, shape, body", [
    ("Red can (port-hand lateral)", "can", "red"), ("Green cone (starboard-hand lateral)", "cone", "green"),
    ("East cardinal (black/yellow/black)", "east", "black"), ("Orange special mark (club-laid)", "can", "orange"),
    ("North cardinal", "north", "yellow"), ("Safe water", "fairway", "yellow")])
def test_another_clubs_marks(buoy, shape, body):
    look = _look(buoy)
    assert (look["shape"], look["body"]) == (shape, body)


def test_every_shape_stands_in_the_water_and_is_the_size_of_a_buoy():
    for shape in mark_shapes.MARKS["shapes"]:
        for top in (None, *mark_shapes.MARKS["topParts"]):
            parts = mark_shapes.parts({"shape": shape, "body": "yellow", "top": top, "top_paint": "red"})
            points = [p for _, faces in parts for face in faces for p in face]
            assert min(p[2] for p in points) < 0 and 1 < max(p[2] for p in points) < 2.6, shape
            assert max(abs(v) for p in points for v in p[:2]) < 0.8, shape


@pytest.mark.parametrize("code, height", [("1", 1.5), ("10", 1.5), ("O", 2), ("F", 2), ("M", 2), ("C", 2)])
def test_the_clubs_marks_are_their_real_height(code, height):
    """Peter, 27 December: marks 1 to 10 are about 1.5 m high; 0, F, M and C 2 m."""
    parts = mark_shapes.parts(mark_shapes.look(CLUB[code]))
    assert max(p[2] for _, faces in parts for face in faces for p in face) == pytest.approx(height, abs=0.02)


def test_the_view_and_the_films_use_the_same_shapes():
    scene = (ROOT / "static" / "race_scene3d.js").read_text(encoding="utf-8")
    film = (ROOT / "scripts" / "replay3d" / "build_scene.py").read_text(encoding="utf-8")
    assert "import('./mark_shapes.js'" in scene and "mark_shapes.look(m)" in film
    words = r"yellow\|orange\|red\|green\|black\|white"
    assert re.search(words, scene) and re.search(words, Path(mark_shapes.__file__).read_text(encoding="utf-8"))
