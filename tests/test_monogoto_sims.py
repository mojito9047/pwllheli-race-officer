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


def _rate_plan(name="PAYG - 0.35 - 69013120031", fee=0.35, policy="Active SIMs", signature_only=False):
    """A /v1/rate-plans item as the club's account answered on 17 December 2026."""
    item = {"rate_plan_name": name, "plan_id": "Bac_69013120031", "currency": "USD", "things": 5,
            "rate_plan_signature": '{"monthly_fee":"%s","data_usage_policy":"payg",'
                                   '"subscription_fee_policy":"active sims","currency":"usd"}' % fee}
    if not signature_only:
        item["recurring_charge"] = {"monthly_fee": fee, "subscription_fee_policy": policy,
                                    "data_usage_policy": "PAYG", "package": "Unlimited"}
    return item


class FakeMonogoto:
    def __init__(self, things, envelope="mcp", plans=None, satellite=7168):
        self.things, self.envelope, self.calls = things, envelope, []
        self.plans = [_rate_plan()] if plans is None else plans
        self.satellite, self.usage_params = satellite, None

    def __call__(self, method, path, body=None, bearer="", params=None):
        self.calls.append((method, path))
        if path == "/auth/token":
            return {"token_type": "Bearer", "access_token": "tok", "expires_in": 14400, "refresh_token": "ref"}
        if path == "/auth/refresh":
            return {"token_type": "Bearer", "access_token": "tok2", "expires_in": 14400, "refresh_token": "ref2"}
        if path == "/rate-plans":
            if isinstance(self.plans, Exception):
                raise self.plans
            return {"status_code": 200, "message": "Success",
                    "data": {"items": self.plans, "pagination": {"total": len(self.plans), "page": 1, "limit": 20}}}
        if path == "/reports/data-usage":
            # As the club's account answered on 17 December 2026 with the Skylo filter.
            self.usage_params = dict(params or {})
            if isinstance(self.satellite, Exception):
                raise self.satellite
            return {"status_code": 200, "message": "Success",
                    "data": {"applied_filters": {"from": "2026-12-01T00:00:00Z", "mno": params.get("mno")},
                             "report": [{"datetime": "2026-12-01T00:00:00.000Z", "usage": 0, "total_usage": 0}],
                             "usage_summary": {"public_total": self.satellite, "private_total": 0,
                                               "total": self.satellite}}}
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


