"""The SIM in each tracker, from whichever provider lists it: Hologram or Monogoto.

Either provider's SIM may be in either kind of tracker (a Hologram SIM in the
club's own tracker is fine inshore but cannot use satellite), so both are asked
and each tracker is matched by its modem's IMEI, which both providers record
against the SIM it was last in. A bought tracker's IMEI is its unique id; the
club's own tracker, known to the gateway by a serial such as ISORA1, has its
IMEI typed in on the Trackers page (the gateway does not pass it on).

Nothing here talks to a provider: core.hologram and core.monogoto do, cached
and failing soft; this only joins what they already hold.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from core import hologram, monogoto


def is_imei(value: Any) -> bool:
    text = str(value or "").strip()
    return len(text) == 15 and text.isdigit()


def tracker_imei(tracker: Any) -> str:
    """The IMEI a tracker's SIM is found by: the one typed in, else its unique
    id when that is an IMEI (a bought tracker), else nothing."""
    def get(key: str) -> str:
        try:
            return str(tracker[key] or "").strip()
        except (KeyError, IndexError, TypeError):
            return ""
    typed = get("imei")
    if is_imei(typed):
        return typed
    uid = get("unique_id")
    return uid if is_imei(uid) else ""


def lookup_enabled() -> bool:
    return hologram.hologram_active() or monogoto.monogoto_active()


def sim_status(trackers: Iterable[Any], blocking: bool = False) -> Dict[str, Any]:
    """``{"sims": {unique_id: summary}, "error": str, "age_s": float}`` for the
    trackers given, each summary naming its provider. Never raises."""
    trackers = list(trackers)
    by_imei = {tracker_imei(t): str(t["unique_id"]) for t in trackers if tracker_imei(t)}
    errors: List[str] = []
    ages: List[float] = []
    found: Dict[str, Dict[str, Any]] = {}
    for provider, module, ask in (("hologram", hologram, hologram.hologram_active),
                                  ("monogoto", monogoto, monogoto.monogoto_active)):
        if not ask():
            continue
        try:
            answer = module.sim_status(list(by_imei), blocking=blocking)
        except Exception as exc:  # noqa: BLE001 - one provider must not break the other
            errors.append(f"{provider}: {exc}")
            continue
        if answer.get("error"):
            errors.append(answer["error"])
        ages.append(float(answer.get("age_s") or 0.0))
        for imei, sim in (answer.get("sims") or {}).items():
            uid = by_imei.get(str(imei))
            if uid is None:
                continue
            sim = dict(sim)
            sim.setdefault("provider", provider)
            sim.setdefault("provider_name", "Hologram" if provider == "hologram" else "Monogoto")
            sim.setdefault("satellite", provider == "monogoto")
            sim.setdefault("console_url", hologram.DASHBOARD_URL if provider == "hologram" else monogoto.CONSOLE_URL)
            # Listed by both (a SIM moved from one provider's tracker to the
            # other's keeps an old record there): the one seen more recently.
            have = found.get(uid)
            if have is None or str(sim.get("last_session") or "") > str(have.get("last_session") or ""):
                found[uid] = sim
    return {"sims": found, "error": "; ".join(errors), "age_s": max(ages) if ages else 0.0}


def blocked(status: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The SIMs that cannot carry data, with the tracker each is in."""
    return [dict(s, unique_id=uid) for uid, s in (status.get("sims") or {}).items() if s.get("blocked")]


def inshore_only(tracker: Any, sim: Optional[Dict[str, Any]]) -> bool:
    """The club's own tracker on a SIM that cannot use satellite: fine for
    inshore racing, not for a coastal or offshore race out of phone signal."""
    try:
        source = str(tracker["source"] or "")
    except (KeyError, IndexError, TypeError):
        source = ""
    return source == "gateway" and bool(sim) and not sim.get("satellite")


def sim_warnings() -> List[Dict[str, Any]]:
    """Blocked SIMs in trackers on a boat, for the dashboard, from either
    provider. The same rule as core.hologram.sim_warnings, which this replaces."""
    try:
        if not lookup_enabled():
            return []
        from core.races import get_boats_by_id
        from core.track import list_trackers
        trackers = [t for t in list_trackers() if t.get("boat_id")]
        bad = blocked(sim_status(trackers))
        if not bad:
            return []
        by_uid = {str(t.get("unique_id")): t for t in trackers}
        boats = get_boats_by_id([by_uid[s["unique_id"]].get("boat_id") for s in bad if s["unique_id"] in by_uid])
        out = []
        for s in bad:
            tk = by_uid.get(s["unique_id"]) or {}
            boat = boats.get(tk.get("boat_id")) or {}
            try:
                name = boat["boat_name"] or ""
            except (KeyError, IndexError, TypeError):
                name = ""
            out.append({"unique_id": s["unique_id"], "label": tk.get("label") or s["unique_id"],
                        "boat_name": name, "state_text": s.get("state_text", ""),
                        "provider_name": s.get("provider_name", "")})
        out.sort(key=lambda r: (r["boat_name"] or r["label"]).lower())
        return out
    except Exception:
        return []


def invalidate_cache() -> None:
    hologram.invalidate_cache()
    monogoto.invalidate_cache()
