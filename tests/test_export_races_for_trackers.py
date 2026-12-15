"""Recorded races written out as a tracker would have been given them.

The club's own trackers claim their own finishes. Whether they would have got
last season's right is found by running the tracker's detection over each
boat's recorded track, on the course it raced; this is the export it runs on.
The course file has to be exactly what the gateway's builder accepts, because
an unknown field there is an error, and the times have to be UTC, because the
app stores the hut's wall clock and a tracker knows nothing of it.
"""
from __future__ import annotations

import importlib.util
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import app as ro
import core.track as track

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "export_races_for_trackers.py"
_spec = importlib.util.spec_from_file_location("export_races_for_trackers", _SCRIPT)
export = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export)

# What the replay tool passes on to the gateway's course builder for each mark
# (docs/REPLAY.md in the tracker's repository); "name" is carried, not used.
MARK_KEYS = {"code", "name", "lat", "lon", "rounding", "radius_m", "gate_reach_m", "wrong_side_m"}


def _boat(name, sail):
    now = datetime.now().isoformat(timespec="seconds")
    with ro.get_db() as db:
        cur = db.execute("INSERT INTO boats (boat_name, sail_no, status, created_at, updated_at)"
                         " VALUES (?, ?, 'ACTIVE', ?, ?)", (name, sail, now, now))
        db.commit()
        return int(cur.lastrowid)


def _race(minutes_ago=60, course_set=1):
    warning = (datetime.now() - timedelta(minutes=minutes_ago)).replace(microsecond=0)
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO races (course_set, name, class_name, course_no, start_time, rating_rule, notes, created_at)"
            " VALUES (?, 'Autumn 3', 'IRC', ?, ?, 'DUAL', '', ?)",
            (course_set, ro.appstate.COURSES[0]["course_no"], warning.isoformat(timespec="seconds"),
             warning.isoformat(timespec="seconds")))
        db.commit()
        return int(cur.lastrowid), warning


def _entry(race_id, boat_id, name, sail, status="RACING", finish=None, source=None):
    with ro.get_db() as db:
        cur = db.execute(
            "INSERT INTO entries (race_id, boat_name, sail_no, boat_id, status, finish_time, finish_source)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)", (race_id, name, sail, boat_id, status, finish, source))
        db.commit()
        return int(cur.lastrowid)


def _sail(unique_id, t0, n, step_s=10, lat=52.87, lon=-4.40):
    track.insert_positions([
        {"device_id": "1", "unique_id": unique_id, "name": "", "lat": lat + 0.0001 * i, "lon": lon,
         "speed_kn": 6.0, "course_deg": 0.0, "fix_time": t0 + i * step_s} for i in range(n)], accept_late=True)


def _exported(client, minutes_ago=60):
    """One race, one tracked boat that finished and one entered that never sailed."""
    race_id, warning = _race(minutes_ago)
    jack = _boat("Jackknife", "GBR8038R")
    track.upsert_tracker("TRK-1", boat_id=jack)
    finish = warning + timedelta(minutes=45)
    entry = _entry(race_id, jack, "Jackknife", "GBR8038R", "FINISHED",
                   finish.isoformat(timespec="seconds"), "manual-now")
    ashore = _entry(race_id, _boat("Ashore", "GBR1"), "Ashore", "GBR1", "DNC")
    _sail("TRK-1", warning.timestamp() - 200, 300)
    doc, reason = export.build_race(ro, track, ro.get_race(race_id))
    assert doc, reason
    boats = {b["id"]: b for b in doc["boats"]}
    return {"race_id": race_id, "warning": warning, "finish": finish, "doc": doc,
            "boat": boats[f"entry-{entry}"], "ashore": boats[f"entry-{ashore}"]}


