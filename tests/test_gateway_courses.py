"""The club API, slice 3: each race's course sent to its trackers, and the
trackers' finish claims turned into finishes (core.gatewaycourses).

The contract is the tracker repository's docs/CLUB-API.md, "Courses from a
race" and "course_taken", version 1.2. As in tests/test_gateway_feed.py, every
call goes to a fake gateway on 127.0.0.1, which here also plays the gateway's
course numbering, and the worker's steps are taken one at a time through the
functions the worker itself calls: no thread, no sleep. The gateway's own
example replies (race-put.json and the rest) are served where the shape of a
real reply matters.

The owner's decisions this holds the code to are in
plans/isora-tracker-integration.md, section 10: the tracker's claim is the
finish; a hand time is kept; auto-confirm decides recorded or offered; doubts
are highlighted and hold nothing back; kind 4 and method 6 are never finishes.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

import app as ro
import core.gatewaycourses as courses
import core.gatewayfeed as feed
import core.track as track
from core import classconfig, lines
from tests.test_gateway_feed import (FakeGateway, TOKEN, _enrol, _error, _feed_reply, _real, _rows, _settings)

EPOCH = "12b184f8274d8366"


# ---------------------------------------------------------------------------
# The gateway's side of courses, enough to number them as it does
# ---------------------------------------------------------------------------
class GatewayCourses:
    """Plays the gateway's PUT and DELETE: a new number for a group's first
    document, a held one, or a start time changed; "unchanged" where only
    name, reason, units or signalled_utc differ; a new revision otherwise
    (CLUB-API.md, "What the gateway decides for each group")."""

    def __init__(self):
        self.next_number = 100
        self.groups = {}
        self.puts = []
        self.deletes = []

    def put(self, request):
        ref = request["path"].split("/")[4]
        body = request["body"]
        self.puts.append((ref, body))
        held_by = self.groups.setdefault(ref, {})
        course = {k: v for k, v in body.items() if k not in ("name", "reason", "force", "starts")}
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out = []
        for start in body["starts"]:
            old = held_by.get(start["group"])
            if old is None or old["held"] or old["start"] != start["start_utc"]:
                self.next_number += 1
                number, revision, change = self.next_number, 0, "new_number"
            elif old.get("course") == course:
                number, revision, change = old["number"], old["revision"], "unchanged"
            else:
                number, revision, change = old["number"], old["revision"] + 1, "new_revision"
            held = start["start_utc"] is None
            held_by[start["group"]] = {"number": number, "revision": revision, "start": start["start_utc"],
                                       "held": held, "course": course}
            out.append({"group": start["group"], "state": "held" if held else "armed", "course_id": number,
                        "revision": revision, "change": change, "in_force_from_utc": stamp,
                        "start_utc": start["start_utc"], "warnings": [],
                        "units": [{"id": u, "taken": False, "holds": None, "holds_age_s": None, "link": "cell",
                                   "heard_age_s": 5, "taken_from": None} for u in start["units"]]})
        return 200, {"race_ref": ref, "doc_hash": "sha256:" + "0" * 64, "warnings": [], "groups": out}

    def delete(self, request):
        ref = request["path"].split("/")[4]
        self.deletes.append((ref, request["query"].get("reason")))
        self.groups.pop(ref, None)
        return 200, {"race_ref": ref, "reason": request["query"].get("reason"), "parked": [], "moved": []}

    def number(self, ref, group="1"):
        return self.groups[ref][group]["number"]


def _serve(gw, race_id, numbering):
    ref = courses.race_ref(ro.get_race(race_id))
    gw.script("PUT", f"/club/v1/races/{ref}/course", numbering.put)
    gw.script("DELETE", f"/club/v1/races/{ref}/course", numbering.delete)
    return ref


@pytest.fixture()
def gw(client):
    """A gateway that takes courses (contract 1.2), set in Settings, with
    ISORA1 and ISORA2 gateway trackers here and the gateway already greeted."""
    fake = FakeGateway()
    fake.script("GET", "/club/v1/", (200, _real("root")))
    fake.script("GET", "/club/v1/feed", _feed_reply(epoch=EPOCH))
    _settings(gateway_api_url=fake.url, gateway_api_token=TOKEN)
    _enrol(client, "ISORA1")
    _enrol(client, "ISORA2")
    assert feed.hello_step() == 0.0
    fake.numbering = GatewayCourses()
    yield fake
    fake.close()


# ---------------------------------------------------------------------------
# Races, boats and trackers
# ---------------------------------------------------------------------------
def _boat(name, sail, irc=None, ytc=None):
    now = datetime.now().isoformat(timespec="seconds")
    with ro.get_db() as db:
        cur = db.execute("INSERT INTO boats (boat_name, sail_no, status, created_at, updated_at, irc_rating, ytc_rating)"
                         " VALUES (?, ?, 'ACTIVE', ?, ?, ?, ?)", (name, sail, now, now, irc, ytc))
        db.commit()
        return int(cur.lastrowid)


def _race(minutes_to_warning=30, course_set=1, series_id=None, race_type="", gps=1, auto=1, name="Race 3"):
    warning = (datetime.now() + timedelta(minutes=minutes_to_warning)).replace(microsecond=0)
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO races (course_set, name, class_name, course_no, start_time, rating_rule, notes, created_at,"
            " gps_finish_enabled, gps_auto_confirm, series_id, race_type)"
            " VALUES (?, ?, 'IRC', ?, ?, 'DUAL', '', ?, ?, ?, ?, ?)",
            (course_set, name, ro.appstate.COURSES[0]["course_no"], warning.isoformat(timespec="seconds"),
             datetime.now().isoformat(timespec="seconds"), gps, auto, series_id, race_type))
        db.commit()
        return int(cur.lastrowid)


def _entry(race_id, boat_id, name, status="RACING", irc=None, ytc=None, finish=None, source=None, trial=None):
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO entries (race_id, boat_name, sail_no, boat_id, status, manual_irc_rating, manual_ytc_rating,"
            " finish_time, finish_source, trial_tracker_unique_id) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?)",
            (race_id, name, boat_id, status, irc, ytc, finish, source, trial))
        db.commit()
        return int(cur.lastrowid)


def _boat_with(unit, name="Jackknife", race_id=None, **entry):
    """A boat carrying a gateway tracker, entered in the race."""
    boat = _boat(name, "GBR" + name[:3])
    track.upsert_tracker(unit, boat_id=boat)
    return boat, (_entry(race_id, boat, name, **entry) if race_id else None)


def _set(race_id, **values):
    with ro.get_db() as db:
        db.execute(f"UPDATE races SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?",
                   (*values.values(), race_id))
        db.commit()


def _entry_row(entry_id):
    with ro.get_db() as db:
        return dict(db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone())


def _doc(race_id):
    doc, why, _facts = courses.build_document(ro.get_race(race_id))
    assert doc, why
    return doc


def _puts(gw):
    return [r for r in gw.requests if r["method"] == "PUT"]


def _deletes(gw):
    return [r for r in gw.requests if r["method"] == "DELETE"]


def _utc(local):
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _first_start(race_id):
    return classconfig.race_start_schedule(ro.get_race(race_id))[0]["dt"]


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------
class TestTheDocument:
    def test_one_start(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        doc = _doc(race_id)
        start = _first_start(race_id)
        assert doc["starts"] == [{"group": "1", "start_utc": _utc(start), "signalled_utc": None, "units": ["ISORA1"]}]
        assert doc["end_utc"] == _utc(start + timedelta(hours=36)), "the club's cut-off from Settings, 36 h"
        assert doc["force"] is False and doc["name"] == "Race 3"
        assert set(doc) == {"name", "reason", "end_utc", "force", "starts", "start_line", "finish_line", "marks"}

    def test_the_times_are_utc_not_the_hut_s_clock_relabelled(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        local = _first_start(race_id)
        assert _doc(race_id)["starts"][0]["start_utc"] == local.astimezone(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", _doc(race_id)["starts"][0]["start_utc"]), \
            "a whole second"

    def test_the_finish_line_is_the_one_crossings_are_tested_against(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        seaward, shore = track.race_finish_line_for_detection(ro.get_race(race_id))
        assert _doc(race_id)["finish_line"] == {"a": courses._pair(shore), "b": courses._pair(seaward)}

    def test_the_start_line_is_extended_as_the_finish_line_is(self, gw):
        """The gateway extends neither line (CLUB-API.md), so the seaward end
        goes out already carried past the buoy, by the line's own extension."""
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        race = ro.get_race(race_id)
        true_sea, true_shore = track.race_start_line_points(race)
        reach = lines.end_extension_m(lines.race_start_line(race), "seaward")
        got = _doc(race_id)["start_line"]
        assert got["a"] == courses._pair(track._extend_away_from(
            true_sea, true_shore, lines.end_extension_m(lines.race_start_line(race), "shore")))
        moved = track.haversine_nm(true_sea[0], true_sea[1], got["b"][0], got["b"][1]) * 1852.0
        assert moved == pytest.approx(reach, abs=1.0)
        if reach:
            assert got["b"] != courses._pair(true_sea)

    def test_the_marks_are_the_sequence_less_its_finish(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        seq = track.course_rounding_sequence(ro.get_race(race_id))
        cfg = track.track_config()
        marks = _doc(race_id)["marks"]
        assert marks == courses.course_marks(seq[:-1], cfg["rounding_radius_m"], cfg["gate_reach_m"])
        assert len(marks) == len(seq) - 1 and all(len(m["code"]) <= 3 for m in marks)
        assert {m["rounding"] for m in marks} <= {"port", "starboard", "via"}

    def test_two_starts_and_a_boat_rated_under_two_rules_in_the_right_one(self, gw):
        config = classconfig.parse_class_config_text(
            "IRC1, IRC, Numeral 1, 1.050 <= rating < 2.000\n"
            "IRC2, IRC, Numeral 2, 0.500 <= rating < 1.050\n"
            "YTC, YTC, Numeral 3, rating > 0")
        plan = classconfig.parse_start_plan_text("Start 1, 0, IRC1\nStart 2, 5, IRC2, YTC")
        now = datetime.now().isoformat(timespec="seconds")
        with ro.get_db() as db:
            series = db.execute("INSERT INTO race_series (name, created_at, updated_at, class_config_json,"
                                " start_plan_json) VALUES ('Autumn', ?, ?, ?, ?)",
                                (now, now, json.dumps(config), json.dumps(plan))).lastrowid
            db.commit()
        race_id = _race(series_id=series)
        _boat_with("ISORA1", "Fast", race_id=race_id, irc=1.100)
        _boat_with("ISORA2", "Dual", race_id=race_id, irc=0.990, ytc=0.95)
        doc = _doc(race_id)
        first = _first_start(race_id)
        assert doc["starts"] == [
            {"group": "1", "start_utc": _utc(first), "signalled_utc": None, "units": ["ISORA1"]},
            {"group": "2", "start_utc": _utc(first + timedelta(minutes=5)), "signalled_utc": None,
             "units": ["ISORA2"]}]
        assert doc["end_utc"] == _utc(first + timedelta(minutes=5, hours=36)), "36 hours after the LAST start"

    def test_a_trial_tracker_goes_with_its_boat_and_the_boat_s_own_too(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id, trial="ISORA2")
        assert _doc(race_id)["starts"][0]["units"] == ["ISORA1", "ISORA2"]

    def test_a_retired_boat_stays_tracked(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        _boat_with("ISORA2", "Retired", race_id=race_id, status="RET")
        assert _doc(race_id)["starts"][0]["units"] == ["ISORA1", "ISORA2"]

    def test_the_tracking_window_is_a_setting(self, gw):
        _settings(gateway_api_url=gw.url, gateway_api_token=TOKEN, gateway_tracking_window_h="5")
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        assert _doc(race_id)["end_utc"] == _utc(_first_start(race_id) + timedelta(hours=5))

    def test_a_race_s_time_limit_sets_its_trackers_cut_off(self, gw):
        """An offshore race must not drop its trackers to standby mid-sea at a
        figure meant for a club race (the owner, 16 December 2026)."""
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        with ro.get_db() as db:
            db.execute("UPDATE races SET time_limit_h = 50 WHERE id = ?", (race_id,))
            db.commit()
        assert _doc(race_id)["end_utc"] == _utc(_first_start(race_id) + timedelta(hours=51)), "its limit and an hour"

    def test_a_series_time_limit_is_its_races_default(self, gw):
        with ro.get_db() as db:
            series_id = db.execute("INSERT INTO race_series (name, created_at, updated_at, time_limit_h)"
                                   " VALUES ('ISORA 2027', '', '', 20)").lastrowid
            db.commit()
        race_id = _race(series_id=series_id)
        _boat_with("ISORA1", race_id=race_id)
        assert _doc(race_id)["end_utc"] == _utc(_first_start(race_id) + timedelta(hours=21))
        with ro.get_db() as db:
            db.execute("UPDATE races SET time_limit_h = 3 WHERE id = ?", (race_id,))
            db.commit()
        assert _doc(race_id)["end_utc"] == _utc(_first_start(race_id) + timedelta(hours=4)), "the race's own wins"

    def test_a_race_still_sailing_past_the_club_figure_keeps_its_course(self, gw):
        """A 50 h limit sends and keeps the course 40 h after the start, where
        the club's 36 h would already have taken it back."""
        race_id = _race(minutes_to_warning=-40 * 60)
        _boat_with("ISORA1", race_id=race_id)
        with ro.get_db() as db:
            db.execute("UPDATE races SET time_limit_h = 50 WHERE id = ?", (race_id,))
            db.commit()
        ref = _publish(gw, race_id)
        courses.publish_step()
        assert not [r for r in gw.asked(f"/club/v1/races/{ref}/course") if r["method"] == "DELETE"]


class TestTheRaceReference:
    def test_its_shape(self, gw):
        race_id = _race()
        ref = courses.race_ref(ro.get_race(race_id))
        created = datetime.fromisoformat(ro.get_race(race_id)["created_at"])
        assert ref == f"r{race_id}-{created:%Y%m%d%H%M}"
        assert courses.RACE_REF_SHAPE.match(ref) and len(ref) <= 40

    def test_a_race_re_using_an_id_is_not_the_same_race(self, gw):
        """A backup restored over re-used ids presents another race under the same id."""
        race_id = _race()
        ref = courses.race_ref(ro.get_race(race_id))
        assert courses.race_for_ref(ref)["id"] == race_id
        _set(race_id, created_at="2025-01-01T09:00:00")
        assert courses.race_for_ref(ref) is None
        assert courses.race_for_ref("race-52") is None and courses.race_for_ref(None) is None


# ---------------------------------------------------------------------------
# When it is sent
# ---------------------------------------------------------------------------
class TestWhenNothingIsSent:
    def test_without_a_gateway(self, client, monkeypatch):
        _settings()
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        monkeypatch.setattr(feed, "_open", lambda *a, **k: pytest.fail("called a gateway"))
        assert courses.publish_step() is False
        assert feed.worker_step(wait_s=0) == feed.IDLE_S

    def test_while_the_course_is_not_set(self, gw):
        race_id = _race(course_set=0)
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is False and _puts(gw) == []
        assert "not set" in courses.build_document(ro.get_race(race_id))[1]

    def test_for_a_pursuit_race_and_it_says_so(self, gw):
        race_id = _race(race_type="pursuit", name="Pursuit 1")
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is False and _puts(gw) == []
        assert "Pursuit 1's course is not sent to the trackers: a pursuit race" in feed.feed_status_text()

    def test_with_no_gateway_tracker_entered(self, gw):
        race_id = _race()
        _entry(race_id, _boat("Plain", "GBR2"), "Plain")
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is False and _puts(gw) == []

    def test_more_than_a_day_before_the_warning(self, gw):
        race_id = _race(minutes_to_warning=25 * 60)
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is False
        assert courses.publish_step(now=time.time() + 3600) is True, "within the day, it goes"

    def test_to_an_older_gateway_with_no_courses(self, gw):
        root = _real("root")
        gw.script("GET", "/club/v1/", (200, {**root, "contract": "1.1"}))
        feed.hello_step()
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is False and _puts(gw) == []


class TestSentOnceUntilSomethingChanges:
    def test_once(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        ref = _serve(gw, race_id, gw.numbering)
        feed.worker_step(wait_s=0)
        feed.worker_step(wait_s=0)
        courses.publish_step()
        (put,) = _puts(gw)
        assert put["path"] == f"/club/v1/races/{ref}/course" and put["body"]["reason"] == "set"
        assert put["headers"]["x-installation-id"] == feed.installation_id()
        (row,) = _rows("race_publish")
        _doc_now, _why, facts = courses.build_document(ro.get_race(race_id))
        assert row["state"] == "live" and row["doc_hash"] == courses.document_hash(put["body"], facts["units"])
        assert "entries" not in put["body"], "the tracker-to-entry pairs are hashed, never sent"
        assert [(h["grp"], h["course_id"], h["revision"], h["state"]) for h in _rows("race_courses")] == [
            ("1", 101, 0, "armed")]
        assert _rows("race_course_units")[0]["unit"] == "ISORA1"

    def test_a_rename_alone_is_not_sent(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        _set(race_id, name="Race 3 (renamed)")
        assert courses.publish_step() is False and len(_puts(gw)) == 1

    def _published(self, gw, **race):
        race_id = _race(**race)
        boat, entry = _boat_with("ISORA1", race_id=race_id)
        ref = _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is True
        return race_id, ref, boat, entry

    def test_postponed_the_start_is_held_and_sent_again_every_half_hour(self, gw):
        race_id, ref, _b, _e = self._published(gw)
        _set(race_id, postponed_at=datetime.now().isoformat(timespec="seconds"), postponement_kind="AP")
        assert courses.publish_step() is True
        held = _puts(gw)[-1]["body"]
        assert held["reason"] == "postponed" and held["starts"][0]["start_utc"] is None
        assert courses.publish_step() is False, "nothing changed and the half hour is not up"
        assert courses.publish_step(now=time.time() + courses.HELD_RESEND_S + 1) is True
        assert len(_puts(gw)) == 3 and _puts(gw)[-1]["body"]["starts"][0]["start_utc"] is None

    def test_resumed_the_new_times_go_at_once_though_the_flag_is_still_up(self, gw):
        race_id, ref, _b, _e = self._published(gw)
        _set(race_id, postponed_at=datetime.now().isoformat(timespec="seconds"), postponement_kind="AP")
        courses.publish_step()
        later = (datetime.now() + timedelta(minutes=50)).replace(microsecond=0)
        _set(race_id, start_time=later.isoformat(timespec="seconds"),
             postponement_ends_at=(later - timedelta(minutes=1)).isoformat(timespec="seconds"))
        assert courses.publish_step() is True
        body = _puts(gw)[-1]["body"]
        assert body["reason"] == "resumed" and body["starts"][0]["start_utc"] == _utc(later + timedelta(minutes=5))

    def test_shortened_and_unshortened(self, gw):
        race_id, ref, _b, _e = self._published(gw)
        options = ro.course_shorten_options(ro.course_for_race(ro.get_race(race_id)))
        _set(race_id, shortened_at_index=options[0]["index"], shortened_at_mark=options[0]["display"])
        assert courses.publish_step() is True
        shortened = _puts(gw)[-1]["body"]
        assert shortened["reason"] == "shortened" and len(shortened["marks"]) < len(_puts(gw)[0]["body"]["marks"])
        _set(race_id, shortened_at_index=None, shortened_at_mark=None)
        assert courses.publish_step() is True and _puts(gw)[-1]["body"]["reason"] == "unshortened"

    def test_a_mark_moved(self, gw, monkeypatch):
        race_id, ref, _b, _e = self._published(gw)
        code = _puts(gw)[0]["body"]["marks"][0]["name"]
        real = track.race_marks

        def moved(race):
            at = {k: dict(v) for k, v in real(race).items()}
            at[code]["lat"] = float(at[code]["lat"]) + 0.001
            return at
        monkeypatch.setattr(track, "race_marks", moved)
        assert courses.publish_step() is True
        body = _puts(gw)[-1]["body"]
        assert body["reason"] == "corrected" and body["marks"][0]["lat"] != _puts(gw)[0]["body"]["marks"][0]["lat"]
        assert _rows("race_courses")[-1]["revision"] == 1, "the gateway made a new revision of the same number"

    def test_a_tracker_moved_to_another_boat(self, gw):
        race_id, ref, boat, _e = self._published(gw)
        track.upsert_tracker("ISORA1", boat_id=None)
        track.upsert_tracker("ISORA2", boat_id=boat)
        assert courses.publish_step() is True
        assert _puts(gw)[-1]["body"]["starts"][0]["units"] == ["ISORA2"]

    def test_an_entry_added(self, gw):
        race_id, ref, _b, _e = self._published(gw)
        _boat_with("ISORA2", "Late", race_id=race_id)
        assert courses.publish_step() is True
        assert _puts(gw)[-1]["body"]["starts"][0]["units"] == ["ISORA1", "ISORA2"]

    def test_a_restored_gateway_is_sent_every_race_again(self, gw):
        race_id, ref, _b, _e = self._published(gw)
        gw.script("GET", "/club/v1/feed", _feed_reply(epoch=EPOCH, next_cursor=EPOCH + ".3.aa"),
                  (409, _error("epoch_changed", epoch="ffff")))
        feed.feed_step(wait_s=0)
        feed.feed_step(wait_s=0)
        assert courses.publish_step() is True and len(_puts(gw)) == 2


class TestAGeneralRecall:
    """The app records a general recall as a race-log line from the General
    Recall button (event type "recall", label "General recall / First
    Substitute"), stamped when pressed and naming no start; the restart is the
    race officer setting a new start time."""

    def test_the_recalled_start_is_held_until_its_time_is_set_again(self, gw):
        race_id = _race(minutes_to_warning=-6)          # started a minute ago
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        ro.log_event(race_id, "recall", "General recall / First Substitute", "manual")
        assert courses.publish_step() is True
        recalled = _puts(gw)[-1]["body"]
        assert recalled["reason"] == "recalled" and recalled["starts"][0]["start_utc"] is None
        again = (datetime.now() + timedelta(minutes=5)).replace(microsecond=0)
        _set(race_id, start_time=again.isoformat(timespec="seconds"))
        assert courses.publish_step() is True
        restarted = _puts(gw)[-1]["body"]
        assert restarted["reason"] == "resumed" and restarted["starts"][0]["start_utc"] == _utc(
            again + timedelta(minutes=5))

    def test_an_individual_recall_holds_nothing(self, gw):
        race_id = _race(minutes_to_warning=-6)
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        ro.log_event(race_id, "recall", "Individual recall / Flag X", "manual")
        assert courses.publish_step() is False


class TestTakenBack:
    def test_over_once(self, gw):
        race_id = _race()
        _b, entry = _boat_with("ISORA1", race_id=race_id)
        ref = _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ? WHERE id = ?",
                       (datetime.now().isoformat(timespec="seconds"), entry))
            db.commit()
        assert courses.publish_step() is True
        assert courses.publish_step() is False
        (gone,) = _deletes(gw)
        assert gone["query"] == {"reason": "over"} and gone["path"] == f"/club/v1/races/{ref}/course", \
            "the day's last race too: day_over would park at once and cut the end of the track"
        assert _rows("race_publish")[0]["state"] == "deleted"

    def test_over_keeps_its_trackers_at_race_rates(self, gw, logged_in_client):
        """Contract 1.3: "over" gives the trackers the gateway's between-races
        course, so the next race's course reaches them in seconds. Seen in the
        desk run of 16 December 2026, when the old DELETE parked the tracker 7 s
        after its finish and cut its ten minutes at race rates."""
        race_id = _race(minutes_to_warning=-60)
        boat, entry = _boat_with("ISORA1", race_id=race_id)
        later = _race(minutes_to_warning=30, name="Race 4")
        _entry(later, boat, "Jackknife")
        ref = _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        until_utc = datetime.fromtimestamp(time.time() + 3600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        gw.script("DELETE", f"/club/v1/races/{ref}/course",
                  (200, {**_real("race-delete"), "race_ref": ref, "holding_until_utc": until_utc}))
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ? WHERE id = ?",
                       (datetime.now().isoformat(timespec="seconds"), entry))
            db.commit()
        for _ in range(3):
            courses.publish_step()
        assert [d["query"] for d in _deletes(gw)] == [{"reason": "over"}]
        until = courses._clock(feed._utc_ms(until_utc))[:5]
        page = logged_in_client.get(f"/admin/race/{race_id}").get_data(as_text=True)
        assert f"They stay at race rates for the next race until {until}." in page

    def test_once_the_holding_time_has_passed_they_are_back_in_standby(self, gw):
        row = {"deleted_reply": json.dumps({**_real("race-delete"), "holding_until_utc": "2026-01-01T00:00:00Z"})}
        assert courses._released_to(row) == " They are back in standby."

    def test_day_over_says_the_trackers_are_back_in_standby(self, gw, logged_in_client):
        race_id = _race(minutes_to_warning=-60)
        _b, entry = _boat_with("ISORA1", race_id=race_id)
        ref = _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        parked = {**_real("race-delete"), "race_ref": ref, "reason": "day_over", "parked": ["ISORA1"],
                  "holding": [], "holding_until_utc": None}
        gw.script("DELETE", f"/club/v1/races/{ref}/course", (200, parked))
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ? WHERE id = ?",
                       (datetime.now().isoformat(timespec="seconds"), entry))
            db.commit()
        courses.publish_step()
        page = logged_in_client.get(f"/admin/race/{race_id}").get_data(as_text=True)
        assert "The trackers were released: the race was over. They are back in standby." in page

    def test_abandoned(self, gw):
        race_id = _race(minutes_to_warning=-10)
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        ro.log_event(race_id, "abandon", "Abandonment", "manual")
        assert courses.publish_step() is True
        assert _deletes(gw)[0]["query"] == {"reason": "abandoned"}
        assert courses.publish_step() is False

    def test_ap_over_a_is_an_abandonment(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        _serve(gw, race_id, gw.numbering)
        courses.publish_step()
        _set(race_id, postponed_at=datetime.now().isoformat(timespec="seconds"), postponement_kind="AP_A")
        assert courses.publish_step() is True and _deletes(gw)[0]["query"] == {"reason": "abandoned"}

    def test_a_race_never_sent_is_not_taken_back(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id, status="RET")
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is False and _deletes(gw) == []


class TestARefusal:
    def test_shown_and_backed_off_for_that_race_only(self, gw, logged_in_client):
        bad = _race(name="Bad")
        _boat_with("ISORA1", race_id=bad)
        good = _race(minutes_to_warning=40, name="Good")
        _boat_with("ISORA2", "Other", race_id=good)
        bad_ref = courses.race_ref(ro.get_race(bad))
        gw.script("PUT", f"/club/v1/races/{bad_ref}/course", (422, _real("error-race-invalid")))
        _serve(gw, good, gw.numbering)
        for _ in range(4):
            courses.publish_step()
        assert [r["path"].split("/")[4] for r in _puts(gw)].count(bad_ref) == 1, "the same document sent again"
        assert len(_puts(gw)) == 2
        rows = {r["race_ref"]: r for r in _rows("race_publish")}
        assert rows[bad_ref]["refusal"] == ('marks[0] (A) latitude is missing; marks[0] (A) "rounding" must be one '
                                            'of port, starboard, via; not None')
        assert json.loads(rows[bad_ref]["refusal_fields"])[0]["path"] == "marks[0] (A)"
        assert rows[courses.race_ref(ro.get_race(good))]["state"] == "live"
        page = logged_in_client.get(f"/admin/race/{bad}").get_data(as_text=True)
        assert "The gateway refused the course" in page and "latitude is missing" in page
        assert "Send the changed course anyway" not in page, "only for marks changed after the start"
        assert "The gateway refused the course for Bad: marks[0] (A) latitude is missing" in feed.feed_status_text()
        # A change to the race is sent again.
        _boat_with("ISORA2", "Moved", race_id=bad)
        assert courses.publish_step() is True and _puts(gw)[-1]["path"].split("/")[4] == bad_ref


class TestACourseChangedAfterTheStart:
    """The gateway refuses marks added, removed or reordered after a start
    unless the document says "force"; the race officer is asked, never the
    app deciding by itself, since a boat's next mark may then point at
    another mark."""

    REFUSED = {"error": {"code": "invalid", "message": "the race document cannot be used", "fields": [
        {"path": "marks", "problem": 'group "1" has started: marks may not be added, removed or put in another '
                                     'order now unless "force" is true, and then a boat\'s next mark may point at '
                                     'another mark'}]}, "now_utc": "2026-12-16T18:12:18Z"}

    def _refused(self, gw, racing):
        gw.script("PUT", f"/club/v1/races/{racing['ref']}/course", (422, self.REFUSED))
        _boat_with("ISORA2", "Second", race_id=racing["race_id"])      # anything that makes a new document
        assert courses.publish_step() is True
        assert courses.publish_step() is False, "not sent again by itself"

    def test_the_race_officer_is_asked_and_it_is_sent_with_force(self, gw, racing, logged_in_client, csrf_post):
        self._refused(gw, racing)
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "Send the changed course anyway" in page and "has started" in page
        gw.script("PUT", f"/club/v1/races/{racing['ref']}/course", gw.numbering.put)
        csrf_post(f"/race/{racing['race_id']}/trackers/force-course")
        assert courses.publish_step() is True
        assert _puts(gw)[-1]["body"]["force"] is True
        row = _rows("race_publish")[0]
        assert row["state"] == "live" and row["refused_hash"] is None
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "Send the changed course anyway" not in page

    def test_a_later_change_is_sent_without_force(self, gw, racing, csrf_post, logged_in_client):
        self._refused(gw, racing)
        gw.script("PUT", f"/club/v1/races/{racing['ref']}/course", gw.numbering.put)
        csrf_post(f"/race/{racing['race_id']}/trackers/force-course")
        courses.publish_step()
        _enrol(logged_in_client, "ISORA3")
        _boat_with("ISORA3", "Third", race_id=racing["race_id"])
        assert courses.publish_step() is True and _puts(gw)[-1]["body"]["force"] is False

    def test_nothing_to_send_says_so(self, gw, racing, csrf_post):
        reply = csrf_post(f"/race/{racing['race_id']}/trackers/force-course")
        assert reply.status_code == 302 and courses.publish_step() is False


class TestEditingTheStartOfARaceTheTrackersHold:
    """A new start time or start plan after the start gives the trackers a new
    course number: each starts again from the start line. Said, and asked."""

    def test_warned_once_boats_have_started(self, gw, racing, logged_in_client):
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "boats have started. A new" in page and 'data-trackers-started="1"' in page

    def test_not_before_the_start(self, gw, logged_in_client):
        race_id = _race(minutes_to_warning=30)
        _boat_with("ISORA1", race_id=race_id)
        _publish(gw, race_id)
        page = logged_in_client.get(f"/admin/race/{race_id}").get_data(as_text=True)
        assert "boats have started. A new" not in page and "data-trackers-started" not in page

    def test_not_once_the_trackers_are_released(self, gw, racing, logged_in_client):
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ? WHERE id = ?",
                       (_local(time.time()), racing["entry"]))
            db.commit()
        courses.publish_step()
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "boats have started. A new" not in page


class TestTheGatewaysOwnReplies:
    def test_put_held_get_delete_and_a_refusal(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        race = ro.get_race(race_id)
        ref = courses.race_ref(race)
        doc, _why, facts = courses.build_document(race)
        courses.store_put_reply(ref, race_id, doc, courses.document_hash(doc), facts, _real("race-put"))
        (history,) = _rows("race_courses")
        assert (history["grp"], history["course_id"], history["revision"], history["state"], history["change"],
                history["in_force_from_utc"]) == ("1", 1, 0, "armed", "new_number", "2026-12-16T18:12:18Z")
        (unit,) = _rows("race_course_units")
        assert (unit["unit"], unit["taken"], unit["holds_course_id"], unit["link"]) == ("ISORA17", 0, None, None)
        courses.store_put_reply(ref, race_id, doc, courses.document_hash(doc), facts, _real("race-put-held"))
        assert ("1", 2, 0, "held") in {(h["grp"], h["course_id"], h["revision"], h["state"])
                                       for h in _rows("race_courses")}
        assert courses.store_history(ref, _real("race-get")) == 0, "already known from the PUT"
        assert courses.store_history("r9-202601010000", _real("race-get")) == 1
        gw.script("DELETE", f"/club/v1/races/{ref}/course", (200, _real("race-delete")))
        assert courses._delete(feed.feed_config(), ref, race_id, "abandoned", "", time.time()) is True
        row = _rows("race_publish")[0]
        assert row["state"] == "deleted" and row["deleted_reason"] == "abandoned"
        assert json.loads(row["deleted_reply"])["holding"] == ["ISORA17"], "1.3: held between races, not parked"

    def test_the_history_is_asked_for_when_a_claim_names_a_number_not_on_record(self, gw):
        race_id = _race(minutes_to_warning=-60)
        _boat_with("ISORA1", race_id=race_id)
        ref = courses.race_ref(ro.get_race(race_id))
        gw.script("GET", f"/club/v1/races/{ref}/course", (200, {**_real("race-get"), "race_ref": ref}))
        claim = _claim(ref, course_id=1)
        gw.script("GET", "/club/v1/feed", _feed_reply(claim, epoch=EPOCH))
        feed.feed_step(wait_s=0)
        assert _rows("finish_claims") == [], "a number with no record ties the claim to nobody"
        courses.publish_step()      # its document first (this fake refuses it, 404)
        assert courses.publish_step() is True
        assert [r["method"] for r in gw.asked(f"/club/v1/races/{ref}/course")] == ["PUT", "GET"]
        assert [(h["course_id"], h["revision"], h["reason"]) for h in courses.course_history(ref)] == [(1, 0, "set")]
        # The history says the number was this race's, but not which boat each
        # tracker stood for then, so the claim is still evidence only.
        assert _rows("finish_claims") == [] and _entry_row_status(race_id) == ["RACING"]

    def test_course_taken_is_stored_once(self, gw, client):
        _enrol(client, "ISORA17")
        gw.script("GET", "/club/v1/feed", (200, _real("feed")))
        feed.feed_step(wait_s=0)
        feed.feed_step(wait_s=0)
        (taken,) = _rows("course_taken")
        assert (taken["unit"], taken["course_id"], taken["revision"], taken["race_ref"], taken["grp"],
                taken["taken_utc"], taken["seen_in"]) == ("ISORA17", 1, 0, "race-52", "1", "2026-12-16T18:02:10Z",
                                                          "claim")
        assert feed.FEED_STATE["unknown_items"] == 0

    def test_a_course_taken_reaches_the_race_s_tracker_row_at_once(self, gw, racing, logged_in_client):
        """Seen in the desk run of 16 December 2026: the race sheet said the
        tracker had not taken its course long after the feed said it had,
        because the row was only what the last PUT reply said."""
        def taken(seq, course_id, revision=0):
            return {"seq": seq, "type": "course_taken", "unit": "ISORA1", "course_id": course_id,
                    "revision": revision, "race_ref": racing["ref"], "group": "1",
                    "taken_utc": "2026-12-16T17:16:57Z", "seen_in": "status", "link": "cell",
                    "received_utc": "2026-12-16T17:16:58Z"}

        (row,) = _rows("race_course_units")
        assert row["taken"] == 0
        _deliver(gw, taken(2, racing["number"]))
        (row,) = _rows("race_course_units")
        assert (row["taken"], row["holds_course_id"], row["holds_revision"]) == (1, racing["number"], 0)
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "holds the current course" in page and "not yet taken" not in page
        # An older course handed over late moves nothing back.
        _deliver(gw, taken(3, racing["number"] - 1))
        (row,) = _rows("race_course_units")
        assert (row["taken"], row["holds_course_id"]) == (1, racing["number"])

    def test_an_older_course_taken_is_not_the_current_one(self, gw, racing):
        """A tracker that takes the race's first number after the start has
        moved, as ISORA2 did in the desk run, holds a course but not this one."""
        with feed._feed_db() as db:
            db.execute("INSERT INTO race_courses (race_ref, grp, course_id, revision, state, recorded_at)"
                       " VALUES (?, '1', ?, 0, 'armed', ?)", (racing["ref"], racing["number"] + 1, time.time()))
            db.commit()
        _deliver(gw, {"seq": 2, "type": "course_taken", "unit": "ISORA1", "course_id": racing["number"],
                      "revision": 0, "race_ref": racing["ref"], "group": "1", "taken_utc": "2026-12-16T17:11:39Z",
                      "seen_in": "status", "link": "cell", "received_utc": "2026-12-16T17:11:40Z"})
        (row,) = _rows("race_course_units")
        assert (row["taken"], row["holds_course_id"]) == (0, racing["number"])

    def test_the_race_s_name_beside_its_claims_on_the_trackers_page(self, gw, logged_in_client):
        race_id = _race(minutes_to_warning=-60, name="Wednesday 4")
        _boat_with("ISORA1", race_id=race_id)
        ref = _publish(gw, race_id)
        gw.script("GET", "/club/v1/feed", _feed_reply(_claim(ref, course_id=gw.numbering.number(ref)), epoch=EPOCH))
        feed.feed_step(wait_s=0)
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "<th>Race</th>" in page and "Wednesday 4" in page


# ---------------------------------------------------------------------------
# A finish from a claim
# ---------------------------------------------------------------------------
def _claim(ref, unit="ISORA1", kind=3, method=0, course_id=101, revision=0, at=None, group="1", **more):
    at = at if at is not None else time.time() - 30
    t_utc = datetime.fromtimestamp(at, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    names = {1: "start", 2: "mark", 3: "finish", 4: "line"}
    return {"seq": 1, "type": "claim", "claim_id": int(at) % 100000, "unit": unit, "kind": kind,
            "kind_name": names.get(kind), "method": method, "method_name": feed.METHOD_NAMES.get(method),
            "mark_index": None, "mark_code": None, "mark_dist_m": None, "course_id": course_id,
            "revision": revision, "race_ref": ref, "group": group, "t_utc": t_utc, "lat": 52.88, "lon": -4.40,
            "sog_kn": 6.0, "cog_deg": 90.0, "seg_gap_ms": None, "start_utc": more.pop("start_utc", None),
            "start_signalled_utc": None, "link": "cell", "received_utc": t_utc, "conflicts_with": [], **more}


def _publish(gw, race_id):
    ref = _serve(gw, race_id, gw.numbering)
    assert courses.publish_step() is True
    return ref


def _deliver(gw, *items):
    gw.script("GET", "/club/v1/feed", _feed_reply(*items, epoch=EPOCH))
    feed.feed_step(wait_s=0)


def _finding(role="own"):
    rows = [r for r in _rows("finish_claims") if r["role"] == role]
    return rows[0] if rows else None


def _forget_verdicts():
    with feed._feed_db() as db:
        db.execute("UPDATE finish_claims SET inputs = NULL")
        db.commit()


def _proposal_rows(entry_id):
    with ro.get_db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM finish_proposals WHERE entry_id = ? ORDER BY id",
                                            (entry_id,))]


@pytest.fixture()
def racing(gw):
    """A race under way, its course with the gateway, ISORA1 aboard a RACING boat."""
    race_id = _race(minutes_to_warning=-60)
    boat, entry = _boat_with("ISORA1", race_id=race_id)
    ref = _publish(gw, race_id)
    return {"race_id": race_id, "entry": entry, "boat": boat, "ref": ref, "number": gw.numbering.number(ref)}


def _entry_row_status(race_id):
    with ro.get_db() as db:
        return [r[0] for r in db.execute("SELECT status FROM entries WHERE race_id = ?", (race_id,))]


def _revision(gw, ref, group="1"):
    return gw.numbering.groups[ref][group]["revision"]


def _local(at):
    return datetime.fromtimestamp(int(at)).isoformat(timespec="seconds")


class TestAFinishFromAClaim:
    def test_recorded_from_the_tracker_under_auto_confirm(self, gw, racing):
        at = time.time() - 30.7
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        entry = _entry_row(racing["entry"])
        assert (entry["status"], entry["finish_source"], entry["finish_time"]) == ("FINISHED", "tracker", _local(at))
        (proposal,) = _proposal_rows(racing["entry"])
        assert (proposal["source"], proposal["status"]) == ("tracker", "confirmed")
        assert _finding()["outcome"] == "recorded"
        # The millisecond stays with the claim.
        assert _rows("tracker_events")[0]["t_ms"] == int(at * 1000)

    def test_offered_for_confirmation_without_auto_confirm(self, gw, racing):
        _set(racing["race_id"], gps_auto_confirm=0)
        at = time.time() - 30
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        assert _entry_row(racing["entry"])["status"] == "RACING"
        (proposal,) = _proposal_rows(racing["entry"])
        assert (proposal["source"], proposal["status"], proposal["detected_time"]) == ("tracker", "pending", _local(at))
        assert track.confirm_proposal(proposal["id"]) is True
        assert _entry_row(racing["entry"])["finish_source"] == "tracker"

    def test_a_pending_crossing_from_this_app_s_own_working_gives_way(self, gw, racing):
        _set(racing["race_id"], gps_auto_confirm=0)
        track.create_finish_proposal(racing["race_id"], racing["entry"], _local(time.time() - 40), 52.88, -4.40)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        states = [(p["source"], p["status"]) for p in _proposal_rows(racing["entry"])]
        assert states == [("gps", "superseded"), ("tracker", "pending")]
        assert track.detection_blocked_by_proposal(racing["race_id"], racing["entry"], None)

    def test_a_finish_this_app_worked_out_is_replaced(self, gw, racing):
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'gps-auto'"
                       " WHERE id = ?", (_local(time.time() - 45), racing["entry"]))
            db.commit()
        at = time.time() - 30
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        assert (_entry_row(racing["entry"])["finish_source"], _entry_row(racing["entry"])["finish_time"]) == (
            "tracker", _local(at))

    @pytest.mark.parametrize("source", ["manual-now", "manual", "race-log-event-7", "sailwave-import"])
    def test_never_over_a_hand_time(self, gw, racing, source, logged_in_client):
        hand = _local(time.time() - 40)
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = ? WHERE id = ?",
                       (hand, source, racing["entry"]))
            db.commit()
        at = time.time() - 30
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        entry = _entry_row(racing["entry"])
        assert (entry["finish_time"], entry["finish_source"]) == (hand, source)
        found = _finding()
        assert found["outcome"] == "hand-time"
        assert any(r.startswith("the hand time is") for r in json.loads(found["reasons"]))
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "Tracker " + courses._clock(int(at * 1000), True) in page and "the hand time is kept" in page

    def test_kept_and_shown_for_a_retired_boat(self, gw, racing):
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'RET' WHERE id = ?", (racing["entry"],))
            db.commit()
        at = time.time() - 30
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        assert _entry_row(racing["entry"])["status"] == "RET"
        assert _finding()["note"] == f"claimed a finish at {courses._clock(int(at * 1000), True)}; entry is RET"

    def test_a_trial_tracker_s_claim_is_never_recorded(self, gw, racing):
        with ro.get_db() as db:
            db.execute("UPDATE entries SET trial_tracker_unique_id = 'ISORA2' WHERE id = ?", (racing["entry"],))
            db.commit()
        assert courses.publish_step() is True, "the trial tracker joins the course"
        _deliver(gw, _claim(racing["ref"], unit="ISORA2", course_id=racing["number"],
                            revision=_revision(gw, racing["ref"])))
        assert _entry_row(racing["entry"])["status"] == "RACING" and _proposal_rows(racing["entry"]) == []
        assert _finding("trial")["outcome"] == "trial" and "not recorded" in _finding("trial")["note"]

    def test_a_line_crossed_with_marks_to_go_and_an_early_start_are_no_finish(self, gw, racing):
        _deliver(gw, _claim(racing["ref"], kind=4, course_id=racing["number"]),
                 _claim(racing["ref"], kind=1, method=6, course_id=racing["number"]))
        assert _entry_row(racing["entry"])["status"] == "RACING" and _proposal_rows(racing["entry"]) == []
        assert _rows("finish_claims") == []

    def test_a_claim_with_no_race_is_evidence_only(self, gw, racing):
        _deliver(gw, _claim(None, course_id=racing["number"]))
        assert _entry_row(racing["entry"])["status"] == "RACING" and _rows("finish_claims") == []

    def test_a_claim_on_another_course_number_is_evidence_only(self, gw, racing):
        _deliver(gw, _claim(racing["ref"], course_id=999))
        assert _entry_row(racing["entry"])["status"] == "RACING"
        assert _rows("finish_claims") == [], "tied to no entry"

    def test_not_recorded_where_gps_finishes_are_off(self, gw, racing):
        _set(racing["race_id"], gps_finish_enabled=0)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        assert _entry_row(racing["entry"])["status"] == "RACING" and _finding()["outcome"] == "shown"

    @staticmethod
    def _published(race_id, at):
        now = datetime.now().isoformat(timespec="seconds")
        with ro.get_db() as db:
            series = db.execute("INSERT INTO race_series (name, created_at, updated_at) VALUES ('S', ?, ?)",
                                (now, now)).lastrowid
            db.execute("UPDATE races SET series_id = ? WHERE id = ?", (series, race_id))
            db.execute("INSERT INTO published_results (series_id, object_key, url, stable_url, size_bytes,"
                       " published_at, published_by) VALUES (?, 'k', 'u', 's', 1, ?, 'admin')", (series, at))
            db.commit()

    def test_a_claim_after_the_results_are_published_changes_nothing(self, gw, racing, logged_in_client):
        """Published after the race was over and after its last finish: the
        claim would have replaced the finish worked out from the track."""
        worked_out = _local(time.time() - 120)
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'gps-auto'"
                       " WHERE id = ?", (worked_out, racing["entry"]))
            db.commit()
        self._published(racing["race_id"], _local(time.time() - 60))
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        entry = _entry_row(racing["entry"])
        assert (entry["finish_time"], entry["finish_source"]) == (worked_out, "gps-auto")
        assert _proposal_rows(racing["entry"]) == []
        assert _finding()["outcome"] == "after-results"
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert "after the results were published" in page

    def test_a_series_published_while_the_race_is_sailed_holds_nothing_back(self, gw, racing):
        """Published between races, or mid-race for the races already done,
        it says nothing about this race's finishes."""
        self._published(racing["race_id"], _local(time.time() - 10))
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        assert _entry_row(racing["entry"])["finish_source"] == "tracker"

    def test_the_race_officer_s_undo_stands(self, gw, racing):
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'RACING', finish_time = NULL, finish_source = NULL WHERE id = ?",
                       (racing["entry"],))
            db.commit()
        courses.review_race(ro.get_race(racing["race_id"]))
        assert _entry_row(racing["entry"])["status"] == "RACING" and _finding()["outcome"] == "cleared"

    def test_looked_at_again_when_the_track_is_all_in(self, gw, racing, monkeypatch):
        _set(racing["race_id"], gps_finish_enabled=0)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        _set(racing["race_id"], gps_finish_enabled=1)
        _deliver(gw, {"seq": 9, "type": "track_complete", "unit": "ISORA1", "through_utc": None, "unsent": 0,
                      "course_id": racing["number"], "race_ref": racing["ref"], "group": "1",
                      "received_utc": "2026-12-16T11:00:00Z"})
        assert _entry_row(racing["entry"])["finish_source"] == "tracker"


