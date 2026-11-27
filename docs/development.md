# Development and testing

## Environment

Python 3.13, Node 22, PostgreSQL 16, Redis 7. Set-up commands are in the
[README](../README.md#quick-start-development).

Backend layout and the connector contract are described in
[architecture.md](architecture.md) and [integration-development.md](integration-development.md).
Frontend conventions are in `frontend/README.md`.

Useful commands (from `backend/`):

```bash
.venv/bin/alembic upgrade head                       # apply migrations
.venv/bin/alembic revision --autogenerate -m "..."   # new migration (review it by hand)
.venv/bin/python -m app.cli seed                     # reference data + partitions
.venv/bin/python -m devtools.demo                    # DEMO data, OPSIQ_ENVIRONMENT=development only
.venv/bin/python -m devtools.gen_capability_matrix > ../docs/capability-matrix.md
.venv/bin/ruff check app tests devtools
```

Regenerate `docs/openapi.json` after API changes:

```bash
OPSIQ_ENVIRONMENT=test OPSIQ_SESSION_SECRET=$(printf 't%.0s' {1..40}) \
OPSIQ_CREDENTIAL_KEYS=$(.venv/bin/python -m app.cli generate-key) \
.venv/bin/python -c "import json; from app.api.main import create_app; json.dump(create_app().openapi(), open('../docs/openapi.json','w'), indent=1)"
```

## Running the tests

The suite uses a **real PostgreSQL and Redis** (partitioning, triggers, advisory locks and
JSONB behaviour are part of what is tested).

```bash
cd backend
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_scenarios.py -q      # the mandatory scenarios only
```

| Variable | Default |
|---|---|
| `OPSIQ_TEST_DATABASE_URL` | `postgresql+psycopg://opsiq:opsiq@localhost:5432/opsiq_test` |
| `OPSIQ_TEST_REDIS_URL` | `redis://localhost:6379/15` |

**The test database is destroyed**: the session fixture drops and recreates the `public`
schema and runs the Alembic migration; every test truncates all tables, flushes the Redis
database and re-seeds reference data. Never point these variables at a real database.

## Test layout

| Path | Covers |
|---|---|
| `tests/helpers.py` | `FakeConnector` (type `fake`, scriptable per category), record factories, `collect()`, `login()` |
| `tests/conftest.py` | environment, schema, per-test clean-up, `instance` and `client` fixtures |
| `tests/test_scenarios.py` | the 15 mandatory scenarios and core principles, end to end through the engines |
| `tests/test_api.py` | authentication, CSRF, authorisation, security headers, credential non-disclosure, issue workflow, daily review, policy precedence/versioning, exclusions and maintenance; a smoke test of every read endpoint |
| `tests/test_engines.py` | HTTP guard (allowlist, read-only, retries, rate limits), credential encryption and key rotation, DST scheduling, notifications (dedupe, retry, maintenance, Teams), audit chain, retention, change de-duplication, correlation rules and dry-run, scheduler dispatch, failure isolation |
| `tests/connectors/test_*.py` | each connector against `httpx.MockTransport` (pyVmomi fakes for VMware): auth failure, pagination, rate limiting, permissions, malformed items, normalisation, default-check references |

All infrastructure data in tests is synthetic (`test-…`, `example` names).

## Mandatory scenarios (specification §31)

| # | Scenario | Test in `tests/test_scenarios.py` |
|---|---|---|
| 1 | Source reports 2,000 devices, 1,500 retrieved | `test_01_source_reports_2000_but_1500_retrieved` |
| 2 | Unexpectedly empty response | `test_02_unexpectedly_empty_response` |
| 3 | Healthy integration becomes unreachable | `test_03_previously_healthy_integration_becomes_unreachable` |
| 4 | Critical issue persists across cycles | `test_04_critical_issue_persists_without_duplicates` |
| 5 | Resolved issue returns | `test_05_resolved_issue_returns_as_recurring` |
| 6 | Two unrelated devices, same hostname | `test_06_two_unrelated_devices_with_same_hostname` |
| 7 | Laptop rebuilt and re-enrolled | `test_07_laptop_rebuilt_and_re_enrolled` |
| 8 | Virtual machine renamed | `test_08_virtual_machine_renamed` |
| 9 | Accepted risk expires | `test_09_accepted_risk_expires` |
| 10 | 09:00 report while an integration is unavailable | `test_10_daily_report_generated_while_integration_unavailable` |
| 11 | Asset disappears from one source only | `test_11_asset_disappears_from_one_source_but_remains_in_another` |
| 12 | Administrative API without permission | `test_12_admin_api_requires_permission` |
| 13 | Failure halfway through database processing | `test_13_failure_halfway_through_database_processing` |
| 14 | Threshold changed after a historical report | `test_14_threshold_change_does_not_rewrite_history` |
| 15 | Worker or scheduler restart during collection | `test_15_worker_restart_during_collection` |

Related: daylight saving - `test_report_schedule_is_0900_local_across_dst`
(`tests/test_engines.py`); overlap prevention - `test_overlapping_collection_is_prevented`.

What the tests do **not** cover: real vendor APIs, the real Entra sign-in round trip (role
resolution and token validation are not unit-tested), real SMTP/Teams delivery, the Docker
images, load at target scale, and the frontend beyond its own unit tests.

## Lint and CI

`ruff` (rules E, F, I, B, UP, S) on `app`, `tests`, `devtools`. CI
(`.github/workflows/ci.yml`) runs lint, migration up/check/down, the test suite, `pip-audit`,
frontend typecheck/tests/build, `npm audit`, image builds and a Trivy scan.

## Adding things

* **Connector:** copy `app/integrations/connectors/_template.py`; see
  [integration-development.md](integration-development.md). Regenerate the capability matrix.
* **Check:** add to the connector's `default_checks` (seeded only where the key does not
  exist) or create it in the Check Library.
* **API route:** add `require("<permission>")`, audit state changes with `audit.record`, and
  extend `test_every_read_endpoint_responds` for new GET routes.
* **Table:** model + Alembic revision ([upgrade.md](upgrade.md) conventions) + retention class
  if it grows.
