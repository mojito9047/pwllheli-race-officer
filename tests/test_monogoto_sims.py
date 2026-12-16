"""Monogoto SIMs beside Hologram ones, matched to trackers by IMEI.

The club's own trackers (ISORA1 and the like) carry Monogoto SIMs, which can use
satellite; a Hologram SIM can be in one too, for inshore racing. Monogoto's
answers here are shaped as its account answered on 16 December 2026; nothing
talks to Monogoto: core.monogoto._request is replaced.
"""
from __future__ import annotations

import urllib.error

import pytest

import app as ro
from core import hologram, monogoto, sims

ISORA2_IMEI = "355025937454229"
ISORA1_IMEI = "355025937423547"
GL = "864864070498856"          # a bought tracker: its unique id is its IMEI


def _thing(iccid, imei, state="ACTIVE", **more):
    return {"iccid": iccid, "imei": imei, "state": state, "mno_name": "VODAFONE LTD United Kingdom",
            "technology": "CAT-M", "data_session": True, "last_data_time": 1797451900013,
            "current_month_data_usage": {"bytes": 2433024, "formatted": "2.32 MB"},
            "current_rateplan": "PAYG - 0.35 - 69013120031", **more}


class FakeMonogoto:
    def __init__(self, things, envelope="mcp"):
        self.things, self.envelope, self.calls = things, envelope, []

    def __call__(self, method, path, body=None, bearer="", params=None):
        self.calls.append((method, path))
        if path == "/auth/token":
            return {"token_type": "Bearer", "access_token": "tok", "expires_in": 14400, "refresh_token": "ref"}
        if path == "/auth/refresh":
            return {"token_type": "Bearer", "access_token": "tok2", "expires_in": 14400, "refresh_token": "ref2"}
        assert path == "/things" and bearer
        if self.envelope == "mcp":
            return {"status_code": 200, "message": "Success",
                    "data": {"items": self.things, "pagination": {"limit": 100, "page": 1, "total": len(self.things)}}}
        return {"items": self.things, "total": len(self.things), "page": 1, "page_size": 100}


@pytest.fixture
def mono(client, monkeypatch):
    from core import horn
    horn.save_hardware_config({**horn.hardware_config(), "monogoto_enabled": "1",
                               "monogoto_username": "monitor@example.org", "monogoto_password": "pw"})
    monogoto.invalidate_cache()
    monogoto._token.update({"key": "", "access": "", "access_until": 0.0, "refresh": "", "refresh_until": 0.0})
    fake = FakeMonogoto([_thing("8999920200410941129", ISORA2_IMEI),
                         _thing("8999920200410941131", ISORA1_IMEI, state="SUSPENDED"),
                         _thing("8999920200410941130", None, data_session=False)])
    monkeypatch.setattr(monogoto, "_request", fake)
    yield fake
    monogoto.invalidate_cache()


class TestOneSim:
    def test_an_active_sim(self):
        sim = monogoto.summarise(_thing("8999920200410941129", ISORA2_IMEI))
        assert (sim["health"], sim["rag"], sim["label"], sim["blocked"]) == ("ok", "green", "OK", False)
        assert (sim["network"], sim["rat"], sim["connected"], sim["period_bytes"]) == \
            ("VODAFONE LTD United Kingdom", "CAT-M", True, 2433024)
        assert sim["satellite"] is True and sim["provider_name"] == "Monogoto"
        assert sim["last_session"].startswith("2026-12-16")

    def test_suspended_and_retired_cannot_carry_data(self):
        for state in ("SUSPENDED", "RETIRED", "PROVISIONED"):
            assert monogoto.summarise(_thing("1", ISORA1_IMEI, state=state))["blocked"], state

    def test_a_state_it_was_not_taught_is_check_not_healthy(self):
        sim = monogoto.summarise(_thing("1", ISORA1_IMEI, state="SOMETHING_NEW"))
        assert (sim["rag"], sim["label"], sim["blocked"]) == ("amber", "Check", False)

    def test_a_sim_never_in_a_device_matches_nothing(self):
        assert monogoto.summarise(_thing("1", None)) is None


