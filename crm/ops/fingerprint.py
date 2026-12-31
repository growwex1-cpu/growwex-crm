"""
SQL "shape" fingerprints for N+1 / hot-query detection. Pure Python (no Django import) so it is cheap and testable.

Django sends parameters separately (``%s`` placeholders), so the SQL text itself holds no customer data; literals that
do appear inline (LIMIT 21, ids) are replaced anyway. The column list is collapsed so the same query shape against the
same table/WHERE groups together. Only the normalised text and a short hash are ever stored - never parameters.
"""
import hashlib
import re

_STR = re.compile(r"'(?:[^']|'')*'")
_NUM = re.compile(r"\b\d+(?:\.\d+)?\b")
_PLACEHOLDER_LIST = re.compile(r"\(\s*\?(?:\s*,\s*\?)+\s*\)")
_SELECT_COLUMNS = re.compile(r"^SELECT\s+(?:DISTINCT\s+)?.*?\s+FROM\s", re.I | re.S)
_WS = re.compile(r"\s+")
MAX_LEN = 240


def normalize(sql):
    s = _STR.sub("?", sql or "")
    s = _NUM.sub("?", s).replace("%s", "?")
    s = _PLACEHOLDER_LIST.sub("(?, ...)", s)
    s = _SELECT_COLUMNS.sub("SELECT ... FROM ", s, count=1)
    return _WS.sub(" ", s).strip()[:MAX_LEN]


def fingerprint(sql):
    """(short_id, normalised_text)."""
    text = normalize(sql)
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:10], text
