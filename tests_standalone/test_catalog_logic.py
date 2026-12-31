"""
Django-free tests of the pure modules (crm/catalog.py, crm/security_tokens.py, crm/requirements_seed.py).
Run:  python3 -m unittest discover -s tests_standalone -v
"""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


catalog = _load("g_catalog", "crm/catalog.py")
tokens = _load("g_tokens", "crm/security_tokens.py")
seed = _load("g_seed", "crm/requirements_seed.py")

F = lambda **kw: {"label": "Field", "field_type": "text", "required": False, "options": [], **kw}  # noqa: E731


class ValidateFieldValue(unittest.TestCase):
    def test_blank_optional_ok_blank_required_error(self):
        self.assertEqual(catalog.validate_field_value(F(), "  "), ("", None))
        v, e = catalog.validate_field_value(F(required=True, label="Tenure"), "")
        self.assertEqual(v, ""); self.assertIn("Tenure is required", e)

    def test_text_collapses_spaces_and_limits(self):
        self.assertEqual(catalog.validate_field_value(F(), "  a   b  ")[0], "a b")
        self.assertIsNotNone(catalog.validate_field_value(F(), "x" * 501)[1])
        self.assertIsNone(catalog.validate_field_value(F(field_type="textarea"), "x" * 2000)[1])
        self.assertIsNotNone(catalog.validate_field_value(F(field_type="textarea"), "x" * 2001)[1])

    def test_control_characters_rejected(self):
        self.assertIsNotNone(catalog.validate_field_value(F(), "a\x00b")[1])

    def test_amount_and_number(self):
        for raw, want in [("250000", "250000"), ("2,50,000", "250000"), ("\u20b9 1,000.50", "1000.5"), ("007", "7"), ("10.00", "10")]:
            self.assertEqual(catalog.validate_field_value(F(field_type="amount"), raw), (want, None), raw)
        for bad in ["abc", "-5", "1e9", "1.2.3", "NaN", "inf", "1" + "0" * 13, "5%"]:
            self.assertIsNotNone(catalog.validate_field_value(F(field_type="number"), bad)[1], bad)

    def test_select_is_case_insensitive_and_returns_canonical(self):
        f = F(field_type="select", options=["Salaried", "Self Employed"])
        self.assertEqual(catalog.validate_field_value(f, "self employed"), ("Self Employed", None))
        self.assertIsNotNone(catalog.validate_field_value(f, "Hacker")[1])

    def test_yesno(self):
        f = F(field_type="yesno")
        for raw in ("yes", "Y", "TRUE", "1"):
            self.assertEqual(catalog.validate_field_value(f, raw)[0], "Yes")
        for raw in ("no", "N", "false", "0"):
            self.assertEqual(catalog.validate_field_value(f, raw)[0], "No")
        self.assertIsNotNone(catalog.validate_field_value(f, "maybe")[1])

    def test_date_accepts_ddmmyyyy_and_iso_rejects_impossible(self):
        f = F(field_type="date")
        self.assertEqual(catalog.validate_field_value(f, "25/11/2026")[0], "2026-11-25")
        self.assertEqual(catalog.validate_field_value(f, "2026-11-25")[0], "2026-11-25")
        self.assertIsNotNone(catalog.validate_field_value(f, "31/02/2026")[1])
        self.assertIsNotNone(catalog.validate_field_value(f, "11/25/2026")[1])

    def test_unknown_type_is_an_error_not_a_pass(self):
        self.assertIsNotNone(catalog.validate_field_value(F(field_type="exec"), "x")[1])


class Display(unittest.TestCase):
    def test_indian_grouping(self):
        for n, want in [("0", "0"), ("999", "999"), ("1000", "1,000"), ("250000", "2,50,000"), ("12345678.5", "1,23,45,678.5"), ("100000", "1,00,000")]:
            self.assertEqual(catalog.indian_group(n), want)

    def test_display_value(self):
        self.assertEqual(catalog.display_value("amount", "250000"), "\u20b92,50,000")
        self.assertEqual(catalog.display_value("date", "2026-11-25"), "25/11/2026")
        self.assertEqual(catalog.display_value("text", "x"), "x")
        self.assertEqual(catalog.display_value("amount", ""), "")


class Options(unittest.TestCase):
    def test_one_per_line_dedupe_keeps_commas(self):
        self.assertEqual(catalog.parse_options("Pvt Ltd, Partnership\n\n  LLP \nllp\nOther"), ["Pvt Ltd, Partnership", "LLP", "Other"])


class SheetTab(unittest.TestCase):
    def test_illegal_chars_replaced_length_capped(self):
        self.assertEqual(catalog.safe_sheet_tab("Industrial/Business [Planning]"), "Industrial-Business -Planning-")
        self.assertEqual(catalog.safe_sheet_tab("Industrial & Business Planning"), "Industrial & Business Planning")
        self.assertEqual(len(catalog.safe_sheet_tab("x" * 300)), 100)
        self.assertEqual(catalog.safe_sheet_tab("", fallback="Loans"), "Loans")
        self.assertEqual(catalog.safe_sheet_tab("'quoted'"), "quoted")

    def test_slugify_key(self):
        self.assertEqual(catalog.slugify_key("Existing EMIs (Rs per month)"), "existing_emis_rs_per_month")
        self.assertEqual(catalog.slugify_key("  CIBIL Score "), "cibil_score")
        self.assertEqual(catalog.slugify_key("\u0939\u093f\u0902\u0926\u0940"), "")


