"""Tenant-scoped, provider-agnostic file storage (local disk for development, any S3-compatible service for production).

Configuration (environment):
    FILE_STORAGE_BACKEND = local (default) | s3
    S3_BUCKET, S3_REGION, S3_ENDPOINT_URL (Cloudflare R2 / Backblaze / MinIO / Wasabi ...; blank for AWS), S3_ACCESS_KEY_ID,
    S3_SECRET_ACCESS_KEY, S3_PREFIX (optional "folder" inside the bucket), S3_ADDRESSING_STYLE (auto|virtual|path)

Guarantees:
  * With the default ``local`` backend NOTHING changes: logos stay under MEDIA_ROOT and import files under IMPORT_UPLOAD_DIR.
  * Objects are PRIVATE (no public ACL, signed short-lived URLs only if one is ever needed; the app streams files itself).
  * Every object key starts with ``org-<organisation id>/`` and every read/delete re-checks that prefix against the caller's
    organisation (``check_key``): a forged row, a path with ``..`` or a key from another tenant is refused.
  * Nothing here copies existing customer files anywhere. Moving existing files is a separate, owner-approved step
    (docs/migration/STORAGE_MIGRATION_GUIDE.md, management command ``storage_migrate`` which defaults to a dry run).
"""
import os
import posixpath
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage

LEGACY_IMPORT_PREFIX = ""          # local import rows keep their absolute path (unchanged); S3 rows are "s3:<key>"
S3_MARK = "s3:"
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
CATEGORIES = ("imports", "logos", "exports", "attachments", "recordings")


class StorageAccessDenied(PermissionDenied):
    pass


def backend_name():
    return str(getattr(settings, "FILE_STORAGE_BACKEND", "local")).strip().lower()


def is_s3():
    return backend_name() == "s3"


def _s3_options():
    g = lambda n, d="": getattr(settings, n, d)  # noqa: E731
    opts = {
        "bucket_name": g("S3_BUCKET"), "access_key": g("S3_ACCESS_KEY_ID") or None, "secret_key": g("S3_SECRET_ACCESS_KEY") or None,
        "region_name": g("S3_REGION") or None, "endpoint_url": g("S3_ENDPOINT_URL") or None, "location": g("S3_PREFIX").strip("/"),
        "default_acl": None, "querystring_auth": True, "querystring_expire": 300, "file_overwrite": False, "signature_version": "s3v4",
        "addressing_style": g("S3_ADDRESSING_STYLE") or None, "object_parameters": {"ServerSideEncryption": "AES256"} if g("S3_SERVER_SIDE_ENCRYPTION") else {},
    }
    return {k: v for k, v in opts.items() if v not in (None, "")}


def build_s3_storage():
    from storages.backends.s3 import S3Storage
    opts = _s3_options()
    if not opts.get("bucket_name"):
        raise RuntimeError("FILE_STORAGE_BACKEND=s3 needs S3_BUCKET (and credentials) to be set.")
    return S3Storage(**opts)


def tenant_storage():
    """The backing Storage for tenant files (a fresh object each call: cheap, and picks up test overrides)."""
    if is_s3():
        return build_s3_storage()
    root = getattr(settings, "TENANT_FILES_ROOT", None) or os.path.join(str(settings.MEDIA_ROOT), "tenant_files")
    return FileSystemStorage(location=root)


def logo_storage():
    """Callable used by Organization.logo: S3 in production, the unchanged MEDIA_ROOT storage in development."""
    if is_s3():
        return build_s3_storage()
    return FileSystemStorage()          # no location: MEDIA_ROOT is read lazily, exactly like the previous default storage


# ------------------------------------------------------------------ keys
def safe_name(filename):
    base = posixpath.basename(str(filename).replace("\\", "/"))
    stem, ext = os.path.splitext(base)
    stem = _SAFE_NAME.sub("-", stem).strip("-.")[:80] or "file"
    ext = _SAFE_NAME.sub("", ext)[:10]
    return f"{stem}{ext}"


def org_prefix(org_id):
    if not str(org_id).isdigit():
        raise StorageAccessDenied("No organisation for this file.")
    return f"org-{int(org_id)}/"


def tenant_key(org_id, category, filename):
    if category not in CATEGORIES:
        raise ValueError(f"unknown storage category {category!r}")
    return f"{org_prefix(org_id)}{category}/{uuid.uuid4().hex[:12]}-{safe_name(filename)}"


def check_key(org_id, key):
    """Raise unless ``key`` is a plain relative key inside THIS organisation's prefix (no traversal, no other tenant)."""
    k = str(key or "")
    if (not k or k.startswith(("/", "\\")) or "\\" in k or "\x00" in k or any(part in ("..", ".", "") for part in k.split("/"))
            or not k.startswith(org_prefix(org_id))):
        raise StorageAccessDenied("That file does not belong to this organisation.")
    return k


# ------------------------------------------------------------------ operations
def put(org_id, category, filename, fileobj):
    key = tenant_key(org_id, category, filename)
    data = fileobj.read() if hasattr(fileobj, "read") else bytes(fileobj)
    saved = tenant_storage().save(key, ContentFile(data))
    return saved


def open_file(org_id, key, mode="rb"):
    return tenant_storage().open(check_key(org_id, key), mode)


def exists(org_id, key):
    return tenant_storage().exists(check_key(org_id, key))


def delete(org_id, key):
    tenant_storage().delete(check_key(org_id, key))


def local_copy(org_id, key, suffix=""):
    """Download an object to a private temporary file and return its path (importers need a real file). Caller removes it."""
    check_key(org_id, key)
    fd, path = tempfile.mkstemp(prefix="gwx-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as out, open_file(org_id, key) as src:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                out.write(chunk)
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise
    return path


@contextmanager
def materialised(org_id, stored_ref, suffix=""):
    """Yield a local path for an import row's ``stored_path``: S3 rows are downloaded (and deleted afterwards); local rows are
    passed through untouched."""
    if str(stored_ref).startswith(S3_MARK):
        path = local_copy(org_id, str(stored_ref)[len(S3_MARK):], suffix)
        try:
            yield path
        finally:
            Path(path).unlink(missing_ok=True)
    else:
        yield stored_ref