class TestTheHorn:
    def test_only_for_a_claim_that_has_just_happened(self, gw, racing, monkeypatch):
        _settings(gateway_api_url=gw.url, gateway_api_token=TOKEN, gps_finish_horn=True)
        sounded = []
        monkeypatch.setattr(track.horn, "fire_horn", lambda *a, **k: sounded.append(1) or {"ok": True})
        _b, late = _boat_with("ISORA2", "Late", race_id=racing["race_id"])
        assert courses.publish_step() is True
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=time.time() - 20))
        assert sounded == [1]
        _deliver(gw, _claim(racing["ref"], unit="ISORA2", course_id=racing["number"],
                            revision=_revision(gw, racing["ref"]),
                            at=time.time() - track.GPS_FINISH_HORN_MAX_LATE_S - 60))
        assert _entry_row(late)["finish_source"] == "tracker" and sounded == [1], "a horn for nobody"


class TestReasonsForDoubt:
    def _reasons(self):
        return json.loads(_finding()["reasons"])

    def test_an_inferred_mark_is_named_and_the_finish_still_goes_through(self, gw, racing):
        mark = _claim(racing["ref"], kind=2, method=5, course_id=racing["number"], at=time.time() - 300,
                      mark_index=1, mark_code="B", mark_dist_m=412.6)
        _deliver(gw, mark, _claim(racing["ref"], course_id=racing["number"]))
        assert _entry_row(racing["entry"])["finish_source"] == "tracker"
        assert "mark B inferred, not seen rounded, came within 413 m" in self._reasons()

    def test_no_track_no_finish_of_its_own_and_the_fixes_not_yet_in(self, gw, racing):
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        reasons = self._reasons()
        assert "Race Officer's own working from the track finds no finish" in reasons
        assert "the fixes around the claim are not yet received" in reasons

    def test_this_app_s_own_working_differs(self, gw, racing, monkeypatch):
        at = time.time() - 60
        track.insert_positions([{"device_id": "", "unique_id": "ISORA1", "name": "", "lat": 52.88, "lon": -4.40,
                                 "speed_kn": 5.0, "course_deg": 0.0, "fix_time": at + d} for d in (-5, 5)],
                               accept_late=True)
        found = {"finished": True, "finish_time": at + 10.0}
        monkeypatch.setattr(track, "boat_course_progress", lambda *a, **k: found)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        reasons = self._reasons()
        assert any(r.startswith("Race Officer's own working puts the finish at") and "+10.0 s" in r for r in reasons)
        assert not any("fixes" in r for r in reasons), "fixes 10 s apart either side are no gap"
        found["finish_time"] = at + 2.0
        _forget_verdicts()          # nothing the cache sees has changed; the test changed the working itself
        courses.review_race(ro.get_race(racing["race_id"]))
        assert not any("own working" in r for r in self._reasons()), "within 3 s is agreement"

    def test_a_gap_in_the_fixes(self, gw, racing):
        at = time.time() - 200
        track.insert_positions([{"device_id": "", "unique_id": "ISORA1", "name": "", "lat": 52.88, "lon": -4.40,
                                 "speed_kn": 5.0, "course_deg": 0.0, "fix_time": at + d} for d in (-50, 40)],
                               accept_late=True)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        assert "a gap of 90 s in the fixes at the claim" in self._reasons()

    def test_the_next_mark_moved_on_by_hand(self, gw, racing):
        track.set_next_mark_override(racing["race_id"], racing["entry"], 2)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        assert "the next mark was moved on by hand" in self._reasons()

    def test_an_older_revision_counts_and_is_doubted(self, gw, racing, monkeypatch):
        real = track.race_marks

        def moved(race):
            at = {k: dict(v) for k, v in real(race).items()}
            for v in at.values():
                if v.get("lat") is not None:
                    v["lat"] = float(v["lat"]) + 0.0005
            return at
        monkeypatch.setattr(track, "race_marks", moved)
        courses.publish_step()
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], revision=0))
        assert _entry_row(racing["entry"])["finish_source"] == "tracker"
        assert any(r.startswith("claimed on revision 0; revision 1 (corrected) was issued at")
                   for r in self._reasons())

    def test_the_course_taken_after_the_start(self, gw, racing):
        start = courses.utc_text(_first_start(racing["race_id"]))
        taken = datetime.fromtimestamp(time.time() - 600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _deliver(gw, {"seq": 2, "type": "course_taken", "unit": "ISORA1", "course_id": racing["number"],
                      "revision": 0, "race_ref": racing["ref"], "group": "1", "taken_utc": taken,
                      "seen_in": "status", "link": "cell", "received_utc": taken},
                 _claim(racing["ref"], course_id=racing["number"], start_utc=start))
        assert any(r.startswith("the tracker took the course at") and r.endswith("after its start")
                   for r in self._reasons())

    def test_more_than_one_finish_claimed(self, gw, racing):
        first = _claim(racing["ref"], course_id=racing["number"], at=time.time() - 90, claim_id=6)
        second = _claim(racing["ref"], course_id=racing["number"], at=time.time() - 30, claim_id=7,
                        conflicts_with=[6])
        _deliver(gw, first, second)
        assert any(r.startswith("the tracker claimed more than one finish") for r in self._reasons())
        assert _rows("finish_claims")[0]["t_ms"] == min(c["t_ms"] for c in _rows("tracker_events")), \
            "the first claim is the finish"

    def test_a_method_this_app_does_not_know(self, gw, racing):
        _deliver(gw, _claim(racing["ref"], method=9, course_id=racing["number"]))
        assert _entry_row(racing["entry"])["finish_source"] == "tracker"
        assert "claimed by a method this app does not know (9)" in self._reasons()

    def test_shown_on_the_race_sheet_with_the_check_marker(self, gw, racing, logged_in_client):
        at = time.time() - 30
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        assert f"Tracker {courses._clock(int(at * 1000), True)}" in page
        assert 'class="pill warn-pill"' in page and ">check<" in page
        assert "finds no finish" in page
        assert "Course sent to the trackers at" in page
        assert "Jackknife: not yet taken since" in page


# ---------------------------------------------------------------------------
# A club with no gateway
# ---------------------------------------------------------------------------
class TestAClubWithNoGateway:
    def test_nothing_changes(self, client, logged_in_client, monkeypatch):
        _settings()
        race_id = _race(minutes_to_warning=-60)
        boat = _boat("Plain", "GBR3")
        entry = _entry(race_id, boat, "Plain")
        monkeypatch.setattr(feed, "get_feed_db", lambda: pytest.fail("opened the gateway's store"))
        monkeypatch.setattr(feed, "_open", lambda *a, **k: pytest.fail("called a gateway"))
        assert courses.publish_step() is False and courses.review_step() == 0
        assert feed.worker_step(wait_s=0) == feed.IDLE_S
        page = logged_in_client.get(f"/admin/race/{race_id}").get_data(as_text=True)
        for new in ("gatewayCourse", "Tracker ", "sent to the trackers", "warn-pill"):
            assert new not in page
        assert _entry_row(entry)["status"] == "RACING"
        assert "Tracking cut-off for races with no time limit" in logged_in_client.get("/admin/settings").get_data(as_text=True)

    def test_a_race_with_no_gateway_tracker_shows_nothing_new(self, gw, logged_in_client):
        race_id = _race()
        _entry(race_id, _boat("Plain", "GBR3"), "Plain")
        page = logged_in_client.get(f"/admin/race/{race_id}").get_data(as_text=True)
        assert "gatewayCourse" not in page and "sent to the trackers" not in page


# ---------------------------------------------------------------------------
# What an independent review of the first version found
# ---------------------------------------------------------------------------
def _three_class_series():
    config = classconfig.parse_class_config_text(
        "IRC1, IRC, Numeral 1, 1.100 <= rating < 2.000\n"
        "IRC2, IRC, Numeral 2, 1.000 <= rating < 1.100\n"
        "IRC3, IRC, Numeral 3, 0.500 <= rating < 1.000")
    plan = classconfig.parse_start_plan_text("Start 1, 0, IRC1\nStart 2, 5, IRC2\nStart 3, 10, IRC3")
    now = datetime.now().isoformat(timespec="seconds")
    with ro.get_db() as db:
        series = db.execute("INSERT INTO race_series (name, created_at, updated_at, class_config_json,"
                            " start_plan_json) VALUES ('Three', ?, ?, ?, ?)",
                            (now, now, json.dumps(config), json.dumps(plan))).lastrowid
        db.commit()
    return series


class TestATrackerMovedAfterARace:
    def test_its_claim_stays_with_the_boat_that_carried_it(self, gw):
        """Tied to the boat holding the tracker now, the claim was moved onto
        the other boat's entry in the earlier race."""
        race_id = _race(minutes_to_warning=-60)
        boat_x, entry_x = _boat_with("ISORA1", "Xanadu", race_id=race_id)
        boat_y = _boat("Yarrow", "GBRY")
        entry_y = _entry(race_id, boat_y, "Yarrow")
        ref = _publish(gw, race_id)
        at = time.time() - 30
        track.upsert_tracker("ISORA1", boat_id=boat_y)          # moved after X finished
        courses.publish_step()                                  # the move is sent, from now on
        _deliver(gw, _claim(ref, course_id=gw.numbering.number(ref), at=at))
        assert _entry_row(entry_x)["finish_source"] == "tracker" and _entry_row(entry_x)["finish_time"] == _local(at)
        assert _entry_row(entry_y)["status"] == "RACING"
        courses.review_race(ro.get_race(race_id))
        assert _entry_row(entry_y)["status"] == "RACING", "a later look moved it"


class TestTwoRacesSharingTrackers:
    def test_the_later_race_waits_until_the_earlier_is_over(self, gw):
        earlier = _race(minutes_to_warning=-30, name="Morning")
        boat, entry = _boat_with("ISORA1", race_id=earlier)
        later = _race(minutes_to_warning=120, name="Afternoon")
        _entry(later, boat, "Jackknife")
        _serve(gw, earlier, gw.numbering)
        later_ref = _serve(gw, later, gw.numbering)
        for _ in range(3):
            courses.publish_step()
        assert [r["path"].split("/")[4] for r in _puts(gw)] == [courses.race_ref(ro.get_race(earlier))]
        assert "Afternoon's course is not sent to the trackers: waiting: ISORA1 still racing in Morning" in \
            feed.feed_status_text()
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ? WHERE id = ?",
                       (_local(time.time()), entry))
            db.commit()
        courses.publish_step()                       # the earlier race released
        assert _deletes(gw)[0]["path"].split("/")[4] == courses.race_ref(ro.get_race(earlier))
        assert courses.publish_step() is True and _puts(gw)[-1]["path"].split("/")[4] == later_ref

    def test_a_race_a_tracker_was_taken_from_is_sent_again(self, gw):
        first = _race(minutes_to_warning=-30, name="First")
        _boat_with("ISORA1", race_id=first)
        first_ref = _publish(gw, first)
        assert _rows("race_publish")[0]["republish"] == 0
        second = _race(minutes_to_warning=60, name="Second")
        _boat_with("ISORA2", "Other", race_id=second)
        race = ro.get_race(second)
        doc, _why, facts = courses.build_document(race)
        reply = gw.numbering.put({"path": f"/club/v1/races/{courses.race_ref(race)}/course", "body": doc})[1]
        reply["groups"][0]["units"][0]["taken_from"] = first_ref
        courses.store_put_reply(courses.race_ref(race), second, doc, courses.document_hash(doc), facts, reply)
        assert {r["race_ref"]: r["republish"] for r in _rows("race_publish")}[first_ref] == 1