REQS = [
    {"name": "Home Loan", "name_hi": "\u0939\u094b\u092e \u0932\u094b\u0928", "aliases": ["housing loan"], "category": "Loans"},
    {"name": "Health Insurance", "name_hi": "", "aliases": ["mediclaim"], "category": "Insurance"},
    {"name": "Business: GST Registration", "name_hi": "", "aliases": ["gstin"], "category": "Industrial / Business Planning"},
    {"name": "Mutation (Namantaran)", "name_hi": "\u0928\u093e\u092e\u093e\u0902\u0924\u0930\u0923", "aliases": [], "category": "Property"},
]


class Search(unittest.TestCase):
    names = staticmethod(lambda q: [r["name"] for r in catalog.search_requirements(q, REQS)])

    def test_prefix_beats_substring(self):
        self.assertEqual(self.names("home")[0], "Home Loan")

    def test_empty_query_lists_everything_in_order(self):
        self.assertEqual(self.names(""), [r["name"] for r in REQS])

    def test_alias_hindi_and_category_match(self):
        self.assertEqual(self.names("mediclaim"), ["Health Insurance"])
        self.assertEqual(self.names("\u0939\u094b\u092e"), ["Home Loan"])
        self.assertEqual(self.names("\u0928\u093e\u092e\u093e\u0902\u0924\u0930\u0923"), ["Mutation (Namantaran)"])
        self.assertIn("Health Insurance", self.names("insurance"))

    def test_all_words_must_match(self):
        self.assertEqual(self.names("home insurance"), [])
        self.assertEqual(self.names("gst reg"), ["Business: GST Registration"])

    def test_case_and_space_insensitive(self):
        self.assertEqual(self.names("  HOME   LOAN "), ["Home Loan"])

    def test_resolve_by_name_exact_only(self):
        self.assertEqual(catalog.resolve_by_name("home loan", REQS)["name"], "Home Loan")
        self.assertEqual(catalog.resolve_by_name("MEDICLAIM", REQS)["name"], "Health Insurance")
        self.assertIsNone(catalog.resolve_by_name("home", REQS), "never guesses on a partial match")
        self.assertIsNone(catalog.resolve_by_name("", REQS))


class SheetRow(unittest.TestCase):
    def test_row_has_every_common_header_and_one_line_values(self):
        row = catalog.build_sheet_row({"Lead ID": "KM-1", "Full Name": "A\nB", "Amount": "100"}, [("Tenure", "20"), ("Empty", ""), ("Note", "x  y")])
        self.assertEqual(list(row)[:len(catalog.COMMON_HEADERS)], catalog.COMMON_HEADERS)
        self.assertEqual(row["Full Name"], "A B"); self.assertEqual(row["Details"], "Tenure: 20 | Note: x y"); self.assertEqual(row["Status"], "")

    def test_extra_columns_cannot_overwrite_core_columns(self):
        row = catalog.build_sheet_row({"Lead ID": "KM-1", "Amount": "100"}, [], {"Amount": "HACK", "Vehicle": "Swift", "": "x"})
        self.assertEqual(row["Amount"], "100"); self.assertEqual(row["Vehicle"], "Swift"); self.assertNotIn("", row)

    def test_legacy_header_names_gone_new_ones_present(self):
        self.assertNotIn("Loan Amount", catalog.COMMON_HEADERS); self.assertNotIn("Bank Calling", catalog.COMMON_HEADERS)
        self.assertIn("Amount", catalog.COMMON_HEADERS); self.assertIn("Calling On The Behalf Of", catalog.COMMON_HEADERS)
        self.assertEqual(catalog.COMMON_HEADERS[:12][7:9], ["Amount", "Calling On The Behalf Of"], "renamed IN PLACE: no column moved")


