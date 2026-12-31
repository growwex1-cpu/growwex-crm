"""
Requirement catalogue - PURE logic (no Django imports, so it is unit-testable anywhere).

Used by:
  * crm/requirements.py   (ORM glue, form validation, Google-Sheet payloads)
  * crm/tests_standalone  (runs without Django)

Nothing in here touches the database. Admin-configurable data (categories, requirements, conditional
fields) lives in the models; this module only knows how to VALIDATE a value for a field definition, SEARCH
a list of requirements and BUILD a Google-Sheet row.
"""
import datetime
import re
import unicodedata
from decimal import Decimal, InvalidOperation

FIELD_TEXT = "text"
FIELD_TEXTAREA = "textarea"
FIELD_NUMBER = "number"
FIELD_AMOUNT = "amount"
FIELD_SELECT = "select"
FIELD_YESNO = "yesno"
FIELD_DATE = "date"
FIELD_TYPES = (FIELD_TEXT, FIELD_TEXTAREA, FIELD_NUMBER, FIELD_AMOUNT, FIELD_SELECT, FIELD_YESNO, FIELD_DATE)

MAX_TEXT = 500
MAX_TEXTAREA = 2000
MAX_NUMBER = Decimal("1000000000000")  # 1 lakh crore: anything bigger is a typo

# Header row of EVERY lead tab. The first twelve are the existing Sheet1 columns (two of them renamed); Category
# and Details are appended on the right so nothing already in the sheet moves.
COMMON_HEADERS = [
    "Lead ID", "Date (DD/MM/YYYY)", "Full Name", "Contact No.", "Work Profile", "Income", "Requirement",
    "Amount", "Calling On The Behalf Of", "Status", "Reference by", "Assigned To", "Category", "Details",
]
LEGACY_HEADER_RENAMES = {"Loan Amount": "Amount", "Bank Calling": "Calling On The Behalf Of"}

# Google Sheets forbids  : \ / ? * [ ]  in a tab name and caps it at 100 characters.
_BAD_TAB_CHARS = re.compile(r"[:\\/?*\[\]]")


def safe_sheet_tab(name, fallback="Loans"):
    cleaned = _BAD_TAB_CHARS.sub("-", " ".join(str(name or "").split())).strip("' ")
    return (cleaned or fallback)[:100]


def slugify_key(text, max_len=60):
    """Stable ascii key ('Property Value' -> 'property_value')."""
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s[:max_len]


# ---------------------------------------------------------------- validation
def parse_options(raw):
    """Admin enters one option per line (commas are NOT separators, so 'Pvt Ltd, Partnership' stays intact)."""
    out, seen = [], set()
    for line in str(raw or "").splitlines():
        opt = " ".join(line.split())
        if opt and opt.lower() not in seen:
            seen.add(opt.lower())
            out.append(opt)
    return out


def _to_decimal(raw):
    s = str(raw).strip().replace("\u20b9", "").replace(",", "").replace(" ", "")
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        raise InvalidOperation("not a plain non-negative number")
    d = Decimal(s)
    if d > MAX_NUMBER:
        raise InvalidOperation("too large")
    return d


