# GitHub remediation guide
**State, verified 27 Dec 2026:** the repository is public; `db.sqlite3` is on `main` (in one commit). No literal API keys,
passwords or private keys were found by pattern scan of the history (not a guarantee). Nothing was rewritten or pushed.

## 1. Today
1. GitHub → repository → Settings → General → Danger Zone → **Change visibility → Private**.
   If Render deploys from it, check afterwards that Render still has access.
2. Change the passwords of the accounts in that database, and anywhere the same password was reused. A password change
   ends their sessions. To end all sessions: `python manage.py clearsessions` removes only expired ones, so use
   `python manage.py shell -c "from django.contrib.sessions.models import Session; Session.objects.all().delete()"`.
3. Create new n8n webhook paths, set `N8N_LEAD_WEBHOOK_URL`, `N8N_LEAD_UPDATE_WEBHOOK_URL` and the form URL in Render.
4. Tell the person whose lead was in the file if your privacy obligations require it.
Do **not** change `SECRET_KEY` blindly: without `MFA_ENCRYPTION_KEYS` it also protects authenticator secrets.

## 2. Save your unpushed work first
Copy the whole project folder (including `.git`) somewhere safe. Commit your current work and push it to the
now-private repository **before** rewriting, so it is included. Check `git status` shows no database or `.env` file.

## 3. Rewrite history (only when you decide to; rehearsed on a copy: 18 → 17 commits, 0 references left)
```powershell
pip install git-filter-repo
git clone --mirror https://github.com/graduall113/kota-money-crm.git cleanup.git
cd cleanup.git
git filter-repo --invert-paths --path db.sqlite3 --force
git log --all --oneline -- db.sqlite3      # must print nothing
git remote add origin https://github.com/graduall113/kota-money-crm.git
git push --force --all origin
git push --force --tags origin
```
This changes commit IDs. Anyone with an old clone must delete it and clone again, or the file can come back.

## 4. Verify the remote (required before calling it cleaned)
```powershell
git clone --mirror https://github.com/graduall113/kota-money-crm.git verify.git
git -C verify.git log --all --oneline -- db.sqlite3      # must print nothing
```
Old commits can stay reachable by ID in GitHub's caches, forks and pull requests. Check for forks and ask GitHub Support
to purge cached views. Treat the data as already copied regardless.

## 5. Keep it out
`.gitignore` already covers `*.sqlite3`, `*.db`, `*.dump`, `.env*`, keys. Enable GitHub secret scanning and push protection.
