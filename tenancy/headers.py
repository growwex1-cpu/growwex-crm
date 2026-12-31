"""Content-Security-Policy with a per-request nonce. CSP_MODE = report-only (default) | enforce | off."""
import secrets

from django.conf import settings

BASE = {
    "default-src": "'self'",
    "script-src": "'self'",                      # inline <script> blocks carry the request nonce
    "style-src": "'self' 'unsafe-inline'",       # templates use style="" attributes
    "img-src": "'self' data: blob:",
    "font-src": "'self'",
    "connect-src": "'self'",
    "media-src": "'self' blob: https:",          # call recordings may be served from signed storage URLs
    "object-src": "'none'",
    "base-uri": "'self'",
    "form-action": "'self'",
}


def build_policy(nonce, frame_self=False, extra=""):
    policy = dict(BASE)
    policy["script-src"] += f" 'nonce-{nonce}'"
    policy["frame-ancestors"] = "'self'" if frame_self else "'none'"
    for part in (extra or "").split(";"):          # CSP_EXTRA="connect-src https://a.example; img-src https://b.example"
        bits = part.split()
        if len(bits) > 1 and bits[0] in policy and bits[0] != "frame-ancestors":
            policy[bits[0]] += " " + " ".join(bits[1:])
    return "; ".join(f"{k} {v}" for k, v in policy.items())


class ContentSecurityPolicyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)
        mode = getattr(settings, "CSP_MODE", "report-only")
        if mode == "off" or not response.get("Content-Type", "").startswith("text/html"):
            return response
        header = "Content-Security-Policy" if mode == "enforce" else "Content-Security-Policy-Report-Only"
        response.setdefault(header, build_policy(request.csp_nonce, response.get("X-Frame-Options") == "SAMEORIGIN",
                                                 getattr(settings, "CSP_EXTRA", "")))
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(self), payment=()")
        return response