def _canonical_number(d):
    text = format(d.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def parse_date(raw):
    s = str(raw or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def validate_field_value(field, raw):
    """
    field: dict with keys label, field_type, required, options (list[str]).
    Returns (clean_value:str, error:str|None). A blank optional value is ("", None).
    The stored value is ALWAYS a short string so it can go straight into a Sheet cell.
    """
    label = field.get("label") or "This field"
    ftype = field.get("field_type") or FIELD_TEXT
    value = "" if raw is None else str(raw).strip()
    if value == "":
        return ("", f"{label} is required." if field.get("required") else None)

    if ftype in (FIELD_TEXT, FIELD_TEXTAREA):
        limit = MAX_TEXTAREA if ftype == FIELD_TEXTAREA else MAX_TEXT
        value = value if ftype == FIELD_TEXTAREA else " ".join(value.split())
        if len(value) > limit:
            return ("", f"{label} is too long (maximum {limit} characters).")
        if any(ord(c) < 32 and c not in "\n\r\t" for c in value):
            return ("", f"{label} contains invalid characters.")
        return (value, None)

    if ftype in (FIELD_NUMBER, FIELD_AMOUNT):
        try:
            return (_canonical_number(_to_decimal(value)), None)
        except InvalidOperation:
            return ("", f"Enter a valid {'amount' if ftype == FIELD_AMOUNT else 'number'} for {label}.")

    if ftype == FIELD_SELECT:
        for opt in field.get("options") or []:
            if opt.lower() == value.lower():
                return (opt, None)
        return ("", f"Choose one of the listed options for {label}.")

    if ftype == FIELD_YESNO:
        low = value.lower()
        if low in ("yes", "y", "true", "1", "on"):
            return ("Yes", None)
        if low in ("no", "n", "false", "0", "off"):
            return ("No", None)
        return ("", f"Choose Yes or No for {label}.")

    if ftype == FIELD_DATE:
        d = parse_date(value)
        return (d.isoformat(), None) if d else ("", f"Enter {label} as DD/MM/YYYY.")

    return ("", f"{label} has an unsupported field type.")


def display_value(ftype, value):
    """Human form of a stored value (dates DD/MM/YYYY, amounts with Indian grouping and the rupee sign)."""
    value = "" if value is None else str(value)
    if not value:
        return ""
    if ftype == FIELD_DATE:
        d = parse_date(value)
        return d.strftime("%d/%m/%Y") if d else value
    if ftype == FIELD_AMOUNT:
        try:
            return "\u20b9" + indian_group(_to_decimal(value))
        except InvalidOperation:
            return value
    return value


def indian_group(d):
    """12345678.5 -> '1,23,45,678.5' (lakh/crore grouping)."""
    text = _canonical_number(Decimal(d))
    whole, _, frac = text.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return whole + ("." + frac if frac else "")


# ---------------------------------------------------------------- search
def normalize_query(text):
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).lower().split())


def score_requirement(query, req):
    """
    req: dict(name, name_hi, aliases(list[str]), category(str)).
    Every query word must match somewhere (AND). Score: higher is better, 0 = no match.
    The browser (static/js/requirement_search.js) implements the SAME rules; tests compare both.
    """
    q = normalize_query(query)
    if not q:
        return 1
    name = normalize_query(req.get("name"))
    hi = normalize_query(req.get("name_hi"))
    cat = normalize_query(req.get("category"))
    aliases = [normalize_query(a) for a in (req.get("aliases") or []) if a]
    haystack = " ".join([name, hi, cat] + aliases)
    words = q.split(" ")
    if not all(w in haystack for w in words):
        return 0
    score = 10
    if name == q:
        score += 200
    elif name.startswith(q):
        score += 120
    elif q in name:
        score += 80
    elif hi and q in hi:
        score += 70
    elif any(q in a for a in aliases):
        score += 50
    elif q in cat:
        score += 20
    name_words = name.split(" ")
    if all(any(nw.startswith(w) for nw in name_words) for w in words):
        score += 30
    return score


def search_requirements(query, reqs, limit=50):
    scored = [(score_requirement(query, r), i, r) for i, r in enumerate(reqs)]
    scored = [t for t in scored if t[0] > 0]
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [t[2] for t in scored[:limit]]


def resolve_by_name(text, reqs):
    """Exact (case/space-insensitive) match on a requirement name or alias, else None. Never guesses."""
    key = normalize_query(text)
    if not key:
        return None
    for r in reqs:
        if normalize_query(r.get("name")) == key or normalize_query(r.get("name_hi")) == key:
            return r
    for r in reqs:
        if key in [normalize_query(a) for a in (r.get("aliases") or [])]:
            return r
    return None


# ---------------------------------------------------------------- sheet rows
def details_text(items):
    """items: [(label, display_value)] -> 'Label: value | Label: value' (blank values skipped)."""
    return " | ".join(f"{label}: {val}" for label, val in items if str(val or "").strip())


def build_sheet_row(core, detail_items, extra_columns=None):
    """
    core: dict keyed by COMMON_HEADERS entries (missing keys become '').
    detail_items: [(label, display_value)] for the 'Details' column.
    extra_columns: {sheet header: value} for admin fields that have their own sheet column. A header that
    collides with a COMMON header is ignored - admin config can never overwrite a core column.
    All values are strings; no newlines (one Sheet cell, one line).
    """
    def clean(v):
        return " ".join(str(v if v is not None else "").split())

    row = {h: clean(core.get(h, "")) for h in COMMON_HEADERS}
    row["Details"] = clean(details_text(detail_items))
    for header, value in (extra_columns or {}).items():
        header = clean(header)
        if header and header not in COMMON_HEADERS:
            row[header] = clean(value)
    return row
