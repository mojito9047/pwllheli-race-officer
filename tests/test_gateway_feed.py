"""The feed from the tracker gateway: what the club's own trackers say and claim.

The gateway pushes positions here and nothing else. A tracker's battery, its
mode, and its own claims of a start, a mark and a finish stay on the gateway
unless this app asks for them, and it has to be this app that asks: the hut is
behind an outbound-only link. core.gatewayfeed is the asking side of the club
API, slice 1. The contract is the tracker repository's docs/CLUB-API.md.

Everything here runs against a fake gateway on 127.0.0.1 that remembers what it
was asked. It serves two sets of replies. One is the gateway's own: the example
files copied from the tracker repository into tests/fixtures/club_api/, which a
test over there keeps equal in shape to what the real gateway answers. The other
is scripted here, for what the real examples do not show: a restored gateway, a
gateway at fault, fields from later slices. The worker's steps are taken one at
a time through the functions the worker itself calls, so no test starts the
thread or sleeps.

Nothing in this slice records a finish. Claims are stored and shown.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import urllib.parse
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import app as ro
import core.gatewayfeed as feed
import core.track as track
from core import appstate
from core.horn import hardware_config, save_hardware_config

TOKEN = "club-feed-token"
PUSH_TOKEN = "gateway-push-token"
EPOCH = "9f2c41d07a6e"

FIXTURES = Path(__file__).parent / "fixtures" / "club_api"


def _real(name):
    """One of the gateway's own example replies, less its ``now_utc``, which
    the fake stamps afresh as the gateway does."""
    body = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body.pop("now_utc", None)
    return body


# The examples of the proposal (plans/gateway-club-api-contract.md, sections 2
# to 5), as written there. They carry fields the built gateway leaves null
# until a later slice (race_ref, group, start_signalled_utc), which the client
# must already keep.
HELLO = {"contract": "1.0", "epoch": EPOCH,
         "club": {"id": "pwllheli", "name": "Pwllheli Sailing Club"}, "installation_bound": True,
         "items": ["claim", "status", "charger"], "commands": [], "course_numbers_left": 61200,
         "limits": {"calls_per_min": 120, "feed_wait_max_s": 25, "feed_batch_max": 500, "feed_kept_days": 30,
                    "identify_max_s": 600, "command_expiry_max_s": 3600, "start_ahead_max_s": 172800,
                    "marks_max": 32, "code_len_max": 3, "groups_max": 6}}
FLEET_UNIT = {"id": "ISORA1", "name": "ISORA 1",
              "heard": {"age_s": 12, "link": "cell"},
              "state": {"mode": "race", "battery_pct": 87, "battery_mv": 4012, "gps_fix": True, "rsrp_dbm": -97,
                        "lte_mode": 7, "plmn": 23415, "age_s": 12},
              "status": {"firmware": "0.10", "unsent": 0, "next_mark": 3,
                         "course_held": {"course_id": 413, "revision": 1, "race_ref": "race-52", "group": "1"},
                         "age_s": 340},
              "course_wanted": {"course_id": 413, "revision": 1, "race_ref": "race-52", "group": "1",
                                "since_age_s": 5400},
              "charger": {"on": False, "charging": False, "changed_age_s": 18000},
              "last_fix": {"t_utc": "2027-04-10T10:02:29Z", "lat": 52.8801234, "lon": -4.3905678, "age_s": 14},
              "identify": {"on": False, "until_utc": None}}
CLAIM = {"seq": 5160, "type": "claim", "claim_id": 3312, "unit": "ISORA1", "kind": 3, "kind_name": "finish",
         "method": 0, "method_name": "line", "mark_index": 0, "mark_code": None, "mark_dist_m": None,
         "course_id": 413, "revision": 1, "race_ref": "race-52", "group": "1",
         "t_utc": "2027-04-10T12:41:07.482Z", "lat": 52.8853312, "lon": -4.4012207, "sog_kn": 6.1,
         "cog_deg": 312.2, "seg_gap_ms": None, "start_utc": "2027-04-10T10:05:00Z",
         "start_signalled_utc": "2027-04-10T10:05:00.310Z", "link": "cell",
         "received_utc": "2027-04-10T12:41:09Z", "conflicts_with": []}
STATUS = {"seq": 5141, "type": "status", "unit": "ISORA1", "full": True, "t_utc": "2027-04-10T10:02:30Z",
          "received_utc": "2027-04-10T10:02:31Z", "link": "cell", "mode": "race", "battery_pct": 87,
          "battery_mv": 4012, "gps_fix": True, "firmware": "0.10", "rsrp_dbm": -97, "lte_mode": 7, "plmn": 23415,
          "unsent": 6, "course_held": {"course_id": 413, "revision": 1}, "next_mark": 3,
          "charger": {"on": False, "charging": False}}
CHARGER = {"seq": 5142, "type": "charger", "unit": "ISORA2", "id": 77, "on": True,
           "changed_utc": "2027-04-10T17:20:11Z", "off_for_s": 41.3, "charging": True, "battery_pct": 64,
           "missed": 0, "received_utc": "2027-04-10T17:20:12Z"}
COURSE_TAKEN = {"seq": 5150, "type": "course_taken", "unit": "ISORA1", "course_id": 413, "revision": 1,
                "race_ref": "race-52", "group": "1", "taken_utc": "2027-04-10T10:31:00Z", "seen_in": "status",
                "link": "cell", "received_utc": "2027-04-10T10:31:02Z"}
IDENTIFY = {"id": "ISORA1", "on": True, "until_utc": "2027-04-10T09:07:00Z", "heard_age_s": 12, "link": "cell",
            "expect_within_s": 300}
CURSOR = "9f2c41d07a6e.5160.c41a"


def _error(code, message="", **more):
    return {"error": {"code": code, "message": message or code, "fields": []}, **more}


class FakeGateway:
    """A stand-in for the gateway's club API, on 127.0.0.1.

    Each path answers from a list of scripted replies, the last of which goes on
    being given. A reply is (status, body), (status, body, headers), or a
    function of the request returning one of those. Every request is kept, with
    its headers. ``now_utc`` is stamped on each body as the contract requires,
    from this PC's clock moved by ``clock_ahead_s``: to the millisecond, or cut
    to the whole second as the real gateway cuts it when ``whole_seconds`` is
    set. A body given as bytes is sent as it is, as a web page would be.
    """

    def __init__(self):
        self.requests = []
        self.clock_ahead_s = 0.0
        self.whole_seconds = False
        self.replies = {}
        self.script("GET", "/club/v1/", (200, HELLO))
        self.script("GET", "/club/v1/fleet", (200, {"units": [FLEET_UNIT]}))
        self.script("GET", "/club/v1/feed", (200, {"epoch": EPOCH, "items": [], "next": CURSOR, "more": False}))
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                parts = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                request = {"method": self.command, "path": parts.path,
                           "query": dict(urllib.parse.parse_qsl(parts.query)),
                           "headers": {k.lower(): v for k, v in self.headers.items()},
                           "body": json.loads(raw) if raw else None}
                fake.requests.append(request)
                status, body, headers = fake._reply_to(request)
                raw = isinstance(body, bytes)
                payload = body if raw else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html" if raw else "application/json")
                self.send_header("Content-Length", str(len(payload)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def script(self, method, path, *replies):
        self.replies[(method, path)] = list(replies)

    def _reply_to(self, request):
        queue = self.replies.get((request["method"], request["path"]))
        if not queue:
            return 404, _error("not_found"), {}
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(reply):
            reply = reply(request)
        headers = reply[2] if len(reply) > 2 else {}
        if isinstance(reply[1], bytes):
            return reply[0], reply[1], headers
        status, body = reply[0], dict(reply[1])
        when = datetime.fromtimestamp(time.time() + self.clock_ahead_s, tz=timezone.utc)
        body.setdefault("now_utc", when.isoformat(
            timespec="seconds" if self.whole_seconds else "milliseconds").replace("+00:00", "Z"))
        return status, body, headers

    def asked(self, path):
        return [r for r in self.requests if r["path"] == path]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _settings(**values):
    save_hardware_config({**hardware_config(), "track_enabled": True, "track_ingest_secret": "",
                          "track_gateway_ingest_secret": PUSH_TOKEN, "traccar_base_url": "", "traccar_token": "",
                          "track_sim_enabled": False, **values})


def _enrol(client, unique_id="ISORA1", history=False):
    """Heard once through the push, then added. Adding a tracker asks for its
    history from the gateway; most tests are about something else and would
    otherwise see that call first, so it is forgotten unless ``history``."""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    client.post("/api/track/ingest", headers={"X-RO-Track-Token": PUSH_TOKEN}, json={
        "position": {"deviceId": 1, "protocol": "isora", "valid": True, "latitude": 52.88, "longitude": -4.40,
                     "fixTime": now},
        "device": {"id": 1, "uniqueId": unique_id, "name": unique_id}})
    track._GATEWAY_SEEN_WRITTEN.clear()
    ok, message = track.add_gateway_tracker(unique_id)
    assert ok, message
    if not history:
        with feed._feed_db() as db:
            db.execute("DELETE FROM backfill_wanted")
            db.commit()


def _positions(unit):
    track.init_track_db()
    with track.get_track_db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM track_positions WHERE unique_id = ? ORDER BY fix_time",
                                            (unit,))]


def _feed_reply(*items, next_cursor=CURSOR, more=False, epoch=EPOCH):
    return 200, {"epoch": epoch, "items": list(items), "next": next_cursor, "more": more}


def _rows(table):
    with feed._feed_db() as db:
        return [dict(r) for r in db.execute(f"SELECT * FROM {table}")]


def _saved():
    return _rows("feed_state")[0]


@pytest.fixture()
def gateway(client):
    """A fake gateway, set in Settings as this club's, with ISORA1 a gateway
    tracker here. ISORA2 is deliberately not."""
    fake = FakeGateway()
    _settings(gateway_api_url=fake.url, gateway_api_token=TOKEN)
    _enrol(client)
    yield fake
    fake.close()


class TestTheAddressRule:
    """The token goes in a header on every call. Over plain http it can be read
    by anything on the way, so plain http is for a gateway on this PC only."""

    def test_https_is_accepted_anywhere(self):
        assert feed.address_refusal({"url": "https://gateway.example.org", "token": "t"}) is None

    @pytest.mark.parametrize("address", ["http://127.0.0.1:8080", "http://localhost:8080", "http://[::1]:8080"])
    def test_plain_http_is_accepted_on_this_pc(self, address):
        assert feed.address_refusal({"url": address, "token": "t"}) is None

    @pytest.mark.parametrize("address", [
        "http://gateway.example.org", "http://192.168.1.20:8080",
        "http://localhost.example.org",        # only the name itself is this PC
        "http://127.0.0.1@gateway.example.org",  # the host is what follows the @
        "ftp://gateway.example.org", "gateway.example.org"])
    def test_anything_else_is_refused_and_says_why(self, address):
        refusal = feed.address_refusal({"url": address, "token": "t"})
        assert refusal and ("https" in refusal)

    def test_a_refused_address_is_never_called(self, client, monkeypatch):
        _settings(gateway_api_url="http://gateway.example.org", gateway_api_token=TOKEN)
        monkeypatch.setattr(feed, "_open", lambda *a, **k: pytest.fail("called a refused address"))
        assert feed.worker_step() == feed.IDLE_S
        assert feed.feed_step() == feed.IDLE_S
        assert feed.fleet_step() is False
        text = feed.feed_status_text()
        assert text.startswith("Gateway feed: address refused") and "gateway.example.org" in text

    def test_identify_refuses_it_too(self, client, monkeypatch):
        _settings(gateway_api_url="http://gateway.example.org", gateway_api_token=TOKEN)
        _enrol(client)
        monkeypatch.setattr(feed, "_open", lambda *a, **k: pytest.fail("called a refused address"))
        ok, message = feed.identify("ISORA1")
        assert not ok and "plain http" in message

    def test_a_character_that_cannot_be_sent_is_named(self):
        """urllib would raise a UnicodeEncodeError from deep inside itself."""
        refusal = feed.address_refusal({"url": "https://gateway.example.org", "token": "tok–en"})
        assert refusal and "token" in refusal

    def test_the_whole_api_address_pasted_in_is_understood(self, client):
        _settings(gateway_api_url="https://gateway.example.org/club/v1/", gateway_api_token=TOKEN)
        assert feed.feed_config()["url"] == "https://gateway.example.org"

    def test_a_redirect_is_not_followed(self, gateway):
        """urllib would follow it and send the token wherever it pointed."""
        gateway.script("GET", "/club/v1/feed", (302, {}, {"Location": gateway.url + "/elsewhere"}))
        assert feed.feed_step(wait_s=0) == feed.BACKOFF_FIRST_S
        assert gateway.asked("/elsewhere") == []


class TestWhoIsCalling:
    def test_the_token_goes_on_every_call(self, gateway):
        feed.worker_step(wait_s=0)
        assert [r["path"] for r in gateway.requests] == ["/club/v1/", "/club/v1/fleet", "/club/v1/feed"]
        assert all(r["headers"]["authorization"] == f"Bearer {TOKEN}" for r in gateway.requests)

    def test_the_installation_id_goes_on_every_call_but_the_first(self, gateway):
        """GET / carries none, so that it answers a copy the gateway does not
        know and still says whether the address and token are right."""
        feed.worker_step(wait_s=0)
        hello, fleet, items = gateway.requests
        assert "x-installation-id" not in hello["headers"]
        assert fleet["headers"]["x-installation-id"] == items["headers"]["x-installation-id"] == feed.installation_id()

    def test_the_id_is_the_same_on_the_next_call_and_after_a_restart(self, gateway):
        feed.feed_step(wait_s=0)
        feed.reset_feed_state()       # all a restart forgets,
        feed.forget_installation_id()  # the id held in memory included
        feed.feed_step(wait_s=0)
        first, second = [r["headers"]["x-installation-id"] for r in gateway.asked("/club/v1/feed")]
        assert first == second and len(first) == 32

    def test_the_id_is_kept_in_the_data_folder(self, gateway):
        """An upgrade carries the data folder to the new version and nothing
        else. Kept in runtime/, every release presented a new id and the
        gateway refused it."""
        made = feed.installation_id()
        path = feed.installation_id_path()
        assert path.read_text(encoding="ascii").strip() == made
        assert path == Path(appstate.DATA_DIR) / "installation_id.txt"
        assert not (Path(appstate.RUNTIME_DIR) / "installation_id.txt").exists()

    def test_the_id_is_one_the_gateway_accepts(self, gateway):
        """8 to 64 letters, digits, - and _ (CLUB-API.md, "Which installation")."""
        assert re.fullmatch(r"[A-Za-z0-9_-]{8,64}", feed.installation_id())

    def test_a_copy_the_gateway_does_not_know_stops_calling_and_says_so(self, gateway):
        gateway.script("GET", "/club/v1/feed", (409, _error("installation_mismatch")))
        assert feed.feed_step(wait_s=0) == feed.IDLE_S
        asked = len(gateway.requests)
        for _ in range(3):
            feed.worker_step(wait_s=0)
        assert len(gateway.requests) == asked, "it went on calling a gateway that will not answer it"
        text = feed.feed_status_text()
        assert "stopped" in text and "not the one the gateway knows" in text


class TestItemsAreStoredOnce:
    """Delivery is at least once. The same item again must change nothing."""

    def test_a_claim_a_status_and_a_charger_change_are_stored(self, gateway, client):
        _enrol(client, "ISORA2")
        gateway.script("GET", "/club/v1/feed", _feed_reply(STATUS, CHARGER, CLAIM))
        feed.feed_step(wait_s=0)
        claim = _rows("tracker_events")[0]
        assert (claim["unit"], claim["kind"], claim["kind_name"], claim["method"], claim["method_name"]) == (
            "ISORA1", 3, "finish", 0, "line")
        assert (claim["course_id"], claim["revision"], claim["race_ref"], claim["grp"]) == (413, 1, "race-52", "1")
        assert claim["start_signalled_utc"] == "2027-04-10T10:05:00.310Z" and claim["claim_id"] == 3312
        assert claim["epoch"] == EPOCH and claim["conflicts"] == "[]" and claim["first_seen"]
        status = _rows("tracker_status")[0]
        assert (status["unit"], status["mode"], status["battery_pct"], status["firmware"]) == (
            "ISORA1", "race", 87, "0.10")
        assert (status["course_id"], status["revision"], status["unsent"]) == (413, 1, 6)
        charger = _rows("tracker_chargers")[0]
        assert (charger["unit"], charger["is_on"], charger["off_for_s"], charger["gateway_id"]) == (
            "ISORA2", 1, 41.3, 77)

    def test_the_time_of_a_claim_is_kept_to_the_millisecond(self, gateway):
        """Every other time in the app is cut to the second."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        feed.feed_step(wait_s=0)
        t_ms = _rows("tracker_events")[0]["t_ms"]
        assert isinstance(t_ms, int) and t_ms % 1000 == 482
        assert t_ms // 1000 == int(datetime(2027, 4, 10, 12, 41, 7, tzinfo=timezone.utc).timestamp())

    def test_delivered_five_times_they_are_stored_once(self, gateway, client):
        _enrol(client, "ISORA2")
        gateway.script("GET", "/club/v1/feed", _feed_reply(STATUS, CHARGER, CLAIM))
        for _ in range(5):
            feed.feed_step(wait_s=0)
        assert [len(_rows(t)) for t in ("tracker_events", "tracker_status", "tracker_chargers")] == [1, 1, 1]

    def test_a_restored_gateway_s_new_row_numbers_do_not_make_new_claims(self, gateway):
        """Row ids come back with a restored file, meaning other things. The
        claim is the same claim whatever number the gateway gives it."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM, {**CLAIM, "seq": 9, "claim_id": 4}))
        feed.feed_step(wait_s=0)
        assert len(_rows("tracker_events")) == 1

    def test_another_time_for_the_same_crossing_is_another_claim(self, gateway):
        later = {**CLAIM, "claim_id": 3313, "t_utc": "2027-04-10T12:41:19.000Z", "conflicts_with": [3312]}
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM, later))
        feed.feed_step(wait_s=0)
        newest = feed.recent_claims()[0]
        assert len(feed.recent_claims()) == 2 and newest["conflicts"] == [3312]

    def test_a_claim_with_no_course_number_is_still_stored_once(self, gateway):
        """SQLite counts every NULL in a unique index as different."""
        bare = {**CLAIM, "course_id": None, "revision": None, "mark_index": None}
        gateway.script("GET", "/club/v1/feed", _feed_reply(bare))
        feed.feed_step(wait_s=0)
        feed.feed_step(wait_s=0)
        assert len(_rows("tracker_events")) == 1

    def test_an_older_status_arriving_late_does_not_replace_a_newer(self, gateway):
        """One tracker's items come as received, not in time order."""
        newer = {**STATUS, "t_utc": "2027-04-10T11:00:00Z", "battery_pct": 80}
        gateway.script("GET", "/club/v1/feed", _feed_reply(newer, STATUS))
        feed.feed_step(wait_s=0)
        assert _rows("tracker_status")[0]["battery_pct"] == 80

    def test_a_short_status_leaves_what_only_a_full_one_carries(self, gateway):
        """A state riding on a position message has no firmware in it. It must
        not blank the one the last full status gave."""
        short = {"seq": 5200, "type": "status", "unit": "ISORA1", "full": False, "t_utc": "2027-04-10T10:30:00Z",
                 "received_utc": "2027-04-10T10:30:01Z", "link": "sat", "mode": "race", "battery_pct": 85,
                 "battery_mv": 3990, "gps_fix": True}
        gateway.script("GET", "/club/v1/feed", _feed_reply(STATUS, short))
        feed.feed_step(wait_s=0)
        row = _rows("tracker_status")[0]
        assert (row["battery_pct"], row["link"], row["firmware"], row["course_id"]) == (85, "sat", "0.10", 413)
        assert row["full_t_utc"] == "2027-04-10T10:02:30Z"


