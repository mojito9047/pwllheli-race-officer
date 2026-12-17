"""What the SIM in a tracker is doing, asked of Monogoto: the second SIM provider.

The club's own trackers (the ISORA tracker) carry Monogoto SIMs, which can use
Skylo satellite; a Hologram SIM can be used in one too, for inshore racing, but
cannot. Either may be in either kind of tracker, so the Trackers page asks both
providers and shows whichever lists the tracker (core.sims joins them).

Like core.hologram, it answers whether the SIM can carry data at all (Monogoto's
state: ACTIVE is fine, SUSPENDED and RETIRED are not, anything else is "check")
and which network it is on, with whether it has a data session open now and
this month's data. It is matched by IMEI: Monogoto records against each SIM the
IMEI of the device it was last in, as Hologram does, so a SIM moved to another
tracker is followed without anybody retyping a SIM number.

The API is Monogoto's v1 (https://developer.monogoto.io): POST /v1/auth/token
with a username and password gives a bearer token for four hours and a refresh
token for 24 (single use, rotated); GET /v1/things lists the account's SIMs. The
list's fields are read by name and tolerantly, since only some are documented:
those seen on the club's account on 16 December 2026 were iccid, imei, state,
mno_name, technology, data_session, last_data_time (ms), current_month_data_usage
{bytes} and current_rateplan.

For the costs popout, GET /v1/rate-plans gives each plan's monthly fee per SIM
and its currency (on 17 December 2026 the club's "PAYG - 0.35 - ..." plan read
recurring_charge {monthly_fee 0.35, subscription_fee_policy "Active SIMs",
data_usage_policy "PAYG"}, currency "USD"). It gives no price per megabyte, and
the account has no balance (SIMs are paid for by card), so the popout shows the
fees and the data but no data cost and no top-up date.

Everything fails soft and is cached, exactly as core.hologram: the page never
waits on Monogoto, and a broken Monogoto costs it only the column.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core import horn

API_ROOT = "https://api.monogoto.io/v1"
CONSOLE_URL = "https://console.monogoto.io/"
CACHE_TTL_S = 120.0          # as Hologram, and for the same reason
TIMEOUT_S = 6.0
PAGE_SIZE = 100
MAX_PAGES = 20               # 2,000 SIMs: far beyond a club fleet, and a bound
TOKEN_MARGIN_S = 300.0       # a token this near its end is renewed first

# Monogoto's states (docs.monogoto.io: PROVISIONED, TEST_ACTIVE, SUSPENDED,
# ACTIVE, RETIRED), reduced as core.hologram reduces Hologram's. A state not
# named here is shown as it is, amber, never quietly called healthy.
_STATE_MEANING = {
    "ACTIVE": ("ok", "Active"),
    "TEST_ACTIVE": ("ok", "Test active"),
    "SUSPENDED": ("paused", "Suspended"),
    "RETIRED": ("inactive", "Retired"),
    "PROVISIONED": ("inactive", "Not activated"),
}
_RAG = {"ok": "green", "paused": "red", "inactive": "red", "unknown": "amber"}
_LABEL = {"ok": "OK", "paused": "Error", "inactive": "Error", "unknown": "Check"}

_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": 0.0, "key": "", "sims": {}, "error": "", "fetching": False,
                          "all": [], "plans": {}, "satellite_bytes": None}
_EMPTY = {"sims": {}, "error": "", "fetching": False, "all": [], "plans": {}, "satellite_bytes": None}
# Skylo, the satellite network, as Monogoto names it: by its MNO id in the usage
# report's filter. This is the id seen on the club's account on 17 December
# 2026; a SIM found on a network whose name says Skylo or NTN updates it.
SKYLO_MNO_ID = "MNOId_22467848-25fa-401c-9041-6243532d9ff5"
_skylo = {"id": SKYLO_MNO_ID}
_SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£"}
_token: Dict[str, Any] = {"key": "", "access": "", "access_until": 0.0, "refresh": "", "refresh_until": 0.0}


def monogoto_config() -> Dict[str, Any]:
    cfg = horn.hardware_config()
    return {
        "enabled": bool(cfg.get("monogoto_enabled", False)),
        "username": str(cfg.get("monogoto_username", "") or "").strip(),
        "password": str(cfg.get("monogoto_password", "") or ""),
    }


def monogoto_active(cfg: Optional[Dict[str, Any]] = None) -> bool:
    cfg = cfg or monogoto_config()
    return bool(cfg["enabled"] and cfg["username"] and cfg["password"])


def _request(method: str, path: str, body: Optional[Dict[str, Any]] = None,
             bearer: str = "", params: Optional[Dict[str, Any]] = None) -> Any:
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in ("", None)})
    url = f"{API_ROOT}{path}" + (f"?{query}" if query else "")
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 (PwllheliRaceOfficer)"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    # No proxy is ever wanted here, and a stray one in the environment would
    # see the password; the same rule core.gatewayfeed keeps.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=TIMEOUT_S) as response:
        raw = response.read()
        return json.loads(raw.decode("utf-8", errors="replace")) if raw else None


def _key(cfg: Dict[str, Any]) -> str:
    return hashlib.sha256(f"{cfg['username']}:{cfg['password']}".encode()).hexdigest()[:16]


def _take_tokens(reply: Any, key: str, now: float) -> str:
    if not isinstance(reply, dict) or not reply.get("access_token"):
        raise ValueError("Monogoto gave no token")
    life = float(reply.get("expires_in") or 14400)
    _token.update({"key": key, "access": str(reply["access_token"]), "access_until": now + life,
                   "refresh": str(reply.get("refresh_token") or ""), "refresh_until": now + 24 * 3600.0})
    return _token["access"]


def _bearer(cfg: Dict[str, Any]) -> str:
    """A usable token: the one held, a refreshed one, or a fresh sign-in.

    Monogoto allows ten sign-ins a minute per user, so the token is kept and
    renewed with the refresh token rather than signing in for every fetch.
    """
    now = time.time()
    key = _key(cfg)
    with _lock:
        held = dict(_token) if _token["key"] == key else {}
    if held.get("access") and held["access_until"] - TOKEN_MARGIN_S > now:
        return held["access"]
    if held.get("refresh") and held["refresh_until"] - TOKEN_MARGIN_S > now:
        try:
            reply = _request("POST", "/auth/refresh", {"refresh_token": held["refresh"]})
            with _lock:
                return _take_tokens(reply, key, now)
        except Exception:
            pass          # used, expired or refused: sign in again below
    reply = _request("POST", "/auth/token", {"username": cfg["username"], "password": cfg["password"]})
    with _lock:
        return _take_tokens(reply, key, now)


def _items(payload: Any) -> tuple:
    """The SIMs in a page and whether there may be another, whatever the envelope:
    a bare list, {"items": [...]}, or {"data": {"items": [...]}}."""
    data = payload
    if isinstance(data, dict) and isinstance(data.get("data"), (dict, list)):
        data = data["data"]
    if isinstance(data, list):
        return data, False, None
    if not isinstance(data, dict):
        return [], False, None
    items = data.get("items") if isinstance(data.get("items"), list) else []
    token = data.get("next_page_token") or (data.get("pagination") or {}).get("next_page_token")
    total = data.get("total", (data.get("pagination") or {}).get("total"))
    return items, bool(token) or (isinstance(total, int) and total > 0), token


def _ms_iso(value: Any) -> Optional[str]:
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone().replace(tzinfo=None) \
        .isoformat(timespec="seconds")


def summarise(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One SIM as the Trackers page shows it, in core.hologram's shape, or None
    for a SIM that has never been in a device (no IMEI to match a tracker)."""
    imei = str(record.get("imei") or "").strip()
    if not imei:
        return None
    raw_state = str(record.get("state") or record.get("status") or "").strip().upper()
    health, wording = _STATE_MEANING.get(raw_state, ("unknown", raw_state.title() if raw_state else "Unknown"))
    usage = record.get("current_month_data_usage")
    month_bytes = usage.get("bytes") if isinstance(usage, dict) else None
    try:
        month_bytes = int(month_bytes) if month_bytes is not None else None
    except (TypeError, ValueError):
        month_bytes = None
    session = record.get("data_session")
    return {
        "provider": "monogoto", "provider_name": "Monogoto", "console_url": CONSOLE_URL,
        "satellite": True,
        "imei": imei, "iccid": str(record.get("iccid") or "").strip(),
        "health": health, "status_text": wording, "state_text": wording,
        "rag": _RAG[health], "label": _LABEL[health],
        "paused": health == "paused", "blocked": health in ("paused", "inactive"),
        "connected": bool(session) if session is not None else None,
        "network": str(record.get("mno_name") or "").strip(),
        "country": "", "rat": str(record.get("technology") or "").strip(),
        "last_session": _ms_iso(record.get("last_data_time")),
        "manufacturer": "", "model": "",
        "plan_name": str(record.get("current_rateplan") or "").strip(),
        "rate_per_mb": None, "monthly_fee": None, "month_cost": None, "weeks": [],
        "period_bytes": month_bytes,
    }