class TestTimesAreUtc:
    def test_a_wall_clock_time_is_converted_not_relabelled(self):
        """The app stores the hut's local time with no zone. Written out with a
        Z stuck on, every summer race would be an hour out."""
        local = datetime(2026, 8, 8, 9, 25, 0)
        want = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert export.utc_iso(local) == want
        assert export.utc_iso("2026-08-08T09:25:00") == want

    def test_an_epoch_is_utc_already(self):
        assert export.utc_iso(0) == "1970-01-01T00:00:00Z"
        assert export.utc_iso(1.25) == "1970-01-01T00:00:01.250Z"

    def test_nothing_in_nothing_out(self):
        assert export.utc_iso(None) is None and export.utc_iso("") is None
        assert export.utc_iso("not a time") is None


class TestMarkCodesFitATracker:
    def test_a_code_that_fits_is_left_alone(self):
        assert export.short_codes(["1", "Ya", "O", "1"]) == ["1", "Ya", "O", "1"]

    def test_a_long_one_is_cut(self):
        assert export.short_codes(["ODMY"]) == ["ODM"]

    def test_two_marks_are_not_cut_to_the_same_code(self):
        a, b, c = export.short_codes(["ODMY", "ODMZ", "ODM"])
        assert len({a, b, c}) == 3 and c == "ODM"
        assert all(len(x) <= 3 for x in (a, b))

    def test_the_same_mark_twice_keeps_one_code(self):
        codes = export.short_codes(["ODMY", "3", "ODMY"])
        assert codes[0] == codes[2]


class TestTheCourse:
    def test_each_mark_holds_only_what_a_trackers_course_takes(self, client):
        doc = _exported(client)["doc"]
        assert doc["marks"], "a course with no marks"
        for mark in doc["marks"]:
            assert set(mark) <= MARK_KEYS
            assert mark["rounding"] in ("port", "starboard", "via")
            assert len(mark["code"]) <= 3
            assert isinstance(mark["radius_m"], int) and isinstance(mark["gate_reach_m"], int)
        for line in ("start_line", "finish_line"):
            assert set(doc[line]) == {"a", "b"}
            assert len(doc[line]["a"]) == 2 and len(doc[line]["b"]) == 2

    def test_the_start_is_the_gun_not_the_warning_and_in_utc(self, client):
        got = _exported(client)
        gun = got["warning"] + timedelta(minutes=5)
        assert got["doc"]["starts"] == [{"group": "1", "start_utc": export.utc_iso(gun),
                                         "name": got["doc"]["starts"][0]["name"],
                                         "classes": got["doc"]["starts"][0]["classes"]}]
        assert got["doc"]["race_officer"]["first_warning_utc"] == export.utc_iso(got["warning"])
        assert got["doc"]["end_utc"] > got["doc"]["starts"][0]["start_utc"]

    def test_the_last_point_of_the_course_is_the_finish_not_a_mark(self, client):
        """The app's sequence ends at the centre of the finish line. A tracker
        told to round that would wait for ever at a point on the line."""
        got = _exported(client)
        seq = track.course_rounding_sequence(ro.get_race(got["race_id"]))
        assert len(got["doc"]["marks"]) == len(seq) - 1
        assert got["doc"]["race_officer"]["finish_point"] == [seq[-1]["lat"], seq[-1]["lon"]]

    def test_the_finish_line_is_the_one_crossings_are_tested_against(self, client):
        """Each end carried out by its extension, seaward end as "b". The true
        ends go out beside it, so the difference can be seen."""
        got = _exported(client)
        race = ro.get_race(got["race_id"])
        seaward, shore = track.race_finish_line_for_detection(race)
        assert got["doc"]["finish_line"] == {"a": [round(shore[0], 7), round(shore[1], 7)],
                                             "b": [round(seaward[0], 7), round(seaward[1], 7)]}
        true_sea, true_shore = track.race_finish_line_points(race)
        assert got["doc"]["race_officer"]["finish_line"]["seaward"] == [round(true_sea[0], 7), round(true_sea[1], 7)]
        start_sea, start_shore = track.race_start_line_points(race)
        assert got["doc"]["start_line"]["b"] == [round(start_sea[0], 7), round(start_sea[1], 7)], \
            "the start line was extended, or its ends swapped"

    MARKS = [{"code": "A", "lat": 52.0, "lon": -4.0, "side": None, "via": False, "radius_m": None},
             {"code": "B", "lat": 52.0, "lon": -4.0, "side": "starboard", "via": False, "radius_m": 120},
             {"code": "C", "lat": 52.0, "lon": -4.0, "side": "port", "via": True, "radius_m": None},
             {"code": "D", "lat": 52.0, "lon": -4.0, "side": "port", "via": False, "radius_m": 30,
              "accuracy_m": 80}]

    def test_a_mark_with_no_hand_is_not_a_waypoint(self):
        """A tracker counts a waypoint from any distance off. Race Officer
        rounds a mark with no hand by its radius or by coming near and leaving,
        so it is given a gate of no length, which leaves a tracker the same."""
        a, b, c, d = export.course_marks(self.MARKS, 50, 750)
        assert (a["rounding"], a["gate_reach_m"], a["wrong_side_m"]) == ("port", 0, 0)
        assert c["rounding"] == "via" and "wrong_side_m" not in c
        assert [m["radius_m"] for m in (a, b, c, d)] == [50, 120, 50, 30]

    def test_the_short_arm_of_the_gate_is_race_officers_own(self):
        """Left out, a tracker takes it to be the radius. Race Officer never
        lets it fall below how well the mark's position is known."""
        a, b, c, d = export.course_marks(self.MARKS, 50, 750)
        assert b["wrong_side_m"] == 120
        assert d["wrong_side_m"] == 80, "a mark known to 80 m had its side judged at 30"


