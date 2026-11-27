# Architecture

## Logical services and where they live

| # | Logical service (spec §3) | Implementation | Container |
|---|---|---|---|
| 1 | Web frontend | `frontend/` (React, TypeScript, Vite), served as static files | `web` (nginx) |
| 2 | Backend API | `backend/app/api/` (FastAPI) | `api` |
| 3 | Authentication and authorisation | `app/core/security.py` (Entra OIDC, Redis sessions, CSRF, role → permission map) | `api` |
| 4 | Integration workers | `app/integrations/` + `app/worker/tasks.py::collect`, `test_connection` | `worker` (Celery queue `collect`) |
| 5 | Collection scheduler | `app/worker/scheduler.py::tick` driven by one Celery beat entry | `scheduler` (beat + queue `system`) |
| 6 | Health check engine | `app/engines/checks.py`, `coverage.py` | `worker` after each run; `scheduler` for sweeps |
| 7 | Data assurance engine | `app/engines/assurance.py` | `worker`; `scheduler` for freshness sweep |
| 8 | Asset correlation engine | `app/engines/correlation.py` | `worker`; `api` for manual operations |
| 9 | Issue management engine | `app/engines/issues.py` | `worker`; `api` for workflow actions |
| 10 | Notification engine | `app/engines/notifications.py` | rows created anywhere; delivered by `scheduler` |
| 11 | Reporting engine | `app/engines/reporting.py` | `scheduler` (scheduled), `api` (manual, PDF/CSV) |
| 12 | Database and persistent storage | PostgreSQL 16, Redis 7 | `postgres`, `redis` |

The engines are Python modules sharing one codebase and one image, not separate network
services. They are separated by process role (API / collection worker / scheduler), which is
what provides the isolation the specification asks for. `migrate` is a one-shot container that
validates configuration, runs Alembic and seeds reference data.

The API process never contacts infrastructure. "Test connection" and "Collect now" enqueue
worker tasks; the test result is polled from Redis.

## One collection run

`engines/collection.py::run_collection(instance_id, category)`:

1. **Lock.** `pg_try_advisory_lock` on a hash of instance + category. If held, the run is
   skipped (no overlapping jobs). The lock belongs to a database session, so it disappears if
   the worker dies.
2. **Start.** A `collection_runs` row is created (`running`). Any older `running` row for the
   same key is marked `abandoned` - its worker must be gone, since we hold the lock.
   Full vs incremental is decided (full if the category does not support incremental, no
   cursor, or `full_every_hours` has elapsed).
3. **Collect.** The connector is built with decrypted secrets and a `GuardedClient`; it
   authenticates and collects under an overall timeout. Typed errors map to
   `connection_ok / auth_ok / permissions_ok` on the run. `CapabilityUnsupported` gives run
   status `unsupported`.
4. **Validate.** Schema checks and de-duplication. Rejected, skipped and duplicate records are
   counted on the run and itemised in `collection_errors` (first 500 itemised; totals always
   complete).
5. **Completeness decision.** Incomplete if pagination did not finish, the source-reported
   total differs from what was received, or the response is unexpectedly empty (zero records
   where records existed before and the source did not confirm zero).
6. **Persist** in one transaction: upsert by `(instance, kind, source_id)`; write a change row
   only when the content hash changes; relationships; metrics; cursor. Records absent from a
   *complete full* run get `missing_since` - never deleted. Any error rolls the whole batch
   back and the run is `failed` at stage `persist`.
7. **Verify.** Rows carrying this run id are re-counted from the database and compared with
   the processed count.
8. **Status.** `success` (complete, nothing rejected, persistence verified), otherwise
   `partial`.
9. **Post-process**, each stage in its own transaction, failures recorded on the run and not
   masking later stages: correlation → checks and issues → assurance → notifications.

Retryable failures are retried by the Celery task up to twice with exponential backoff; each
attempt is its own run row. HTTP-level retries (429/5xx/transport, backoff with jitter,
`Retry-After`) happen inside `GuardedClient` and are bounded.

## State models