def account_row(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One SIM on the account for the costs popout, whether or not it has been
    in a device: a spare SIM that is active pays its monthly fee all the same."""
    iccid = str(record.get("iccid") or "").strip()
    if not iccid:
        return None
    raw_state = str(record.get("state") or record.get("status") or "").strip().upper()
    health, wording = _STATE_MEANING.get(raw_state, ("unknown", raw_state.title() if raw_state else "Unknown"))
    usage = record.get("current_month_data_usage")
    try:
        month_bytes = int(usage.get("bytes")) if isinstance(usage, dict) and usage.get("bytes") is not None else None
    except (TypeError, ValueError):
        month_bytes = None
    network = str(record.get("mno_name") or "").strip()
    return {"iccid": iccid, "imei": str(record.get("imei") or "").strip(), "health": health,
            "state_text": wording, "month_bytes": month_bytes,
            "plan_name": str(record.get("current_rateplan") or "").strip(),
            "network": network, "satellite_now": is_satellite_network(network),
            "network_short": short_network(network)}


def short_network(name: Any) -> str:
    """A network's name to fit a table cell: "Skylo satellite" for Skylo, else
    the operator's first word ("VODAFONE LTD United Kingdom" is "Vodafone")."""
    text = str(name or "").strip()
    if not text:
        return ""
    if is_satellite_network(text):
        return "Skylo satellite"
    return text.split()[0].title()


def is_satellite_network(name: Any) -> bool:
    text = str(name or "").lower()
    return "skylo" in text or "ntn" in text


def satellite_bytes(payload: Any) -> Optional[int]:
    """This month's bytes from a /v1/reports/data-usage reply: its summary's
    total, else the sum of its daily points, else None."""
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return None
    summary = data.get("usage_summary")
    if isinstance(summary, dict) and summary.get("total") is not None:
        try:
            return int(summary["total"])
        except (TypeError, ValueError):
            pass
    points = data.get("report")
    if isinstance(points, list):
        total = 0
        for p in points:
            try:
                total += int((p or {}).get("total_usage", (p or {}).get("usage")) or 0)
            except (TypeError, ValueError, AttributeError):
                return None
        return total
    return None


def parse_rate_plans(payload: Any) -> Dict[str, Dict[str, Any]]:
    """``{plan name: {"monthly_fee", "currency", "fee_policy", "data_policy"}}``
    from /v1/rate-plans, read tolerantly: the fee from ``recurring_charge``, else
    from the ``rate_plan_signature`` JSON string beside it."""
    items, _more, _token = _items(payload)
    plans: Dict[str, Dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("rate_plan_name") or item.get("name") or "").strip()
        if not name:
            continue
        charge = item.get("recurring_charge") if isinstance(item.get("recurring_charge"), dict) else {}
        signature: Dict[str, Any] = {}
        try:
            parsed = json.loads(item.get("rate_plan_signature") or "{}")
            signature = parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            pass
        try:
            fee = float(charge.get("monthly_fee", signature.get("monthly_fee")))
        except (TypeError, ValueError):
            fee = None
        plans[name] = {
            "monthly_fee": fee,
            "currency": str(item.get("currency") or signature.get("currency") or "").strip().upper(),
            "fee_policy": str(charge.get("subscription_fee_policy") or signature.get("subscription_fee_policy") or ""),
            "data_policy": str(charge.get("data_usage_policy") or signature.get("data_usage_policy") or ""),
        }
    return plans


def _fetch(cfg: Dict[str, Any], key: str) -> None:
    sims: Dict[str, Dict[str, Any]] = {}
    everything: List[Dict[str, Any]] = []
    plans: Dict[str, Dict[str, Any]] = {}
    sat_bytes: Optional[int] = None
    error = ""
    try:
        bearer = _bearer(cfg)
        token = None
        for page in range(1, MAX_PAGES + 1):
            payload = _request("GET", "/things", bearer=bearer, params={
                "limit": PAGE_SIZE, "page_size": PAGE_SIZE, "page": page, "next_page_token": token})
            items, more, token = _items(payload)
            for record in items:
                if isinstance(record, dict):
                    sim = summarise(record)
                    if sim:
                        # A SIM moved between trackers keeps the newer record.
                        sims[sim["imei"]] = sim
                    row = account_row(record)
                    if row:
                        everything.append(row)
                    if is_satellite_network(record.get("mno_name")) and record.get("mnoid"):
                        _skylo["id"] = str(record["mnoid"])
            if not items or not more or len(items) < PAGE_SIZE:
                break
        # The fees, for the costs popout. Its own failure: losing the prices
        # must not lose the SIM states beside them.
        try:
            plans = parse_rate_plans(_request("GET", "/rate-plans", bearer=bearer))
        except Exception:  # noqa: BLE001
            plans = {}
        # The satellite share of this month's data, for the whole account: the
        # usage report filters by network but its per-SIM form ignores the
        # filter, so there is no per-SIM figure to be had. Its own failure too.
        try:
            sat_bytes = satellite_bytes(_request("GET", "/reports/data-usage", bearer=bearer,
                                                 params={"period": "this_month", "mno": _skylo["id"]}))
        except Exception:  # noqa: BLE001
            sat_bytes = None
    except urllib.error.HTTPError as exc:
        error = ("Monogoto refused the username or password" if exc.code in (401, 403)
                 else f"Monogoto answered {exc.code}")
        if exc.code in (401, 403):
            with _lock:
                _token.update({"key": "", "access": "", "refresh": ""})
    except Exception as exc:  # noqa: BLE001 - fail soft, said in the column
        error = f"Monogoto could not be reached ({exc.__class__.__name__})"
    with _lock:
        if _cache["key"] == key:
            if error and not sims:
                sims = dict(_cache["sims"])        # keep the last good answer, with the error
                everything = list(_cache["all"])
                plans = plans or dict(_cache["plans"])
                sat_bytes = sat_bytes if sat_bytes is not None else _cache["satellite_bytes"]
            _cache.update({"at": time.time(), "sims": sims, "error": error, "fetching": False,
                           "all": everything, "plans": plans, "satellite_bytes": sat_bytes})


def sim_status(imeis: Optional[Iterable[str]] = None, cfg: Optional[Dict[str, Any]] = None,
               blocking: bool = False) -> Dict[str, Any]:
    """``{"sims": {imei: summary}, "error": str, "age_s": float}``. Never raises,
    and never waits unless ``blocking``, as core.hologram.sim_status."""
    cfg = cfg or monogoto_config()
    if not monogoto_active(cfg):
        return {"sims": {}, "error": "", "age_s": 0.0}
    key = _key(cfg)
    with _lock:
        if _cache["key"] != key:
            _cache.update({"at": 0.0, "key": key, **_EMPTY, "sims": {}, "all": [], "plans": {}})
        stale = _cache["at"] <= 0 or (time.time() - _cache["at"]) >= CACHE_TTL_S
        start = stale and not _cache.get("fetching")
        if start:
            _cache["fetching"] = True
    if start:
        if blocking:
            _fetch(cfg, key)
        else:
            threading.Thread(target=_fetch, args=(cfg, key), daemon=True, name="monogoto-refresh").start()
    with _lock:
        sims, error, at = dict(_cache["sims"]), _cache["error"], _cache["at"]
    if imeis is not None:
        wanted = {str(i).strip() for i in imeis}
        sims = {k: v for k, v in sims.items() if k in wanted}
    return {"sims": sims, "error": error, "age_s": max(0.0, time.time() - at) if at > 0 else 0.0}


def currency_symbol(code: str) -> str:
    code = str(code or "").strip().upper()
    return _SYMBOL.get(code, f"{code} " if code else "")


def account(trackers: Optional[Iterable[Any]] = None) -> Dict[str, Any]:
    """Every SIM on the Monogoto account with this month's data, the tracker it
    is in where one matches by IMEI, and the monthly fees, for the costs popout.

    Never raises and never waits. ``asked`` is False until the first answer is
    in, so the popout can say so rather than show an empty account.
    """
    empty = {"sims": [], "totals": {}, "error": "", "age_s": 0.0, "asked": False,
             "console_url": CONSOLE_URL}
    try:
        status = sim_status()                # starts a refresh when stale
        with _lock:
            rows = [dict(r) for r in _cache["all"]]
            plans = dict(_cache["plans"])
            sat = _cache.get("satellite_bytes")
            asked = _cache["at"] > 0
        from core.sims import tracker_imei   # core.sims imports this module
        labels: Dict[str, str] = {}
        for tk in trackers or []:
            imei = tracker_imei(tk)
            if imei:
                try:
                    labels[imei] = str(tk["label"] or tk["unique_id"])
                except (KeyError, IndexError, TypeError):
                    labels[imei] = imei
        fees = 0.0
        charged = 0
        currencies = set()
        for row in rows:
            row["tracker"] = labels.get(row["imei"], "")
            plan = plans.get(row["plan_name"]) or {}
            fee = plan.get("monthly_fee")
            per_active = "active" in str(plan.get("fee_policy") or "active").lower()
            row["monthly_fee"] = fee if fee is not None and (row["health"] == "ok" or not per_active) else None
            if row["monthly_fee"] is not None:
                fees += row["monthly_fee"]
                charged += 1
                currencies.add(plan.get("currency") or "")
        # In a tracker first, then spares, each by ICCID: the order the reader
        # looks for them in.
        rows.sort(key=lambda r: (not r["tracker"], r["tracker"].lower(), r["iccid"]))
        currency = next(iter(currencies)) if len(currencies) == 1 else ""
        totals = {"sims": len(rows), "charged": charged, "fees": fees,
                  "month_bytes": sum(r["month_bytes"] or 0 for r in rows),
                  "currency": currency, "symbol": currency_symbol(currency),
                  "priced": bool(plans),
                  # Bytes on Skylo this calendar month, all SIMs together;
                  # None when Monogoto would not say.
                  "satellite_bytes": sat}
        return {**empty, "sims": rows, "totals": totals, "error": status["error"],
                "age_s": status["age_s"], "asked": asked}
    except Exception:  # noqa: BLE001 - the popout loses this section, nothing else
        return empty


def invalidate_cache() -> None:
    with _lock:
        _cache.update({"at": 0.0, "key": "", **_EMPTY})
