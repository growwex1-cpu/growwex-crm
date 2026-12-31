from django.urls import path

from . import views_org as v

app_name = "orgadmin"
from . import invites

urlpatterns = [
    path("invitations/", invites.invitations, name="invitations"),
    path("invitations/<int:pk>/revoke/", invites.revoke, name="invitation_revoke"),
    path("", v.dashboard, name="org_dashboard"),
    path("api-key/new/", v.api_key_issue, name="api_key_issue"),
    path("api-key/revoke/", v.api_key_revoke, name="api_key_revoke"),
]