class TestAStaleTrackerProposal:
    @pytest.mark.parametrize("change", ["hand time", "retired"])
    def test_cannot_be_confirmed_over_what_has_happened_since(self, gw, racing, change):
        _set(racing["race_id"], gps_auto_confirm=0)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        (proposal,) = _proposal_rows(racing["entry"])
        hand = _local(time.time() - 50)
        with ro.get_db() as db:
            if change == "hand time":
                db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'manual-now'"
                           " WHERE id = ?", (hand, racing["entry"]))
            else:
                db.execute("UPDATE entries SET status = 'RET' WHERE id = ?", (racing["entry"],))
            db.commit()
        ok, message = track.confirm_proposal_checked(proposal["id"])
        assert not ok and message.startswith("Not recorded")
        entry = _entry_row(racing["entry"])
        assert entry["finish_source"] == ("manual-now" if change == "hand time" else None)
        assert _proposal_rows(racing["entry"])[0]["status"] == "superseded"

    def test_is_closed_when_the_review_finds_it_no_longer_stands(self, gw, racing):
        _set(racing["race_id"], gps_auto_confirm=0)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'manual'"
                       " WHERE id = ?", (_local(time.time() - 50), racing["entry"]))
            db.commit()
        courses.review_race(ro.get_race(racing["race_id"]))
        assert [p["status"] for p in _proposal_rows(racing["entry"])] == ["superseded"]

    def test_the_race_officer_is_told_on_the_page(self, gw, racing, logged_in_client, csrf_post):
        _set(racing["race_id"], gps_auto_confirm=0)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        (proposal,) = _proposal_rows(racing["entry"])
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'DNF' WHERE id = ?", (racing["entry"],))
            db.commit()
        page = csrf_post(f"/admin/race/{racing['race_id']}/finish_proposal/{proposal['id']}/confirm",
                         follow_redirects=True).get_data(as_text=True)
        assert "Not recorded" in page and _entry_row(racing["entry"])["status"] == "DNF"

    def test_confirmed_then_cleared_is_not_offered_again(self, gw, racing):
        _set(racing["race_id"], gps_auto_confirm=0)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        (proposal,) = _proposal_rows(racing["entry"])
        assert track.confirm_proposal(proposal["id"]) is True
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'RACING', finish_time = NULL, finish_source = NULL WHERE id = ?",
                       (racing["entry"],))
            db.commit()
        courses.review_race(ro.get_race(racing["race_id"]))
        assert [p["status"] for p in _proposal_rows(racing["entry"])] == ["confirmed"]
        assert _finding()["outcome"] == "cleared"


