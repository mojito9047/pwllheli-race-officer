"""Boats drawn at their own hull length, in the 3D race view and the 3D replay films.

Peter, 27 December: "lets use real sized boats, lets just scale from the length", and a
boat with no length is 10.5 m. The lengths come from the two rating lists.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IRC = [{"Boat Name": "MOJITO", "Sail No": "GBR4822R", "TCC": "1.05", "LH": "12.19"},
       {"Boat Name": "OTHER", "Sail No": "GBR7", "TCC": "0.9", "LH": "8"}]
YTC = [{"Boat Name": "Mojito", "Sail Number": "GBR 4822R", "YTC": "800", "Length - m": "12.5"},
       {"Boat Name": "Theia", "Sail Number": "GBR 4700L", "YTC": "950", "Length - m": "9.373"}]


@pytest.fixture
def boats(client, monkeypatch):
    from core import boats
    monkeypatch.setattr(boats, "read_irc_listing", lambda *a, **k: IRC)
    monkeypatch.setattr(boats, "read_ytc_listing", lambda *a, **k: YTC)
    boats.init_db()
    with boats.get_db() as db:                   # the boats already on file would match too
        db.execute("UPDATE boats SET boat_name = 'Old ' || id, sail_no = 'OLD' || id")
        db.commit()
    return boats


def _add(boats, name, sail, length=None):
    with boats.get_db() as db:
        cur = db.execute("INSERT INTO boats (boat_name, sail_no, hull_length_m, created_at, updated_at) "
                         "VALUES (?, ?, ?, '', '')", (name, sail, length))
        db.commit()
        return cur.lastrowid


def _length(boats, boat_id):
    return boats.get_boat(boat_id)["hull_length_m"]


def test_lengths_come_from_the_lists_already_downloaded(boats):
    mojito, theia = _add(boats, "Mojito", "GBR 4822R"), _add(boats, "THEIA", "GBR4700L")
    kept, stranger = _add(boats, "Other", "GBR7", 7.5), _add(boats, "Someone Else", "GBR4822R")
    boats.fill_hull_lengths()
    assert _length(boats, mojito) == 12.19, "the measured IRC length comes first"
    assert _length(boats, theia) == 9.37
    assert _length(boats, kept) == 7.5, "a length already there is not changed"
    assert _length(boats, stranger) is None, "the same sail number is not the same boat"


def test_one_list_out_of_reach_leaves_the_other(boats, monkeypatch):
    def down(*a, **k):
        raise OSError("no signal")
    monkeypatch.setattr(boats, "read_irc_listing", down)
    theia = _add(boats, "THEIA", "GBR4700L")
    boats.fill_hull_lengths()
    assert _length(boats, theia) == 9.37


@pytest.mark.parametrize("value, metres", [("12.19", 12.19), ("", None), (None, None), ("0", None), ("34ft", None), ("345", None)])
def test_only_a_yachts_length_counts(boats, value, metres):
    assert boats.hull_length(value) == metres


def test_imports_bring_the_length(boats):
    one = boats.upsert_boat_from_irc_row(IRC[1])
    assert _length(boats, one) == 8
    two = boats.upsert_boat_from_ytc_row(boats.normalise_ytc_row(YTC[1]))
    assert _length(boats, two) == 9.37
    boats.upsert_boat_from_irc_row({"Boat Name": "OTHER", "Sail No": "GBR7", "TCC": "0.9"})
    assert _length(boats, one) == 8, "a row with no length leaves it alone"


def test_the_boat_form_keeps_it(boats, logged_in_client):
    boat = _add(boats, "Theia", "GBR4700L")
    with logged_in_client.session_transaction() as session:
        session["_csrf_token"] = "token"
    saved = logged_in_client.post(f"/admin/boats/{boat}/edit", data={
        "boat_name": "Theia", "sail_no": "GBR4700L", "hull_length_m": "9.4", "_csrf_token": "token"})
    assert saved.status_code == 302
    assert _length(boats, boat) == 9.4
    assert 'name="hull_length_m"' in logged_in_client.get(f"/admin/boats/{boat}/edit").get_data(as_text=True)


def test_both_draw_a_boat_with_no_length_at_ten_and_a_half_metres():
    scene = (ROOT / "static" / "race_scene3d.js").read_text(encoding="utf-8")
    film = (ROOT / "scripts" / "replay3d" / "build_scene.py").read_text(encoding="utf-8")
    assert re.search(r"const USUAL_M = 10\.5;", scene) and "(b.length || USUAL_M) / BOAT_M" in scene
    assert re.search(r"^LOA_M = 10\.5 ", film, re.M) and 'b.get("length_m") or LOA_M) / LOA_M' in film