class TestWhatItCosts:
    """The costs popout's Monogoto section. Monogoto's API gives each plan's
    monthly fee but no price per megabyte and no balance."""

    def test_the_fee_comes_from_the_rate_plan_or_its_signature(self):
        plans = monogoto.parse_rate_plans({"data": {"items": [_rate_plan()]}})
        assert plans["PAYG - 0.35 - 69013120031"]["monthly_fee"] == 0.35
        assert plans["PAYG - 0.35 - 69013120031"]["currency"] == "USD"
        only = monogoto.parse_rate_plans({"items": [_rate_plan(fee=0.5, signature_only=True)]})
        assert only["PAYG - 0.35 - 69013120031"]["monthly_fee"] == 0.5
        assert monogoto.parse_rate_plans({"data": {"items": [{"rate_plan_name": "X"}]}})["X"]["monthly_fee"] is None
        assert monogoto.parse_rate_plans(None) == {}

    def test_every_active_sim_pays_its_fee_spares_too(self, mono):
        monogoto.sim_status(blocking=True)
        acct = monogoto.account([{"unique_id": "ISORA2", "label": "Bench unit 2", "imei": ISORA2_IMEI}])
        rows = {r["iccid"][-4:]: r for r in acct["sims"]}
        assert acct["asked"] and set(rows) == {"1129", "1131", "1130"}
        assert rows["1129"]["tracker"] == "Bench unit 2", "matched to its tracker by IMEI"
        assert rows["1130"]["tracker"] == "" and rows["1130"]["monthly_fee"] == 0.35, "an active spare pays"
        assert rows["1131"]["monthly_fee"] is None, "a suspended SIM pays no active-SIM fee"
        t = acct["totals"]
        assert (t["charged"], round(t["fees"], 2), t["symbol"]) == (2, 0.70, "$")
        assert t["month_bytes"] == 3 * 2433024
        assert acct["sims"][0]["tracker"] == "Bench unit 2", "SIMs in a tracker come first"

    def test_no_prices_still_shows_the_data(self, mono):
        mono.plans = urllib.error.HTTPError("/rate-plans", 403, "Forbidden", {}, None)
        status = monogoto.sim_status(blocking=True)
        assert status["error"] == "" and len(status["sims"]) == 2
        acct = monogoto.account()
        assert not acct["totals"]["priced"] and all(r["monthly_fee"] is None for r in acct["sims"])
        assert acct["totals"]["month_bytes"] == 3 * 2433024

    def test_the_satellite_share_is_asked_for_by_network_for_the_whole_account(self, mono):
        monogoto.sim_status(blocking=True)
        assert mono.usage_params == {"period": "this_month", "mno": monogoto.SKYLO_MNO_ID}
        assert monogoto.account()["totals"]["satellite_bytes"] == 7168

    def test_a_sim_seen_on_skylo_teaches_its_network_id(self, mono):
        mono.things.append(_thing("8999920200410941127", "355025937400000",
                                  mno_name="Skylo NTN Technologies", mnoid="MNOId_new"))
        try:
            monogoto.sim_status(blocking=True)
            assert mono.usage_params["mno"] == "MNOId_new"
            row = [r for r in monogoto.account()["sims"] if r["iccid"].endswith("1127")][0]
            assert (row["network_short"], row["satellite_now"]) == ("Skylo satellite", True)
        finally:
            monogoto._skylo["id"] = monogoto.SKYLO_MNO_ID

    def test_the_satellite_total_reads_its_summary_or_its_points(self):
        assert monogoto.satellite_bytes({"data": {"usage_summary": {"total": 10}}}) == 10
        assert monogoto.satellite_bytes({"data": {"report": [{"total_usage": 3}, {"usage": 4}]}}) == 7
        assert monogoto.satellite_bytes({"data": {}}) is None and monogoto.satellite_bytes(None) is None
        assert monogoto.short_network("VODAFONE LTD United Kingdom") == "Vodafone"

    def test_no_satellite_answer_costs_only_that_line(self, mono):
        mono.satellite = urllib.error.HTTPError("/reports/data-usage", 500, "Error", {}, None)
        status = monogoto.sim_status(blocking=True)
        assert status["error"] == "" and len(status["sims"]) == 2
        assert monogoto.account()["totals"]["satellite_bytes"] is None

    def test_before_the_first_answer_it_says_so(self, mono, monkeypatch):
        monkeypatch.setattr(monogoto.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
        acct = monogoto.account()
        assert acct["asked"] is False and acct["sims"] == []

    def test_off_is_empty(self):
        monogoto.invalidate_cache()
        assert monogoto.account()["sims"] == []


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

    def test_the_gateway_s_imei_is_taken_and_wins_over_a_typed_one(self, client):
        """Club API 1.4: the fleet carries each tracker's IMEI, so nobody types it."""
        from core import track
        self._gateway_tracker("ISORA2", "111111111111111")       # typed before 1.4
        self._gateway_tracker("ISORA1")
        track.upsert_tracker(GL, label="bought")                  # not the gateway's
        changed = track.adopt_gateway_imeis({"ISORA2": ISORA2_IMEI, "ISORA1": ISORA1_IMEI,
                                             GL: "999999999999999"})
        held = {t["unique_id"]: t["imei"] for t in track.list_trackers()}
        assert changed == 2 and held["ISORA2"] == ISORA2_IMEI and held["ISORA1"] == ISORA1_IMEI
        assert not held[GL], "a bought tracker's IMEI is its unique id, never the gateway's"
        assert track.adopt_gateway_imeis({"ISORA2": ISORA2_IMEI}) == 0, "written only when it differs"
        track.adopt_gateway_imeis({"ISORA2": None, "ISORA1": "12345"})
        held = {t["unique_id"]: t["imei"] for t in track.list_trackers()}
        assert (held["ISORA2"], held["ISORA1"]) == (ISORA2_IMEI, ISORA1_IMEI), \
            "a null or malformed IMEI from the gateway clears nothing"

    def test_the_imei_is_shown_not_typed_and_the_save_ignores_one(self, mono, logged_in_client, csrf_post):
        from core import track
        self._gateway_tracker("ISORA2", ISORA2_IMEI)
        self._gateway_tracker("ISORA1")
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert 'name="imei_ISORA2"' not in page
        assert f"IMEI {ISORA2_IMEI}</div>" in page and "IMEI —</div>" in page
        csrf_post("/trackers/save", {"tracker_uids": "ISORA2", "label_ISORA2": "ISORA2",
                                     "imei_ISORA2": "111111111111111"})
        assert {t["unique_id"]: t["imei"] for t in track.list_trackers()}["ISORA2"] == ISORA2_IMEI

    def test_the_sim_column_shows_monogoto_and_a_suspended_sim_is_warned(self, mono, logged_in_client):
        self._gateway_tracker("ISORA2", ISORA2_IMEI)
        self._gateway_tracker("ISORA1", ISORA1_IMEI)
        sims.sim_status(__import__("core.track", fromlist=["x"]).list_trackers(), blocking=True)
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert f"IMEI {ISORA2_IMEI}" in page and 'data-provider="Monogoto"' in page
        assert "stay silent until the SIM is resumed at its provider" in page
        assert "Suspended at Monogoto" in page
        assert "inshore only, no satellite" not in page

    def test_the_costs_popout_has_a_monogoto_section(self, mono, logged_in_client):
        self._gateway_tracker("ISORA2", ISORA2_IMEI)
        monogoto.sim_status(blocking=True)
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert 'id="simCostsOpen"' in page, "the button shows with Monogoto alone"
        section = page[page.index('id="monoCosts"'):]
        section = section[:section.index("</table>")]
        assert "ISORA2" in section and "spare …1130" in section
        assert "$0.35" in section and "Fees a month (2 active SIMs)" in section
        assert "of which satellite (7 KB)" in section and ">Vodafone</td>" in section
        assert "Hologram</h4>" not in page, "no Hologram section without Hologram"
        assert "sim-cost-tabs" not in page, "one provider needs no tab bar"

    def test_with_both_providers_each_has_its_own_tab(self, mono, logged_in_client, monkeypatch):
        from core import horn
        horn.save_hardware_config({**horn.hardware_config(), "hologram_enabled": "1", "hologram_api_key": "k"})
        monkeypatch.setattr(hologram, "sim_status", lambda imeis=None, cfg=None, blocking=False: {
            "sims": {}, "error": "", "age_s": 1.0})
        monogoto.sim_status(blocking=True)
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert 'class="tab-nav sim-cost-tabs"' in page
        assert 'data-tab="simCostsHologram"' in page and 'data-tab="simCostsMonogoto"' in page
        assert 'id="simCostsHologram" class="tab-pane active"' in page, "Hologram is the first tab"
        assert 'id="simCostsMonogoto" class="tab-pane"' in page

    def test_the_costs_popout_says_when_monogoto_has_not_answered_yet(self, mono, logged_in_client, monkeypatch):
        monkeypatch.setattr(monogoto.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: None})())
        page = logged_in_client.get("/admin/trackers").get_data(as_text=True)
        assert "Still asking Monogoto" in page and 'id="monoCosts"' not in page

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