class TestFinishPressedAtTheSameMoment:
    def test_the_hand_time_wins(self, gw, racing, monkeypatch):
        """_judge reads the entry, then writes. A Finish pressed in between is
        kept: the check is in the UPDATE itself."""
        hand = _local(time.time() - 25)
        real = courses.doubts

        def pressed(*args, **kwargs):
            with ro.get_db() as db:
                db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'manual-now'"
                           " WHERE id = ?", (hand, racing["entry"]))
                db.commit()
            return real(*args, **kwargs)
        monkeypatch.setattr(courses, "doubts", pressed)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        entry = _entry_row(racing["entry"])
        assert (entry["finish_time"], entry["finish_source"]) == (hand, "manual-now")
        assert _finding()["outcome"] == "hand-time"


class TestARecallOfALaterStart:
    def test_starts_10_05_and_10_10_with_a_recall_at_10_06_then_start_2_at_10_15(self, gw, client):
        """Worked out afresh from the edited plan, the recall fell to start 1,
        already racing, and held it for good."""
        series = _three_class_series()
        now = datetime.now().replace(microsecond=0)
        first = now - timedelta(minutes=6)                 # "10:00"; start 2 "10:05", start 3 "10:10"
        race_id = _race(series_id=series)
        _set(race_id, start_time=(first - timedelta(minutes=5)).isoformat(timespec="seconds"))
        _boat_with("ISORA1", "One", race_id=race_id, irc=1.200)
        _boat_with("ISORA2", "Two", race_id=race_id, irc=1.050)
        _enrol(client, "ISORA3")
        _boat_with("ISORA3", "Three", race_id=race_id, irc=0.900)
        _serve(gw, race_id, gw.numbering)
        assert courses.publish_step() is True
        ro.log_event(race_id, "recall", "General recall / First Substitute", "manual")    # "10:06"
        assert courses.publish_step() is True
        held = {s["group"]: s["start_utc"] for s in _puts(gw)[-1]["body"]["starts"]}
        assert held["1"] == _utc(first) and held["2"] is None and held["3"] is not None
        _set(race_id, start_plan_json=json.dumps(
            classconfig.parse_start_plan_text("Start 1, 0, IRC1\nStart 2, 15, IRC2\nStart 3, 10, IRC3")))
        assert courses.publish_step() is True
        moved = {s["group"]: s["start_utc"] for s in _puts(gw)[-1]["body"]["starts"]}
        assert moved == {"1": _utc(first), "2": _utc(first + timedelta(minutes=15)),
                         "3": _utc(first + timedelta(minutes=10))}


