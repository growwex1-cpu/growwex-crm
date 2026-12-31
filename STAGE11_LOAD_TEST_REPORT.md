# Stage 11 — Load test report
**Environment:** one sandbox CPU shared by Locust, gunicorn (2 workers x 4 threads) and PostgreSQL 16; 20,000 leads,
10,000 contacts, 100 users. Login throttle and MFA off. 45-second runs, 1–3 s think time.
**These are not Render numbers** and short runs are indicative only.

| Users | Requests | Failed | Median ms | p95 ms | Req/s | Dashboard p50/p95 | Lead list p50/p95 | Login p50/p95 | App memory MB |
|---|---|---|---|---|---|---|---|---|---|
| 10 | 225 | 0 | 47 | 1700 | 5.0 | 98 / 1700 | 38 / 430 | 1900 / 2656 | 224 |
| 25 | 506 | 0 | 67 | 2900 | 11.3 | 100 / 1600 | 66 / 440 | 3200 / 5800 | 229 |
| 50 | 765 | 4 | 240 | 7500 | 17.0 | 390 / 5800 | 190 / 1100 | 7200 / 12000 | 229 |
| 100 | 740 | 4 | 2100 | 18000 | 16.4 | 2300 / 17000 | 2100 / 16000 | 11000 / 20000 | 230 |

- Throughput stopped rising at about 17 requests/s on this machine; beyond ~25 users requests queue.
- The failures are connection resets; the server log showed no application traceback.
- Login is slow under a burst because password hashing is deliberately CPU-heavy and all users signed in at once.
- Page queries (single user): dashboard 29–31 (first load 402 ms), lists 14–19, no query repeated more than 4 times,
  except Staff list: one query repeated for each of its 10 rows (bounded by page size).
- Import of 5,000 contacts: analysed and imported in a few seconds. A 10,000-row file analysed; its import step was
  not timed.
- Not tested: long-running soak, background queue backlog, database connection exhaustion, large report exports.