class TestTheCursor:
    def test_it_is_sent_back_on_the_next_call(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        feed.feed_step(wait_s=0)
        feed.feed_step(wait_s=0)
        first, second = gateway.asked("/club/v1/feed")
        assert "after" not in first["query"], "the first call reads from the oldest the gateway keeps"
        assert second["query"]["after"] == CURSOR
        assert (_saved()["epoch"], _saved()["cursor"]) == (EPOCH, CURSOR)

    def test_the_worker_holds_the_call_open_for_twenty_five_seconds(self, gateway, monkeypatch):
        asked = []
        real = feed._call

        def call(cfg, method, path, **kwargs):
            asked.append((path, kwargs.get("timeout")))
            return real(cfg, method, "/feed?wait=0", **kwargs) if path.startswith("/feed") else real(
                cfg, method, path, **kwargs)

        monkeypatch.setattr(feed, "_call", call)
        feed.worker_step()
        path, timeout = asked[-1]
        assert path == "/feed?wait=25" and timeout > 25

    def test_it_moves_only_after_the_items_are_stored(self, gateway, monkeypatch):
        """The app stops between storing a batch and noting how far it had
        read. The gateway sends the batch again, and nothing is stored twice."""
        def served(request):
            if "after" not in request["query"]:
                return _feed_reply(STATUS, CLAIM)
            return _feed_reply(next_cursor=request["query"]["after"])

        gateway.script("GET", "/club/v1/feed", served)
        real = feed._save_cursor
        monkeypatch.setattr(feed, "_save_cursor", lambda *a: (_ for _ in ()).throw(RuntimeError("power cut")))
        with pytest.raises(RuntimeError):
            feed.feed_step(wait_s=0)
        assert len(_rows("tracker_events")) == 1, "the items were not stored before the cursor"
        assert _saved()["cursor"] is None, "the cursor moved before the items were safe"

        monkeypatch.setattr(feed, "_save_cursor", real)
        feed.feed_step(wait_s=0)
        assert "after" not in gateway.asked("/club/v1/feed")[-1]["query"], "the batch was not asked for again"
        assert len(_rows("tracker_events")) == 1 and len(_rows("tracker_status")) == 1
        assert _saved()["cursor"] == CURSOR

    def test_more_true_is_read_again_at_once(self, gateway):
        second = {**CLAIM, "seq": 5161, "claim_id": 3313, "kind": 2, "kind_name": "mark", "mark_index": 2,
                  "t_utc": "2027-04-10T11:30:00.100Z"}
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM, next_cursor="c1", more=True),
                       _feed_reply(second, next_cursor="c2"), _feed_reply(next_cursor="c2"))
        assert feed.feed_step(wait_s=0) == 0.0
        assert feed.feed_step(wait_s=0) == 0.0
        assert gateway.asked("/club/v1/feed")[1]["query"]["after"] == "c1"
        assert len(_rows("tracker_events")) == 2 and _saved()["cursor"] == "c2"

    def test_an_empty_answer_given_at_once_is_not_asked_for_again_at_once(self, gateway):
        """A gateway that does not hold the call open would be called in a
        tight loop."""
        assert feed.feed_step(wait_s=0) == feed.EMPTY_PAUSE_S
        assert feed.feed_step(wait_s=0) == feed.EMPTY_PAUSE_S

    def test_a_cursor_from_another_gateway_is_forgotten(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        feed.feed_step(wait_s=0)
        other = FakeGateway()
        try:
            _settings(gateway_api_url=other.url, gateway_api_token=TOKEN)
            feed.feed_step(wait_s=0)
            assert "after" not in other.asked("/club/v1/feed")[0]["query"]
        finally:
            other.close()


class TestARestoredGateway:
    def test_epoch_changed_reads_again_from_the_oldest_and_says_so(self, gateway):
        """A gateway restored from a backup has re-used its row numbers for
        other things. The cursor is worthless and the feed is read again."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM),
                       (409, _error("epoch_changed", "the feed was restored")),
                       _feed_reply({**CLAIM, "seq": 12, "claim_id": 40}, next_cursor="aa11.12.ffff", epoch="aa11"))
        feed.feed_step(wait_s=0)
        assert feed.feed_step(wait_s=0) == 0.0, "it should read again at once"
        assert _saved()["cursor"] is None
        feed.feed_step(wait_s=0)
        first, refused, again = gateway.asked("/club/v1/feed")
        assert refused["query"]["after"] == CURSOR and "after" not in again["query"]
        assert (_saved()["epoch"], _saved()["cursor"]) == ("aa11", "aa11.12.ffff")
        assert len(_rows("tracker_events")) == 1, "the same claim under a new number was stored twice"
        assert "restored or replaced" in feed.feed_status_text()
        assert any("restored or replaced" in (e["label"] or "") for e in ro.get_events(None, limit=20))

    def test_an_epoch_that_changes_without_a_refusal_is_treated_the_same(self, gateway):
        other = {**CLAIM, "claim_id": 1, "t_utc": "2027-04-11T09:00:00.000Z"}
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM), _feed_reply(other, epoch="aa11"),
                       _feed_reply(CLAIM, other, epoch="aa11", next_cursor="aa11.2.ffff"))
        feed.feed_step(wait_s=0)
        assert feed.feed_step(wait_s=0) == 0.0
        assert _saved()["cursor"] is None and len(_rows("tracker_events")) == 1
        feed.feed_step(wait_s=0)
        assert len(_rows("tracker_events")) == 2

    def test_cursor_expired_restarts_at_the_oldest_the_gateway_names(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM),
                       (410, _error("cursor_expired", oldest="9f2c41d07a6e.9000.beef")),
                       _feed_reply(next_cursor="9f2c41d07a6e.9000.beef"))
        feed.feed_step(wait_s=0)
        assert feed.feed_step(wait_s=0) == 0.0
        feed.feed_step(wait_s=0)
        assert gateway.asked("/club/v1/feed")[-1]["query"]["after"] == "9f2c41d07a6e.9000.beef"
        assert "was not received" in feed.feed_status_text()


class TestWhenTheGatewayRefusesOrIsNotThere:
    def test_a_token_the_gateway_does_not_know_stops_the_loop(self, gateway):
        gateway.script("GET", "/club/v1/feed", (401, _error("unauthorized")))
        assert feed.feed_step(wait_s=0) == feed.IDLE_S
        asked = len(gateway.requests)
        for _ in range(3):
            assert feed.worker_step(wait_s=0) == feed.IDLE_S
        assert len(gateway.requests) == asked
        assert "does not accept this token" in feed.feed_status_text()

    def test_a_changed_setting_starts_it_again(self, gateway):
        gateway.script("GET", "/club/v1/feed", (401, _error("unauthorized")))
        feed.feed_step(wait_s=0)
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        _settings(gateway_api_url=gateway.url, gateway_api_token="the-right-token")
        feed.feed_step(wait_s=0)
        assert gateway.requests[-1]["headers"]["authorization"] == "Bearer the-right-token"
        assert len(_rows("tracker_events")) == 1

    def test_an_address_that_is_not_a_gateway_stops_it_too(self, gateway):
        gateway.script("GET", "/club/v1/", (404, _error("not_found")))
        assert feed.worker_step(wait_s=0) == feed.IDLE_S
        assert [r["path"] for r in gateway.requests] == ["/club/v1/"]
        assert "Nothing at this address" in feed.feed_status_text()

    def test_a_gateway_that_cannot_be_reached_is_left_alone_for_longer_each_time(self, gateway, monkeypatch):
        """Five seconds, doubling to five minutes."""
        monkeypatch.setattr(feed, "_call", lambda *a, **k: (_ for _ in ()).throw(OSError("connection refused")))
        waits = [feed.feed_step(wait_s=0) for _ in range(8)]
        assert waits == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
        text = feed.feed_status_text()
        assert text.startswith("Gateway feed: never reached") and "connection refused" in text

    def test_the_worker_does_not_call_while_it_is_waiting(self, gateway, monkeypatch):
        calls = []
        monkeypatch.setattr(feed, "_call", lambda *a, **k: calls.append(a[2]) or (_ for _ in ()).throw(OSError("down")))
        now = time.time()
        feed.worker_step(now=now)
        made = len(calls)
        assert feed.worker_step(now=now + 1) <= feed.IDLE_S
        assert len(calls) == made
        feed.worker_step(now=now + 6)
        assert len(calls) > made

    def test_a_busy_gateway_is_asked_again_when_it_says(self, gateway):
        gateway.script("GET", "/club/v1/feed", (503, _error("busy"), {"Retry-After": "2"}))
        assert feed.feed_step(wait_s=0) == 2.0

    def test_success_ends_the_waiting(self, gateway, monkeypatch):
        real = feed._call
        monkeypatch.setattr(feed, "_call", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
        feed.feed_step(wait_s=0)
        feed.feed_step(wait_s=0)
        monkeypatch.setattr(feed, "_call", real)
        feed.feed_step(wait_s=0)
        monkeypatch.setattr(feed, "_call", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
        assert feed.feed_step(wait_s=0) == feed.BACKOFF_FIRST_S
        assert "Since then: could not reach the gateway" in feed.feed_status_text()


class TestWhatThisAppHasNotBeenTaught:
    def test_an_item_type_it_does_not_know_is_passed_over_not_an_error(self, gateway):
        """The gateway will grow item types before this app learns them. A feed
        that stopped at the first would stop for good."""
        new = {"seq": 5170, "type": "something_new", "unit": "ISORA1", "received_utc": "2027-04-10T12:00:00Z"}
        gateway.script("GET", "/club/v1/feed", _feed_reply(COURSE_TAKEN, new, CLAIM, "not an item"))
        assert feed.feed_step(wait_s=0) == 0.0
        assert len(_rows("tracker_events")) == 1 and _saved()["cursor"] == CURSOR
        # course_taken has been kept since slice 3 (core.gatewaycourses); the
        # type nobody has heard of is the one passed over.
        assert (feed.FEED_STATE["unknown_items"], feed.FEED_STATE["unreadable_items"]) == (1, 1)
        assert len(_rows("course_taken")) == 1

    def test_a_kind_or_method_number_it_does_not_know_is_kept_as_it_is(self, gateway):
        odd = {**CLAIM, "kind": 7, "kind_name": "gybe", "method": 9, "method_name": "sprint"}
        nameless = {**CLAIM, "kind": 8, "kind_name": None, "method": 11, "method_name": None,
                    "t_utc": "2027-04-10T12:50:00.000Z"}
        gateway.script("GET", "/club/v1/feed", _feed_reply(odd, nameless))
        feed.feed_step(wait_s=0)
        bare, named = feed.recent_claims()
        assert (named["kind"], named["method"]) == (7, 9) and (bare["kind"], bare["method"]) == (8, 11)
        assert (feed.describe_claim(named)["what"], feed.describe_claim(named)["how"]) == ("gybe (7)", "sprint (9)")
        assert (feed.describe_claim(bare)["what"], feed.describe_claim(bare)["how"]) == ("kind 8", "method 11")

    def test_a_claim_with_no_readable_time_is_set_aside(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply({**CLAIM, "t_utc": "yesterday"}, {**CLAIM, "kind": None}))
        feed.feed_step(wait_s=0)
        assert _rows("tracker_events") == [] and feed.FEED_STATE["unreadable_items"] == 2

    def test_a_tracker_that_is_not_a_gateway_tracker_here_is_dropped(self, gateway):
        """For the reason the push drops their positions: the gateway's word is
        not enough to write against a tracker this club has not said is its own."""
        track.upsert_tracker("864864070498856", label="GL521")     # this club's, but through Traccar
        gateway.script("GET", "/club/v1/feed", _feed_reply(
            CHARGER, {**CLAIM, "unit": "ISORA9"}, {**STATUS, "unit": "864864070498856"}, CLAIM))
        feed.feed_step(wait_s=0)
        assert [c["unit"] for c in feed.recent_claims()] == ["ISORA1"]
        assert _rows("tracker_status") == [] and _rows("tracker_chargers") == []
        assert feed.FEED_STATE["other_unit_items"] == 3

    def test_the_fleet_keeps_only_this_club_s_gateway_trackers(self, gateway):
        gateway.script("GET", "/club/v1/fleet", (200, {"units": [FLEET_UNIT, {**FLEET_UNIT, "id": "ISORA9"}]}))
        assert feed.fleet_step() is True
        assert [r["unit"] for r in _rows("tracker_fleet")] == ["ISORA1"]
        assert json.loads(_rows("tracker_fleet")[0]["fleet_json"]) == FLEET_UNIT


class TestTheFleetIsFetchedOnceAMinute:
    def test_not_on_every_pass(self, gateway):
        now = time.time()
        for seconds in (0, 20, 40, 59):
            feed.worker_step(now=now + seconds, wait_s=0)
        assert len(gateway.asked("/club/v1/fleet")) == 1
        feed.worker_step(now=now + 61, wait_s=0)
        assert len(gateway.asked("/club/v1/fleet")) == 2
        assert len(gateway.asked("/club/v1/")) == 1, "the gateway is asked who it is once"


class TestTheClocks:
    """The hut's clock times the start and the tracker's own times the finish,
    so a hut clock that is out shifts every elapsed time."""

    def test_a_pc_five_seconds_fast_is_measured_and_warned_of(self, gateway):
        gateway.clock_ahead_s = -5.0
        feed.hello_step()
        assert feed.clock_offset_s() == pytest.approx(5.0, abs=0.5)
        assert "5.0 s ahead of the gateway's" in feed.feed_status_text()

    def test_a_pc_behind_reads_as_behind(self, gateway):
        gateway.clock_ahead_s = 3.0
        feed.hello_step()
        assert feed.clock_offset_s() == pytest.approx(-3.0, abs=0.5)
        assert "behind the gateway's" in feed.feed_status_text()

    def test_within_a_second_nothing_is_said(self, gateway):
        feed.hello_step()
        assert abs(feed.clock_offset_s()) < 0.5
        assert "clock" not in feed.feed_status_text()

    def test_half_the_round_trip_is_allowed_for(self):
        """Asked at 100.0, answered at 100.4, stamped 100.2 by the gateway: the
        clocks agree."""
        stamped = datetime.fromtimestamp(100.2, tz=timezone.utc).isoformat(timespec="milliseconds")
        feed._note_clock(feed.Reply(200, {"now_utc": stamped}, {}, 100.0, 100.4))
        assert feed.clock_offset_s() == pytest.approx(0.0, abs=0.002)

    def test_a_call_that_was_held_open_says_nothing_about_the_clocks(self):
        """Its 25 seconds were spent waiting, not travelling."""
        feed.reset_feed_state()
        stamped = datetime.fromtimestamp(125.0, tz=timezone.utc).isoformat(timespec="milliseconds")
        feed._note_clock(feed.Reply(200, {"now_utc": stamped}, {}, 100.0, 125.0))
        assert feed.clock_offset_s() is None


class TestIdentify:
    def test_it_posts_what_the_contract_asks_with_a_key_of_its_own(self, gateway):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        ok, message = feed.identify("ISORA1", on=True, for_s=120)
        sent = gateway.asked("/club/v1/units/ISORA1/identify")[0]
        assert sent["method"] == "POST" and sent["body"] == {"on": True, "for_s": 120}
        assert len(sent["headers"]["idempotency-key"]) >= 16
        assert sent["headers"]["authorization"] == f"Bearer {TOKEN}"
        assert sent["headers"]["x-installation-id"] == feed.installation_id()
        assert ok and message == ("ISORA1 asked to flash for 2 minutes. "
                                  "It should start flashing within 5 minutes.")

    def test_each_press_has_a_different_key(self, gateway):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        feed.identify("ISORA1")
        feed.identify("ISORA1")
        first, second = [r["headers"]["idempotency-key"] for r in gateway.asked("/club/v1/units/ISORA1/identify")]
        assert first != second

    def test_a_racing_tracker_is_told_within_a_minute(self, gateway):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, {**IDENTIFY, "expect_within_s": 30}))
        assert "within 1 minute." in feed.identify("ISORA1")[1]

    def test_stopping_it_sends_no_length(self, gateway):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, {**IDENTIFY, "on": False}))
        ok, message = feed.identify("ISORA1", on=False)
        assert ok and "stop flashing" in message
        assert gateway.requests[-1]["body"] == {"on": False}

    def test_the_length_is_held_to_what_the_gateway_allows(self, gateway):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        feed.identify("ISORA1", for_s=86400)
        assert gateway.requests[-1]["body"]["for_s"] == feed.IDENTIFY_MAX_S

    def test_only_a_gateway_tracker_here_can_be_asked(self, gateway):
        track.upsert_tracker("864864070498856", label="GL521")
        for unique_id in ("864864070498856", "ISORA9", ""):
            ok, message = feed.identify(unique_id)
            assert not ok and "not a gateway tracker" in message
        assert gateway.requests == []

    def test_a_tracker_the_gateway_does_not_hold_for_this_club(self, gateway):
        ok, message = feed.identify("ISORA1")        # nothing scripted: the fake answers 404
        assert not ok and "one of this club's trackers" in message
        assert feed.feed_step(wait_s=0) != feed.IDLE_S, "one tracker's 404 stopped the whole feed"

    def test_the_button_is_for_race_officers_and_is_logged(self, gateway, logged_in_client, csrf_post, monkeypatch):
        import routes.trackers as trackers_routes
        logged = []
        monkeypatch.setattr(trackers_routes, "audit", lambda *a: logged.append(a))
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        resp = csrf_post("/trackers/identify", {"unique_id": "ISORA1"}, follow_redirects=True)
        assert "It should start flashing within 5 minutes." in resp.get_data(as_text=True)
        assert gateway.requests[-1]["body"] == {"on": True, "for_s": feed.IDENTIFY_DEFAULT_S}
        assert logged == [("tracker identify asked", "ISORA1")]
        assert "trackers_identify" not in ro.ADMIN_ONLY_ENDPOINTS


class TestHealth:
    def test_it_comes_from_the_gateway_s_summary_with_each_part_s_own_age(self, gateway):
        feed.fleet_step()
        fetched = _rows("tracker_fleet")[0]["fetched_at"]
        health = feed.gateway_health(now=fetched + 100)["ISORA1"]
        assert health == {"battery_pct": 87, "battery_age_s": 112, "mode": "race", "link": "cell",
                          "firmware": "0.10", "heard_age_s": 112, "unsent": 0, "on_charger": False,
                          "course_held": {"course_id": 413, "revision": 1, "race_ref": "race-52", "group": "1"},
                          "silent": True}
        assert feed.gateway_health(now=fetched + 10)["ISORA1"]["silent"] is False

    def test_without_a_summary_it_falls_back_to_the_last_status(self, gateway):
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60))
        gateway.script("GET", "/club/v1/feed", _feed_reply(
            {**STATUS, "t_utc": recent, "received_utc": recent, "charger": {"on": True, "charging": True}}))
        feed.feed_step(wait_s=0)
        health = feed.gateway_health()["ISORA1"]
        assert (health["battery_pct"], health["mode"], health["link"], health["firmware"]) == (87, "race", "cell", "0.10")
        assert 55 < health["battery_age_s"] < 70 and 55 < health["heard_age_s"] < 70
        assert health["course_held"] == {"course_id": 413, "revision": 1}
        assert (health["unsent"], health["on_charger"]) == (6, True)

    def test_a_tracker_no_longer_a_gateway_tracker_here_is_not_reported(self, gateway):
        feed.fleet_step()
        with ro.get_db() as db:
            db.execute("UPDATE trackers SET active = 0 WHERE unique_id = 'ISORA1'")
            db.commit()
        assert feed.gateway_health() == {}


class TestWhatAClaimReadsAs:
    def _claim(self, **changes):
        claim = {**CLAIM, **changes}
        return feed.describe_claim({**claim, "t_ms": feed._utc_ms(claim["t_utc"])})

    def test_the_time_is_utc_to_the_tenth_of_a_second_cut_not_rounded(self):
        assert self._claim()["time"] == "2027-04-10 12:41:07.4"
        assert self._claim(t_utc="2027-04-10T12:41:07.999Z")["time"] == "2027-04-10 12:41:07.9"

    def test_a_finish_on_the_line(self):
        assert self._claim() == {"time": "2027-04-10 12:41:07.4", "unit": "ISORA1", "what": "finish",
                                 "how": "line", "mark": "—", "course": "413 rev 1"}

    def test_the_number_decides_the_name_whatever_name_was_sent(self):
        assert self._claim(kind_name="start")["what"] == "finish"

    def test_the_line_crossed_before_the_gun_is_not_a_start(self):
        assert self._claim(kind=1, kind_name="start", method=6, method_name="early")["what"] == (
            "crossed early (not a start)")

    def test_the_finish_line_crossed_with_marks_to_go_is_not_a_finish(self):
        told = self._claim(kind=4, kind_name="line", mark_index=3, mark_code="T")
        assert told["what"] == "crossed the finish line with marks to go (not a finish)" and told["mark"] == "T"

    def test_an_inferred_mark_says_how_near_the_boat_came(self):
        told = self._claim(kind=2, kind_name="mark", method=5, method_name="inferred", mark_index=2,
                           mark_code="T", mark_dist_m=431.6)
        assert (told["what"], told["how"], told["mark"]) == ("mark", "inferred, 432 m from the mark", "T")
        assert self._claim(kind=2, method=5, mark_index=2)["how"] == "inferred"

    def test_a_mark_with_no_code_is_shown_by_its_number(self):
        assert self._claim(kind=2, kind_name="mark", method=1, mark_index=2)["mark"] == "no. 2"


class TestTheTrackersPage:
    def test_a_gateway_tracker_shows_its_health_its_claims_and_identify(self, gateway, logged_in_client):
        early = {**CLAIM, "claim_id": 3300, "kind": 1, "kind_name": "start", "method": 6, "method_name": "early",
                 "t_utc": "2027-04-10T10:04:51.250Z"}
        gateway.script("GET", "/club/v1/feed", _feed_reply(early, CLAIM))
        feed.fleet_step()
        feed.feed_step(wait_s=0)
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "race · phone signal · firmware 0.10" in page
        assert "87%" in page and "Reported by the tracker" in page
        assert ">Identify<" in page and 'trackers/identify"' in page
        assert "What the trackers have claimed" in page and "<details" in page.split("trackerClaims")[0][-80:]
        assert "2027-04-10 12:41:07.4" in page and "413 rev 1" in page
        assert "crossed early (not a start)" in page
        assert page.index("12:41:07.4") < page.index("10:04:51.2"), "the newest claim is listed first"

    def test_the_battery_is_the_tracker_s_own_not_the_newest_fix_s(self, gateway, logged_in_client):
        """A position in the feed carries no battery, and the push's is only as
        fresh as the last position."""
        track.insert_positions([{"device_id": "1", "unique_id": "ISORA1", "name": "", "lat": 52.88, "lon": -4.40,
                                 "speed_kn": 0.0, "course_deg": 0.0, "fix_time": time.time() - 7200,
                                 "battery_pct": 41}], accept_late=True)
        assert track.tracker_report_status()["ISORA1"]["battery"] == 41
        feed.fleet_step()
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "87%" in page and "41%" not in page
        report = logged_in_client.get("/api/trackers/status").get_json()["report"]["ISORA1"]
        assert (report["battery"], report["rag"]) == (87, "green"), "a repaint put the old battery back"

    def test_nothing_is_recorded_from_a_claim(self, gateway, logged_in_client):
        """This slice stores and shows. A finish claim finishes nobody."""
        with ro.get_db() as db:
            before = [tuple(r) for r in db.execute("SELECT * FROM entries")]
            proposals = db.execute("SELECT COUNT(*) FROM finish_proposals").fetchone()[0]
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        feed.feed_step(wait_s=0)
        logged_in_client.get("/trackers")
        with ro.get_db() as db:
            assert [tuple(r) for r in db.execute("SELECT * FROM entries")] == before
            assert db.execute("SELECT COUNT(*) FROM finish_proposals").fetchone()[0] == proposals

    def test_a_club_with_no_gateway_sees_nothing_new(self, logged_in_client, monkeypatch):
        track.upsert_tracker("864864070498856", label="GL521")
        monkeypatch.setattr(feed, "get_feed_db", lambda: pytest.fail("opened the feed's database"))
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        for new in ("Identify", "What the trackers have claimed", "tracker-feed-summary"):
            assert new not in page
        assert logged_in_client.get("/api/trackers/status").status_code == 200

    def test_a_gateway_tracker_with_the_push_only_gains_nothing_either(self, client, logged_in_client):
        _settings()
        _enrol(client)
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "ISORA1" in page and "Identify" not in page


class TestTheWorker:
    def test_it_does_nothing_at_all_with_no_gateway_set(self, client, monkeypatch):
        monkeypatch.setattr(feed, "_open", lambda *a, **k: pytest.fail("called with no gateway set"))
        monkeypatch.setattr(feed, "get_feed_db", lambda: pytest.fail("opened the feed's database"))
        monkeypatch.setattr(feed, "installation_id", lambda: pytest.fail("made an installation id"))
        assert feed.worker_step() == feed.IDLE_S
        assert feed.feed_status_text() == ""
        assert not feed.installation_id_path().exists()

    @pytest.mark.parametrize("url, token", [("https://gateway.example.org", ""), ("", TOKEN)])
    def test_it_needs_both_the_address_and_the_token(self, client, monkeypatch, url, token):
        _settings(gateway_api_url=url, gateway_api_token=token)
        monkeypatch.setattr(feed, "_open", lambda *a, **k: pytest.fail("called with half the settings"))
        assert feed.worker_step() == feed.IDLE_S
        assert "needs both" in feed.feed_status_text()

    def test_it_is_started_with_the_other_workers(self, client, monkeypatch):
        started = []
        monkeypatch.setattr(feed.threading, "Thread", lambda **k: started.append(k["name"]) or type(
            "T", (), {"start": lambda self: None})())
        with feed.FEED_LOCK:
            feed.FEED_STATE["started"] = False
        ro.ensure_background_tasks_running()
        ro.ensure_background_tasks_running()
        assert started.count("gateway-feed") == 1


class TestSettings:
    def test_the_token_is_a_secret_setting(self):
        from core import activitylog
        assert activitylog.is_secret_setting("gateway_api_token")
        assert not activitylog.is_secret_setting("gateway_api_url")

    def test_the_token_is_blanked_on_a_developer_s_copy_of_hut_data(self):
        """With it present a development PC would call the club's gateway.
        Tested properly, both tables, in tests/test_use_hut_data.py."""
        script = (Path(ro.__file__).parent / "scripts" / "use_hut_data.py").read_text(encoding="utf-8")
        assert "is_secret_setting" in script and '"hardware_settings"' in script

    def test_both_are_saved_from_the_settings_form(self, client):
        with ro.app.test_request_context("/settings", method="POST", data={
                "gateway_api_url": " https://gateway.example.org/ ", "gateway_api_token": " tok "}):
            hardware = ro.read_settings_form()[1]
        save_hardware_config({**hardware_config(), **hardware})
        assert feed.feed_config() == {"url": "https://gateway.example.org", "token": "tok"}

    def test_the_environment_supplies_them_until_one_is_saved(self, client, monkeypatch):
        from core import horn
        monkeypatch.setitem(horn.DEFAULT_HARDWARE_CONFIG, "gateway_api_url", "https://from-env.example.org")
        monkeypatch.setitem(horn.DEFAULT_HARDWARE_CONFIG, "gateway_api_token", "env-token")
        assert feed.feed_config() == {"url": "https://from-env.example.org", "token": "env-token"}

    def test_the_settings_page_has_the_fields_and_the_status_line(self, gateway, logged_in_client):
        feed.worker_step(wait_s=0)
        page = logged_in_client.get("/admin/settings").get_data(as_text=True)
        assert 'name="gateway_api_url"' in page and 'name="gateway_api_token"' in page
        assert 'type="password" name="gateway_api_token"' in page
        assert "Gateway feed: working, last answered" in page
        assert track.track_runtime_status()["gateway_feed_text"].startswith("Gateway feed: working")

    def test_a_club_with_no_gateway_has_no_status_line(self, logged_in_client):
        page = logged_in_client.get("/admin/settings").get_data(as_text=True)
        assert 'name="gateway_api_url"' in page and "Gateway feed:" not in page


class TestBackup:
    def test_the_feed_s_database_is_a_backup_section(self, gateway):
        from core import backup, offsite
        assert "gateway_feed" in [s["id"] for s in backup.BACKUP_SECTION_DEFINITIONS]
        assert backup.backup_section_prefixes("gateway_feed") == ["data/gateway_feed.db"]
        assert backup.restore_member_destination("data/gateway_feed.db") == Path(feed.GATEWAY_FEED_DB_PATH)
        assert "gateway_feed" in backup.database_backup_section_ids()
        assert "gateway_feed" in offsite.DEFAULT_OFFSITE_SECTIONS

    def test_a_backup_holds_the_claims_and_not_the_installation_id(self, gateway, tmp_path):
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        feed.feed_step(wait_s=0)
        made = feed.installation_id()
        zip_path, summary = ro.create_data_backup_zip([s["id"] for s in ro.backup_sections_for_template()
                                                       if s["id"] != "videos"])
        try:
            assert summary["files"]["gateway_feed"] == 1
            with zipfile.ZipFile(zip_path) as archive:
                assert "data/gateway_feed.db" in archive.namelist()
                assert not any("installation" in name for name in archive.namelist())
                extracted = tmp_path / "restored_feed.db"
                extracted.write_bytes(archive.read("data/gateway_feed.db"))
                assert not any(made.encode() in archive.read(name) for name in archive.namelist())
        finally:
            Path(zip_path).unlink(missing_ok=True)
        import sqlite3
        conn = sqlite3.connect(extracted)
        try:
            assert conn.execute("SELECT COUNT(*) FROM tracker_events").fetchone()[0] == 1
        finally:
            conn.close()

    def test_a_restore_brings_the_claims_back(self, gateway):
        class Upload:
            def __init__(self, path):
                self.filename = "backup.zip"
                self._path = path

            def save(self, destination):
                Path(destination).write_bytes(Path(self._path).read_bytes())

        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM))
        feed.feed_step(wait_s=0)
        zip_path, _ = ro.create_data_backup_zip(["gateway_feed"])
        try:
            with feed._feed_db() as db:
                db.execute("DELETE FROM tracker_events")
                db.commit()
            result = ro.restore_data_backup_zip(Upload(zip_path), ["gateway_feed"])
        finally:
            Path(zip_path).unlink(missing_ok=True)
        assert result["ok"] and result["restored_counts"]["gateway_feed"] == 1
        assert [c["unit"] for c in feed.recent_claims()] == ["ISORA1"]


# ---------------------------------------------------------------------------
# The gateway's own replies
# ---------------------------------------------------------------------------
REAL_UNIT = "ISORA17"       # the one tracker in the gateway's examples
REAL_CURSOR = "12b184f8274d8366.18.37e5832e"
REAL_EPOCH = "12b184f8274d8366"


@pytest.fixture()
def real_gateway(client):
    """A fake that answers with the gateway's own example replies, stamped to
    the whole second as the gateway stamps them. ISORA17 is a gateway tracker
    here. The feed gives the full example once and the empty one after."""
    fake = FakeGateway()
    fake.whole_seconds = True
    fake.script("GET", "/club/v1/", (200, _real("root")))
    fake.script("GET", "/club/v1/fleet", (200, _real("fleet")))
    fake.script("GET", "/club/v1/feed", (200, _real("feed")), (200, _real("feed-empty")))
    fake.script("POST", f"/club/v1/units/{REAL_UNIT}/identify", (200, _real("identify")))
    _settings(gateway_api_url=fake.url, gateway_api_token=TOKEN)
    _enrol(client, REAL_UNIT)
    yield fake
    fake.close()


class TestAgainstTheGatewaysOwnReplies:
    """The files in tests/fixtures/club_api/ are what the other side sends."""

    def test_the_fleet_gives_each_tracker_its_modem_imei(self, real_gateway):
        """Contract 1.4: the tracker's IMEI comes with the fleet and is stored
        with the tracker, where its SIM is found by it (core.sims)."""
        from core import sims
        assert _real("root")["contract"] == "1.4"
        assert feed.fleet_step() is True
        tracker = {t["unique_id"]: t for t in track.list_trackers()}[REAL_UNIT]
        assert tracker["imei"] == "490154203237518"
        assert sims.tracker_imei(tracker) == "490154203237518"

    def test_the_examples_are_the_ones_the_readme_lists(self):
        listed = set(re.findall(r"`([a-z-]+\.json)`", (FIXTURES / "README.md").read_text(encoding="utf-8")))
        assert listed == {p.name for p in FIXTURES.glob("*.json")} and len(listed) == 15

    def test_one_pass_of_the_worker_reads_them_all(self, real_gateway):
        assert feed.worker_step(wait_s=0) == 0.0
        assert [r["path"] for r in real_gateway.requests] == ["/club/v1/", "/club/v1/fleet", "/club/v1/feed"]
        assert [len(_rows(t)) for t in ("tracker_events", "tracker_status", "tracker_chargers", "tracker_fleet",
                                        "tracker_track_in")] == [7, 1, 1, 1, 1]
        assert (_saved()["epoch"], _saved()["cursor"]) == (REAL_EPOCH, REAL_CURSOR)
        text = feed.feed_status_text()
        assert text.startswith("Gateway feed: working") and "clock" not in text

    def test_the_positions_in_the_feed_are_stored(self, real_gateway):
        """Four fix items, eight positions."""
        feed.worker_step(wait_s=0)
        assert "fix" in feed.FEED_STATE["hello"]["items"]
        times = sorted(r["fix_time"] for r in _positions(REAL_UNIT) if r["fix_time"] < 1797445000)
        assert times == [1797444128, 1797444133, 1797444138, 1797444193, 1797444198, 1797444223, 1797444228,
                         1797444698]
        assert feed.FEED_STATE["fixes_stored"] == 8
        assert (feed.FEED_STATE["unknown_items"], feed.FEED_STATE["unreadable_items"],
                feed.FEED_STATE["other_unit_items"], feed.FEED_STATE["not_kept_items"]) == (0, 0, 0, 0)

    def test_what_the_gateway_says_about_itself_is_kept(self, real_gateway):
        feed.hello_step()
        hello = feed.FEED_STATE["hello"]
        assert (hello["contract"], hello["club_name"], hello["installation_bound"]) == ("1.4", "Pwllheli SC", True)
        assert hello["units"] == [REAL_UNIT] and hello["identify_max_s"] == 600
        assert hello["kinds"][4] == "line" and hello["methods"][6] == "early"

    def test_delivered_again_nothing_is_stored_twice(self, real_gateway):
        real_gateway.script("GET", "/club/v1/feed", (200, _real("feed")))
        for _ in range(3):
            feed.feed_step(wait_s=0)
        assert [len(_rows(t)) for t in ("tracker_events", "tracker_status", "tracker_chargers")] == [7, 1, 1]
        assert real_gateway.asked("/club/v1/feed")[-1]["query"]["after"] == REAL_CURSOR

    def test_the_claims_read_as_what_they_are(self, real_gateway):
        feed.feed_step(wait_s=0)
        claims = list(reversed(feed.recent_claims()))            # in the order they were made
        told = [feed.describe_claim(c) for c in claims]
        assert [t["what"] for t in told] == [
            "crossed early (not a start)", "start", "mark", "mark",
            "crossed the finish line with marks to go (not a finish)", "finish", "finish"]
        assert [t["mark"] for t in told] == ["—", "—", "A", "B", "B", "—", "—"]
        assert told[3]["how"] == "inferred, 3983 m from the mark"
        assert told[5]["time"] == "2026-12-16 18:22:18.4" and {t["course"] for t in told} == {"1 rev 0"}
        assert claims[-1]["conflicts"] == [6] and claims[-2]["conflicts"] == []

    def test_the_race_a_claim_was_made_in_is_kept(self, real_gateway):
        """Since contract 1.2 a claim names the race and start group its course
        was published for. start_signalled_utc is null when the race office
        gave no signalled time, and a start or a finish has no mark."""
        feed.feed_step(wait_s=0)
        for claim in _rows("tracker_events"):
            assert (claim["race_ref"], claim["grp"], claim["start_signalled_utc"], claim["seg_gap_ms"]) == (
                "race-52", "1", None, None)
            assert claim["start_utc"] == "2026-12-16T18:42:18Z"
        start = next(c for c in _rows("tracker_events") if c["kind"] == 1 and c["method"] == 0)
        assert (start["mark_index"], start["mark_code"], start["mark_dist_m"]) == (None, None, None)

    def test_a_charger_change_with_no_time_of_its_own_takes_when_it_was_received(self, real_gateway):
        """The first change heard from a tracker has none. The time received is
        the same at every delivery, so it is still stored once."""
        real_gateway.script("GET", "/club/v1/feed", (200, _real("feed")))
        feed.feed_step(wait_s=0)
        feed.feed_step(wait_s=0)
        (charger,) = _rows("tracker_chargers")
        assert charger["changed_utc"] == charger["received_utc"] == "2026-12-16T18:12:18Z"
        assert charger["changed_ms"] == feed._utc_ms("2026-12-16T18:12:18Z")
        assert (charger["is_on"], charger["charging"], charger["missed"], charger["off_for_s"]) == (1, 1, None, None)

    def test_a_status_from_a_tracker_with_no_clock_yet_takes_when_it_was_received(self, real_gateway):
        status = next(i for i in _real("feed")["items"] if i["type"] == "status")
        real_gateway.script("GET", "/club/v1/feed", _feed_reply({**status, "t_utc": None}, epoch=REAL_EPOCH))
        feed.feed_step(wait_s=0)
        (row,) = _rows("tracker_status")
        assert row["t_utc"] == "2026-12-16T18:12:18Z" and row["t_ms"] == feed._utc_ms("2026-12-16T18:12:18Z")
        assert (row["firmware"], row["course_id"], row["charger_on"], row["mode"]) == ("0.10", 1, 1, "race")

    def test_the_summary_of_each_tracker(self, real_gateway):
        assert feed.fleet_step() is True
        fetched = _rows("tracker_fleet")[0]["fetched_at"]
        assert feed.gateway_health(now=fetched + 30)[REAL_UNIT] == {
            "battery_pct": 86, "battery_age_s": 30, "mode": "race", "link": "cell", "firmware": "0.10",
            "heard_age_s": 30, "course_held": {"course_id": 1, "revision": 0, "race_ref": "race-52", "group": "1"},
            "unsent": 0, "on_charger": True, "silent": False}
        assert feed.page_health(now=fetched + 30)[REAL_UNIT]["summary"] == (
            "race · phone signal · firmware 0.10 · on charger")

    def test_a_tracker_never_heard_reads_as_never_not_as_just_now(self, real_gateway):
        """Every part of a tracker's summary is null when the gateway has
        nothing behind it, and a null age is not 0 seconds."""
        unit = _real("fleet")["units"][0]
        bare = {**{part: None for part in unit}, "id": REAL_UNIT, "name": "Jackknife",
                "identify": {"on": False, "until_utc": None}}
        real_gateway.script("GET", "/club/v1/fleet", (200, {"units": [bare]}))
        assert feed.fleet_step() is True
        health = feed.gateway_health()[REAL_UNIT]
        assert (health["heard_age_s"], health["battery_pct"], health["mode"], health["silent"]) == (
            None, None, None, False)
        report = feed.tracker_report()[REAL_UNIT]
        assert (report["text"], report["rag"], report["battery_text"]) == ("never", "none", "—")

        # The parts are there and their ages are not known.
        unknown = {**unit, "heard": {"age_s": None, "link": None}, "state": {**unit["state"], "age_s": None}}
        real_gateway.script("GET", "/club/v1/fleet", (200, {"units": [unknown]}))
        feed.fleet_step()
        report = feed.tracker_report()[REAL_UNIT]
        assert (report["text"], report["battery_text"]) == ("never", "86%")

    def test_a_tracker_on_satellite(self, real_gateway):
        """Its radio mode stays 14 with no signal strength and no network."""
        unit = _real("fleet")["units"][0]
        at_sea = {**unit, "heard": {"age_s": 400, "link": "sat"},
                  "state": {**unit["state"], "mode": "race", "rsrp_dbm": None, "lte_mode": 14, "plmn": None}}
        real_gateway.script("GET", "/club/v1/fleet", (200, {"units": [at_sea]}))
        feed.fleet_step()
        health = feed.page_health()[REAL_UNIT]
        assert health["link"] == "sat" and health["summary"].startswith("race · satellite")
        assert health["silent"] is False, "ten minutes between sendings on satellite, not half a minute"
        # And where the gateway does not know which link it was last heard on.
        real_gateway.script("GET", "/club/v1/fleet", (200, {"units": [
            {**at_sea, "heard": {"age_s": 400, "link": None}}]}))
        feed.fleet_step()
        assert feed.page_health()[REAL_UNIT]["link"] == "sat"

        status = next(i for i in _real("feed")["items"] if i["type"] == "status")
        real_gateway.script("GET", "/club/v1/feed", _feed_reply(
            {**status, "link": "sat", "rsrp_dbm": None, "lte_mode": 14, "plmn": None}, epoch=REAL_EPOCH))
        feed.feed_step(wait_s=0)
        (row,) = _rows("tracker_status")
        assert (row["link"], row["lte_mode"], row["rsrp_dbm"], row["plmn"]) == ("sat", 14, None, None)

    def test_a_number_this_app_does_not_know_takes_the_gateway_s_own_name_for_it(self, real_gateway):
        """GET / lists the gateway's names for its kind and method numbers."""
        root = _real("root")
        real_gateway.script("GET", "/club/v1/", (200, {**root, "kinds": {**root["kinds"], "7": "gybe"},
                                                       "methods": {**root["methods"], "9": "sprint"}}))
        claim = next(i for i in _real("feed")["items"] if i["type"] == "claim")
        real_gateway.script("GET", "/club/v1/feed", _feed_reply(
            {**claim, "kind": 7, "kind_name": None, "method": 9, "method_name": None}, epoch=REAL_EPOCH))
        feed.feed_step(wait_s=0)
        told = feed.describe_claim(feed.recent_claims()[0])
        assert (told["what"], told["how"]) == ("kind 7", "method 9"), "before the gateway has been asked"
        feed.hello_step()
        told = feed.describe_claim(feed.recent_claims()[0])
        assert (told["what"], told["how"]) == ("gybe (7)", "sprint (9)")

    def test_without_a_good_token_every_address_answers_401(self, real_gateway):
        for path in ("/club/v1/", "/club/v1/fleet", "/club/v1/feed"):
            real_gateway.script("GET", path, (401, _real("error-unauthorized")))
        assert feed.worker_step(wait_s=0) == feed.IDLE_S
        assert [r["path"] for r in real_gateway.requests] == ["/club/v1/"], "it went on after being refused"
        assert "does not accept this token" in feed.feed_status_text()

    def test_a_cursor_from_another_feed(self, real_gateway):
        real_gateway.script("GET", "/club/v1/feed", (200, _real("feed")), (409, _real("error-epoch-changed")),
                            (200, _real("feed")))
        feed.feed_step(wait_s=0)
        assert feed.feed_step(wait_s=0) == 0.0
        assert (_saved()["epoch"], _saved()["cursor"]) == (None, None)
        feed.feed_step(wait_s=0)
        assert "after" not in real_gateway.asked("/club/v1/feed")[-1]["query"]
        assert len(_rows("tracker_events")) == 7 and _saved()["cursor"] == REAL_CURSOR

    def test_a_copy_the_gateway_does_not_know_is_refused_on_every_call_but_the_first(self, real_gateway):
        refused = (409, {"error": {"code": "installation_mismatch", "fields": [],
                                   "message": "this club's token is bound to another installation"}})
        real_gateway.script("GET", "/club/v1/fleet", refused)
        real_gateway.script("GET", "/club/v1/feed", refused)
        assert feed.worker_step(wait_s=0) == feed.IDLE_S
        assert [r["path"] for r in real_gateway.requests] == ["/club/v1/", "/club/v1/fleet"]
        assert feed.FEED_STATE["hello"]["club_name"] == "Pwllheli SC", "GET / still answers a copy"
        assert "not the one the gateway knows" in feed.feed_status_text()
        ok, message = feed.identify(REAL_UNIT)
        assert not ok and "not the one the gateway knows" in message

    def test_identify(self, real_gateway):
        ok, message = feed.identify(REAL_UNIT)
        sent = real_gateway.requests[-1]
        assert ok and message == f"{REAL_UNIT} asked to flash for 2 minutes. It should start flashing within 1 minute."
        assert sent["body"] == {"on": True, "for_s": 120}
        assert re.fullmatch(r"[A-Za-z0-9_-]{8,64}", sent["headers"]["x-installation-id"]), (
            "a POST without an installation id the gateway accepts is answered 400")

    def test_identify_refused_says_which_field(self, real_gateway):
        real_gateway.script("POST", f"/club/v1/units/{REAL_UNIT}/identify", (422, _real("error-invalid")))
        ok, message = feed.identify(REAL_UNIT)
        assert not ok
        assert message == "The gateway did not accept that: for_s must be a whole number of seconds, 1..600."

    def test_identify_when_the_gateway_is_busy(self, real_gateway):
        busy = {"error": {"code": "busy", "message": "the gateway is busy; try again", "fields": []}}
        real_gateway.script("POST", f"/club/v1/units/{REAL_UNIT}/identify", (503, busy, {"Retry-After": "2"}))
        ok, message = feed.identify(REAL_UNIT)
        assert not ok and message == "The gateway is busy. Nothing was changed; try again in 2 seconds."
        assert feed.feed_step(wait_s=0) != feed.IDLE_S, "a busy moment stopped the feed"

    def test_identify_for_a_tracker_the_gateway_does_not_hold(self, real_gateway):
        real_gateway.script("POST", f"/club/v1/units/{REAL_UNIT}/identify", (404, {
            "error": {"code": "not_found", "message": "no such unit", "fields": []}}))
        ok, message = feed.identify(REAL_UNIT)
        assert not ok and "one of this club's trackers" in message

    def test_the_call_is_held_no_longer_than_the_gateway_allows(self, real_gateway, monkeypatch):
        root = _real("root")
        real_gateway.script("GET", "/club/v1/", (200, {**root, "limits": {**root["limits"], "feed_wait_max_s": 10.0}}))
        feed.hello_step()
        asked = []
        real = feed._call
        monkeypatch.setattr(feed, "_call", lambda cfg, method, path, **k: asked.append(path) or real(
            cfg, method, "/feed?wait=0", **k))
        feed.feed_step()
        assert asked == ["/feed?wait=10"]


# ---------------------------------------------------------------------------
# What a review of the first version found
# ---------------------------------------------------------------------------
def _locked(*args, **kwargs):
    raise sqlite3.OperationalError("database is locked")


class TestALockedRaceDatabaseIsNotNoTrackers:
    """track.gateway_tracker_ids() answers with an empty set when the race
    database is locked. Taken as "no trackers", every item was dropped as
    another club's and the cursor moved past them for good."""

    def test_nothing_is_dropped_and_the_cursor_stays(self, gateway, monkeypatch):
        gateway.script("GET", "/club/v1/feed", _feed_reply(STATUS, CLAIM))
        with monkeypatch.context() as during:
            during.setattr(track, "get_db", _locked)
            assert track.gateway_tracker_ids() == set(), "the push's reading is unchanged"
            assert feed.feed_step(wait_s=0) == feed.BACKOFF_FIRST_S
            assert _rows("tracker_events") == [] and _saved()["cursor"] is None
            assert feed.FEED_STATE["other_unit_items"] == 0
            assert "could not be stored yet" in feed.feed_status_text()
        feed.feed_step(wait_s=0)
        assert "after" not in gateway.asked("/club/v1/feed")[-1]["query"], "the batch was not asked for again"
        assert len(_rows("tracker_events")) == 1 and _saved()["cursor"] == CURSOR

    def test_the_summary_held_is_not_emptied(self, gateway, monkeypatch):
        assert feed.fleet_step() is True
        with monkeypatch.context() as during:
            during.setattr(track, "get_db", _locked)
            assert feed.fleet_step() is False
        assert [r["unit"] for r in _rows("tracker_fleet")] == ["ISORA1"]


class TestNoProxyForAGatewayOnThisPc:
    """A call to http://127.0.0.1 handed to a system proxy gives the proxy the
    token in clear, and the proxy then calls its own 127.0.0.1."""

    def test_the_call_goes_straight_to_the_gateway(self, gateway, monkeypatch):
        proxy = FakeGateway()
        try:
            monkeypatch.setenv("http_proxy", proxy.url)
            monkeypatch.setenv("HTTP_PROXY", proxy.url)
            monkeypatch.delenv("no_proxy", raising=False)
            monkeypatch.delenv("NO_PROXY", raising=False)
            # The openers are made when the module is loaded, as the app's are
            # made when it starts: with the proxy already set.
            monkeypatch.setattr(feed, "_OPENER", feed._make_opener(local=False))
            monkeypatch.setattr(feed, "_LOCAL_OPENER", feed._make_opener(local=True))
            assert feed.hello_step() == 0.0
            feed.feed_step(wait_s=0)
            assert proxy.requests == [], "the token was handed to the proxy"
            assert [r["path"] for r in gateway.requests] == ["/club/v1/", "/club/v1/feed"]
        finally:
            proxy.close()

    def test_a_gateway_elsewhere_keeps_the_system_proxy(self, monkeypatch):
        """A club may need one to reach the internet at all, and that call is https."""
        import urllib.request
        used = []
        monkeypatch.setattr(feed._OPENER, "open", lambda request, timeout=None: used.append("system") or (
            _ for _ in ()).throw(OSError("stopped here")))
        monkeypatch.setattr(feed._LOCAL_OPENER, "open", lambda request, timeout=None: used.append("none") or (
            _ for _ in ()).throw(OSError("stopped here")))
        for address in ("https://gateway.example.org/club/v1/", "http://127.0.0.1:8095/club/v1/",
                        "http://localhost:8095/club/v1/", "http://[::1]:8095/club/v1/"):
            with pytest.raises(OSError):
                feed._open(urllib.request.Request(address), 1)
        assert used == ["system", "none", "none", "none"]
        assert not any(isinstance(h, urllib.request.ProxyHandler) for h in feed._LOCAL_OPENER.handlers)


class TestAGatewayAtFaultIsNotCalledInATightLoop:
    def test_a_refusal_of_a_call_that_carried_no_cursor_backs_off(self, gateway):
        """409 epoch_changed means "forget your cursor". With none to forget,
        the next call is the same call and gets the same answer."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM), (409, _error("epoch_changed")))
        feed.feed_step(wait_s=0)
        waits = [feed.feed_step(wait_s=0) for _ in range(4)]
        assert waits == [0.0, 5.0, 10.0, 20.0]
        told = [e for e in ro.get_events(None, limit=50) if "restored or replaced" in (e["label"] or "")]
        assert len(told) == 1, "the same notice was raised on every pass"

    def test_a_cursor_that_has_expired_and_is_named_again_backs_off(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM), (410, _error("cursor_expired", oldest="o.1.a")))
        feed.feed_step(wait_s=0)
        assert feed.feed_step(wait_s=0) == 0.0, "the cursor was replaced by a different one"
        assert _saved()["cursor"] == "o.1.a"
        assert [feed.feed_step(wait_s=0) for _ in range(2)] == [5.0, 10.0], "it named the cursor it was just sent"
        told = [e for e in ro.get_events(None, limit=50) if "was not received" in (e["label"] or "")]
        assert len(told) == 1

    def test_a_gateway_that_takes_each_cursor_and_then_refuses_it(self, gateway):
        """Every call changes what the next one sends, so each alone looks like
        progress. The second refusal within a few minutes is backed off."""
        gateway.script("GET", "/club/v1/feed", lambda request: (409, _error("epoch_changed")) if (
            "after" in request["query"]) else _feed_reply(CLAIM))
        waits = [feed.feed_step(wait_s=0) for _ in range(4)]
        assert waits == [0.0, 0.0, 0.0, 5.0]
        assert len(_rows("tracker_events")) == 1


class TestANumberTooLargeToHold:
    """JSON sets no limit on a number. float() of a four-hundred-digit one and
    a whole number past 64 bits both raised, the batch was never committed and
    the same batch failed for ever."""

    def test_the_readers_give_none(self):
        assert feed._float(10 ** 400) is None and feed._int(10 ** 400) is None
        assert feed._int(2 ** 63) is None and feed._int(-(2 ** 63)) is None
        assert feed._int(2 ** 63 - 1) == 2 ** 63 - 1 and feed._int("12") == 12 and feed._float("1e999") is None

    def test_the_item_is_set_aside_and_the_rest_of_the_batch_is_stored(self, gateway):
        huge = {**CLAIM, "kind": 2 ** 70, "t_utc": "2027-04-10T12:00:00.000Z"}
        odd = {**CLAIM, "claim_id": 10 ** 30, "sog_kn": 10 ** 400, "seg_gap_ms": 2 ** 64,
               "conflicts_with": [10 ** 40, 3], "t_utc": "2027-04-10T12:00:01.000Z"}
        gateway.script("GET", "/club/v1/feed", _feed_reply(
            huge, odd, {**STATUS, "battery_mv": 10 ** 400, "plmn": 2 ** 80}, CLAIM))
        assert feed.feed_step(wait_s=0) == 0.0
        assert _saved()["cursor"] == CURSOR
        kept = _rows("tracker_events")
        assert len(kept) == 2 and feed.FEED_STATE["unreadable_items"] == 1
        stored_odd = next(c for c in kept if c["claim_id"] is None)
        assert (stored_odd["sog_kn"], stored_odd["seg_gap_ms"], stored_odd["conflicts"]) == (None, None, "[3]")
        assert (_rows("tracker_status")[0]["battery_mv"], _rows("tracker_status")[0]["plmn"]) == (None, None)

    def test_an_item_that_cannot_be_stored_at_all_does_not_take_the_batch_with_it(self, gateway, monkeypatch):
        real = feed._store_claim

        def store(db, item, *rest):
            if item.get("claim_id") == 13:
                db.execute("INSERT INTO tracker_status (unit) VALUES ('half-written')")
                raise OverflowError("Python int too large to convert to SQLite INTEGER")
            return real(db, item, *rest)

        monkeypatch.setitem(feed._ITEM_STORES, "claim", store)
        gateway.script("GET", "/club/v1/feed", _feed_reply(
            {**CLAIM, "claim_id": 13, "t_utc": "2027-04-10T12:00:00.000Z"}, CLAIM))
        assert feed.feed_step(wait_s=0) == 0.0
        assert [c["claim_id"] for c in _rows("tracker_events")] == [3312] and _rows("tracker_status") == []
        assert feed.FEED_STATE["unreadable_items"] == 1 and _saved()["cursor"] == CURSOR


class TestTheFeedAndTheSummaryBackOffApart:
    def test_a_summary_that_answers_does_not_reset_a_failing_feed(self, gateway):
        gateway.script("GET", "/club/v1/feed", (503, _error("busy")))
        assert feed.feed_step(wait_s=0) == 5.0
        assert feed.fleet_step() is True
        assert feed.feed_step(wait_s=0) == 10.0
        assert feed.fleet_step() is True
        assert feed.feed_step(wait_s=0) == 20.0
        assert "the gateway answered 503" in feed.feed_status_text()

    def test_a_failing_summary_does_not_hold_the_feed_back(self, gateway):
        gateway.script("GET", "/club/v1/fleet", (500, _error("server_error")))
        now = time.time()
        assert feed.worker_step(now=now, wait_s=0) == feed.EMPTY_PAUSE_S
        assert len(gateway.asked("/club/v1/feed")) == 1
        feed.worker_step(now=now + 1, wait_s=0)
        assert len(gateway.asked("/club/v1/feed")) == 2 and len(gateway.asked("/club/v1/fleet")) == 1
        text = feed.feed_status_text()
        assert text.startswith("Gateway feed: working") and "summary was not fetched" in text


def _stamped(pc_mid_s, pc_ahead_s, round_trip_s=0.1):
    """A reply as the real gateway stamps it: its own clock cut to the second."""
    gateway_s = int(pc_mid_s - pc_ahead_s)
    stamp = datetime.fromtimestamp(gateway_s, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return feed.Reply(200, {"now_utc": stamp}, {}, pc_mid_s - round_trip_s / 2, pc_mid_s + round_trip_s / 2)


class TestAClockStampedToTheWholeSecond:
    """The gateway's now_utc has no fraction. Read as an exact instant, a PC
    three tenths of a second out measured anything from 0.3 to 1.3 s, and the
    warning came and went with each reply."""

    def test_a_clock_within_a_second_is_never_warned_of(self):
        for mid in (1_800_000_001.25, 1_800_000_002.40, 1_800_000_003.29, 1_800_000_004.95):
            feed._note_clock(_stamped(mid, pc_ahead_s=0.3))
            assert feed._clock_text(*feed._clock_reading()) == ""
        assert abs(feed.clock_offset_s()) <= 0.5

    def test_a_clock_five_seconds_out_is_warned_of_in_the_same_words_each_time(self):
        said = set()
        for mid in (1_800_000_001.25, 1_800_000_002.70, 1_800_000_003.15, 1_800_000_004.60, 1_800_000_005.99,
                    1_800_000_007.01, 1_800_000_008.50):
            feed._note_clock(_stamped(mid, pc_ahead_s=5.2))
            said.add(feed._clock_text(*feed._clock_reading()))
        assert said == {" This PC's clock is about 5 s ahead of the gateway's: check the PC's time."}

    def test_only_the_last_few_replies_are_kept(self):
        for second in range(20):
            feed._note_clock(_stamped(1_800_000_000.5 + second, pc_ahead_s=0.0))
        assert len(feed.FEED_STATE["clock_readings"]) == feed.CLOCK_READINGS_KEPT

    def test_the_real_gateway_s_stamp_from_end_to_end(self, real_gateway):
        for _ in range(3):
            feed.hello_step()
        assert abs(feed.clock_offset_s()) <= 0.6 and "clock" not in feed.feed_status_text()


class TestOnlyAClubApiReplyCountsAsTheGatewayWorking:
    """Any web server answers 200 to something."""

    PAGE = b"<!doctype html><html><body><h1>It works!</h1></body></html>"

    def test_a_web_page_at_the_address_is_not_a_gateway(self, gateway):
        gateway.script("GET", "/club/v1/", (200, self.PAGE))
        assert feed.worker_step(wait_s=0) == feed.BACKOFF_FIRST_S
        assert [r["path"] for r in gateway.requests] == ["/club/v1/"]
        assert feed.FEED_STATE["hello"] is None
        text = feed.feed_status_text()
        assert text.startswith("Gateway feed: never reached") and "not as a tracker gateway" in text

    def test_json_that_is_not_the_club_api_s_is_not_a_gateway_either(self, gateway):
        gateway.script("GET", "/club/v1/", (200, {"status": "ok"}))
        assert feed.hello_step() == feed.BACKOFF_FIRST_S and feed.FEED_STATE["hello"] is None

    @pytest.mark.parametrize("answer", [
        PAGE, b"[]", b'[{"type": "claim"}]',
        {"items": [], "next": "x.1.y"},                      # no epoch
        {"epoch": "", "items": [], "next": "x.1.y"},
        {"epoch": EPOCH, "next": "x.1.y"},                   # no items
        {"epoch": EPOCH, "items": {"0": CLAIM}, "next": "x.1.y"},
    ])
    def test_a_feed_reply_needs_its_items_and_its_epoch(self, gateway, answer):
        gateway.script("GET", "/club/v1/feed", _feed_reply(STATUS), (200, answer))
        feed.feed_step(wait_s=0)
        assert feed.feed_step(wait_s=0) == feed.BACKOFF_FIRST_S
        assert (_saved()["epoch"], _saved()["cursor"]) == (EPOCH, CURSOR), "the epoch or cursor held was overwritten"
        assert _rows("tracker_events") == []
        assert "not as a tracker gateway" in feed.feed_status_text()

    def test_a_summary_needs_its_units(self, gateway):
        feed.fleet_step()
        gateway.script("GET", "/club/v1/fleet", (200, self.PAGE))
        assert feed.fleet_step() is False
        gateway.script("GET", "/club/v1/fleet", (200, {"fleet": [FLEET_UNIT]}))
        assert feed.fleet_step() is False
        assert [r["unit"] for r in _rows("tracker_fleet")] == ["ISORA1"], "the summary held was emptied"


class TestAFullStatusOlderThanAShortOne:
    SHORT = {"seq": 5200, "type": "status", "unit": "ISORA1", "full": False, "t_utc": "2027-04-10T10:30:00Z",
             "received_utc": "2027-04-10T10:30:01Z", "link": "sat", "mode": "race", "battery_pct": 85,
             "battery_mv": 3990, "gps_fix": True}

    def test_it_still_brings_what_only_a_full_one_carries(self, gateway):
        """A short status rides on every position message, so a full one made
        just before it and delivered just after it is older than the row. It
        was thrown away whole, firmware and course with it."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(self.SHORT, STATUS))
        feed.feed_step(wait_s=0)
        (row,) = _rows("tracker_status")
        assert (row["battery_pct"], row["link"], row["t_utc"]) == (85, "sat", "2027-04-10T10:30:00Z"), (
            "the older status replaced the newer battery")
        assert (row["firmware"], row["course_id"], row["unsent"], row["charger_on"]) == ("0.10", 413, 6, 0)
        assert row["full_t_utc"] == "2027-04-10T10:02:30Z"

    def test_but_not_over_a_newer_full_one(self, gateway):
        older = {**STATUS, "t_utc": "2027-04-10T09:00:00Z", "firmware": "0.09", "unsent": 99}
        gateway.script("GET", "/club/v1/feed", _feed_reply(self.SHORT, STATUS, older))
        feed.feed_step(wait_s=0)
        (row,) = _rows("tracker_status")
        assert (row["firmware"], row["unsent"], row["battery_pct"]) == ("0.10", 6, 85)


class TestANoticeIsShownForADay:
    def _raise_one(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply(CLAIM), (409, _error("epoch_changed")), _feed_reply())
        for _ in range(3):
            feed.feed_step(wait_s=0)

    def test_it_is_shown_with_its_time(self, gateway):
        self._raise_one(gateway)
        raised = datetime.fromtimestamp(feed._utc_ms(_saved()["notice_utc"]) / 1000.0)
        assert f" At {raised:%H:%M} on {raised.day} {raised:%b}: The tracker gateway's record was restored" in (
            feed.feed_status_text())

    def test_it_is_dropped_after_twenty_four_hours(self, gateway):
        self._raise_one(gateway)
        feed._update_feed_row(notice_utc=feed._iso_utc(time.time() - 23 * 3600))
        assert "restored or replaced" in feed.feed_status_text()
        feed._update_feed_row(notice_utc=feed._iso_utc(time.time() - 25 * 3600))
        text = feed.feed_status_text()
        assert "restored or replaced" not in text and text.startswith("Gateway feed: working")

    def test_it_is_cleared_when_the_address_changes(self, gateway):
        self._raise_one(gateway)
        other = FakeGateway()
        try:
            _settings(gateway_api_url=other.url, gateway_api_token=TOKEN)
            assert "restored or replaced" not in feed.feed_status_text()
            assert (_saved()["notice"], _saved()["notice_utc"]) == (None, None)
            _settings(gateway_api_url=gateway.url, gateway_api_token=TOKEN)
            assert "restored or replaced" not in feed.feed_status_text(), "it came back with the old address"
        finally:
            other.close()

    def test_the_same_thing_again_after_a_day_is_said_again(self, gateway):
        feed.feed_step(wait_s=0)
        feed._raise_notice(feed.EPOCH_NOTICE)
        feed._raise_notice(feed.EPOCH_NOTICE)
        feed._update_feed_row(notice_utc=feed._iso_utc(time.time() - 25 * 3600))
        feed._raise_notice(feed.EPOCH_NOTICE)
        told = [e for e in ro.get_events(None, limit=50) if "restored or replaced" in (e["label"] or "")]
        assert len(told) == 2 and "restored or replaced" in feed.feed_status_text()


class TestTheInstallationIdIsNotLostToAPassingFault:
    def _unreadable(self, monkeypatch):
        real = Path.read_text

        def read_text(self, *args, **kwargs):
            if self.name == feed.INSTALLATION_ID_FILE:
                raise PermissionError(13, "the file is in use by another process")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)

    def test_a_file_that_cannot_be_read_is_not_replaced(self, gateway, monkeypatch):
        """A virus scanner holding the file for a moment made a new id, and the
        gateway then refused the hut until its operator released it."""
        made = feed.installation_id()
        feed.forget_installation_id()                     # as after a restart
        with monkeypatch.context() as during:
            self._unreadable(during)
            with pytest.raises(OSError):
                feed.installation_id()
            assert feed.feed_step(wait_s=0) == feed.BACKOFF_FIRST_S
            assert gateway.requests == [], "it called under some other name"
        assert feed.installation_id_path().read_text(encoding="ascii").strip() == made
        assert feed.installation_id() == made
        feed.feed_step(wait_s=0)
        assert gateway.requests[-1]["headers"]["x-installation-id"] == made

    def test_once_read_it_is_held(self, gateway, monkeypatch):
        made = feed.installation_id()
        self._unreadable(monkeypatch)
        assert feed.installation_id() == made
        feed.installation_id_path().unlink()
        assert feed.installation_id() == made

    @pytest.mark.parametrize("held", ["", "\n", "short", "not an id at all!", "a" * 65])
    def test_an_empty_or_malformed_file_is_replaced(self, gateway, held):
        path = feed.installation_id_path()
        path.write_text(held, encoding="ascii")
        made = feed.installation_id()
        assert made != held.strip() and re.fullmatch(r"[0-9a-f]{32}", made)
        assert path.read_text(encoding="ascii").strip() == made

    def test_a_file_that_is_not_text_is_replaced(self, gateway):
        feed.installation_id_path().write_bytes(b"\xff\xfe\x00\x01")
        assert re.fullmatch(r"[0-9a-f]{32}", feed.installation_id())

    def test_one_written_by_hand_to_the_gateway_s_rule_is_kept(self, gateway):
        feed.installation_id_path().write_text("hut-pc_2026\n", encoding="ascii")
        assert feed.installation_id() == "hut-pc_2026"