class TestARaceSheetSailedAgain:
    def test_a_claim_from_the_first_sailing_counts_for_nothing(self, gw):
        race_id = _race(minutes_to_warning=-20)
        _b, entry = _boat_with("ISORA1", race_id=race_id)
        ref = _publish(gw, race_id)
        old_number = gw.numbering.number(ref)
        ro.log_event(race_id, "abandon", "Abandonment", "manual")
        assert courses.publish_step() is True and _deletes(gw)
        again = (datetime.now() + timedelta(minutes=10)).replace(microsecond=0)
        _set(race_id, start_time=again.isoformat(timespec="seconds"))
        assert courses.publish_step() is True
        new_number = gw.numbering.number(ref)
        assert new_number != old_number and courses.generation(ref) == 2
        assert [h["course_id"] for h in courses.course_history(ref)] == [new_number]
        _deliver(gw, _claim(ref, course_id=old_number),
                 _claim(ref, course_id=new_number, at=time.time() - 20))      # before the new start
        assert _entry_row(entry)["status"] == "RACING" and _rows("finish_claims") == []
        assert feed.FEED_STATE["history_wanted"] == set(), "asked the gateway about a number it already knows"


class TestConflictingClaimsOutOfOrder:
    def test_the_claim_made_first_is_the_finish_whatever_its_time(self, gw, racing):
        first_made = time.time() - 30
        made_later = time.time() - 90                       # a later claim with an earlier time
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=made_later, claim_id=7,
                            conflicts_with=[6]),
                 _claim(racing["ref"], course_id=racing["number"], at=first_made, claim_id=6))
        assert _entry_row(racing["entry"])["finish_time"] == _local(first_made)