class TestWhichStartABoatWasIn:
    SCHEDULE = [{"index": 1, "name": "Start 1", "classes": ["IRC1"], "dt": datetime(2026, 8, 8, 10, 0)},
                {"index": 2, "name": "Start 2", "classes": ["IRC2", "YTC"], "dt": datetime(2026, 8, 8, 10, 5)}]

    def test_a_boat_rated_under_two_rules_is_found_by_either(self):
        """Its label is both classes in one, which is in no start's list. It
        used to fall through to the first start whatever it was."""
        assert export.start_for_entry(self.SCHEDULE, "IRC2 / YTC")["index"] == 2
        assert export.start_for_entry(self.SCHEDULE, "IRC1 / YTC")["index"] == 1
        assert export.start_for_entry(self.SCHEDULE, "YTC")["index"] == 2

    def test_a_class_in_no_start_goes_where_the_app_would_put_it(self):
        assert export.start_for_entry(self.SCHEDULE, "Cruisers")["index"] == 1
        assert export.start_for_entry(self.SCHEDULE, None)["index"] == 1


class TestWhatRaceOfficerMakesOfTheSameTrack:
    def test_each_tracked_boat_carries_the_apps_own_unaided_result(self, client):
        """The fair thing to set a tracker's claims against. This boat sails
        north up one meridian and rounds nothing."""
        got = _exported(client)
        unaided = got["boat"]["race_officer_unaided"]
        assert unaided["finished"] is False and unaided["finish_utc"] is None
        assert unaided["marks"] == 0 and unaided["of"] == len(got["doc"]["marks"])
        assert unaided["stopped_at"] == got["doc"]["marks"][0]["name"]
        assert got["ashore"]["race_officer_unaided"] is None

    def test_a_boat_the_race_officer_moved_on_by_hand_says_so(self, client):
        """Then the app's own detection could not carry it round, and a tracker
        that stops at the same mark has not got anything wrong."""
        race_id, warning = _race()
        boat = _boat("Corrected", "G5")
        track.upsert_tracker("TRK-5", boat_id=boat)
        entry = _entry(race_id, boat, "Corrected", "G5", "FINISHED",
                       (warning + timedelta(minutes=40)).isoformat(timespec="seconds"), "gps-auto")
        _sail("TRK-5", warning.timestamp(), 200)
        at = warning.timestamp() + 900
        with ro.get_db() as db:
            db.execute("UPDATE entries SET next_mark_override_idx = 2, next_mark_override_at = ? WHERE id = ?",
                       (at, entry))
            db.commit()
        doc, _ = export.build_race(ro, track, ro.get_race(race_id))
        assert doc["boats"][0]["mark_correction"] == {"next_mark_index": 2, "at_utc": export.utc_iso(at)}
        assert doc["boats"][0]["race_officer_unaided"]["finished"] is False, "the correction leaked into the unaided walk"
        assert any("by hand" in w and "Corrected" in w for w in doc["race_officer"]["warnings"])

    def test_no_correction_is_null(self, client):
        assert _exported(client)["boat"]["mark_correction"] is None