class TestAReplyToACallMadeWithOldSettings:
    def test_it_is_not_stored_against_the_new_gateway(self, gateway):
        """The feed call is held open for 25 seconds, long enough for somebody
        to save a different gateway in Settings."""
        other = FakeGateway()
        try:
            def served(request):
                _settings(gateway_api_url=other.url, gateway_api_token=TOKEN)     # saved while the call was out
                return _feed_reply(STATUS, CLAIM)

            gateway.script("GET", "/club/v1/feed", served)
            gateway.script("GET", "/club/v1/fleet", lambda request: served(request) and (200, {"units": [FLEET_UNIT]}))
            assert feed.feed_step(wait_s=0) == feed.EMPTY_PAUSE_S
            assert _rows("tracker_events") == [] and _rows("tracker_status") == []
            assert (_saved()["epoch"], _saved()["cursor"]) == (None, None)
            assert feed.clock_offset_s() is None, "the old gateway's clock was measured against"
            feed.feed_step(wait_s=0)
            assert len(other.asked("/club/v1/feed")) == 1 and "after" not in other.asked("/club/v1/feed")[0]["query"]

            _settings(gateway_api_url=gateway.url, gateway_api_token=TOKEN)
            assert feed.fleet_step() is False and _rows("tracker_fleet") == []
        finally:
            other.close()

    def test_a_changed_token_counts_too(self, gateway):
        gateway.script("GET", "/club/v1/", lambda request: _settings(
            gateway_api_url=gateway.url, gateway_api_token="another-token") or (200, HELLO))
        assert feed.hello_step() == feed.EMPTY_PAUSE_S
        assert feed.FEED_STATE["hello"] is None


