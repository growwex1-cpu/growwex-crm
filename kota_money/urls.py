from django.contrib import admin
from tenancy import invites, workspaces
from django.urls import path, include

from engage import seo

# Branded 500 page (standalone template: works even when the database is down). 404/403 keep their own pages.
handler500 = "crm.error_views.server_error"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("robots.txt", seo.robots_txt, name="robots_txt"),
    path("sitemap.xml", seo.sitemap_xml, name="sitemap_xml"),
    path("invite/<str:token>/", invites.accept, name="invite_accept"),
    path("workspace/<slug:key>/", workspaces.go, name="workspace_go"),
    path("platform/", include("tenancy.urls")),
    path("account/security/", include("tenancy.urls_account")),
    path("organisation/", include("tenancy.urls_org")),
    path("engage/", include("engage.urls")),
    path("", include("crm.urls")),
]
