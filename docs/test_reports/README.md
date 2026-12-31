# Test reports (real output, sandbox without Django or network)

| Report | What ran | Result |
|---|---|---|
| 01 | py_compile of 183 Python files, undefined-name scan, JS syntax, JSON validity | pass |
| 02 | `scripts/static_consistency_check.py`: url names, views, static files, migration chain, model-vs-0028, permissions-vs-0030 | OK |
| 03 | `tests_standalone` (32 tests: validation, search, sheet rows, seed data vs flyer, tokens, HMAC) | 32 pass |
| 04 | Python vs JavaScript requirement search parity | 1144 scores + 26 rankings identical |
| 05 | `scripts/test_n8n_workflows.js` runs the REAL Code-node JavaScript of all 5 workflows + structure + "original preserved" checks | **59 pass** |
| 06 | Apps Script against a mock Spreadsheet: original 12-assertion test (mock fixed, see below) + 15 multi-tab tests | pass |
| 07 | Existing WhatsApp harness on the unchanged workflow | runs |
| 08 | 101 new Django tests | **NOT EXECUTED** - Django unavailable here |

Notes: the original `test_code.js` mock returned the same sheet for every tab name; it now returns it only for "Loans" so the all-tabs recolour cannot count it six times. No assertion was changed.

## Not verified (needs your environment)
Django tests and migrations on a real database, every rendered page and the JavaScript in a browser (combobox, mobile layout), real n8n nodes (Google Sheets, Gmail, WhatsApp), real Apps Script, e-mail delivery.

To re-run: `python3 -m unittest discover -s tests_standalone`; `python3 tests_standalone/gen_search_fixture.py && node tests_standalone/test_search_parity.js`; `node scripts/test_n8n_workflows.js --orig <original lead sync json>`; `(cd google_sheets_row_colour && node test_code.js && node test_code_multitab.js)`; `python3 scripts/static_consistency_check.py`.