def _old_fix(battery, age_s, unique_id="ISORA1"):
    track.insert_positions([{"device_id": "1", "unique_id": unique_id, "name": "", "lat": 52.88, "lon": -4.40,
                             "speed_kn": 0.0, "course_deg": 0.0, "fix_time": time.time() - age_s,
                             "battery_pct": battery}], accept_late=True)


class TestTheFeedSValuesAreUsedOnlyWhileTheyAreTheFresher:
    def test_a_summary_fetched_ten_minutes_ago_is_not_shown_as_now(self, gateway, logged_in_client):
        """The stored row said 87% twelve seconds ago for as long as it sat
        there, however long ago the feed had last been read."""
        _old_fix(41, 7200)
        feed.fleet_step()
        with feed._feed_db() as db:
            db.execute("UPDATE tracker_fleet SET fetched_at = fetched_at - 600")
            db.commit()
        assert feed.gateway_health() == {}
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "41%" in page and "87%" not in page and "tracker-feed-summary" not in page
        assert "tracker(s) reporting (a fix within the last hour)" in page
        answer = logged_in_client.get("/api/trackers/status").get_json()
        assert (answer["report"]["ISORA1"]["battery"], answer["report"]["ISORA1"]["rag"]) == (41, "red")
        assert answer["heard_from_feed"] is False

    def test_nor_is_a_status_once_the_feed_has_gone_unanswered(self, gateway):
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60))
        gateway.script("GET", "/club/v1/feed", _feed_reply({**STATUS, "t_utc": recent, "received_utc": recent}))
        feed.feed_step(wait_s=0)
        assert feed.gateway_health()["ISORA1"]["battery_pct"] == 87
        feed.FEED_STATE["feed"]["ok_at"] -= 600
        assert feed.gateway_health() == {}

    def test_nor_is_anything_once_the_feed_has_been_stopped(self, gateway, logged_in_client):
        _old_fix(41, 7200)
        feed.fleet_step()
        assert feed.tracker_report()["ISORA1"]["battery"] == 87
        gateway.script("GET", "/club/v1/feed", (401, _error("unauthorized")))
        feed.feed_step(wait_s=0)
        assert feed.gateway_health() == {} and feed.tracker_report()["ISORA1"]["battery"] == 41
        assert "87%" not in logged_in_client.get("/trackers").get_data(as_text=True)

    def test_a_position_newer_than_the_summary_keeps_its_own_age_and_battery(self, gateway, logged_in_client):
        """A tracker racing sends a position every few seconds; the summary is
        fetched once a minute and said "heard 12 s ago" when it was."""
        _old_fix(41, 3)
        feed.fleet_step()
        row = feed.tracker_report()["ISORA1"]
        assert (row["text"], row["battery"]) == ("just now", 41) and not row.get("heard_from_feed")
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "tracker(s) reporting (a fix within the last hour)" in page
        assert "race · phone signal · firmware 0.10" in page, "the line beneath is still the tracker's own"

    def test_where_the_feed_is_the_fresher_the_count_is_not_called_fixes(self, gateway, logged_in_client):
        _old_fix(41, 7200)
        feed.fleet_step()
        page = logged_in_client.get("/trackers").get_data(as_text=True)
        assert "1 of 1 tracker(s) heard from in the last hour." in page and "a fix within" not in page.split(
            "trackersSummary")[1].split("</span>")[0]
        answer = logged_in_client.get("/api/trackers/status").get_json()
        assert answer["heard_from_feed"] is True and answer["reporting"] == 1
        assert "heard from in the last hour" in page.split("<script", 1)[1], "the repaint would put the old words back"


