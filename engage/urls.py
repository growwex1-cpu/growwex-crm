from django.urls import path

from . import views, views_whatsapp

app_name = "engage"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("design-system/", views.design_system, name="design_system"),
    path("whatsapp-cloud-api/", views_whatsapp.settings_page, name="whatsapp_cloud_api"),
    path("whatsapp-cloud-api/save/", views_whatsapp.save_settings, name="whatsapp_save"),
    path("whatsapp-cloud-api/test/", views_whatsapp.test_connection, name="whatsapp_test"),
    path("whatsapp-cloud-api/verify-token/", views_whatsapp.new_verify_token, name="whatsapp_verify_token"),
    path("whatsapp-cloud-api/forward-retry/", views_whatsapp.forward_retry, name="whatsapp_forward_retry"),
    path("whatsapp-cloud-api/forward-dispatch/", views_whatsapp.forward_dispatch, name="whatsapp_forward_dispatch"),
    path("whatsapp-cloud-api/forward-discard/", views_whatsapp.forward_discard, name="whatsapp_forward_discard"),
    path("whatsapp-cloud-api/send-template/", views_whatsapp.send_template, name="whatsapp_send_template"),
    path("whatsapp-cloud-api/send-text/", views_whatsapp.send_text, name="whatsapp_send_text"),
    # Meta calls this URL without a session: it is authenticated by the X-Hub-Signature-256 HMAC, not by login/CSRF.
    path("webhook/whatsapp/", views_whatsapp.whatsapp_webhook, name="whatsapp_webhook"),
    path("<slug:slug>/", views.module_page, name="module"),
]
