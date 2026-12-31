# AI provider configuration (call summaries)

Keys live **only** in the server environment (Render → Environment). They are never sent to the Android app or the browser, never stored in the database and never logged.
Nothing is sent to any provider until **both** are true: a provider key is configured **and** an admin switches on *Calling → Smart calling → Generate AI call summaries*.

| Variable | Meaning |
|---|---|
| `CALL_AI_PROVIDER` | `anthropic`, `openai_compatible` or `none` (default) |
| `CALL_AI_API_KEY` | provider key (secret) |
| `CALL_AI_BASE_URL` | blank = public endpoint; set for gateways / self-hosted OpenAI-compatible servers |
| `CALL_AI_MODEL` | blank = default (`claude-haiku-5-5` for anthropic, `gpt-4o-mini` for openai_compatible). Use any model your account has. |
| `CALL_STT_API_KEY`, `CALL_STT_BASE_URL`, `CALL_STT_MODEL` | speech-to-text via an OpenAI-compatible `/audio/transcriptions` endpoint (default `https://api.openai.com/v1`, `whisper-1`) |
| `CALL_AI_TIMEOUT`, `CALL_AI_MAX_ATTEMPTS` | request timeout (s, default 60) and attempts before a call is marked failed (default 5) |

## Running the worker
Summaries are produced by a background job, never inside call sync:
```
python manage.py process_call_ai --loop            # Render Background Worker (keeps running)
python manage.py process_call_ai                   # or as a cron job every minute
python manage.py process_call_ai --status          # queue counts
python manage.py process_call_ai --requeue         # retry failed/skipped calls after fixing configuration
python manage.py purge_call_recordings             # daily: retention deletion
```
(Adding a worker/cron service in Render is a deployment change — not done here.)

## Behaviour guarantees
* Input is a **real transcript** (speech-to-text of an uploaded recording, or a device transcript). Call-log metadata is never summarised; with no source the call is `skipped / no_source` and no summary exists.
* The prompt forbids inventing facts, keeps the customer's language (Hindi / English / Hinglish in Roman script), and the output is validated JSON (purpose, requirement, discussion points, interest, objections, documents, commitments, next action, next follow-up). Invalid output is retried, never stored.
* The phone number is not sent to the provider; only the transcript and short context (requirement, follow-up purpose, direction).
* Retries: 1, 5, 15, 30, 60 min back-off for network/429/5xx; permanent errors fail at once; a missing key is `skipped` (requeue after configuring). Stuck jobs are recovered after 20 min. Only short error codes are stored.
* Idempotent: one transcript, one summary and **one timeline entry per call** however often a call is re-synced or the job re-runs.
* Staff can correct a summary; the generated text is kept beside the correction, and clearing the correction restores it. All AI text is labelled "AI-generated".

## Data-protection note
Audio/transcripts leave your server to the provider you configure. Pick a provider whose terms fit your customers' data (and any regional rules) and record that decision in your privacy notice.
