#!/usr/bin/env bash
# Phase 01 verification runbook. Run from the project root, in the real environment (Claude Code / your machine).
# Uses the TEST settings so no production database is touched. Review kota_money/settings_test.py first.
set -u
python3 --version; python3 -m venv .venv-verify && . .venv-verify/bin/activate
pip install -r requirements.txt || { echo "DEPENDENCY INSTALL FAILED"; exit 1; }
python -c "import django;print('Django',django.get_version())"
S=--settings=kota_money.settings_test
python manage.py check $S                                  || echo "FAIL: check"
python manage.py makemigrations --check --dry-run $S       || echo "FAIL: makemigrations --check"
python manage.py migrate --plan $S | tail -5               # read-only plan
python manage.py sqlmigrate crm 0027 $S                    # expect no SQL (unmanaged model)
python manage.py test engage -v 2 $S                       || echo "FAIL: engage tests"
python manage.py test $S                                   || echo "FAIL: full suite"