class TestTheStartCannotBeScored:
    def test_each_boat_shows_how_its_track_sits_against_the_time_given(self, client):
        """Race Officer records no start for a boat. The time in the file is
        when the start was due, and this is all there is to check it by."""
        got = _exported(client)
        gun = (got["warning"] + timedelta(minutes=5)).timestamp()
        line = track.race_start_line_points(ro.get_race(got["race_id"]))
        fixes = [{"t": row[0], "lat": row[1], "lon": row[2]} for row in got["boat"]["track"]]
        crossing = export.nearest_line_crossing(fixes, line[0], line[1], gun)
        want = None if crossing is None else round(crossing - gun, 1)
        assert got["boat"]["start_crossing_minus_gun_s"] == want


class TestWhereATrackStops:
    def test_it_runs_past_the_last_recorded_finish(self, client):
        """The replay window ends two minutes after it. A boat that crossed
        later than its time says would have its finish cut off."""
        got = _exported(client)
        ro_block = got["doc"]["race_officer"]
        assert ro_block["tracks_end_utc"] > ro_block["window_utc"][1]
        assert got["doc"]["end_utc"] == ro_block["tracks_end_utc"]

    def test_it_stops_where_the_next_race_begins(self, client):
        """A track is read by boat, so nothing else stops it."""
        race_id, warning = _race(minutes_ago=120)
        boat = _boat("Two Races", "G7")
        track.upsert_tracker("TRK-7", boat_id=boat)
        _entry(race_id, boat, "Two Races", "G7", "FINISHED",
               (warning + timedelta(minutes=30)).isoformat(timespec="seconds"), "manual")
        _sail("TRK-7", warning.timestamp(), 600)                 # 100 minutes of it
        next_warning = warning.timestamp() + 45 * 60
        doc, _ = export.build_race(ro, track, ro.get_race(race_id), next_warning)
        assert max(row[0] for row in doc["boats"][0]["track"]) <= next_warning
        assert doc["race_officer"]["tracks_end_utc"] == export.utc_iso(next_warning)

    def test_a_next_race_started_before_the_last_boat_was_home_costs_no_finish(self, client):
        race_id, warning = _race(minutes_ago=120)
        boat = _boat("Late Home", "G8")
        track.upsert_tracker("TRK-8", boat_id=boat)
        _entry(race_id, boat, "Late Home", "G8", "FINISHED",
               (warning + timedelta(minutes=60)).isoformat(timespec="seconds"), "manual")
        _sail("TRK-8", warning.timestamp(), 600)
        doc, _ = export.build_race(ro, track, ro.get_race(race_id), warning.timestamp() + 20 * 60)
        assert doc["race_officer"]["tracks_end_utc"] == doc["race_officer"]["window_utc"][1]

    def test_the_gap_in_the_track_at_the_finish_is_given(self):
        fixes = [{"t": 0.0}, {"t": 10.0}, {"t": 400.0}]
        assert export.fix_gap_at(fixes, 5.0) == 10.0 and export.fix_gap_at(fixes, 200.0) == 390.0
        assert export.fix_gap_at(fixes, 500.0) is None


class TestTheClockOfThePcItRunsOn:
    def test_a_uk_pc_converts_both_halves_of_the_year(self):
        """Pinned to real values where it can be: computed with the same call
        as the code, this would pass on a PC in any zone."""
        if not export.local_zone_is_uk():
            import pytest
            pytest.skip("this PC is not on UK time, which the export warns about")
        assert export.utc_iso("2026-08-08T09:25:00") == "2026-08-08T08:25:00Z"
        assert export.utc_iso("2026-11-01T10:00:00") == "2026-11-01T10:00:00Z"