class TestOneFinishOneHorn:
    def test_the_app_s_own_detection_does_not_write_over_a_finish_made_meanwhile(self, gw, monkeypatch):
        _settings(gateway_api_url=gw.url, gateway_api_token=TOKEN, gps_finish_horn=True)
        race_id = _race(minutes_to_warning=-60)
        _b, entry = _boat_with("ISORA1", race_id=race_id)
        hand = _local(time.time() - 40)
        sounded = []
        monkeypatch.setattr(track.horn, "fire_horn", lambda *a, **k: sounded.append(1) or {"ok": True})

        def meanwhile(*args, **kwargs):
            with ro.get_db() as db:
                db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'tracker'"
                           " WHERE id = ?", (hand, entry))
                db.commit()
            return {"finished": True, "finish_time": time.time() - 30, "finish_lat": 52.88, "finish_lon": -4.40,
                    "direction_skipped_time": None}
        monkeypatch.setattr(track, "boat_course_progress", meanwhile)
        assert track.run_finish_detection() == 0
        assert (_entry_row(entry)["finish_time"], _entry_row(entry)["finish_source"]) == (hand, "tracker")
        assert sounded == [] and _proposal_rows(entry) == []

    def test_an_ordinary_detection_still_records(self, gw, monkeypatch):
        race_id = _race(minutes_to_warning=-60)
        _b, entry = _boat_with("ISORA1", race_id=race_id)
        monkeypatch.setattr(track, "boat_course_progress", lambda *a, **k: {
            "finished": True, "finish_time": time.time() - 30, "finish_lat": 52.88, "finish_lon": -4.40,
            "direction_skipped_time": None})
        assert track.run_finish_detection() == 1
        assert _entry_row(entry)["finish_source"] == "gps-auto"


