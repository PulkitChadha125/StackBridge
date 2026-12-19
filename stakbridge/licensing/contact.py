"""Contact details for the "Contact us" pop-up, and the "connect on WhatsApp" pop-up.

The phone pop-up never asks the user to type a number. It shows a QR code that opens WhatsApp on
their phone with a message to us already typed (it carries their username). When they send it we
see the real number it came from, and the SuperAdmin enters it in the panel. So a number can't be
mistyped or made up, and the laptop doesn't need WhatsApp at all.
"""

import re
from functools import lru_cache
from urllib.parse import quote

_WA_DIGITS = re.compile(r"(?:wa\.me/|[?&]phone=)\+?(\d{6,15})")


def whatsapp_digits(url: str | None) -> str | None:
    """'https://wa.me/918273366104' -> '918273366104' (also api.whatsapp.com/send?phone=...)."""
    found = _WA_DIGITS.search(url or "")
    return found.group(1) if found else None


def display_phone(digits: str | None) -> str | None:
    """'918273366104' -> '+91 82733 66104'. Other countries: '+' and the digits."""
    if not digits:
        return None
    if digits.startswith("91") and len(digits) == 12:
        return f"+91 {digits[2:7]} {digits[7:]}"
    return f"+{digits}"


def contact_out(support: dict | None) -> dict:
    """What the page shows under "Contact us"."""
    support = support or {}
    url = support.get("whatsapp_url") or None
    return {"email": support.get("email") or None, "whatsappUrl": url, "phone": display_phone(whatsapp_digits(url))}


def phone_message(username: str | None) -> str:
    who = f" My StakBridge username: {username}." if username else ""
    return f"Hi ThinkStak! I'm trying StakBridge and would like help setting it up.{who}"


def whatsapp_link(digits: str, text: str) -> str:
    return f"https://wa.me/{digits}?text={quote(text)}"


@lru_cache(maxsize=8)
def qr_svg(data: str) -> str | None:
    """The QR code of data as an inline <svg>, or None when the QR library is missing (the link still works)."""
    try:
        import segno
    except ImportError:
        return None
    # Black on white whatever the page theme: phone cameras read that best.
    # omitsize gives the SVG a viewBox: without it the page's size for it cuts the code off instead of scaling it.
    return segno.make(data, error="m").svg_inline(scale=5, border=4, dark="#000", light="#fff", omitsize=True)