class TestTheBoats:
    def test_a_boat_is_listed_whether_or_not_it_was_tracked(self, client):
        ashore = _exported(client)["ashore"]
        assert ashore["track"] == [] and ashore["fixes"] == 0
        assert ashore["status"] == "DNC" and ashore["finish_utc"] is None
        assert ashore["finish_shown_by_track"] is None

    def test_the_recorded_finish_goes_out_in_utc_with_how_it_was_come_by(self, client):
        got = _exported(client)
        assert got["boat"]["finish_utc"] == export.utc_iso(got["finish"])
        assert got["boat"]["finish_how"] == "manual-now" and got["boat"]["group"] == "1"

    def test_the_track_is_the_boats_own_with_times_a_tracker_tool_will_take(self, client):
        """Seconds since 1970: a time with no zone is refused by the replay tool."""
        boat = _exported(client)["boat"]
        assert len(boat["track"]) == boat["fixes"] > 0
        times = [row[0] for row in boat["track"]]
        assert times == sorted(times) and all(isinstance(t, float) for t in times)
        assert abs(times[-1] - time.time()) < 4000
        assert all(len(row) == 5 for row in boat["track"])
        assert boat["usual_interval_s"] == 10 and boat["trackers"] == ["TRK-1"]

    def test_a_track_nowhere_near_the_line_at_the_finish_is_said_not_to_show_it(self, client):
        """A finish no detection could claim from that track: say so, rather
        than have it counted against the tracker. This boat was over the line
        once, half an hour before the time it was given."""
        got = _exported(client)
        apart = got["boat"]["crossing_minus_finish_s"]
        assert apart is None or abs(apart) > export.FINISH_SHOWN_WITHIN_S
        assert got["boat"]["finish_shown_by_track"] is False
        assert export.index_line(got["doc"], "x.json")["finish_shown_by_track"] == 0
        assert any("does not show the recorded finish" in w for w in got["doc"]["race_officer"]["warnings"])

    def test_the_whole_file_is_plain_json(self, client):
        doc = _exported(client)["doc"]
        assert json.loads(json.dumps(doc)) == doc


class TestWhereATrackMeetsTheLine:
    A, B = (52.0, -4.001), (52.0, -3.999)

    def _north(self, t0, lat0=51.999):
        return [{"t": t0 + i * 10.0, "lat": lat0 + 0.0001 * i, "lon": -4.0} for i in range(30)]

    def test_the_crossing_is_timed_between_the_fixes_either_side(self):
        t = export.nearest_line_crossing(self._north(1000.0), self.A, self.B, 0.0)
        assert abs(t - 1100.0) < 0.5

    def test_the_one_nearest_the_recorded_finish_is_taken(self):
        """The same line is crossed at the start."""
        fixes = self._north(1000.0) + [{"t": 5000.0 + i * 10.0, "lat": 52.002 - 0.0001 * i, "lon": -4.0}
                                       for i in range(40)]
        assert abs(export.nearest_line_crossing(fixes, self.A, self.B, 5190.0) - 5200.0) < 0.5
        assert abs(export.nearest_line_crossing(fixes, self.A, self.B, 900.0) - 1100.0) < 0.5

    def test_passing_beyond_the_end_is_not_a_crossing(self):
        wide = [{"t": f["t"], "lat": f["lat"], "lon": -3.99} for f in self._north(1000.0)]
        assert export.nearest_line_crossing(wide, self.A, self.B, 0.0) is None


class TestWhatIsLeftOut:
    def test_a_race_with_no_course_set(self, client):
        race_id, warning = _race(course_set=0)
        doc, reason = export.build_race(ro, track, ro.get_race(race_id))
        assert doc is None and "no course" in reason

    def test_a_race_nobody_was_tracked_in(self, client):
        race_id, warning = _race()
        _entry(race_id, _boat("Untracked", "G9"), "Untracked", "G9")
        doc, reason = export.build_race(ro, track, ro.get_race(race_id))
        assert doc is None and "no boat has a recorded track" in reason