class TestTheReviewIsNotRepeatedForNothing:
    def test_only_when_something_it_rests_on_changes(self, gw, racing, monkeypatch):
        _set(racing["race_id"], gps_finish_enabled=0)      # judged, nothing written
        calls = []
        real = courses.doubts
        monkeypatch.setattr(courses, "doubts", lambda *a, **k: calls.append(1) or real(*a, **k))
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]))
        assert len(calls) == 1, "worked out twice when nothing was written"
        courses.review_race(ro.get_race(racing["race_id"]))
        assert len(calls) == 1, "worked out again with nothing changed"
        with ro.get_db() as db:
            db.execute("UPDATE entries SET notes = 'protest' WHERE id = ?", (racing["entry"],))
            db.commit()
        courses.review_race(ro.get_race(racing["race_id"]))
        assert len(calls) == 2


class TestOneBadRaceStopsNothing:
    def test_publishing_goes_on_for_the_others(self, gw, monkeypatch):
        bad = _race(minutes_to_warning=20, name="Broken")
        _boat_with("ISORA1", race_id=bad)
        good = _race(minutes_to_warning=40, name="Fine")
        _boat_with("ISORA2", "Other", race_id=good)
        good_ref = _serve(gw, good, gw.numbering)
        real = courses.build_document

        def broken(race, entries=None):
            if int(race["id"]) == bad:
                raise ValueError("a mark with no position")
            return real(race, entries)
        monkeypatch.setattr(courses, "build_document", broken)
        assert courses.publish_step() is True
        assert _puts(gw)[-1]["path"].split("/")[4] == good_ref
        assert "Broken's course is not sent to the trackers: its course could not be worked out" in \
            feed.feed_status_text()

    def test_judging_goes_on_for_the_other_entries(self, gw, racing, monkeypatch):
        _b, other = _boat_with("ISORA2", "Other", race_id=racing["race_id"])
        courses.publish_step()
        real = courses.doubts

        def broken(race, entry, claim, ctx):
            if int(entry["id"]) == racing["entry"]:
                raise ValueError("bad data")
            return real(race, entry, claim, ctx)
        monkeypatch.setattr(courses, "doubts", broken)
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"]),
                 _claim(racing["ref"], unit="ISORA2", course_id=racing["number"],
                        revision=_revision(gw, racing["ref"])))
        assert _entry_row(other)["finish_source"] == "tracker"
        outcomes = {r["entry_id"]: r["outcome"] for r in _rows("finish_claims")}
        assert outcomes[racing["entry"]] == "error"

    def test_the_two_steps_are_tried_apart(self, gw, monkeypatch):
        reviewed = []
        monkeypatch.setattr(courses, "publish_step", lambda now=None: 1 / 0)
        monkeypatch.setattr(courses, "review_step", lambda now=None: reviewed.append(1) or 0)
        feed.worker_step(wait_s=0)
        assert reviewed == [1]


class TestSeenInARealRun:
    def test_a_warning_is_kept_once(self, gw):
        race_id = _race()
        _boat_with("ISORA1", race_id=race_id)
        race = ro.get_race(race_id)
        doc, _why, facts = courses.build_document(race)
        body = {**_real("race-put"), "warnings": ["ISORA17 is on satellite"]}
        body["groups"] = [{**body["groups"][0], "warnings": ["ISORA17 is on satellite"]}]
        courses.store_put_reply(courses.race_ref(race), race_id, doc, courses.document_hash(doc), facts, body)
        assert json.loads(_rows("race_publish")[0]["warnings"]) == ["ISORA17 is on satellite"]

    def test_the_claim_is_shown_beside_the_finish_recorded_from_it(self, gw, racing, logged_in_client):
        at = time.time() - 30.6
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        page = logged_in_client.get(f"/admin/race/{racing['race_id']}").get_data(as_text=True)
        shown = f"Tracker {courses._clock(int(at * 1000), True)}"
        assert shown in page
        assert not page.split(shown, 1)[1].lstrip().startswith("("), "a difference of nothing"


# ---------------------------------------------------------------------------
# What a check of those fixes found
# ---------------------------------------------------------------------------
class TestATrackerMovedWithinARace:
    def test_a_claim_after_the_move_is_the_new_boat_s(self, gw):
        """Sent the evening before with ISORA1 on Alpha; on race morning it goes
        to Bravo. The document is the same, so is the course number, and Alpha,
        which never sails, stays RACING."""
        race_id = _race(minutes_to_warning=-60)
        boat_a, entry_a = _boat_with("ISORA1", "Alpha", race_id=race_id)
        boat_b = _boat("Bravo", "GBRB")
        entry_b = _entry(race_id, boat_b, "Bravo")
        ref = _serve(gw, race_id, gw.numbering)
        t0 = time.time()
        assert courses.publish_step(now=t0 - 3000) is True
        track.upsert_tracker("ISORA1", boat_id=boat_b)
        assert courses.publish_step(now=t0 - 600) is True, "the move was not noticed"
        assert _puts(gw)[-1]["body"]["starts"] == _puts(gw)[0]["body"]["starts"], "nothing sent changed"
        assert len(_rows("race_courses")) == 1, "the gateway gave neither a number nor a revision"
        at = t0 - 30
        _deliver(gw, _claim(ref, course_id=gw.numbering.number(ref), at=at))
        assert _entry_row(entry_b)["finish_time"] == _local(at) and _entry_row(entry_b)["finish_source"] == "tracker"
        assert _entry_row(entry_a)["status"] == "RACING"

    def test_a_claim_before_the_move_stays_with_the_boat_it_was_made_aboard(self, gw):
        race_id = _race(minutes_to_warning=-60)
        boat_a, entry_a = _boat_with("ISORA1", "Alpha", race_id=race_id)
        boat_b = _boat("Bravo", "GBRB")
        entry_b = _entry(race_id, boat_b, "Bravo")
        ref = _serve(gw, race_id, gw.numbering)
        t0 = time.time()
        courses.publish_step(now=t0 - 3000)
        track.upsert_tracker("ISORA1", boat_id=boat_b)
        courses.publish_step(now=t0 - 600)
        at = t0 - 1200                                          # before the move came into force
        _deliver(gw, _claim(ref, course_id=gw.numbering.number(ref), at=at))
        assert _entry_row(entry_a)["finish_time"] == _local(at) and _entry_row(entry_b)["status"] == "RACING"


