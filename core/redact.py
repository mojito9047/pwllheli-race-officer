"""Saved keys and passwords stay on the hut: what a page or a JSON answer may carry.

A setting that is a key, a token or a password is written once and then only
ever used. Nobody needs to read it back, and a browser is the wrong place to
keep one: the page source, a screenshot for a manual and a status answer polled
every two seconds are all places it has no business being. So the Settings page
shows such a field empty with "Saved — leave blank to keep", and anything that
sends a settings dictionary to a browser passes it through :func:`for_display`
first.

Two kinds of thing are covered:

* **Named secrets** (``SECRET_KEYS``). The value is blanked and ``<name>_set``
  says whether one is saved.
* **A password inside an address**, as in ``rtsp://user:password@camera/...``.
  The password is replaced by ``***`` wherever such an address appears: in a
  setting, in the FFmpeg command line shown for diagnosis, in a log tail. On
  save, an address that comes back still carrying ``***`` is given the saved
  password again (:func:`restore_url_password`), so the form round-trips.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Mapping

# Every setting whose value is a credential. Adding a new one here is all it
# takes to keep it out of pages and JSON; tests/test_saved_keys_stay_private.py
# fails for a secret-looking setting that is missing.
SECRET_KEYS = frozenset({
    # hardware_settings
    "traccar_token",
    "track_ingest_secret",
    "track_gateway_ingest_secret",
    "gateway_api_token",
    "hologram_api_key",
    "monogoto_password",
    "assistant_api_key",
    # app_settings
    "video_public_r2_secret_access_key",
    "ptz_password",
    "offsite_backup_passphrase",
    # The same R2 key under the name the off-site backup reads it by.
    "r2_secret_access_key",
})

# The secrets the Settings form reads through read_settings_form's own
# blank-means-keep rule. The other three have had that rule in
# save_app_settings since they were added.
FORM_KEPT_SECRET_KEYS = (
    "traccar_token",
    "track_ingest_secret",
    "track_gateway_ingest_secret",
    "gateway_api_token",
    "hologram_api_key",
    "monogoto_password",
    "assistant_api_key",
)

# Settings that are addresses and may carry a login.
URL_KEYS_WITH_LOGIN = ("video_rtsp_url", "video_preview_rtsp_url", "ptz_camera_url")

PASSWORD_MASK = "***"

# scheme://user:password@host -- the password runs to the LAST "@" before the
# path, because a camera password may itself contain one.
_URL_LOGIN = re.compile(r"(?P<head>\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s/:@'\"]*:)(?P<password>[^\s/'\"]*)(?P<at>@)")


def mask_url_passwords(text: str) -> str:
    """Every ``scheme://user:password@`` in ``text`` with the password masked."""
    if not text or "://" not in text:
        return text
    return _URL_LOGIN.sub(lambda m: m.group("head") + PASSWORD_MASK + m.group("at"), text)


def url_password(url: str) -> str:
    """The password inside an address, or "" when it has none."""
    match = _URL_LOGIN.search(str(url or ""))
    return match.group("password") if match else ""


def restore_url_password(submitted: Any, saved: Any) -> str:
    """An address from the Settings form, with a masked password put back.

    The form shows ``rtsp://user:***@camera``. Saved unchanged it comes back
    the same way, and must not be stored like that. A password typed over the
    mask is simply the new password.
    """
    text = str(submitted or "").strip()
    match = _URL_LOGIN.search(text)
    if not match or match.group("password") != PASSWORD_MASK:
        return text
    kept = url_password(str(saved or ""))
    if not kept or kept == PASSWORD_MASK:
        return text
    return text[:match.start("password")] + kept + text[match.end("password"):]


def for_display(value: Any, secret_keys: Iterable[str] = SECRET_KEYS) -> Any:
    """A copy of ``value`` that is safe to send to a browser.

    Dictionaries and lists are walked. A named secret becomes "" with a
    ``<name>_set`` flag beside it; every string has address passwords masked.
    Anything else is returned as it is.
    """
    keys = frozenset(secret_keys)

    def clean(item: Any) -> Any:
        if isinstance(item, Mapping):
            out: Dict[Any, Any] = {}
            for key, inner in item.items():
                if key in keys:
                    out[key] = ""
                    out.setdefault(f"{key}_set", bool(inner))
                else:
                    out[key] = clean(inner)
            return out
        if isinstance(item, (list, tuple)):
            cleaned = [clean(inner) for inner in item]
            return tuple(cleaned) if isinstance(item, tuple) else cleaned
        if isinstance(item, str):
            return mask_url_passwords(item)
        return item

    return clean(value)