**Check state** (per check × instance, `check_states`): `healthy | warning | critical | unknown
| stale | not_applicable`.

| Data condition | Result |
|---|---|
| No successful collection yet | `unknown` |
| Last usable collection older than the check's freshness limit | `stale` |
| Capability unsupported / licence required / secondary method | `not_applicable` (with reason) |
| Latest usable collection partial, no findings | `unknown` |
| Any record lacking the evaluated field | at best `unknown` |
| Findings present | `critical` or `warning` (even on partial data - a real finding is still real) |
| Complete, current, every applicable record healthy | `healthy` |
| Complete, current, no applicable records | `not_applicable` |

Note: if the most recent attempt failed but an earlier successful run is still inside the
freshness window, the last evaluation stands until it ages to `stale`. Assurance shows the
failure immediately.

**Issue.** Three independent fields:

* `severity`: `critical | warning | info` - technical.
* `technical_state`: `open | resolved | unknown`. `unknown` means the affected object stopped
  being returned or lost the evaluated field, so the fault cannot be confirmed fixed.
* `workflow_state`: `new | acknowledged | assigned | investigating | accepted_risk | suppressed`
  - human process only.

`classification` (new / existing / recurring / …) is derived for display by `issues.classify`.
Resolution methods: `verified_by_collection`, `no_longer_applicable` (applicability or an
audited exclusion/policy now excludes the record), `administrative` (IT Manager/Administrator,
justification required). A resolved fingerprint that is detected again reopens the same issue
with `recurrence_count + 1`.

**Assurance status** (per instance × category): `verified`, `verified_with_exceptions`,
`partial`, `failed`, `stale`, `not_collected`, `unverifiable` ("independent verification
unavailable"). `verified*` requires a source-reported total; see ADR 0011.

## Scheduling

Celery beat has a single entry: `opsiq.tick` every 30 seconds. Everything else is data:

* `collection_schedules.next_run_at` per instance + category (default every 15 minutes).
  Due rows are selected `FOR UPDATE SKIP LOCKED`, advanced, and a `collect` task is enqueued.
* `report_schedules` - cron expression evaluated in the schedule's own time zone
  (`reporting.next_fire`), so `0 9 * * *` Europe/London is 09:00 local in GMT and BST.
* Housekeeping jobs gated by a last-run timestamp in `system_settings`: accepted-risk and
  suppression expiry, notification delivery/digest/escalation, abandoned-run reaper, assurance
  freshness sweep, check sweep (ageing to stale, time-based thresholds), coverage checks,
  partitions, metric roll-ups, retention, daily statistics, daily-review reminder.

Because schedules are rows with a due time, work that fell due while the scheduler was down
runs on the next tick. Run exactly one `scheduler` container.

## Failure isolation

* One Celery task per instance + category; a crash in a task is caught and recorded in
  `job_failures`.
* Connector exceptions never propagate out of `run_collection`.
* Each scheduler job and each post-processing stage is wrapped separately.
* The API reads only from PostgreSQL/Redis, so it stays responsive regardless of integrations.

## Scale notes (targets: 25,000 assets, 100 instances, 1,000 checks, 100 users)

These are design intentions; **no load test has been run**.

* Persistence loads the existing records of one instance + category into memory and bulk
  updates unchanged rows; new/changed rows are written individually. Fine for thousands of
  records per category; a first full collection of tens of thousands of new rows will be slow.
* The matcher builds in-memory identifier indexes per batch. A full-population dry-run loads
  all inventory records.
* `check_results` and `metric_observations` are monthly range partitions; old data is removed
  by dropping partitions. History rows are written on change plus a 24-hour heartbeat.
* `build_summary` (dashboard, integration list) loads all open issues and check states per
  request. Acceptable at the stated scale; a cache is the obvious next step if it is not.
* Worker concurrency (`OPSIQ_WORKER_CONCURRENCY`, default 8) and per-instance
  `max_concurrency` bound outbound load. Add `worker` replicas to scale collection.
* The API runs 4 uvicorn workers with a SQLAlchemy pool of 10 (+20 overflow) each; PostgreSQL
  is configured for 200 connections in Compose.
