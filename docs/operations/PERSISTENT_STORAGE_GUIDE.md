# Persistent storage configuration and migration guide

Render's disk is ephemeral: files written to `MEDIA_ROOT` (organisation logos) or `import_uploads/` (import files) vanish on redeploy. This pass adds a provider-neutral storage layer (`tenancy/storage.py`). **Default is unchanged local storage; nothing moves until you configure and approve it.**

## Backends
| `FILE_STORAGE_BACKEND` | Logos | Import files |
|---|---|---|
| `local` (default) | `MEDIA_ROOT` (as before). New logos use `org-logos/<slug>/<random>.<ext>` | `import_uploads/org_<id>/` (as before) |
| `s3` | private bucket object `org-logos/<slug>/...` | private bucket object `org-<id>/imports/<random>-<name>`; the database row stores `s3:<key>` |

## Environment variables (S3-compatible: AWS S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO, DigitalOcean Spaces)
| Variable | Example | Notes |
|---|---|---|
| `FILE_STORAGE_BACKEND` | `s3` | |
| `S3_BUCKET` | `growwex-crm-files` | required; **keep the bucket private (block public access)** |
| `S3_REGION` | `ap-south-1` | `auto` for R2 |
| `S3_ENDPOINT_URL` | `https://<account>.r2.cloudflarestorage.com` | blank for AWS |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | | a key limited to this bucket (list/get/put/delete) |
| `S3_PREFIX` | `prod` | optional folder inside the bucket |
| `S3_ADDRESSING_STYLE` | `path` | needed by some providers (MinIO) |
| `S3_SERVER_SIDE_ENCRYPTION` | `1` | request AES256 where the provider supports it |

The app refuses to start an upload with `FILE_STORAGE_BACKEND=s3` and no `S3_BUCKET` (it never silently falls back to disk). Packages `django-storages` and `boto3` are in `requirements.txt`.

## Tenant isolation (tested, `tenancy/tests_storage.py`, against a mocked S3 with `moto`)
- Every object key starts with `org-<id>/` (imports) or `org-logos/<slug>/` (logos).
- `check_key` rejects other organisations' keys, `..`, `.`, empty segments, absolute paths, backslashes, NUL bytes and upper-case prefix tricks; `open/exists/delete/local_copy` all call it with the **caller's** organisation.
- A forged import row pointing at another tenant's key is refused (`ImportProblem`); the foreign object is untouched.
- The logo view serves only the signed-in organisation's own logo (owner may see any); a logo name outside `org_logos/` (legacy) or `org-logos/<its slug>/` returns 404.
- Objects are private (no public ACL); the app streams files itself, no public URL is ever issued.

## Storage migration guide (existing customer files)
**Nothing is uploaded without owner approval.** Steps:
1. Create the bucket (private) and a scoped key; set the `S3_*` variables on a **staging** service first.
2. With `FILE_STORAGE_BACKEND=local` still set, run the dry run (lists counts, uploads nothing):
   ```powershell
   python manage.py storage_migrate
   ```
3. Owner approves moving customer files. Switch to `FILE_STORAGE_BACKEND=s3` and run (copies; **never deletes local files**):
   ```powershell
   python manage.py storage_migrate --execute --owner-approved
   ```
   Logos keep the same relative name (no row changes). Import files are copied to `org-<id>/imports/`; add `--update-rows` to point existing batches at the bucket copy. Without it existing batches keep reading their local path.
4. Verify in the UI: logos display; open an old import's detail page; start a new import and confirm no file remains under `import_uploads/`.
5. Keep the local copies until a backup of the bucket exists. Rollback = set `FILE_STORAGE_BACKEND=local` (rows that were updated to `s3:` need the bucket; revert them with a SQL update from your backup if you must).

## Caveats
- The logo field binds its storage at process start, so changing the backend needs a restart.
- Import processing downloads the object to a temporary local file for the duration of the read and deletes it afterwards.
- Existing exports/other files are not part of this change.