class SeedData(unittest.TestCase):
    def test_six_requested_categories_with_distinct_tabs(self):
        keys = [c[0] for c in seed.CATEGORIES]
        self.assertEqual(keys, ["loans", "insurance", "property", "investments", "credit_cards", "industrial_business"])
        tabs = [c[3] for c in seed.CATEGORIES]
        self.assertEqual(len(set(tabs)), 6)
        for tab in tabs:
            self.assertEqual(catalog.safe_sheet_tab(tab), tab, "seed tab name must already be legal")

    def test_flyer_items_present(self):
        names = {c: {r[0] for r in rows} for c, rows in seed.REQUIREMENTS.items()}
        for want in ["Business/MSME Loan", "Home Loan", "Personal Loan", "Car/Vehicle Loan", "Mortgage Loan / Loan Against Property", "CC/OD Limit"]:
            self.assertIn(want, names["loans"])
        for want in ["Life Insurance", "Health Insurance", "Accidental Insurance", "General Insurance", "Motor Insurance", "Non-motor Insurance"]:
            self.assertIn(want, names["insurance"])
        for want in ["Mutual Funds", "Financial Planning", "Property / Flats (Investment)", "Retirement Planning"]:
            self.assertIn(want, names["investments"])
        self.assertEqual(len(names["credit_cards"]), 5)
        self.assertEqual(len([n for n in names["industrial_business"] if n.startswith("Industrial:")]), 6)
        self.assertEqual(len([n for n in names["industrial_business"] if n.startswith("Business:")]), 6)
        self.assertEqual(len(names["property"]), 9)

    def test_integrity(self):
        for key, rows in seed.REQUIREMENTS.items():
            nm = [r[0] for r in rows]
            self.assertEqual(len(nm), len(set(nm)), key)
            for r in rows:
                self.assertTrue(r[0] and r[1], "English + Hindi name present: " + r[0])
        for key, fields in seed.FIELDS.items():
            names = {r[0] for r in seed.REQUIREMENTS[key]}
            seen = set()
            for req, fkey, label, ftype, required, options, _h in fields:
                self.assertTrue(req is None or req in names, (key, req))
                self.assertNotIn((req, fkey), seen); seen.add((req, fkey))
                self.assertIn(ftype, catalog.FIELD_TYPES)
                self.assertEqual(ftype == "select", bool(options), (key, fkey))
                self.assertEqual(catalog.slugify_key(label) != "", True)

    def test_every_seed_requirement_resolves_by_its_own_name(self):
        reqs = [{"name": r[0], "name_hi": r[1], "aliases": [a.strip() for a in r[2].split(",")], "category": c} for c, rows in seed.REQUIREMENTS.items() for r in rows]
        for r in reqs:
            self.assertEqual(catalog.resolve_by_name(r["name"], reqs)["name"], r["name"])
            self.assertEqual(catalog.search_requirements(r["name"], reqs)[0]["name"], r["name"], "searching a name finds it first")

    def test_legacy_names_used_by_existing_clients_resolve(self):
        reqs = [{"name": r[0], "name_hi": r[1], "aliases": [a.strip() for a in r[2].split(",")], "category": c} for c, rows in seed.REQUIREMENTS.items() for r in rows]
        self.assertEqual(catalog.resolve_by_name("Home loan", reqs)["name"], "Home Loan")
        self.assertEqual(catalog.resolve_by_name("Personal loan", reqs)["name"], "Personal Loan")


class Tokens(unittest.TestCase):
    def test_new_tokens_are_long_unique_urlsafe(self):
        a, b = tokens.new_token(), tokens.new_token()
        self.assertNotEqual(a, b); self.assertGreaterEqual(len(a), 43); self.assertRegex(a, r"^[A-Za-z0-9_-]+$")

    def test_hash_is_keyed_deterministic_and_not_the_token(self):
        t = tokens.new_token()
        self.assertEqual(tokens.hash_token(t, "k1"), tokens.hash_token(t, "k1"))
        self.assertNotEqual(tokens.hash_token(t, "k1"), tokens.hash_token(t, "k2"))
        self.assertNotIn(t, tokens.hash_token(t, "k1")); self.assertEqual(len(tokens.hash_token(t, "k1")), 64)
        self.assertTrue(tokens.tokens_match("ab", "ab")); self.assertFalse(tokens.tokens_match("ab", "ac"))

    def test_signature_roundtrip_and_cross_language_vector(self):
        canon = "\n".join(["password_reset", "auth-7", "rahul@example.com", "https://crm.test/password-reset/confirm/TOKEN/"])
        self.assertEqual(tokens.sign_body("test-signing-secret", 1700000000, canon),
                         "sha256=c72b32ed77ca7910a6205bb78f7e690cac9b94571ff72cfc65c5b1f6a9eaf00b")
        sig = tokens.sign_body("s", 1000, "body")
        self.assertTrue(tokens.verify_signature("s", 1000, "body", sig, now=1100))

    def test_signature_rejects_tamper_wrong_key_stale_garbage(self):
        sig = tokens.sign_body("s", 1000, "body")
        self.assertFalse(tokens.verify_signature("s", 1000, "bodY", sig, now=1000))
        self.assertFalse(tokens.verify_signature("other", 1000, "body", sig, now=1000))
        self.assertFalse(tokens.verify_signature("s", 1000, "body", sig, now=1000 + 301))
        self.assertFalse(tokens.verify_signature("s", "abc", "body", sig, now=1000))
        self.assertFalse(tokens.verify_signature("s", None, "body", None, now=1000))
        self.assertFalse(tokens.verify_signature("s", 1000, "body", "", now=1000))

    def test_mask_email(self):
        self.assertEqual(tokens.mask_email("rahul.sharma@gmail.com"), "r**********a@gmail.com")
        self.assertEqual(tokens.mask_email("ab@x.com"), "a*@x.com"); self.assertEqual(tokens.mask_email("nonsense"), "***")


if __name__ == "__main__":
    unittest.main()
