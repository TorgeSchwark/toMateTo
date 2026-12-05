"""Der Spendenknopf ("Buy me a coffee") fuehrt nur zu PayPal."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from errors import ApiError

_NAME = re.compile(r"[A-Za-z0-9]{1,20}")
_PAYPAL_ME_PATH = re.compile(r"/[A-Za-z0-9]{1,20}(/[0-9]{1,6}([.,][0-9]{1,2})?([A-Z]{3})?)?/?")
_PAYPAL_PATH = re.compile(r"/(paypalme/[A-Za-z0-9]{1,20}/?|donate/?)")
_QUERY = re.compile(r"[A-Za-z0-9_=&%.\-]{0,200}")


def normalize_donate_link(value: object) -> str:
    """Aus einem PayPal.me-Namen oder PayPal-Link wird eine gepruefte
    https-Adresse; "" entfernt den Knopf."""
    wrong = ApiError(400, "Bitte deinen PayPal.me-Namen oder einen https-Link zu paypal.me bzw. paypal.com "
                          "angeben.")
    if not isinstance(value, str) or len(value) > 300:
        raise wrong
    value = value.strip()
    if not value:
        return ""
    if _NAME.fullmatch(value):
        return f"https://paypal.me/{value}"
    if "://" not in value:
        value = "https://" + value
    try:
        url = urlsplit(value)
    except ValueError:
        raise wrong
    host = url.netloc.lower()  # mit Benutzer oder Port passt er unten nicht
    if url.scheme != "https" or url.fragment or not _QUERY.fullmatch(url.query):
        raise wrong
    if host in ("paypal.me", "www.paypal.me"):
        allowed = _PAYPAL_ME_PATH
    elif host in ("paypal.com", "www.paypal.com"):
        allowed = _PAYPAL_PATH
    else:
        raise wrong
    if not allowed.fullmatch(url.path):
        raise wrong
    return f"https://{host}{url.path}" + (f"?{url.query}" if url.query else "")