class TestTheLaterRaceDoesNotWaitTooLong:
    def _two(self, gw, later_in=120):
        earlier = _race(minutes_to_warning=-30, name="Morning")
        boat, carrying = _boat_with("ISORA1", race_id=earlier)
        left_racing = _entry(earlier, _boat("Ashore", "GBRZ"), "Ashore")     # a non-starter, never changed
        later = _race(minutes_to_warning=later_in, name="Afternoon")
        _entry(later, boat, "Jackknife")
        _serve(gw, earlier, gw.numbering)
        later_ref = _serve(gw, later, gw.numbering)
        assert courses.publish_step() is True                      # the earlier race
        return earlier, later, carrying, left_racing, later_ref

    def test_only_the_boat_carrying_the_tracker_holds_it(self, gw):
        earlier, later, carrying, left_racing, later_ref = self._two(gw)
        assert courses.publish_step() is False
        with ro.get_db() as db:
            db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ? WHERE id = ?",
                       (_local(time.time()), carrying))
            db.commit()
        assert courses.publish_step() is True and _puts(gw)[-1]["path"].split("/")[4] == later_ref
        assert _entry_row(left_racing)["status"] == "RACING", "the earlier race is not over"

    def test_five_minutes_before_its_warning_the_later_race_takes_them(self, gw, logged_in_client):
        earlier, later, carrying, _left, later_ref = self._two(gw, later_in=4)
        assert courses.publish_step() is True and _puts(gw)[-1]["path"].split("/")[4] == later_ref
        page = logged_in_client.get(f"/admin/race/{earlier}").get_data(as_text=True)
        assert "Trackers taken by a later race: ISORA1 taken by Afternoon" in page
        assert "less than 5 minutes away" in page
        # The earlier race does not take them back.
        with feed._feed_db() as db:
            db.execute("UPDATE race_publish SET republish = 1 WHERE race_id = ?", (earlier,))
            db.commit()
        assert courses.publish_step() is False and len(_puts(gw)) == 2
        assert "ISORA1 taken by Afternoon, which starts next" in feed.feed_status_text()

    def test_races_half_an_hour_apart_do_not_take_a_boat_s_tracker_mid_race(self, gw):
        """Thirty minutes before the next warning was the old rule: with club
        races half an hour apart, that took the tracker off a boat still
        sailing the first race."""
        earlier, later, carrying, _left, later_ref = self._two(gw, later_in=20)
        assert courses.publish_step() is False
        assert not any(r["path"].split("/")[4] == later_ref for r in _puts(gw))

    def test_a_tracker_that_has_claimed_its_finish_is_free_for_the_next_race(self, gw):
        """Its boat may still read RACING until the race officer confirms the
        finish, but the tracker is done with the race."""
        earlier, later, carrying, _left, later_ref = self._two(gw, later_in=20)
        earlier_ref = courses.race_ref(ro.get_race(earlier))
        with feed._feed_db() as db:
            db.execute("INSERT INTO tracker_events (unit, kind, kind_name, race_ref, t_ms, claim_id, epoch)"
                       " VALUES ('ISORA1', 3, 'finish', ?, ?, 99, 'e')", (earlier_ref, int(time.time() * 1000)))
            db.commit()
        with ro.get_db() as db:
            db.execute("UPDATE races SET gps_auto_confirm = 0 WHERE id = ?", (earlier,))
            db.commit()
        assert _entry_row(carrying)["status"] == "RACING"
        assert courses.publish_step() is True and _puts(gw)[-1]["path"].split("/")[4] == later_ref

    def test_the_waiting_line_is_on_the_later_race_s_page(self, gw, logged_in_client):
        earlier, later, *_rest = self._two(gw)
        courses.publish_step()
        page = logged_in_client.get(f"/admin/race/{later}").get_data(as_text=True)
        assert "Course not sent to the trackers yet, waiting: ISORA1 still racing in Morning" in page

    def test_an_earlier_race_that_cannot_be_worked_out_holds_nobody_up(self, gw, monkeypatch):
        earlier, later, _c, _l, later_ref = self._two(gw)
        real = courses.race_abandoned

        def broken(race):
            if int(race["id"]) == earlier:
                raise ValueError("bad data")
            return real(race)
        monkeypatch.setattr(courses, "race_abandoned", broken)
        assert courses.publish_step() is True
        assert any(r["path"].split("/")[4] == later_ref for r in _puts(gw))

    def test_a_race_its_trackers_were_taken_from_says_so(self, gw, logged_in_client):
        first = _race(minutes_to_warning=-30, name="First")
        _boat_with("ISORA1", race_id=first)
        first_ref = _publish(gw, first)
        second = _race(minutes_to_warning=60, name="Second")
        _boat_with("ISORA2", "Other", race_id=second)
        race = ro.get_race(second)
        doc, _why, facts = courses.build_document(race)
        reply = gw.numbering.put({"path": f"/club/v1/races/{courses.race_ref(race)}/course", "body": doc})[1]
        reply["groups"][0]["units"][0]["taken_from"] = first_ref
        courses.store_put_reply(courses.race_ref(race), second, doc, courses.document_hash(doc), facts, reply)
        page = logged_in_client.get(f"/admin/race/{first}").get_data(as_text=True)
        assert "Trackers taken by a later race: ISORA2 taken by Second" in page
        assert "Course sent to the trackers at" not in page


class TestARecallIsDecidedWhenItIsLogged:
    def _race(self, gw, client):
        series = _three_class_series()
        first = datetime.now().replace(microsecond=0) - timedelta(minutes=6)
        race_id = _race(series_id=series)
        _set(race_id, start_time=(first - timedelta(minutes=5)).isoformat(timespec="seconds"))
        _enrol(client, "ISORA3")
        for unit, name, irc in (("ISORA1", "One", 1.2), ("ISORA2", "Two", 1.05), ("ISORA3", "Three", 0.9)):
            _boat_with(unit, name, race_id=race_id, irc=irc)
        _serve(gw, race_id, gw.numbering)
        return race_id, first

    def _move_start_2(self, race_id):
        _set(race_id, start_plan_json=json.dumps(
            classconfig.parse_start_plan_text("Start 1, 0, IRC1\nStart 2, 15, IRC2\nStart 3, 10, IRC3")))

    def test_at_the_race_console_before_the_gateway_is_reached(self, gw, client, logged_in_client, csrf_post):
        """General Recall pressed while the gateway was out of reach, and start 2
        set again before the link came back."""
        race_id, first = self._race(gw, client)
        csrf_post(f"/admin/race/{race_id}/event", {"label": "General recall / First Substitute",
                                                   "event_type": "recall", "source": "manual"})
        (kept,) = _rows("race_recalls")
        assert kept["start_index"] == 2
        self._move_start_2(race_id)
        assert courses.publish_step() is True
        starts = {s["group"]: s["start_utc"] for s in _puts(gw)[-1]["body"]["starts"]}
        assert starts["1"] == _utc(first), "the racing start was held"
        assert starts["2"] == _utc(first + timedelta(minutes=15))

    def test_logged_some_other_way_it_goes_by_the_start_horn_logged_before_it(self, gw, client):
        race_id, first = self._race(gw, client)
        second = first + timedelta(minutes=5)
        with ro.get_db() as db:
            # As the start sequence logs the start horn for start 2.
            db.execute("INSERT INTO race_events (race_id, event_time, event_type, label, source, details)"
                       " VALUES (?, ?, 'horn', 'Start 2 - Start signal', 'central-start-sequence', ?)",
                       (race_id, second.isoformat(timespec="seconds"),
                        json.dumps({"event_kind": "horn", "event_sec": 0.0, "start_name": "Start 2",
                                    "start_time": second.isoformat(timespec="seconds")})))
            db.commit()
        ro.log_event(race_id, "recall", "General recall / First Substitute", "manual")
        self._move_start_2(race_id)
        assert courses.publish_step() is True
        starts = {s["group"]: s["start_utc"] for s in _puts(gw)[-1]["body"]["starts"]}
        assert starts["1"] == _utc(first) and starts["2"] == _utc(first + timedelta(minutes=15))

    def test_a_club_with_no_gateway_keeps_nothing(self, client, logged_in_client, csrf_post, monkeypatch):
        _settings()
        race_id = _race(minutes_to_warning=-6)
        monkeypatch.setattr(feed, "get_feed_db", lambda: pytest.fail("opened the gateway's store"))
        csrf_post(f"/admin/race/{race_id}/event", {"label": "General recall / First Substitute",
                                                   "event_type": "recall"})
        assert any(e["event_type"] == "recall" for e in ro.get_events(race_id, limit=None))


class TestTheHornDecidedInTheWrite:
    def test_no_second_horn_when_this_app_s_detection_recorded_it_meanwhile(self, gw, racing, monkeypatch):
        _settings(gateway_api_url=gw.url, gateway_api_token=TOKEN, gps_finish_horn=True)
        sounded = []
        monkeypatch.setattr(track.horn, "fire_horn", lambda *a, **k: sounded.append(1) or {"ok": True})
        real = courses.doubts

        done = []

        def detected_meanwhile(*args, **kwargs):
            if done:
                return real(*args, **kwargs)
            done.append(1)
            with ro.get_db() as db:
                db.execute("UPDATE entries SET status = 'FINISHED', finish_time = ?, finish_source = 'gps-auto'"
                           " WHERE id = ?", (_local(time.time() - 25), racing["entry"]))
                db.commit()
            return real(*args, **kwargs)
        monkeypatch.setattr(courses, "doubts", detected_meanwhile)
        at = time.time() - 20
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        assert (_entry_row(racing["entry"])["finish_source"], _entry_row(racing["entry"])["finish_time"]) == (
            "tracker", _local(at))
        assert sounded == [], "a second horn for one finish"


class TestTheReviewHashesWhatItReads:
    def test_fixes_after_the_working_change_nothing_and_a_mark_moved_does(self, gw, racing, monkeypatch):
        at = time.time() - 600
        calls = []
        real = courses.doubts
        monkeypatch.setattr(courses, "doubts", lambda *a, **k: calls.append(1) or real(*a, **k))
        _set(racing["race_id"], gps_finish_enabled=0)      # judged, nothing written
        _deliver(gw, _claim(racing["ref"], course_id=racing["number"], at=at))
        assert len(calls) == 1

        def fix(t):
            track.insert_positions([{"device_id": "", "unique_id": "ISORA1", "name": "", "lat": 52.88,
                                     "lon": -4.40, "speed_kn": 5.0, "course_deg": 0.0, "fix_time": t}],
                                   accept_late=True)
        fix(at + 300)                                       # sailing home
        courses.review_race(ro.get_race(racing["race_id"]))
        assert len(calls) == 1, "a fix after the working's end re-ran it"
        fix(at + 60)                                        # one the working reads
        courses.review_race(ro.get_race(racing["race_id"]))
        assert len(calls) == 2
        real_marks = track.race_marks
        code = track.course_rounding_sequence(ro.get_race(racing["race_id"]))[0]["code"]

        def moved(race):
            out = {k: dict(v) for k, v in real_marks(race).items()}
            out[code]["lat"] = float(out[code]["lat"]) + 0.001
            return out
        monkeypatch.setattr(track, "race_marks", moved)
        courses.review_race(ro.get_race(racing["race_id"]))
        assert len(calls) == 3, "a mark moved and the reasons were not worked out again"
