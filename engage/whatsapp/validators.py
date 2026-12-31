"""Input validation for everything that reaches Meta or the database. Pure functions; raise ValueError with a
message safe to show to the administrator."""
import re

ID_RE = re.compile(r"^\d{5,20}$")
GRAPH_VERSION_RE = re.compile(r"^v\d{1,2}\.\d{1,2}$")
TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9_]{1,512}$")
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(_[A-Za-z]{2,4})?$")
MAX_TEMPLATE_PARAMS = 10
MAX_PARAM_LEN = 1024
MAX_TEXT_LEN = 1000


def clean_id(value, label):
    value = (value or "").strip()
    if not ID_RE.match(value):
        raise ValueError(f"{label} must be digits only (5 to 20 digits).")
    return value


def clean_graph_version(value):
    value = (value or "").strip()
    if not GRAPH_VERSION_RE.match(value):
        raise ValueError("Graph API version must look like v23.0.")
    return value


def clean_secret(value, label, min_len=16):
    value = (value or "").strip()
    if len(value) < min_len or len(value) > 1024 or re.search(r"\s", value):
        raise ValueError(f"{label} looks invalid (it must be at least {min_len} characters with no spaces).")
    return value


def normalize_recipient(raw):
    """Phone in international format -> digits only (the form Cloud API expects, no '+')."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10:
        raise ValueError("Include the country code (for India: 91 followed by the 10 digits).")
    if not 11 <= len(digits) <= 15 or digits.startswith("0"):
        raise ValueError("Enter the phone number in international format, e.g. +91 98765 43210.")
    return digits


def parse_recipient_list(text):
    out, bad = [], []
    for line in re.split(r"[\n,;]+", text or ""):
        line = line.strip()
        if not line:
            continue
        try:
            n = normalize_recipient(line)
            if n not in out:
                out.append(n)
        except ValueError:
            bad.append(line)
    if bad:
        raise ValueError("These numbers are not valid international numbers: " + ", ".join(bad[:5]))
    if len(out) > 20:
        raise ValueError("At most 20 authorised test recipients.")
    return out


def validate_template(name, language):
    name, language = (name or "").strip(), (language or "").strip()
    if not TEMPLATE_NAME_RE.match(name):
        raise ValueError("Template name: lowercase letters, digits and underscores only.")
    if not LANGUAGE_RE.match(language):
        raise ValueError("Language code must look like en, en_US or hi.")
    return name, language


def build_template_components(params):
    """List of body variable strings -> Cloud API components (text variables only in Phase 03)."""
    cleaned = []
    for p in params or []:
        p = re.sub(r"\s+", " ", (p or "")).strip()
        if not p:
            continue
        if len(p) > MAX_PARAM_LEN:
            raise ValueError(f"A template variable is longer than {MAX_PARAM_LEN} characters.")
        cleaned.append(p)
    if len(cleaned) > MAX_TEMPLATE_PARAMS:
        raise ValueError(f"At most {MAX_TEMPLATE_PARAMS} template variables.")
    if not cleaned:
        return None
    return [{"type": "body", "parameters": [{"type": "text", "text": p} for p in cleaned]}]


def clean_text_body(body):
    body = (body or "").strip()
    if not body:
        raise ValueError("Message text is empty.")
    if len(body) > MAX_TEXT_LEN:
        raise ValueError(f"Message text is longer than {MAX_TEXT_LEN} characters.")
    return body
