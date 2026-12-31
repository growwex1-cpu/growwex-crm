"""Writes search_fixture.json: every query scored against every requirement by the PYTHON implementation (the reference)."""
import importlib.util, json, os
here = os.path.dirname(__file__)
def load(n, rel):
    s = importlib.util.spec_from_file_location(n, os.path.join(here, "..", rel)); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
catalog, seed = load("c", "crm/catalog.py"), load("s", "crm/requirements_seed.py")
cats = {c[0]: c[1] for c in seed.CATEGORIES}
reqs = [{"name": r[0], "name_hi": r[1], "aliases": [a.strip() for a in r[2].split(",") if a.strip()], "category": cats[c]} for c, rows in seed.REQUIREMENTS.items() for r in rows]
queries = ["", "home", "Home Loan", "  HOME   loan ", "loan", "insurance", "health", "mediclaim", "gst", "gst reg", "mutation", "\u0928\u093e\u092e\u093e\u0902\u0924\u0930\u0923",
           "\u0939\u094b\u092e", "sbi", "credit card", "udyam", "xyz-no-match", "bus loan", "msme", "sip", "fd", "naksha", "pension", "NPS", "industrial", "property"]
fixture = {"reqs": reqs, "queries": queries, "scores": {q: [catalog.score_requirement(q, r) for r in reqs] for q in queries},
           "ranked": {q: [r["name"] for r in catalog.search_requirements(q, reqs, 60)] for q in queries}}
json.dump(fixture, open(os.path.join(here, "search_fixture.json"), "w", encoding="utf-8"), ensure_ascii=False)
print("fixture:", len(queries), "queries x", len(reqs), "requirements")