class TestEveryScreenReadsTheSameBattery:
    def _on_a_boat(self):
        now = "2026-12-16T09:00:00"
        with ro.get_db() as db:
            boat_id = int(db.execute(
                "INSERT INTO boats (boat_name, sail_no, status, created_at, updated_at)"
                " VALUES ('Jackknife', 'GBR 1', 'ACTIVE', ?, ?)", (now, now)).lastrowid)
            db.execute("UPDATE trackers SET boat_id = ? WHERE unique_id = 'ISORA1'", (boat_id,))
            db.commit()

    def test_the_dashboard_warning_and_the_assistant_agree_with_the_trackers_page(self, gateway, logged_in_client):
        """Both read the newest fix alone, so the dashboard warned of a flat
        tracker that the Trackers page showed at 87%."""
        from routes import assistant_reads
        self._on_a_boat()
        _old_fix(10, 7200)
        assert [w["unique_id"] for w in track.low_battery_trackers()] == ["ISORA1"], "before the feed is read"
        feed.fleet_step()
        assert track.low_battery_trackers() == []
        assert "battery 87%" in assistant_reads.tracker_status({})
        assert "87%" in logged_in_client.get("/trackers").get_data(as_text=True)
        assert logged_in_client.get("/api/trackers/status").get_json()["report"]["ISORA1"]["battery"] == 87

    def test_a_battery_the_tracker_reports_low_is_warned_of(self, gateway):
        from routes import assistant_reads
        self._on_a_boat()
        _old_fix(80, 7200)
        gateway.script("GET", "/club/v1/fleet", (200, {"units": [
            {**FLEET_UNIT, "state": {**FLEET_UNIT["state"], "battery_pct": 9}}]}))
        feed.fleet_step()
        (warned,) = track.low_battery_trackers()
        assert (warned["unique_id"], warned["battery"], warned["boat_name"]) == ("ISORA1", 9, "Jackknife")
        assert "battery 9%" in assistant_reads.tracker_status({})

    def test_all_of_them_go_through_the_one_helper(self):
        import inspect
        import routes.api as api_routes
        import routes.assistant_reads as assistant_reads
        import routes.trackers as trackers_routes
        for function in (track.low_battery_trackers, assistant_reads.tracker_status,
                         api_routes.api_trackers_status, trackers_routes.trackers_page):
            source = inspect.getsource(function)
            assert "gatewayfeed.tracker_report(" in source and "tracker_report_status(" not in source


