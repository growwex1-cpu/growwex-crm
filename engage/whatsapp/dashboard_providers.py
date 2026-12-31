"""
Feeds the Engage dashboard with REAL WhatsApp data (engage.models.WhatsAppMessage). Registered at app start.

Definitions (outbound = sent by Growwex through the Cloud API; inbound = received through the verified webhook):
  Total      all messages, inbound + outbound, created in the range
  Sent       outbound accepted by WhatsApp (has a message id / sent_at)
  Delivered  outbound with a delivered (or read) status
  Failed     outbound whose final status is failed
Nothing is shown unless the integration is configured; there is no sample data. Visible to Engage admins only for now.
A database error here is contained by the dashboard (shown as Unavailable) and never affects the CRM.
"""
from django.db.models import Count, Q

from .. import dashboard, navigation as nav
from ..models import WhatsAppConfig, WhatsAppMessage
from . import service


def _gate(user):
    if not user.has_perm(f"crm.{nav.MANAGE_PERM}"):
        raise dashboard.Restricted("Needs Engage admin access.")
    cfg = getattr(user, "_engage_wa_cfg", False)
    if cfg is False:
        cfg = user._engage_wa_cfg = service.get_config()
    if not service.has_credentials(cfg):
        raise dashboard.NotConnected("Not connected. Add credentials in WhatsApp Cloud API settings.")
    return cfg


def _note(cfg):
    if cfg.connection_status == WhatsAppConfig.STATUS_ERROR:
        return "In range. Connection error: see WhatsApp Cloud API settings."
    if cfg.connection_status != WhatsAppConfig.STATUS_CONNECTED:
        return "In range. Connection not verified yet."
    return "In range"


def _counts(user, rng):
    """One aggregate for all four KPIs (memoised on the request's user object)."""
    cache = user.__dict__.setdefault("_engage_wa_counts", {})
    key = (rng.start, rng.end)
    if key not in cache:
        out = Q(direction=WhatsAppMessage.DIR_OUT)
        cur = Q(created_at__gte=rng.start_dt, created_at__lt=rng.end_dt)
        prev = Q(created_at__gte=rng.prev_start_dt, created_at__lt=rng.start_dt)
        defs = {"total": Q(), "sent": out & Q(sent_at__isnull=False), "delivered": out & Q(delivered_at__isnull=False),
                "failed": out & Q(status=WhatsAppMessage.FAILED)}
        agg = {}
        for name, cond in defs.items():
            agg[name] = Count("pk", filter=cur & cond)
            agg[name + "_prev"] = Count("pk", filter=prev & cond)
        cache[key] = WhatsAppMessage.objects.aggregate(**agg)
    return cache[key]


def _kpi(name):
    def provider(user, rng):
        cfg = _gate(user)
        c = _counts(user, rng)
        return dashboard.KpiValue(c[name], c[name + "_prev"], _note(cfg))
    return provider


def _activity_chart(user, rng):
    _gate(user)
    return dashboard.bucketed_counts(WhatsAppMessage.objects.all(), "created_at", rng)


dashboard.register_kpi_provider("whatsapp_total", _kpi("total"))
dashboard.register_kpi_provider("whatsapp_sent", _kpi("sent"))
dashboard.register_kpi_provider("whatsapp_delivered", _kpi("delivered"))
dashboard.register_kpi_provider("whatsapp_failed", _kpi("failed"))
dashboard.register_chart_provider("whatsapp_activity", _activity_chart)
