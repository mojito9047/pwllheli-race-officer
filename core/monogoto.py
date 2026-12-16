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
_cache: Dict[str, Any] = {"at": 0.0, "key": "", "sims": {}, "error": "", "fetching": False}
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


def _fetch(cfg: Dict[str, Any], key: str) -> None:
    sims: Dict[str, Dict[str, Any]] = {}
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
            if not items or not more or len(items) < PAGE_SIZE:
                break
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
            _cache.update({"at": time.time(), "sims": sims, "error": error, "fetching": False})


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
            _cache.update({"at": 0.0, "key": key, "sims": {}, "error": "", "fetching": False})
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


def invalidate_cache() -> None:
    with _lock:
        _cache.update({"at": 0.0, "key": "", "sims": {}, "error": "", "fetching": False})