class TestTextFromTheGatewayIsCut:
    LONG = "the database is on fire\nand so is the next line\t" * 400

    def test_in_the_status_line(self, gateway):
        gateway.script("GET", "/club/v1/feed", (500, _error("server_error", self.LONG)))
        feed.feed_step(wait_s=0)
        text = feed.feed_status_text()
        assert "the database is on fire and so is the next line" in text
        assert "\n" not in text and "\t" not in text and len(text) < 400
        assert len(_saved()["last_error"]) <= feed.SAID_MAX_CHARS

    def test_in_what_identify_says(self, gateway):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (400, _error("bad_request", self.LONG)))
        ok, message = feed.identify("ISORA1")
        assert not ok and "\n" not in message and len(message) < 300
        fields = [{"path": "for_s", "problem": self.LONG}] * 50
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (422, {
            "error": {"code": "invalid", "message": "no", "fields": fields}}))
        ok, message = feed.identify("ISORA1")
        assert not ok and "\n" not in message and len(message) < 300

    def test_in_what_is_stored_of_an_item(self, gateway):
        gateway.script("GET", "/club/v1/feed", _feed_reply({**CLAIM, "kind": 9, "kind_name": self.LONG,
                                                            "mark_code": "T\nU" * 500}))
        feed.feed_step(wait_s=0)
        (claim,) = _rows("tracker_events")
        assert len(claim["kind_name"]) <= feed.SAID_MAX_CHARS and "\n" not in claim["mark_code"]

    def test_one_line_cuts_and_says_so(self):
        assert feed._one_line("  a\r\n b\x00\x07 ") == "a b"
        cut = feed._one_line("x" * 500)
        assert len(cut) == feed.SAID_MAX_CHARS and cut.endswith("…")


