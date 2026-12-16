"""Trackers that report through the club's own gateway, not through Traccar.

The gateway pushes to the same endpoint Traccar's forwarder does, under a token
of its own. That token sits on a server the club does not run, so what arrives
under it is held to tighter rules than the relay's: only trackers enrolled as
gateway trackers are stored, a fix with no readable time is refused rather than
called "now", and a push of old fixes is stored without looking for finishes in
the request.

A new tracker also has to be tried beside a proven one before it is trusted,
and a boat carries one tracker. So a trial tracker is named on the entry and
compared, and reaches nothing else.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import pytest

import app as ro
import core.track as track
from core.horn import hardware_config, save_hardware_config

RELAY = "relay-token"
GATEWAY = "gateway-token"
URL = "/api/track/ingest"


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _fix(unique_id="ISORA1", *, lat=52.88, lon=-4.40, ts=None, name="Unit 1", fix_time="set"):
    position = {"deviceId": 1, "protocol": "isora", "valid": True,
                "latitude": lat, "longitude": lon, "speed": 6.0, "course": 270.0,
                "attributes": {"batteryLevel": 80}}
    if fix_time == "set":
        position["fixTime"] = _iso(time.time() if ts is None else ts)
    elif fix_time is not None:
        position["fixTime"] = fix_time
    return {"position": position, "device": {"id": 1, "uniqueId": unique_id, "name": name}}


def _settings(**values):
    save_hardware_config({**hardware_config(), "track_enabled": True, "track_ingest_secret": RELAY,
                          "track_gateway_ingest_secret": GATEWAY, "traccar_base_url": "",
                          "traccar_token": "", "track_sim_enabled": False, **values})


def _push(client, payload, token=GATEWAY):
    return client.post(URL, json=payload, headers={"X-RO-Track-Token": token})


def _boat(name="Mojito", sail="GBR4822R"):
    now = datetime.now().isoformat(timespec="seconds")
    with ro.get_db() as db:
        cur = db.execute("INSERT INTO boats (boat_name, sail_no, status, created_at, updated_at)"
                         " VALUES (?, ?, 'ACTIVE', ?, ?)", (name, sail, now, now))
        db.commit()
        return int(cur.lastrowid)


def _enrol(client, unique_id="ISORA1", boat_id=None):
    """Heard once, then added: the only way a gateway tracker is enrolled."""
    _push(client, _fix(unique_id))
    ok, message = track.add_gateway_tracker(unique_id, boat_id=boat_id)
    assert ok, message


def _stored(unique_id):
    track.init_track_db()
    with track.get_track_db() as db:
        return [dict(r) for r in db.execute(
            "SELECT * FROM track_positions WHERE unique_id = ? ORDER BY fix_time", (unique_id,))]


@pytest.fixture(autouse=True)
def forget_what_was_heard():
    track._GATEWAY_SEEN_WRITTEN.clear()
    yield
    track._GATEWAY_SEEN_WRITTEN.clear()


class TestTheGatewayHasATokenOfItsOwn:
    def test_either_token_opens_the_endpoint(self, client):
        _settings()
        assert _push(client, _fix(), RELAY).status_code == 200
        assert _push(client, _fix(), GATEWAY).status_code == 200
        assert _push(client, _fix(), "neither").status_code == 401

    def test_the_gateway_token_alone_opens_it(self, client):
        """A club with a gateway and no relay has no relay token to set."""
        _settings(track_ingest_secret="")
        assert _push(client, _fix()).status_code == 200
        assert _push(client, _fix(), "").status_code == 401

    def test_closed_with_neither(self, client):
        _settings(track_ingest_secret="", track_gateway_ingest_secret="")
        assert _push(client, _fix()).status_code == 503

    def test_an_empty_token_never_matches_an_unset_one(self, client):
        _settings(track_gateway_ingest_secret="")
        assert _push(client, _fix(), "").status_code == 401

    def test_the_same_value_in_both_is_the_relays(self, client):
        """Then nothing tells the two pushers apart, and the looser rules apply.
        Settings says so rather than leaving it to be discovered."""
        _settings(track_gateway_ingest_secret=RELAY)
        assert _push(client, _fix("ANY-BOAT"), RELAY).get_json()["stored"] == 1
        assert "token of its own" in track.track_runtime_status()["gateway_text"]

    def test_the_token_is_a_secret_setting(self):
        from core import activitylog
        assert activitylog.is_secret_setting("track_gateway_ingest_secret")


class TestOnlyEnrolledTrackersAreStored:
    def test_an_unknown_tracker_is_heard_and_not_stored(self, client):
        _settings()
        body = _push(client, _fix("ISORA9")).get_json()
        assert body["ok"] and body["stored"] == 0 and body["ignored"] == 1
        # Counted as received all the same. The gateway compares this with what
        # it sent, and warned on every push while it read 0 (found running the
        # two together, 15 December 2026).
        assert body["received"] == 1
        assert _stored("ISORA9") == []
        assert [d["unique_id"] for d in track.unregistered_gateway_trackers()] == ["ISORA9"]

    def test_the_relay_token_still_stores_anything(self, client):
        """Unchanged: Traccar forwards devices this app has not adopted yet, and
        the Trackers page reads their battery from those fixes."""
        _settings()
        assert _push(client, _fix("NEW-ONE"), RELAY).get_json()["stored"] == 1

    def test_the_gateway_cannot_write_a_traccar_trackers_track(self, client):
        """The point of the second token. This boat's tracker came through
        Traccar, and a gateway naming its id must not move the boat."""
        _settings()
        boat = _boat()
        track.upsert_tracker("864864070498856", label="GL521", boat_id=boat)
        body = _push(client, _fix("864864070498856", lat=10.0, lon=10.0)).get_json()
        assert body["stored"] == 0 and body["ignored"] == 1
        assert _stored("864864070498856") == []

    def test_an_enrolled_tracker_is_stored_as_an_isora_fix(self, client):
        _settings()
        _enrol(client)
        payload = _fix(ts=time.time() - 5)
        payload["position"]["protocol"] = "osmand"     # whatever it claims
        assert _push(client, payload).get_json()["stored"] == 1
        rows = _stored("ISORA1")
        assert len(rows) == 1 and rows[0]["protocol"] == "isora" and rows[0]["battery_pct"] == 80

    def test_a_mixed_batch_keeps_only_the_enrolled(self, client):
        _settings()
        _enrol(client)
        now = time.time()
        body = _push(client, [_fix("ISORA1", ts=now - 2), _fix("ISORA2", ts=now - 2)]).get_json()
        assert (body["received"], body["stored"], body["ignored"]) == (2, 1, 1)

    def test_an_inactive_tracker_is_not_enrolled(self, client):
        _settings()
        _enrol(client)
        with ro.get_db() as db:
            db.execute("UPDATE trackers SET active = 0 WHERE unique_id = 'ISORA1'")
            db.commit()
        assert _push(client, _fix(ts=time.time() - 1)).get_json()["stored"] == 0


class TestEnrolment:
    def test_only_a_tracker_that_has_been_heard_can_be_added(self, client):
        _settings()
        ok, message = track.add_gateway_tracker("NEVER-HEARD")
        assert not ok and "has not sent anything" in message

    def test_adding_it_needs_no_traccar(self, client, monkeypatch):
        _settings()
        monkeypatch.setattr(track, "_traccar_request", lambda *a, **k: pytest.fail("asked Traccar"))
        boat = _boat()
        _enrol(client, boat_id=boat)
        row = {t["unique_id"]: t for t in track.list_trackers()}["ISORA1"]
        assert row["source"] == "gateway" and row["boat_id"] == boat and row["label"] == "Unit 1"
        assert track.unregistered_gateway_trackers() == []

    def test_existing_trackers_are_traccars(self, client):
        track.upsert_tracker("864864070498856")
        assert track.list_trackers()[0]["source"] == "traccar"
        assert track.gateway_tracker_ids() == set()

    def test_one_set_up_through_traccar_is_moved_and_keeps_its_boat(self, client):
        """The club's first units are in this state: the gateway used to feed
        Traccar, and they were adopted from there."""
        _settings()
        boat = _boat()
        track.upsert_tracker("ISORA1", label="Prototype 1", boat_id=boat, traccar_device_id="12")
        _push(client, _fix("ISORA1"))
        offered = track.unregistered_gateway_trackers()
        assert offered[0]["via_traccar"] and offered[0]["boat_id"] == boat
        ok, message = track.add_gateway_tracker("ISORA1")
        assert ok and "through Traccar" in message
        row = track.list_trackers()[0]
        assert (row["source"], row["boat_id"], row["label"]) == ("gateway", boat, "Prototype 1")

    def test_it_cannot_be_added_twice(self, client):
        _settings()
        _enrol(client)
        assert not track.add_gateway_tracker("ISORA1")[0]

    def test_the_model_reads_isora_before_its_first_stored_fix(self, client):
        _settings()
        _enrol(client)
        assert _stored("ISORA1") == []
        assert track.tracker_models_by_unique_id(["ISORA1"])["ISORA1"] == "ISORA tracker"

    def test_a_tracker_heard_every_second_is_written_once_a_minute(self, client):
        _settings()
        _push(client, _fix("ISORA7", name="first"))
        _push(client, _fix("ISORA7", name="second"))
        assert track.unregistered_gateway_trackers()[0]["name"] == "first"

    def test_the_list_of_strangers_is_bounded(self, client, monkeypatch):
        _settings()
        monkeypatch.setattr(track, "GATEWAY_SEEN_MAX", 3)
        _push(client, [_fix(f"X{i}") for i in range(6)])
        assert len(track.unregistered_gateway_trackers()) == 3

    def test_the_page_offers_it_and_adds_it(self, logged_in_client, csrf_post):
        _settings()
        _push(logged_in_client, _fix("ISORA4", name="Unit 4"))
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "Trackers heard through the gateway" in page and "ISORA4" in page
        resp = csrf_post("/trackers/add-gateway", {"unique_id": "ISORA4", "label": "Unit 4"})
        assert resp.status_code == 302
        assert "ISORA4" in track.gateway_tracker_ids()
        assert "Trackers heard through the gateway" not in logged_in_client.get("/trackers").get_data(as_text=True)

    def test_a_gateway_tracker_is_not_offered_traccar_commands(self, logged_in_client):
        """The console sends through Traccar, which does not know it. Seen on
        the page when the two were first run together (15 December 2026)."""
        _settings()
        track.upsert_tracker("864864070498856", label="GL521")
        _enrol(logged_in_client, "ISORA1")
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        import re
        offered = re.findall(r'tracker-command-open"\s+data-uid="([^"]+)"', page)
        assert offered == ["864864070498856"]

    def test_a_club_with_no_gateway_sees_nothing_new(self, logged_in_client):
        assert "heard through the gateway" not in logged_in_client.get("/trackers").get_data(as_text=True)


class TestAFixWithNoTime:
    def test_the_gateway_s_is_refused(self, client):
        """A backlog is hours old. One fix stamped "now" would be the boat's
        newest position, in the wrong place."""
        _settings()
        _enrol(client)
        for bad in (None, "not a time", ""):
            body = _push(client, _fix(fix_time=bad)).get_json()
            assert body["ok"] and body["stored"] == 0
        assert _stored("ISORA1") == []

    def test_the_relay_s_is_still_called_now(self, client):
        _settings()
        assert _push(client, _fix("TRACCAR-1", fix_time=None), RELAY).get_json()["stored"] == 1
        assert abs(_stored("TRACCAR-1")[0]["fix_time"] - time.time()) < 5


class TestALateBatch:
    def _count_detection(self, monkeypatch):
        calls = []
        monkeypatch.setattr(track, "run_finish_detection",
                            lambda only_devices=None: calls.append(only_devices) or 0)
        return calls

    def test_old_fixes_are_stored_without_looking_for_finishes(self, client, monkeypatch):
        _settings()
        _enrol(client)
        calls = self._count_detection(monkeypatch)
        start = time.time() - 4 * 3600
        body = _push(client, [_fix(ts=start + i) for i in range(300)]).get_json()
        assert body["stored"] == 300 and body["deferred"] is True
        assert calls == [], "a backlog walked every race inside the request"

    def test_a_live_fix_is_looked_at_at_once(self, client, monkeypatch):
        """The horn sounds on the fix that crossed the line."""
        _settings()
        _enrol(client)
        calls = self._count_detection(monkeypatch)
        body = _push(client, _fix(ts=time.time() - 2)).get_json()
        assert body["deferred"] is False and calls == [{"ISORA1"}]

    def test_a_batch_ending_in_a_live_fix_is_looked_at(self, client, monkeypatch):
        """A tracker back in signal at the line sends its saved fixes with the
        live one. Judged by the newest fix, not by the oldest."""
        _settings()
        _enrol(client)
        calls = self._count_detection(monkeypatch)
        now = time.time()
        body = _push(client, [_fix(ts=now - 3000), _fix(ts=now - 2)]).get_json()
        assert body["stored"] == 2 and body["deferred"] is False and len(calls) == 1

    def test_with_tracking_off_nothing_else_would_look_so_it_does(self, client, monkeypatch):
        _settings(track_enabled=False)
        calls = self._count_detection(monkeypatch)
        body = _push(client, _fix("OLD", ts=time.time() - 3600), RELAY).get_json()
        assert body["deferred"] is False and len(calls) == 1

    def test_late_fixes_behind_the_newest_are_all_kept(self, client):
        _settings()
        _enrol(client)
        now = time.time()
        _push(client, _fix(ts=now - 1))
        body = _push(client, [_fix(ts=now - 600 + i) for i in range(50)]).get_json()
        assert body["stored"] == 50
        assert _push(client, [_fix(ts=now - 600 + i) for i in range(50)]).get_json()["stored"] == 0


class TestTheWorkerRunsWithoutTraccar:
    def test_a_token_alone_makes_tracking_active(self, client):
        _settings(track_ingest_secret="")
        assert track.track_active()
        _settings(track_ingest_secret="", track_gateway_ingest_secret="")
        assert not track.track_active()
        _settings(track_enabled=False)
        assert not track.track_active()

    def test_traccar_is_not_asked_about_a_gateway_tracker(self, client, monkeypatch):
        """It has never heard of one. On satellite a tracker is quiet for ten
        minutes at a time, and each poll in that time asked for the device list."""
        _settings(traccar_base_url="https://traccar.example", traccar_token="t")
        _enrol(client, boat_id=_boat())
        _push(client, _fix(ts=time.time() - 200))
        monkeypatch.setattr(track, "traccar_list_devices", lambda *a, **k: pytest.fail("asked Traccar"))
        assert track.backfill_positions() == (0, None)

    def test_the_status_counts_what_was_pushed(self, client):
        _settings()
        _enrol(client)
        _push(client, _fix(ts=time.time() - 3))
        status = track._build_status(track.pushed_positions_for_status(), None, "push", track.track_config())
        assert status["reporting"] == 1 and "1 of 1" in status["message"]


class TestATrialTracker:
    def _race(self, minutes_ago=30):
        start = (datetime.now() - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
        boat = _boat("Jackknife", "GBR8038R")
        with ro.get_db() as db:
            cur = db.execute(
                "INSERT INTO races (course_set, name, class_name, course_no, start_time, rating_rule, notes, created_at)"
                " VALUES ('', 'Trial', '', 1, ?, 'IRC_TCC', '', ?)", (start, start))
            race_id = int(cur.lastrowid)
            cur = db.execute("INSERT INTO entries (race_id, boat_name, sail_no, boat_id, status)"
                             " VALUES (?, 'Jackknife', 'GBR8038R', ?, 'RACING')", (race_id, boat))
            db.commit()
            return race_id, int(cur.lastrowid), boat

    def _sail(self, unique_id, t0, n, step_s, offset_deg=0.0):
        """North at about 6 kn, one fix every ``step_s``."""
        track.insert_positions([
            {"device_id": "1", "unique_id": unique_id, "name": "", "lon": -4.40 + offset_deg,
             "lat": 52.80 + 0.0000278 * (i * step_s), "speed_kn": 6.0, "course_deg": 0.0,
             "fix_time": t0 + i * step_s} for i in range(n)], accept_late=True)

    def test_it_must_be_set_up_and_on_no_boat(self, client):
        race_id, entry_id, boat = self._race()
        assert not track.set_entry_trial_tracker(race_id, entry_id, "NOT-SET-UP")[0]
        track.upsert_tracker("ON-A-BOAT", boat_id=_boat("Other", "G1"))
        ok, message = track.set_entry_trial_tracker(race_id, entry_id, "ON-A-BOAT")
        assert not ok and "assigned to a boat" in message
        track.upsert_tracker("FREE")
        assert track.set_entry_trial_tracker(race_id, entry_id, "FREE")[0]
        assert not track.set_entry_trial_tracker(race_id + 99, entry_id, "FREE")[0]

    def test_its_fixes_belong_to_no_boat(self, client):
        """So nothing that reads the boat's track can see them: not the chart,
        not the leaderboard, not finish detection."""
        race_id, entry_id, boat = self._race()
        track.upsert_tracker("OWN", boat_id=boat)
        track.upsert_tracker("TRIAL")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        t0 = time.time() - 600
        self._sail("OWN", t0, 20, 10)
        self._sail("TRIAL", t0, 100, 1, offset_deg=1.0)       # 67 km away: it would show
        assert all(r["boat_id"] is None for r in _stored("TRIAL"))
        assert len(track.positions_for_boat_since(boat, 0)) == 20
        entry = ro.get_entries(race_id)[0]
        assert track.effective_tracker_for_entry(entry) == "OWN"
        assert abs(track.latest_position_for_entry(entry)["lon"] - -4.40) < 1e-9

    def test_the_boat_keeps_its_own_tracker(self, client):
        race_id, entry_id, boat = self._race()
        track.upsert_tracker("OWN", boat_id=boat)
        track.upsert_tracker("TRIAL")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        assert track.tracker_for_boat(boat) == "OWN"

    def test_one_tracker_is_aboard_one_boat(self, client):
        race_id, entry_id, boat = self._race()
        with ro.get_db() as db:
            cur = db.execute("INSERT INTO entries (race_id, boat_name, sail_no, boat_id, status)"
                             " VALUES (?, 'Second', 'G2', ?, 'RACING')", (race_id, _boat("Second", "G2")))
            db.commit()
            second = int(cur.lastrowid)
        track.upsert_tracker("TRIAL")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        track.set_entry_trial_tracker(race_id, second, "TRIAL")
        trials = {e["id"]: e["trial_tracker_unique_id"] for e in ro.get_entries(race_id)}
        assert trials == {entry_id: None, second: "TRIAL"}

    def test_two_trackers_in_one_place_compare_as_together(self, client):
        race_id, entry_id, boat = self._race()
        track.upsert_tracker("OWN", boat_id=boat)
        track.upsert_tracker("TRIAL")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        t0 = time.time() - 900
        self._sail("OWN", t0, 60, 10)
        self._sail("TRIAL", t0, 590, 1)
        row = track.trial_tracker_comparison(ro.get_race(race_id))["rows"][0]
        assert row["own"]["fixes"] == 60 and row["trial"]["fixes"] == 590
        assert row["own"]["interval_s"] == 10 and row["trial"]["interval_s"] == 1
        assert row["separation"]["compared"] == 590 and row["separation"]["max_m"] < 1.0

    def test_a_tracker_twenty_metres_off_reads_twenty_metres(self, client):
        race_id, entry_id, boat = self._race()
        track.upsert_tracker("OWN", boat_id=boat)
        track.upsert_tracker("TRIAL")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        t0 = time.time() - 900
        self._sail("OWN", t0, 60, 10)
        self._sail("TRIAL", t0, 590, 1, offset_deg=0.0002975)   # 20 m of longitude at 52.8 N
        apart = track.trial_tracker_comparison(ro.get_race(race_id))["rows"][0]["separation"]
        assert 19.0 < apart["median_m"] < 21.0 and 19.0 < apart["p95_m"] < 21.0

    def test_a_silence_in_the_boats_own_track_is_not_charged_to_the_trial(self):
        """Across a long gap the boat may have tacked; the straight line between
        the fixes either side says nothing about where it was."""
        own = [{"t": 0.0, "lat": 52.0, "lon": -4.0}, {"t": 10.0, "lat": 52.0, "lon": -4.0},
               {"t": 500.0, "lat": 52.0, "lon": -4.0}]
        trial = [{"t": 5.0, "lat": 52.0, "lon": -4.0}, {"t": 250.0, "lat": 52.1, "lon": -4.0},
                 {"t": 600.0, "lat": 52.0, "lon": -4.0}]
        assert track.track_separation_m(own, trial) == [0.0]

    def test_the_page_sets_one_and_shows_the_comparison(self, logged_in_client, csrf_post):
        race_id, entry_id, boat = self._race()
        track.upsert_tracker("OWN", boat_id=boat)
        track.upsert_tracker("TRIAL", label="Prototype")
        resp = csrf_post(f"/race/{race_id}/tracker-trial", {"entry_id": entry_id, "unique_id": "TRIAL"})
        assert resp.status_code == 302
        t0 = time.time() - 900
        self._sail("OWN", t0, 60, 10)
        self._sail("TRIAL", t0, 590, 1)
        page = logged_in_client.get(f"/admin/race/{race_id}/tracker-trial").get_data(as_text=True)
        assert "Jackknife" in page and "Prototype" in page and ">590<" in page
        csrf_post(f"/race/{race_id}/tracker-trial", {"entry_id": entry_id, "unique_id": ""})
        assert ro.get_entries(race_id)[0]["trial_tracker_unique_id"] is None


class TestWhatAStrangersServerMightSend:
    """The gateway's token is held on a server the club does not run. None of
    this may answer a push with a 500, because a 500 is sent again."""

    def _raw(self, client, text):
        return client.post(URL, data=text, content_type="application/json",
                           headers={"X-RO-Track-Token": GATEWAY})

    def test_a_time_windows_cannot_convert_is_unreadable_not_fatal(self, client):
        _settings()
        _enrol(client)
        for when in ("1960-01-01T00:00:00", "0001-01-01T00:00:00", "9999-12-31T23:59:59"):
            resp = _push(client, [_fix(fix_time=when), _fix(ts=time.time() - 1)])
            assert resp.status_code == 200, when
        assert len(_stored("ISORA1")) == 1

    def test_a_position_that_is_not_a_place_is_skipped(self, client):
        _settings()
        _enrol(client)
        good = '{"position": {"fixTime": "%s", "latitude": 52.8, "longitude": -4.4}, "device": {"uniqueId": "ISORA1"}}' % _iso(time.time() - 1)
        for lat in ("NaN", "Infinity", "1e999", "91"):
            bad = good.replace("52.8", lat)
            assert self._raw(client, "[" + bad + "]").status_code == 200, lat
        assert _stored("ISORA1") == []
        assert self._raw(client, "[" + good + "]").get_json()["stored"] == 1

    def test_one_fix_from_the_future_does_not_make_a_backlog_live(self, client, monkeypatch):
        _settings()
        _enrol(client)
        calls = []
        monkeypatch.setattr(track, "run_finish_detection", lambda only_devices=None: calls.append(1) or 0)
        start = time.time() - 4 * 3600
        batch = [_fix(ts=start + i) for i in range(50)] + [_fix(ts=time.time() + 10 * 365 * 86400)]
        body = _push(client, batch).get_json()
        assert body["stored"] == 50 and body["deferred"] is True and calls == []

    def test_an_id_too_long_to_keep_whole_is_not_kept_cut(self, client):
        """Enrolled under a shortened id it would never match its own pushes."""
        _settings()
        _push(client, _fix("X" * 65))
        assert track.unregistered_gateway_trackers() == []

    def test_a_full_list_makes_room_for_the_next_tracker(self, client, monkeypatch):
        _settings()
        monkeypatch.setattr(track, "GATEWAY_SEEN_MAX", 3)
        _push(client, [_fix(f"STRANGER{i}") for i in range(5)])
        track._GATEWAY_SEEN_WRITTEN.clear()
        _push(client, _fix("OURS"))
        ids = [d["unique_id"] for d in track.unregistered_gateway_trackers()]
        assert "OURS" in ids and len(ids) == 3
        assert track.add_gateway_tracker("OURS")[0]

    def test_gateway_fixes_do_not_vouch_for_the_relay(self, client):
        """Settings says whether Traccar's forwarder is pushing. A relay that
        has gone quiet must still read as quiet beside a busy gateway."""
        _settings()
        _enrol(client)
        with track.TRACK_MONITOR_LOCK:
            track.TRACK_MONITOR_STATE.pop("forward_count", None)
            track.TRACK_MONITOR_STATE.pop("last_forward_at", None)
            track.TRACK_MONITOR_STATE.pop("gateway_count", None)
        _push(client, _fix(ts=time.time() - 1))
        status = track.track_runtime_status()
        assert status["forward_count"] == 0 and "no fix has arrived" in status["push_text"]
        assert "1 fix stored" in status["gateway_text"]


class TestATrialIsJudgedFairly:
    race = TestATrialTracker._race
    sail = TestATrialTracker._sail

    def test_an_entrys_own_tracker_cannot_be_its_trial(self, client):
        race_id, entry_id, boat = self.race()
        track.upsert_tracker("LOANER")
        with ro.get_db() as db:
            db.execute("UPDATE entries SET tracker_unique_id = 'LOANER' WHERE id = ?", (entry_id,))
            db.commit()
        ok, message = track.set_entry_trial_tracker(race_id, entry_id, "LOANER")
        assert not ok and "nothing to compare" in message
        assert track.trial_tracker_candidates(race_id) == []
        assert [t["unique_id"] for t in track.trial_tracker_candidates()] == ["LOANER"]

    def test_a_tracker_that_died_shows_the_silence(self, client):
        race_id, entry_id, boat = self.race(minutes_ago=60)
        track.upsert_tracker("OWN", boat_id=boat)
        track.upsert_tracker("TRIAL")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        t0 = time.time() - 3000
        self.sail("OWN", t0, 30, 10)            # five minutes, then nothing
        self.sail("TRIAL", t0, 290, 10)         # still going
        row = track.trial_tracker_comparison(ro.get_race(race_id))["rows"][0]
        assert row["trial"]["fixes"] == 290, "the trial was cut off where the boat's own stopped"
        assert row["own"]["longest_gap_s"] > 2000 and row["trial"]["longest_gap_s"] < 1000

    def test_a_hole_is_filled_for_the_trial_as_for_the_boats_own(self, client, monkeypatch):
        """Back-fill was for trackers on a boat. A trial is on none, and would
        be marked down for an outage of this app."""
        _settings(traccar_base_url="https://traccar.example", traccar_token="t")
        race_id, entry_id, boat = self.race()
        track.upsert_tracker("TRIAL", traccar_device_id="5")
        track.set_entry_trial_tracker(race_id, entry_id, "TRIAL")
        now = time.time()
        self.sail("TRIAL", now - 900, 1, 1)
        monkeypatch.setattr(track, "traccar_list_devices", lambda *a, **k: [{"uniqueId": "TRIAL", "id": 5}])
        monkeypatch.setattr(track, "_traccar_get", lambda cfg, path, timeout=4.0: [
            {"deviceId": 5, "latitude": 52.81, "longitude": -4.40, "fixTime": _iso(now - 600 + i * 10)}
            for i in range(20)])
        filled, error = track.backfill_positions()
        assert error is None and filled == 20
        assert all(r["boat_id"] is None for r in _stored("TRIAL"))


class TestTheSettingsSayWhichTrackersEachPartIsFor:
    """GPS tracking is in three parts: what applies to every tracker, the
    bought trackers through Traccar, and the club's own through their gateway
    (asked for by the owner, 16 December 2026)."""

    def _part(self, page, part_id):
        start = page.index(f'id="{part_id}"')
        end = page.find("</section>", start)
        return page[start:end]

    def test_each_setting_is_in_its_own_part(self, logged_in_client):
        page = logged_in_client.get("/admin/settings").get_data(as_text=True)
        common = self._part(page, "gps-tracking-common")
        traccar = self._part(page, "gps-tracking-traccar")
        gateway = self._part(page, "gps-tracking-gateway")
        for name in ("track_enabled", "track_sim_enabled", "gps_finish_horn", "track_retention_days",
                     "track_rounding_radius_m", "track_gate_reach_m"):
            assert f'name="{name}"' in common, name
        for name in ("traccar_base_url", "traccar_token", "track_poll_seconds", "track_ingest_secret",
                     "track_race_poll_enabled"):
            assert f'name="{name}"' in traccar, name
        for name in ("gateway_api_url", "gateway_api_token", "gateway_tracking_window_h",
                     "track_gateway_ingest_secret"):
            assert f'name="{name}"' in gateway, name
        assert "Bought trackers (Traccar)" in traccar
        assert "The club's own trackers (tracker gateway)" in gateway

    def test_the_gateway_push_line_is_not_mistaken_for_the_feed(self, client):
        _settings()
        assert track.track_runtime_status()["gateway_text"].startswith("Gateway push:")
