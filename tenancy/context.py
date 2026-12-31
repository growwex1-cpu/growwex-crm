"""Current-organisation context.

The organisation is NEVER read from a URL parameter, header, cookie or request body. It is set only by:
  * the middleware, from the signed-in user's membership (or a Super Admin's audited workspace session),
  * background jobs / management commands, from the job row or an explicit loop over organisations,
  * webhooks, from the verified API key / phone-number id.
"""
from contextlib import contextmanager
from contextvars import ContextVar

_current_org = ContextVar("tenancy_current_org", default=None)
_platform_scope = ContextVar("tenancy_platform_scope", default=False)


class TenantContextMissing(RuntimeError):
    """A tenant-owned table was queried with no organisation context (fail closed)."""


class TenantViolation(RuntimeError):
    """A write tried to cross an organisation boundary."""


def get_current_org():
    return _current_org.get()


def get_current_org_id():
    org = _current_org.get()
    return getattr(org, "pk", org)


def set_current_org(org):
    return _current_org.set(org)


def reset_current_org(token):
    _current_org.reset(token)


@contextmanager
def organization_context(org):
    """Run a block as ``org`` (an Organization or its pk)."""
    token = _current_org.set(org)
    scope_token = _platform_scope.set(False)       # an explicit organisation ALWAYS wins over an enclosing platform_scope()
    try:
        yield org
    finally:
        _platform_scope.reset(scope_token)
        _current_org.reset(token)


def is_platform_scope():
    return _platform_scope.get()


@contextmanager
def platform_scope():
    """Explicit, greppable escape hatch for platform-level code (Super Admin console, migrations, commands).

    Inside this block tenant managers do not filter. It must only be used from allow-listed modules; the CI guard
    (scripts/tenancy/guard_forbidden_patterns.py) fails the build if it appears anywhere else.
    """
    token = _platform_scope.set(True)
    try:
        yield
    finally:
        _platform_scope.reset(token)


def platform_level(fn):
    """Decorator for platform-level maintenance (queue claiming, reaping, purging expired files): runs the function in
    platform_scope. Every use is listed in docs/tenancy/PLATFORM_LEVEL_ALLOWLIST.md and checked by the CI guard."""
    from functools import wraps

    @wraps(fn)
    def wrapper(*a, **kw):
        with platform_scope():
            return fn(*a, **kw)
    return wrapper


def start_thread(target, args=(), kwargs=None, **thread_kw):
    """Start a daemon thread that carries the CALLER's organisation context (new threads do not inherit contextvars)."""
    import contextvars
    import threading

    ctx = contextvars.copy_context()
    t = threading.Thread(target=ctx.run, args=(target, *args), kwargs=kwargs or {}, daemon=True, **thread_kw)
    t.start()
    return t
