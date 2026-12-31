"""
SEO architecture for Growwex.

Two rules:

1. PRIVATE BY DEFAULT. Every response is sent with ``X-Robots-Tag: noindex, nofollow, noarchive`` unless its path
   is registered below as a public page. robots.txt additionally disallows crawling everything that is not public.
   (robots.txt stops well-behaved crawlers from fetching; the header covers crawlers that ignore it or reach a URL
   through a link. Trade-off: a crawler that obeys robots.txt never sees the header, which is the intent.)
2. PUBLIC PAGES ARE OPT-IN. A future marketing page is added to PUBLIC_PAGES (path, title, description...). It is then
   allowed in robots.txt, listed in sitemap.xml, exempted from the noindex header, and rendered with
   ``build_meta()`` + ``templates/seo/meta.html`` (title, description, canonical, Open Graph, Twitter, JSON-LD).

There are NO public marketing pages in the CRM today, so PUBLIC_PAGES is empty and the sitemap is an empty, valid
<urlset>. The login page is deliberately not public.
"""
import json
from dataclasses import dataclass
from typing import Optional

from django.http import HttpResponse
from django.utils.html import escape
from django.utils.safestring import mark_safe

SITE_NAME = "Growwex"
DEFAULT_DESCRIPTION = "Growwex: smart CRM and customer engagement software."
NOINDEX_VALUE = "noindex, nofollow, noarchive"


@dataclass(frozen=True)
class PublicPage:
    path: str                      # absolute path, e.g. "/pricing/"
    title: str
    description: str
    changefreq: str = "monthly"
    priority: str = "0.5"
    lastmod: Optional[str] = None  # YYYY-MM-DD
    image: Optional[str] = None    # absolute path or URL for og:image


PUBLIC_PAGES: tuple = ()


def public_paths():
    return {p.path for p in PUBLIC_PAGES}


def build_meta(request, *, title, description=DEFAULT_DESCRIPTION, path=None, image=None,
               noindex=False, og_type="website", schema=None):
    """Context for templates/seo/meta.html: ``{% include 'seo/meta.html' with seo=seo %}``."""
    path = path or request.path
    canonical = request.build_absolute_uri(path.split("?")[0])
    full_title = title if SITE_NAME in title else f"{title} | {SITE_NAME}"
    meta = {
        "title": full_title[:70], "description": description[:160], "canonical": canonical,
        "robots": NOINDEX_VALUE if noindex else "index, follow, max-image-preview:large",
        "og_type": og_type, "site_name": SITE_NAME,
        "image": request.build_absolute_uri(image) if image else "",
        "schema_json": "",
    }
    if schema:
        # "<" is escaped so the JSON can never close the script element
        meta["schema_json"] = mark_safe(json.dumps(schema, ensure_ascii=False).replace("<", "\\u003c"))
    return meta


class NoIndexMiddleware:
    """Adds X-Robots-Tag noindex to every response that is not a registered public page (or a static file)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path_info
        if (path.startswith("/static/") or path in ("/robots.txt", "/sitemap.xml")
                or path in public_paths() or "X-Robots-Tag" in response):
            return response
        response["X-Robots-Tag"] = NOINDEX_VALUE
        return response


def robots_txt(request):
    lines = ["User-agent: *"]
    allowed = sorted(public_paths())
    for p in allowed:
        lines.append(f"Allow: {p}")
    lines.append("Disallow: /")
    if allowed:
        lines.append(f"Sitemap: {request.build_absolute_uri('/sitemap.xml')}")
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


def sitemap_xml(request):
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for p in PUBLIC_PAGES:
        out.append("<url>")
        out.append(f"<loc>{escape(request.build_absolute_uri(p.path))}</loc>")
        if p.lastmod:
            out.append(f"<lastmod>{escape(p.lastmod)}</lastmod>")
        out.append(f"<changefreq>{escape(p.changefreq)}</changefreq>")
        out.append(f"<priority>{escape(p.priority)}</priority>")
        out.append("</url>")
    out.append("</urlset>")
    return HttpResponse("\n".join(out), content_type="application/xml; charset=utf-8")