def _make_user(username, role, password="a-long-enough-password"):
    from werkzeug.security import generate_password_hash
    now = "2026-12-16T09:00:00"
    with ro.get_db() as db:
        db.execute(
            "INSERT INTO users (username, password_hash, display_name, role, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?)",
            (username, generate_password_hash(password), username.title(), role, now, now))
        db.commit()
    return password


def _post_with_csrf(client, url, data):
    with client.session_transaction() as session:
        session["_csrf_token"] = "test-csrf-token"
    return client.post(url, data={**data, "_csrf_token": "test-csrf-token"})


class TestWhoMayPressIdentify:
    def test_a_race_officer_who_is_not_an_admin_may(self, gateway, client):
        """It is how the tracker for a boat is picked out of a box of them on
        race morning."""
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        password = _make_user("ro", "race_officer")
        assert _post_with_csrf(client, "/login", {"username": "ro", "password": password}).status_code == 302
        resp = _post_with_csrf(client, "/trackers/identify", {"unique_id": "ISORA1"})
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/trackers")
        assert gateway.requests[-1]["path"] == "/club/v1/units/ISORA1/identify"
        assert gateway.requests[-1]["body"] == {"on": True, "for_s": feed.IDENTIFY_DEFAULT_S}
        page = client.get("/trackers").get_data(as_text=True)
        assert "It should start flashing within 5 minutes." in page and ">Identify<" in page

    def test_somebody_who_has_not_logged_in_is_turned_away(self, gateway, client):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        for url in ("/trackers/identify", "/admin/trackers/identify"):
            resp = _post_with_csrf(client, url, {"unique_id": "ISORA1"})
            assert resp.status_code in (302, 401, 403)
            assert resp.status_code != 302 or "/login" in resp.headers["Location"]
        assert gateway.requests == [], "the gateway was called for somebody not logged in"

    def test_nor_without_the_form_s_token(self, gateway, logged_in_client):
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, IDENTIFY))
        resp = logged_in_client.post("/trackers/identify", data={"unique_id": "ISORA1", "_csrf_token": "forged"})
        assert resp.status_code in (400, 403) and gateway.requests == []


# ---------------------------------------------------------------------------
# The installation id's home
# ---------------------------------------------------------------------------
class Upload:
    """A backup ZIP as the restore form hands it over."""

    def __init__(self, path):
        self.filename = "backup.zip"
        self._path = path

    def save(self, destination):
        Path(destination).write_bytes(Path(self._path).read_bytes())


class TestTheInstallationIdNeverTravelsInABackup:
    """It is in data/ so that an upgrade keeps it. A backup opened on another
    PC must still be a stranger to the gateway, or it could act as the hut."""

    def test_it_is_named_as_the_one_file_no_backup_holds(self):
        from core import backup
        assert backup.NEVER_IN_A_BACKUP == {"data/" + feed.INSTALLATION_ID_FILE}
        for name in ("data/installation_id.txt", "data\\installation_id.txt", "/data/Installation_ID.TXT"):
            assert backup.never_in_a_backup(name)
            assert backup.safe_restore_member_name(name) is None
        assert backup.restore_member_destination("data/installation_id.txt") is None
        assert not backup.never_in_a_backup("data/marks.json")
        assert not any(backup.backup_member_is_for_section("data/installation_id.txt", s["id"])
                       for s in backup.BACKUP_SECTION_DEFINITIONS)

    def test_no_section_puts_it_in_even_if_asked_to(self, gateway, tmp_path):
        from core import backup
        made = feed.installation_id()
        with zipfile.ZipFile(tmp_path / "asked.zip", "w") as archive:
            assert backup.add_file_to_backup(archive, feed.installation_id_path(), "data/installation_id.txt") is False
            assert backup.add_directory_to_backup(archive, Path(appstate.DATA_DIR)) > 0
            assert "data/marks.json" in archive.namelist()
            assert not any("installation" in name.lower() for name in archive.namelist())
        with zipfile.ZipFile(tmp_path / "asked.zip") as archive:
            assert not any(made.encode() in archive.read(name) for name in archive.namelist())

    def test_the_off_site_backup_does_not_carry_it(self, gateway):
        import inspect
        from core import backup, offsite
        feed.feed_step(wait_s=0)                          # so that there is a feed database to back up
        made = feed.installation_id()
        assert "backup.create_data_backup_zip(" in inspect.getsource(offsite.run_offsite_backup_once), (
            "the off-site copy is no longer built by the builder this test checks")
        passphrase = "a passphrase for the test" if backup.encryption_available() else ""
        zip_path, _ = backup.create_data_backup_zip(offsite.DEFAULT_OFFSITE_SECTIONS, passphrase=passphrase)
        try:
            with backup.open_backup_zip(zip_path, passphrase) as archive:
                assert "data/gateway_feed.db" in archive.namelist()
                assert not any("installation" in name.lower() for name in archive.namelist())
                assert not any(made.encode() in archive.read(name) for name in archive.namelist())
        finally:
            Path(zip_path).unlink(missing_ok=True)

    def test_a_restore_neither_writes_it_nor_removes_it(self, gateway):
        """Even from a ZIP somebody has added another PC's id to by hand."""
        made = feed.installation_id()
        sections = ["gateway_feed", "marks_courses", "polars_sailcharts", "branding"]
        zip_path, _ = ro.create_data_backup_zip(sections)
        try:
            with zipfile.ZipFile(zip_path, "a") as archive:
                archive.writestr("data/installation_id.txt", "0" * 32 + "\n")
            result = ro.restore_data_backup_zip(Upload(zip_path), sections)
        finally:
            Path(zip_path).unlink(missing_ok=True)
        assert result["ok"]
        assert feed.installation_id_path().read_text(encoding="ascii").strip() == made
        feed.forget_installation_id()
        assert feed.installation_id() == made

    def test_a_restore_onto_a_pc_with_no_id_leaves_it_with_none(self, gateway):
        zip_path, _ = ro.create_data_backup_zip(["marks_courses"])
        try:
            with zipfile.ZipFile(zip_path, "a") as archive:
                archive.writestr("data/installation_id.txt", "0" * 32 + "\n")
            assert not feed.installation_id_path().exists()
            ro.restore_data_backup_zip(Upload(zip_path), ["marks_courses"])
        finally:
            Path(zip_path).unlink(missing_ok=True)
        assert not feed.installation_id_path().exists(), "the hut's id arrived in a backup"

    def test_it_is_not_committed_and_not_shipped_in_a_release(self):
        root = Path(ro.__file__).parent
        assert "data/installation_id.txt" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
        packager = (root / "scripts" / "build_release_zip.py").read_text(encoding="utf-8")
        files = packager.split("EXCLUDE_FILES = {", 1)[1].split("}", 1)[0]
        assert 'str(Path("data") / "installation_id.txt")' in files

    def test_the_documents_say_where_it_is_and_no_longer_to_copy_it_from_runtime(self):
        docs = Path(ro.__file__).parent / "docs"
        for name in ("DATA_AND_BACKUP.md", "DEPLOYMENT_WINDOWS.md", "TRACKING.md", "DEVELOPER_NOTES.md"):
            text = (docs / name).read_text(encoding="utf-8")
            assert "installation_id.txt" in text, name
            assert "runtime/installation_id.txt" not in text and "runtime\\installation_id.txt" not in text, name
        assert "`data/installation_id.txt`" in (docs / "TRACKING.md").read_text(encoding="utf-8")


