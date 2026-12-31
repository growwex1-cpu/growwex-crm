"""
Operational diagnostics and bounded load management for the CRM.

Design rules (see docs/OPS_LOAD_MANAGEMENT.md):
* Deterministic first. Thresholds and rules decide what is wrong and what (if anything) may be done about it.
* The optional AI adapter is ADVISORY ONLY: it receives aggregated numbers and returns text that is stored and shown.
  Nothing it says is ever executed, and it can never change code, schema, secrets, settings or deployment.
* The only automatic mitigation is an allow-listed, self-expiring, audited one (longer report-cache TTL) and it is
  OFF unless OPS_AUTO_MITIGATION is enabled.
* Everything is bounded: sample buffers, event rate, AI calls per day, request timeouts, concurrency.
* If anything in here fails the CRM carries on: every entry point is wrapped.
* No new infrastructure and no new database tables: events are written to the existing AuditLog.
"""
