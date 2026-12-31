"""Call / WhatsApp link building. Pure functions (unit-tested): a link is only produced when the number is usable."""
import re

from crm.settings_store import get_setting

MIN_DIGITS = 6


def tel_href(raw):
    """tel: URI from a stored number; ``None`` when there is nothing dialable. Android opens the dialer (ACTION_VIEW/DIAL)."""
    s = str(raw or "").strip()
    cleaned = ("+" if s.startswith("+") else "") + re.sub(r"\D", "", s)
    return f"tel:{cleaned}" if len(re.sub(r"\D", "", cleaned)) >= MIN_DIGITS else None


def whatsapp_digits(raw, default_cc=None):
    """International digits for wa.me, or None when the country cannot be determined safely (no guessing for odd lengths)."""
    s = str(raw or "").strip()
    digits = re.sub(r"\D", "", s)
    cc = re.sub(r"\D", "", str(default_cc if default_cc is not None else get_setting("default_country_code", "91"))) or "91"
    if digits.startswith("00"):
        digits = digits[2:]
        return digits if 8 <= len(digits) <= 15 else None
    if s.startswith("+"):
        return digits if 8 <= len(digits) <= 15 else None
    if len(digits) == 10:
        return cc + digits
    if len(digits) == 11 and digits.startswith("0"):
        return cc + digits[1:]
    if len(digits) == len(cc) + 10 and digits.startswith(cc):
        return digits
    return None


def whatsapp_href(raw, default_cc=None):
    """https://wa.me/<digits>: opens the chat (WhatsApp Web / desktop / app). WhatsApp has no public deep link that starts a call."""
    d = whatsapp_digits(raw, default_cc)
    return f"https://wa.me/{d}" if d else None