class TestATestNeverReadsADevelopersOwnId:
    def test_the_sandbox_does_not_inherit_it(self, tmp_path, monkeypatch):
        """tests/conftest.py copies the real data folder for every test."""
        from tests import conftest
        real = tmp_path / "a_developers_data"
        real.mkdir()
        (real / "installation_id.txt").write_text("d" * 32 + "\n", encoding="ascii")
        (real / "marks.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(conftest, "_REAL_DATA_DIR", real)
        conftest._copy_real_data_into(tmp_path / "copied")
        assert (tmp_path / "copied" / "marks.json").exists()
        assert not (tmp_path / "copied" / "installation_id.txt").exists()

    def test_each_test_starts_with_none_and_makes_its_own(self, client):
        assert not feed.installation_id_path().exists()
        assert Path(appstate.DATA_DIR).name == "data_sandbox"
        assert feed.installation_id_path().parent == Path(appstate.DATA_DIR)


class TestTheDocuments:
    def test_an_installation_already_backing_up_off_site_is_told_to_tick_the_new_section(self):
        """It keeps its saved list of sections, as with phone notifications."""
        text = (Path(ro.__file__).parent / "docs" / "DATA_AND_BACKUP.md").read_text(encoding="utf-8")
        (entry,) = [line for line in text.splitlines() if line.startswith("- **Tracker claims and status**")]
        (pattern,) = [line for line in text.splitlines() if line.startswith("- **Phone notifications**")]
        said = "keeps its saved list of sections: tick this one under **Settings → Off-site backup**."
        assert said in pattern and said in entry


class TestTheSandboxForRunningTheTwoTogether:
    """scripts/gateway_e2e is run by hand. These only hold the scripts to what
    the gateway's configuration and this app's settings need of them."""

    ROOT = Path(ro.__file__).parent / "scripts" / "gateway_e2e"

    def test_the_scripts_compile(self):
        import py_compile
        for name in ("setup_gateway.py", "run_ro.py", "look.py"):
            py_compile.compile(str(self.ROOT / name), doraise=True)

    def test_setup_writes_the_club_api_section_and_keeps_the_token_out_of_it(self):
        source = (self.ROOT / "setup_gateway.py").read_text(encoding="utf-8")
        assert '"club_api": {"host": "127.0.0.1", "port": CLUB_API_PORT' in source
        assert "CLUB_API_PORT = 8096" in source, "8095 is the club API's default; a real one may be running"
        assert 'hashlib.sha256(saved["club_api_token"].encode("utf-8")).hexdigest()' in source
        assert source.count('saved["club_api_token"]') == 1, "the token itself is written only to secrets.json"
        assert '"id": "pwllheli"' in source and '"units": [1, 3]}]}' in source

    def test_race_officer_is_pointed_at_it_and_reads_into_the_sandbox(self):
        source = (self.ROOT / "run_ro.py").read_text(encoding="utf-8")
        assert '"gateway_api_url": saved["club_api_url"]' in source
        assert '"gateway_api_token": saved["club_api_token"]' in source
        assert 'gatewayfeed.GATEWAY_FEED_DB_PATH = DATA / "gateway_feed.db"' in source
        assert "gatewayfeed.start_gateway_feed_worker()" in source
        assert 'item.name != "installation_id.txt"' in source

    def test_the_readme_has_the_command_that_starts_the_club_api(self):
        readme = (self.ROOT / "README.md").read_text(encoding="utf-8")
        assert "python -m isora_gateway club-api --config G\\gateway.json" in readme
        for seen in ("Gateway feed: working", "What the trackers have claimed", "**Identify**"):
            assert seen in readme


class TestWhatTheLastCheckFound:
    """Four faults found by the check of the fixes above (16 December 2026)."""

    def test_identify_is_not_believed_on_a_200_from_something_else(self, client, gateway):
        """A web page at a wrong address answers 200 to anything. "Asked to
        flash" on that would log a request no gateway ever had."""
        gateway.script("POST", "/club/v1/units/ISORA1/identify", (200, {"hello": "this is a web page"}))
        ok, message = feed.identify("ISORA1")
        assert not ok and "not as a tracker gateway" in message

    def test_more_to_come_beside_nothing_is_not_a_reason_to_call_at_once(self, client, gateway):
        """A gateway at fault answering no items, "more" and a new cursor each
        time had the worker calling without pause."""
        gateway.script("GET", "/club/v1/feed", *[_feed_reply(next_cursor=f"c{k}", more=True) for k in range(3)])
        waits = [feed.feed_step(0) for _ in range(3)]
        assert all(w > 0 for w in waits), waits

    def test_identify_with_the_race_database_busy_says_so(self, client, gateway, monkeypatch):
        """It read as "no trackers", and the race officer was told the tracker
        was not one of the club's."""

        def busy(strict=False):
            raise sqlite3.OperationalError("database is locked")
        monkeypatch.setattr(track, "gateway_tracker_ids", busy)
        ok, message = feed.identify("ISORA1")
        assert not ok and "busy" in message and "not a gateway tracker" not in message
        assert not [r for r in gateway.requests if r["method"] == "POST"]

    def test_a_battery_from_the_tracker_does_not_say_it_came_with_a_fix(self):
        report = feed.apply_health_to_report({}, {"ISORA1": {
            "heard_age_s": None, "battery_pct": 87, "battery_age_s": None}})
        assert report["ISORA1"]["battery"] == 87
        assert "fix" not in report["ISORA1"]["battery_title"]


class TestAStatusSentBeforeTheTrackerHadAClock:
    """What the real gateway sent on the first run against it (16 December
    2026): a status with no time of its own, then two with. Stamped with its
    arrival, the first sat later than the two that followed, and a racing
    tracker read as in standby."""

    def _status(self, mode, t_utc, received_utc, **more):
        return {**STATUS, "mode": mode, "t_utc": t_utc, "received_utc": received_utc, **more}

    def test_the_ones_that_follow_it_replace_it(self, client, gateway):
        feed.store_items([
            self._status("standby", None, "2026-12-16T03:35:48Z"),
            self._status("race", "2026-12-16T03:25:25Z", "2026-12-16T03:35:48Z"),
            self._status("race", "2026-12-16T03:35:25Z", "2026-12-16T03:35:58Z"),
        ], EPOCH)
        row = _rows("tracker_status")[0]
        assert row["mode"] == "race" and row["t_utc"] == "2026-12-16T03:35:25Z"

    def test_two_with_a_clock_are_still_ordered_by_it(self, client, gateway):
        """A status delivered late is older by the tracker's own clock."""
        feed.store_items([
            self._status("race", "2026-12-16T03:35:25Z", "2026-12-16T03:35:58Z"),
            self._status("standby", "2026-12-16T03:20:00Z", "2026-12-16T03:40:00Z"),
        ], EPOCH)
        assert _rows("tracker_status")[0]["mode"] == "race"

    def test_one_with_no_clock_arriving_later_is_the_newer(self, client, gateway):
        feed.store_items([
            self._status("race", "2026-12-16T03:35:25Z", "2026-12-16T03:35:58Z"),
            self._status("standby", None, "2026-12-16T04:00:00Z"),
        ], EPOCH)
        assert _rows("tracker_status")[0]["mode"] == "standby"

    def test_a_replay_of_the_whole_feed_changes_nothing(self, client, gateway):
        items = [self._status("standby", None, "2026-12-16T03:35:48Z"),
                 self._status("race", "2026-12-16T03:35:25Z", "2026-12-16T03:35:58Z")]
        feed.store_items(items, EPOCH)
        feed.store_items(items, EPOCH)
        assert _rows("tracker_status")[0]["mode"] == "race"


# ---------------------------------------------------------------------------
# Slice 2: positions pulled from the feed, history, and the track being in
# ---------------------------------------------------------------------------
def _fix_item(unit="ISORA1", rows=None, cols=None, link="cell"):
    return {"seq": 40, "type": "fix", "unit": unit, "link": link, "received_utc": _iso(time.time()),
            "cols": cols or ["t", "lat", "lon", "sog_kn", "cog_deg", "alt_m", "hdop", "sats"],
            "fixes": rows if rows is not None else [[int(time.time()) - 5, 52.88, -4.40, 6.1, 270.0, 2, 0.9, 11]]}


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@pytest.fixture()
def detections(monkeypatch):
    """Every call to finish detection, with the trackers it was asked about."""
    calls = []
    monkeypatch.setattr(track, "run_finish_detection", lambda only_devices=None: calls.append(only_devices) or 0)
    return calls


class TestPositionsFromTheFeed:
    """A club whose positions come only from the feed needs no public address
    and no push. Until now fix items were passed over."""

    def test_a_fix_item_is_stored_as_the_push_would_store_it(self, gateway):
        t = int(time.time()) - 5
        counts = feed.store_items([_fix_item(rows=[[t, 52.881, -4.401, 6.1, 270.0, 2, 0.9, 11]])], EPOCH)
        assert counts["fixes"] == 1
        row = next(r for r in _positions("ISORA1") if r["fix_time"] == t)
        assert (row["lat"], row["lon"], row["speed_kn"], row["course_deg"]) == (52.881, -4.401, 6.1, 270.0)
        assert (row["altitude"], row["hdop"], row["sat"], row["protocol"]) == (2, 0.9, 11, "isora")
        assert row["battery_pct"] is None, "battery belongs to the tracker's status, not to a fix"

    def test_one_that_came_by_the_push_as_well_is_kept_once(self, client, gateway):
        """While both run, every position arrives twice."""
        t = int(time.time()) - 5
        client.post("/api/track/ingest", headers={"X-RO-Track-Token": PUSH_TOKEN}, json={
            "position": {"deviceId": 1, "protocol": "isora", "valid": True, "latitude": 52.881,
                         "longitude": -4.401, "fixTime": _iso(t)},
            "device": {"id": 1, "uniqueId": "ISORA1", "name": "ISORA1"}})
        feed.store_items([_fix_item(rows=[[t, 52.881, -4.401, 6.1, 270.0, 2, 0.9, 11]])], EPOCH)
        feed.store_items([_fix_item(rows=[[t, 52.881, -4.401, 6.1, 270.0, 2, 0.9, 11]])], EPOCH)
        assert [r["fix_time"] for r in _positions("ISORA1")].count(t) == 1

    def test_a_saved_track_arriving_late_is_kept_whole(self, gateway):
        """Out of order, behind what the tracker has sent since."""
        now = int(time.time())
        feed.store_items([_fix_item(rows=[[now - 2, 52.88, -4.40, 6, 0, None, None, None]])], EPOCH)
        old = [[now - 3600 + i * 10, 52.87, -4.40, 6, 0, None, None, None] for i in range(50)]
        assert feed.store_items([_fix_item(rows=old)], EPOCH)["fixes"] == 50

    def test_rows_are_read_by_the_column_names_sent(self, gateway):
        """The gateway may add columns after these, and order is not promised."""
        t = int(time.time()) - 5
        feed.store_items([_fix_item(cols=["lon", "lat", "t", "spare"], rows=[[-4.402, 52.882, t, "x"]])], EPOCH)
        row = next(r for r in _positions("ISORA1") if r["fix_time"] == t)
        assert (row["lat"], row["lon"], row["speed_kn"]) == (52.882, -4.402, 0.0)

    def test_a_row_that_is_not_a_place_at_a_time_is_left_out(self, gateway):
        now = int(time.time())
        rows = [[now - 9, 95.0, -4.4], [now - 8, 52.8, 200.0], [None, 52.8, -4.4], [now + 3600, 52.8, -4.4],
                ["x", 52.8, -4.4], [now - 7, 1e999, -4.4], "not a row", [now - 6, 52.8, -4.4]]
        assert feed.store_items([_fix_item(cols=["t", "lat", "lon"], rows=rows)], EPOCH)["fixes"] == 1

    def test_another_clubs_tracker_is_not_stored(self, gateway):
        counts = feed.store_items([_fix_item(unit="ISORA2")], EPOCH)
        assert counts["fixes"] == 0 and counts["other_units"] == 1 and _positions("ISORA2") == []

    def test_if_the_rest_cannot_be_stored_the_cursor_stays_and_nothing_doubles(self, gateway, monkeypatch):
        """Positions go to another database first. The batch comes again."""
        t = int(time.time()) - 5
        batch = _feed_reply(_fix_item(rows=[[t, 52.88, -4.40, 6, 0, None, None, None]]), CLAIM, next_cursor="c2")
        gateway.script("GET", "/club/v1/feed", batch, batch)
        real_store = feed._store_claim

        def locked(*a, **k):
            raise sqlite3.OperationalError("database is locked")
        monkeypatch.setattr(feed, "_ITEM_STORES", {**feed._ITEM_STORES, "claim": locked})
        feed.feed_step(0)
        assert _saved()["cursor"] != "c2"
        monkeypatch.setattr(feed, "_ITEM_STORES", {**feed._ITEM_STORES, "claim": real_store})
        feed.feed_step(0)
        assert _saved()["cursor"] == "c2"
        assert [r["fix_time"] for r in _positions("ISORA1")].count(t) == 1 and len(_rows("tracker_events")) == 1


class TestFinishesAreLookedForAsPositionsArrive:
    def test_a_fresh_position_is_looked_at_at_once(self, gateway, detections):
        """So the horn sounds on the fix that crossed the line, as with the push."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(_fix_item(), next_cursor="c2"))
        feed.feed_step(0)
        assert detections == [{"ISORA1"}]

    def test_a_batch_of_old_positions_is_left_to_the_sweep(self, gateway, detections):
        old = [[int(time.time()) - 3600 + i, 52.88, -4.40, 6, 0, None, None, None] for i in range(20)]
        gateway.script("GET", "/club/v1/feed", _feed_reply(_fix_item(rows=old), next_cursor="c2"))
        feed.feed_step(0)
        assert detections == []

    def test_the_track_being_in_is_looked_at(self, gateway, detections):
        """A finish worked out from part of a track can be worked out better
        from the whole of it."""
        done = {"seq": 50, "type": "track_complete", "unit": "ISORA1", "through_utc": _iso(time.time() - 60),
                "unsent": 3, "course_id": 7, "race_ref": None, "group": None, "received_utc": _iso(time.time())}
        gateway.script("GET", "/club/v1/feed", _feed_reply(done, next_cursor="c2"))
        feed.feed_step(0)
        assert detections == [{"ISORA1"}]
        row = _rows("tracker_track_in")[0]
        assert (row["unit"], row["unsent"], row["course_id"]) == ("ISORA1", 3, 7)

    def test_an_older_track_complete_does_not_replace_a_newer(self, gateway):
        newer = {"type": "track_complete", "unit": "ISORA1", "through_utc": "2026-12-16T03:43:26Z", "unsent": 0,
                 "course_id": 7, "received_utc": "2026-12-16T03:43:36Z"}
        older = {**newer, "through_utc": "2026-12-16T02:00:00Z", "received_utc": "2026-12-16T02:00:10Z"}
        feed.store_items([newer, older, newer], EPOCH)
        assert _rows("tracker_track_in")[0]["through_utc"] == "2026-12-16T03:43:26Z"

    def test_finish_detection_failing_does_not_stop_the_feed(self, gateway, monkeypatch):
        def broken(only_devices=None):
            raise RuntimeError("a bug in detection")
        monkeypatch.setattr(track, "run_finish_detection", broken)
        gateway.script("GET", "/club/v1/feed", _feed_reply(_fix_item(), next_cursor="c2"))
        feed.feed_step(0)
        assert _saved()["cursor"] == "c2"


class TestATrackerAddedLateGetsItsHistory:
    """Before a tracker is added here, the push and the feed both set its
    positions aside. Its last few days are fetched from the gateway when it is."""

    def test_adding_a_tracker_asks_for_its_history(self, client, gateway):
        _enrol(client, "ISORA5", history=True)
        (want,) = feed.backfill_pending()
        assert want["unit"] == "ISORA5" and abs(want["from_s"] - (time.time() - 7 * 86400)) < 60

    def test_not_when_the_club_reads_no_feed(self, client):
        _settings(gateway_api_url="", gateway_api_token="")
        _enrol(client, "ISORA5", history=True)
        assert feed.backfill_pending() == []

    def test_positions_then_claims_page_by_page_then_done(self, client, real_gateway, detections):
        hist = f"/club/v1/units/{REAL_UNIT}/fixes"
        # The example says there is more after it.
        real_gateway.script("GET", hist, (200, _real("history-fixes")),
                            (200, {**_real("history-fixes"), "fixes": [], "more": False, "next_from": None}))
        real_gateway.script("GET", "/club/v1/claims", (200, _real("history-claims")),
                            (200, {"items": [], "more": False, "next_from": None}))
        feed.want_backfill(REAL_UNIT)
        assert feed.backfill_step() is True              # the first page of positions
        stored = {r["fix_time"] for r in _positions(REAL_UNIT)}
        assert {f[0] for f in _real("history-fixes")["fixes"]} <= stored
        assert feed.backfill_step() is True              # the second, empty
        assert real_gateway.asked(hist)[-1]["query"]["from"] == _real("history-fixes")["next_from"]
        assert feed.backfill_step() is True              # the first page of claims
        claims_asked = real_gateway.asked("/club/v1/claims")
        assert claims_asked[0]["query"]["unit"] == REAL_UNIT
        assert len(_rows("tracker_events")) == len(_real("history-claims")["items"])
        assert feed.backfill_step() is True              # the second, empty
        assert real_gateway.asked("/club/v1/claims")[-1]["query"]["from"] == _real("history-claims")["next_from"]
        assert feed.backfill_pending() == [] and detections == [{REAL_UNIT}]
        assert feed.backfill_step() is False, "nothing left to fetch"

    def test_it_is_fetched_by_the_worker_between_the_summary_and_the_feed(self, client, real_gateway):
        real_gateway.script("GET", f"/club/v1/units/{REAL_UNIT}/fixes", (200, _real("history-fixes")))
        feed.want_backfill(REAL_UNIT)
        feed.worker_step(wait_s=0)
        assert [r["path"] for r in real_gateway.requests] == [
            "/club/v1/", "/club/v1/fleet", f"/club/v1/units/{REAL_UNIT}/fixes", "/club/v1/feed"]

    def test_a_tracker_the_gateway_does_not_hold_is_dropped(self, client, real_gateway):
        real_gateway.script("GET", f"/club/v1/units/{REAL_UNIT}/fixes",
                            (404, {"error": {"code": "not_found", "message": "no such unit", "fields": []}}))
        feed.want_backfill(REAL_UNIT)
        assert feed.backfill_step() is False
        assert feed.backfill_pending() == []

    def test_a_failure_waits_a_minute_and_leaves_the_feed_alone(self, client, real_gateway):
        real_gateway.script("GET", f"/club/v1/units/{REAL_UNIT}/fixes",
                            (500, {"error": {"code": "server_error", "message": "oops", "fields": []}}))
        feed.want_backfill(REAL_UNIT)
        assert feed.backfill_step() is False
        assert feed.backfill_step() is False and len(real_gateway.asked(f"/club/v1/units/{REAL_UNIT}/fixes")) == 1
        assert feed.FEED_STATE[feed.CHANNEL_FEED]["backoff_s"] == 0, "the history's failure backed off the feed"
        assert "Fetching the history of ISORA17" in feed.feed_status_text()
        assert feed.backfill_pending(), "kept, to be tried again"

    def test_a_gateway_naming_the_same_place_again_does_not_hold_it_for_ever(self, client, real_gateway):
        """"More from here" with "here" where it was asked from would be the
        same call for ever. Taken as the end."""
        page = {**_real("history-fixes"), "more": True, "next_from": "1797000000"}
        real_gateway.script("GET", f"/club/v1/units/{REAL_UNIT}/fixes", (200, page))
        feed.want_backfill(REAL_UNIT)
        with feed._feed_db() as db:
            db.execute("UPDATE backfill_wanted SET fixes_from = '1797000000'")
            db.commit()
        feed.backfill_step()
        assert feed.backfill_pending()[0]["fixes_done"] == 1

    def test_its_progress_survives_a_restart(self, client, real_gateway):
        page = {**_real("history-fixes"), "more": True, "next_from": "2026-12-16T03:44:00Z"}
        real_gateway.script("GET", f"/club/v1/units/{REAL_UNIT}/fixes", (200, page))
        feed.want_backfill(REAL_UNIT)
        feed.backfill_step()
        feed.reset_feed_state()
        (want,) = feed.backfill_pending()
        assert want["fixes_from"] == "2026-12-16T03:44:00Z" and not want["fixes_done"]


class TestAClubThatOnlyReadsTheFeed:
    def test_its_trackers_are_offered_from_the_summary(self, client, gateway):
        """With no push, nothing else would ever offer a tracker to add."""
        gateway.script("GET", "/club/v1/fleet", (200, {"units": [FLEET_UNIT, {**FLEET_UNIT, "id": "ISORA9",
                                                                            "name": "New one"}]}))
        track._GATEWAY_SEEN_WRITTEN.clear()
        assert feed.fleet_step() is True
        offered = {d["unique_id"]: d["name"] for d in track.unregistered_gateway_trackers()}
        assert offered.get("ISORA9") == "New one" and "ISORA1" not in offered

    def test_tracking_is_active_with_the_feed_alone(self, client):
        save_hardware_config({**hardware_config(), "track_enabled": True, "track_ingest_secret": "",
                              "track_gateway_ingest_secret": "", "traccar_base_url": "", "traccar_token": "",
                              "track_sim_enabled": False, "gateway_api_url": "https://gw.example.org",
                              "gateway_api_token": TOKEN})
        assert track.track_active(), "finishes in a late batch would never be looked for"
        save_hardware_config({**hardware_config(), "gateway_api_token": ""})
        assert not track.track_active()

    def test_settings_says_positions_are_arriving_by_the_feed(self, gateway):
        """So that whoever runs the gateway can see it before taking the push away."""
        gateway.script("GET", "/club/v1/feed", _feed_reply(_fix_item(), next_cursor="c2"))
        feed.worker_step(wait_s=0)
        assert "1 position received through it since the app started" in feed.feed_status_text()

    def test_a_silent_tracker_says_no_claim_is_to_be_expected(self, gateway):
        quiet = {**FLEET_UNIT, "heard": {"age_s": 1200, "link": "cell"},
                 "state": {**FLEET_UNIT["state"], "mode": "race", "age_s": 1200}}
        gateway.script("GET", "/club/v1/fleet", (200, {"units": [quiet]}))
        feed.worker_step(wait_s=0)
        assert "silent: no claim to be expected" in feed.page_health()["ISORA1"]["summary"]
