"""
Webhook URL helpers: validation (scheme, credentials, private-network destinations), masking and redaction.

Deliberately free of Django imports so the rules can be unit-tested without a database
(see tests_standalone/test_webhook_url_logic.py).

A webhook URL is a SECRET: anyone holding an n8n production URL can trigger the workflow. So:
* validate_url() refuses URLs that point at this server's own network (SSRF) and, in production, anything but https;
* mask_url() is what screens, logs and audit entries show (host + a masked tail, never the path token);
* redact_text() strips a URL (and its path token) out of an error message before it is stored or displayed.
"""
import ipaddress
import re
from urllib.parse import urlparse

MAX_URL_LENGTH = 500

# Host names that always mean "this machine / the private network", whatever they resolve to.
_BLOCKED_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".corp", ".private")

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{2,59}$")


def is_private_address(value):
    """True for loopback, private, link-local, multicast, reserved and unspecified IP literals (v4 and v6)."""
    try:
        ip = ipaddress.ip_address(str(value).strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
            or ip.is_unspecified or not ip.is_global)


def host_is_blocked(host):
    """True when the host is an internal name or a private/loopback/link-local IP literal."""
    host = (host or "").strip().strip(".").lower()
    if not host:
        return True
    if host in _BLOCKED_NAMES or host.endswith(_BLOCKED_SUFFIXES):
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        # Not a canonical IP literal. Decimal / hex / octal IPv4 spellings (https://2130706433/, https://0x7f.1/) are
        # still read as an address (often 127.0.0.1) by many network stacks, so they are refused outright.
        return bool(re.fullmatch(r"(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}", host))
    return is_private_address(host)


def validate_url(url, allow_http=False, allow_blank=True):
    """
    Returns an error string, or '' when the URL is acceptable.

    allow_http: permit plain http:// (development only; production webhooks must use https).
    allow_blank: a blank URL is acceptable (the workflow is simply "not configured yet").
    """
    url = (url or "").strip()
    if not url:
        return "" if allow_blank else "Enter the webhook URL."
    if len(url) > MAX_URL_LENGTH:
        return "URL is too long (500 characters at most)."
    if any(ch.isspace() for ch in url) or any(ord(ch) < 32 for ch in url):
        return "URL must not contain spaces or control characters."
    try:
        parsed = urlparse(url)
        parsed.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return "URL is not valid."
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return "URL must start with https://"
    if scheme == "http" and not allow_http:
        return "Production webhook URLs must use https://"
    if not parsed.hostname:
        return "URL must include a host name."
    if parsed.username or parsed.password:
        return "Do not embed credentials in the URL."
    if parsed.fragment:
        return "URL must not contain a #fragment."
    if host_is_blocked(parsed.hostname):
        return "URL points to a private or internal network address, which is not allowed."
    return ""


def validate_key(key):
    """Workflow keys are lower-case slugs: letters, digits, underscore; start with a letter; 3-60 characters."""
    if not _KEY_RE.match(key or ""):
        return "Workflow key must be 3-60 characters: lower-case letters, digits and underscores, starting with a letter."
    return ""


def slugify_key(name):
    """'My Loan Alert!' -> 'my_loan_alert' (a valid key, or '' if nothing usable is left)."""
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    if slug and not slug[0].isalpha():
        slug = "wf_" + slug
    return slug[:60].strip("_")


def mask_url(url):
    """
    A safe-to-show form of a webhook URL: 'https://n8n.example.com/webhook/\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022 (ends 1f4c)'.
    Shows the host (needed to recognise the instance) and the last 4 characters; never the path token.
    """
    url = (url or "").strip()
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"
    if not parsed.hostname:
        return "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"
    segments = [s for s in parsed.path.split("/") if s]
    shown = "/".join(segments[:1]) if len(segments) > 1 else ""
    base = f"{parsed.scheme}://{parsed.hostname}" + (f":{parsed.port}" if parsed.port else "")
    base += f"/{shown}" if shown else ""
    tail = url.rstrip("/")[-4:]
    return f"{base}/\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022 (ends {tail})"


def redact_text(text, *urls):
    """
    Removes every given URL, every URL-looking string and the path token of each given URL from `text`, so an exception
    message can be stored or shown without leaking the webhook address. Keeps the text readable otherwise.
    """
    out = str(text or "")
    for url in urls:
        url = (url or "").strip()
        if not url:
            continue
        out = out.replace(url, "[webhook URL]")
        try:
            parsed = urlparse(url)
        except ValueError:
            continue
        for segment in (s for s in parsed.path.split("/") if len(s) >= 8):
            out = out.replace(segment, "[redacted]")
        if parsed.query:
            out = out.replace(parsed.query, "[redacted]")
    return re.sub(r"https?://[^\s'\"<>)]+", "[url]", out)