class TestAskingMonogoto:
    def test_signs_in_once_and_lists_the_sims_by_imei(self, mono):
        status = monogoto.sim_status(blocking=True)
        assert set(status["sims"]) == {ISORA2_IMEI, ISORA1_IMEI} and status["error"] == ""
        monogoto.invalidate_cache()
        monogoto.sim_status(blocking=True)
        assert [c for c in mono.calls if c[1] == "/auth/token"] == [("POST", "/auth/token")], "the token is kept"

    def test_the_documented_envelope_too(self, mono):
        mono.envelope = "v1"
        assert set(monogoto.sim_status(blocking=True)["sims"]) == {ISORA2_IMEI, ISORA1_IMEI}

    def test_a_refused_password_is_said_and_costs_only_the_column(self, mono, monkeypatch):
        def refuse(method, path, body=None, bearer="", params=None):
            raise urllib.error.HTTPError(path, 401, "Unauthorized", {}, None)
        monkeypatch.setattr(monogoto, "_request", refuse)
        status = monogoto.sim_status(blocking=True)
        assert status["sims"] == {} and "refused the username or password" in status["error"]

    def test_off_asks_nothing(self, mono):
        from core import horn
        horn.save_hardware_config({**horn.hardware_config(), "monogoto_enabled": "0"})
        assert monogoto.sim_status(blocking=True) == {"sims": {}, "error": "", "age_s": 0.0}
        assert mono.calls == []


class TestMatchingTrackers:
    def test_by_the_typed_imei_for_the_club_s_own_and_the_unique_id_for_a_bought_one(self, mono):
        assert sims.tracker_imei({"unique_id": "ISORA2", "imei": ISORA2_IMEI}) == ISORA2_IMEI
        assert sims.tracker_imei({"unique_id": GL, "imei": None}) == GL
        assert sims.tracker_imei({"unique_id": "ISORA3", "imei": ""}) == ""
        status = sims.sim_status([{"unique_id": "ISORA2", "imei": ISORA2_IMEI, "source": "gateway"},
                                  {"unique_id": "ISORA1", "imei": ISORA1_IMEI, "source": "gateway"}], blocking=True)
        assert status["sims"]["ISORA2"]["provider"] == "monogoto"
        assert [s["unique_id"] for s in sims.blocked(status)] == ["ISORA1"]

    def test_a_hologram_sim_in_the_club_s_own_tracker_is_inshore_only(self):
        tk = {"unique_id": "ISORA3", "source": "gateway"}
        assert sims.inshore_only(tk, {"provider": "hologram", "satellite": False})
        assert not sims.inshore_only(tk, {"provider": "monogoto", "satellite": True})
        assert not sims.inshore_only({"unique_id": GL, "source": "traccar"}, {"satellite": False}), \
            "a bought tracker has no satellite anyway"


class TestTheTrackersPage:
    def _gateway_tracker(self, uid, imei=None):
        from core import track
        track.upsert_tracker(uid, label=uid)
        with ro.app.app_context(), ro.get_db() as db:
            db.execute("UPDATE trackers SET source = 'gateway' WHERE unique_id = ?", (uid,))
            db.commit()
        if imei:
            track.set_tracker_imei(uid, imei)

    def test_the_imei_is_typed_in_and_checked(self, mono, logged_in_client, csrf_post):
        self._gateway_tracker("ISORA2")
        csrf_post("/trackers/save", {"tracker_uids": "ISORA2", "label_ISORA2": "ISORA2",
                                     "imei_ISORA2": "3550 2593 7454 229"})
        from core import track
        assert {t["unique_id"]: t["imei"] for t in track.list_trackers()}["ISORA2"] == ISORA2_IMEI
        reply = csrf_post("/trackers/save", {"tracker_uids": "ISORA2", "label_ISORA2": "ISORA2",
                                             "imei_ISORA2": "12345"}, follow_redirects=True)
        assert "an IMEI is 15 digits" in reply.get_data(as_text=True)

    def test_the_sim_column_shows_monogoto_and_a_suspended_sim_is_warned(self, mono, logged_in_client):
        self._gateway_tracker("ISORA2", ISORA2_IMEI)
        self._gateway_tracker("ISORA1", ISORA1_IMEI)
        sims.sim_status(__import__("core.track", fromlist=["x"]).list_trackers(), blocking=True)
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert 'name="imei_ISORA2"' in page and 'data-provider="Monogoto"' in page
        assert "stay silent until the SIM is resumed at its provider" in page
        assert "Suspended at Monogoto" in page
        assert "inshore only, no satellite" not in page

    def test_a_hologram_sim_in_the_club_s_own_tracker_is_labelled(self, client, logged_in_client, monkeypatch):
        from core import horn
        horn.save_hardware_config({**horn.hardware_config(), "hologram_enabled": "1", "hologram_api_key": "k"})
        hologram.invalidate_cache()
        self._gateway_tracker("ISORA3", GL)
        monkeypatch.setattr(hologram, "sim_status", lambda imeis=None, cfg=None, blocking=False: {
            "sims": {GL: {"imei": GL, "health": "ok", "rag": "green", "label": "OK", "blocked": False,
                          "status_text": "Live", "state_text": "Live", "weeks": [],
                          "month_cost": None, "period_bytes": None, "rate_per_mb": None, "monthly_fee": None}},
            "error": "", "age_s": 1.0})
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert "inshore only, no satellite" in page and 'data-provider="Hologram"' in page
