# Performance and scale testing

`backend/devtools/loadtest.py` pushes N synthetic devices from two sources through the real
pipeline (collection → persistence → correlation → checks → issues → assurance) and times the
API against the result. It needs a scratch database whose name contains `perf`.

```bash
createdb opsiq_perf
OPSIQ_ENVIRONMENT=development \
OPSIQ_DATABASE_URL=postgresql+psycopg://opsiq:opsiq@localhost/opsiq_perf \
python -m devtools.loadtest 25000
```

## Measured (authoring environment: 4 vCPU container, PostgreSQL 16 on the same host)

50,000 source records → 25,000 correlated canonical assets (the design target), 1,000 issues.

| Operation | Time |
|---|---|
| First collection of 25,000 records (new assets created) | 41 s |
| First collection of 25,000 records from a second source (all auto-linked by serial) | 45 s |
| Re-collection, nothing changed (the normal 15 minute cycle) | 3.6 s |
| Re-collection, every record changed (worst case) | 14 s |
| Dashboard summary | 0.11 s |
| Daily report snapshot | 0.18 s |
| `GET /api/assets` (page of 100) / search / deep page with sort | 0.06 – 0.14 s |
| `GET /api/records` sorted or filtered on a JSON attribute | 0.06 – 0.07 s |
| `GET /api/assets/coverage` | 0.40 s |
| `GET /api/issues`, `/api/daily/checks`, `/api/assurance` | 0.03 – 0.04 s |

These are single-request timings, not a concurrency test. 100 concurrent users has not been
load-tested; the API is stateless (4 uvicorn workers by default, pool of 10+20 connections
each) and every list endpoint is paginated server-side, so this is expected to be comfortable
but should be confirmed on the production host with a tool such as k6 or Locust.

## What was fixed as a result of this test

* Correlation rebuilt its identifier index for every record (quadratic). Indexes are now
  updated incrementally and all correlation writes are issued in bulk: 277 s → 41 s.
* Changed records were updated row by row; now a bulk `UPDATE … executemany`, and identifier
  rows are only rewritten when they actually differ: 124 s → 14 s.

## Known scaling characteristics

* Check evaluation loads the records of one instance+category+kind into memory per check.
  At 25,000 records × a few kB this is tens of MB per evaluation and is fine; a single
  category of several hundred thousand records would need streaming evaluation.
* `check_results` history is written on change plus a 24 h heartbeat per check+instance, so
  1,000 checks × 100 instances yields at most ~100k rows/day even if nothing changes, in
  monthly partitions that retention drops whole.
* Raw metric observations are the largest growth driver; they are kept 30 days by default and
  rolled up hourly/daily. See Administration → Data Retention for the live growth estimate.
