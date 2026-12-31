"""
Phase 3 smart calling: caller identification, follow-up purpose, consent-based recording, AI call summaries.

Additive to the v2 call-sync (crm/calling_api.py). Modules:
  config     feature switches + capability report (server env + organisation settings)
  matching   deterministic, staff-scoped number lookup and pending follow-up retrieval
  ratelimit  DB-backed per-device fixed-window limiter
  crypto     application-level encryption of recordings (Fernet)
  recordings store / open / delete / audit recordings in private tenant storage
  ai         speech-to-text and summarisation through configurable providers
  pipeline   idempotent, retrying background processing (management command ``process_call_ai``)
  api        device-token JSON endpoints under /api/calling/v3/
  views      CRM web endpoints: Call / WhatsApp attempt, call history panel, playback, summary edit
"""
