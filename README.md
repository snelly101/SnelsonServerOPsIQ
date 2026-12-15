# SnelsonServer S.A.M.

**Intelligent IT Operations. Complete Infrastructure Assurance.**

S.A.M. consolidates the daily infrastructure, backup, security and endpoint checks that
engineers otherwise perform by logging in to many separate platforms. It collects from those
platforms (read-only), normalises and correlates the data, evaluates configurable health
checks, tracks issues, and - separately - proves whether the data it holds is complete and
current ("data assurance").

It does not replace the monitoring, security or management platforms. It never writes to them.

> **Status: under construction.** The backend platform, engines, API, nine connectors and
> deployment files exist and are covered by automated tests against mocked APIs. No connector
> has been run against a live system. See [Implementation status](#implementation-status) and
> [docs/assumptions-and-gaps.md](docs/assumptions-and-gaps.md) before planning a rollout.

## Architecture at a glance

```
 Browser ──HTTPS──▶ nginx (web) ──▶ FastAPI (api) ──▶ PostgreSQL 16
                     static SPA        │   ▲              ▲
                                       ▼   │              │
                                     Redis (sessions, rate limit, Celery broker, heartbeats)
                                       ▲                  │
              scheduler (Celery beat + "system" queue) ───┤  tick every 30 s: dispatch due
                                       │                  │  collections, reports, sweeps
                                       ▼                  │
              worker (Celery "collect" queue) ────────────┘
                 │  collect ▶ validate ▶ persist ▶ verify ▶ correlate ▶ checks/issues
                 │                                         ▶ assurance ▶ notifications
                 ▼  (read-only, allowlisted destinations)
   vCenter · Veeam · NinjaOne · Microsoft Graph · Trend Vision One · WatchGuard Cloud · FortiGate
```

One source has no API: the organisation's asset list is uploaded as an Excel workbook
([docs/integrations/assets.md](docs/integrations/assets.md)) and compared with Entra ID and Intune.

* The browser only ever talks to the API. The API never talks to infrastructure; all
  collection (including "test connection") runs on workers.
* A slow or failing integration only affects its own collection runs.
* Infrastructure **health** and **data assurance** are computed and presented independently.

More: [docs/architecture.md](docs/architecture.md).

## Repository layout

```
backend/
  app/core/            config, database, crypto, audit, security (OIDC, sessions, RBAC), logging
  app/models/          SQLAlchemy data model
  app/integrations/    connector contract (base.py), guarded HTTP client (http.py), connectors/
  app/engines/         collection, checks, coverage, issues, correlation, assurance,
                       notifications, reporting, retention, bootstrap
  app/worker/          Celery app, tasks, database-driven scheduler
  app/api/             FastAPI routers
  app/cli.py           operational commands (seed, key rotation, integrity verification)
  alembic/             database migrations
  devtools/            development-only demo data loader, capability matrix generator
  tests/               pytest suite (needs PostgreSQL + Redis)
frontend/              React + TypeScript + Vite single-page application (see frontend/README.md)
deploy/                docker-compose.yml, nginx config, .env template, secret/backup scripts
docs/                  documentation (index below)
.github/workflows/     CI: lint, migrations, tests, dependency and image scans
```

## Quick start (development)

Prerequisites: Python 3.13, Node 22, PostgreSQL 16, Redis 7.

```bash
# database
sudo -u postgres psql -c "create user opsiq with password 'opsiq' createdb" \
                      -c "create database opsiq owner opsiq" -c "create database opsiq_test owner opsiq"

# backend
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
export OPSIQ_ENVIRONMENT=development OPSIQ_DEV_AUTH_ENABLED=true \
       OPSIQ_PUBLIC_URL=http://localhost:5173 \
       OPSIQ_SESSION_SECRET=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))") \
       OPSIQ_CREDENTIAL_KEYS=$(.venv/bin/python -m app.cli generate-key) \
       OPSIQ_DATABASE_URL=postgresql+psycopg://opsiq:opsiq@localhost:5432/opsiq
.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli seed
.venv/bin/uvicorn app.api.main:app --port 8000 --reload                              # API
.venv/bin/celery -A app.worker.celery_app worker -Q collect -c 4 -l INFO             # collection worker
.venv/bin/celery -A app.worker.celery_app worker -B -Q system -c 1 -l INFO           # scheduler (one only)

# frontend
cd ../frontend && npm ci && npm run dev        # http://localhost:5173, proxies /api to :8000
```

Keep the same `OPSIQ_CREDENTIAL_KEYS` value between runs or stored credentials become
undecryptable. Development sign-in (`OPSIQ_DEV_AUTH_ENABLED=true`) is refused when
`OPSIQ_ENVIRONMENT=production`.

**Demonstration data (development only).** `python -m devtools.demo` creates instances named
`DEMO …` and pushes synthetic records (all prefixed `DEMO-`) through the real pipeline. It
refuses to run unless `OPSIQ_ENVIRONMENT=development`, and `devtools/` is not copied into the
production image. Production never contains simulated infrastructure records.

## Quick start (production)

Docker Compose on an Ubuntu host, behind nginx with your TLS certificate, Microsoft Entra ID
single sign-on. Follow [docs/installation.md](docs/installation.md) and
[docs/entra-app-registration.md](docs/entra-app-registration.md).

## Tests

```bash
cd backend
.venv/bin/python -m pytest -q          # 179 tests; needs PostgreSQL and Redis (docs/development.md)
.venv/bin/ruff check app tests devtools
cd ../frontend && npm run typecheck && npm test -- --run && npm run build
```

## Implementation status

| Phase | Scope | State |
|---|---|---|
| 1 Core foundation | Data model + migration, API, Entra OIDC SSO, roles, integration framework, scheduler, credential encryption, Compose files | **Done.** The Compose stack was built and run end to end (all containers healthy; TLS, security headers/CSP, SPA routing, API proxying, rate limiting and the Entra sign-in redirect verified through nginx). The SSO flow itself has not been exercised against a real tenant. |
| 1 Frontend | Design system, navigation, all pages in the navigation tree | **Done.** Every route renders against the API in light and dark themes with no console/API errors (checked with labelled demonstration data). Not every dialog/write flow was clicked through - see `docs/assumptions-and-gaps.md`. |
| 2 Operational engines | Checks, issues, ticket references, policies, maintenance windows, exclusions, audit, assurance, daily checks/review, daily report (snapshot, PDF, CSV), notifications | **Done**, tested with a scriptable fake connector. E-mail/Teams delivery tested with stub transports only. |
| 3 VMware, Veeam, NinjaOne | Connectors + default checks | **Implemented, not live-validated.** Mocked tests only; most vendor documentation was unreachable when written. |
| 4 Intune, Entra ID, Microsoft 365, Trend Vision One | Connectors + default checks | **Implemented, not live-validated.** Graph v1.0 endpoints were checked against Microsoft's published docs source; Trend was checked against its published v3.0 OpenAPI document. **Trend Vision One has since been run read-only against a live tenant (December 2026): all four categories collected and reconciled.** |
| 5 WatchGuard, Fortinet | Connectors + default checks | **Implemented, not live-validated**, with significant gaps (WatchGuard: inventory only). **SNMPv3 and syslog collectors are not implemented.** |
| – Veeam PowerShell collector | Restore verification etc. | **Not implemented.** |
| 6 Unified inventory | Canonical assets, rule engine, suggestions, merge/split/revert, dry-run, attribute precedence, coverage checks | **Done**, including the visual rule builder with dry-run preview. |
| 7 Production readiness | Performance, security, live validation | **Partial.** Scale-tested at 25,000 assets / 50,000 source records ([docs/performance.md](docs/performance.md)); security controls have automated tests and a dependency audit, but there has been no penetration test and no 100-concurrent-user load test. **No connector has been validated against a live system** - that is the main outstanding work. |

Per-capability detail: [docs/capability-matrix.md](docs/capability-matrix.md).

## Documentation

| Topic | Document |
|---|---|
| Architecture | [docs/architecture.md](docs/architecture.md), [docs/adr/](docs/adr/) |
| Database schema, retention, growth | [docs/database-schema.md](docs/database-schema.md) |
| Installation | [docs/installation.md](docs/installation.md) |
| Entra ID SSO app registration | [docs/entra-app-registration.md](docs/entra-app-registration.md) |
| Local accounts (opt-in, e.g. before Entra is ready) | [docs/local-accounts.md](docs/local-accounts.md) |
| Active Directory sign-in (opt-in: domain user name and password, by AD group) | [docs/active-directory-sign-in.md](docs/active-directory-sign-in.md) |
| Security configuration | [docs/security.md](docs/security.md) |
| Credential and key rotation | [docs/credential-rotation.md](docs/credential-rotation.md) |
| Backup and restore | [docs/backup-restore.md](docs/backup-restore.md) |
| Operations, troubleshooting, external monitoring | [docs/operations.md](docs/operations.md) |
| Upgrades and migrations | [docs/upgrade.md](docs/upgrade.md) |
| API | [docs/api.md](docs/api.md), [docs/openapi.json](docs/openapi.json) |
| Integration guides and API permissions | [docs/integrations/](docs/integrations/README.md) |
| Capability matrix (generated) | [docs/capability-matrix.md](docs/capability-matrix.md) |
| Writing a connector | [docs/integration-development.md](docs/integration-development.md) |
| Development and testing | [docs/development.md](docs/development.md) |
| Assumptions, unsupported capabilities, open dependencies | [docs/assumptions-and-gaps.md](docs/assumptions-and-gaps.md) |

## Non-negotiable principles and where they are enforced

| # | Principle | Enforced in | Tested by |
|---|---|---|---|
| 1 | Missing data never appears healthy | `engines/checks.py` (`data_condition`, `evaluate_check`: never/stale/partial/missing field ⇒ unknown or stale) | `test_01`, `test_02`, `test_03` in `tests/test_scenarios.py` |
| 2 | Failed collections never resolve issues | `engines/issues.py::apply_evaluation` (returns early without usable data; resolution needs a healthy evaluation of a collected record) | `test_03`, `test_15` |
| 3 | Acknowledged issues keep their severity | `Issue.severity` / `technical_state` are separate from `workflow_state` | `test_issue_workflow_keeps_technical_severity` |
| 4 | Ticket references do not resolve faults | `issues.link_ticket` touches no state | same test |
| 5 | Correlation is transparent and reversible | `engines/correlation.py` (`AssetMatchingDecision.reason`, `revert_decision`), audited | `test_correlation_is_transparent_and_reversible`, correlation tests in `tests/test_engines.py` |
| 6 | Historical reports are not rewritten | `daily_snapshots` append-only trigger + hash chain; corrections stored separately | `test_14` |
| 7 | Credentials are never exposed | `core/crypto.py`; API returns field names only; audit/log redaction | `test_credentials_are_never_returned_or_logged_in_audit`, `test_crypto_roundtrip_and_key_rotation` |
| 8 | Integrations are read-only | `integrations/http.py` (`GuardedClient` has GET and allowlisted query-POST only) | `test_http_guard_blocks_unlisted_hosts_plain_http_and_writes` |
| 9 | One failing collection does not affect others | per-category runs, advisory locks, isolated post-processing stages | `test_one_integration_failing_does_not_affect_another` |
| 10 | Metrics are traceable to source | `source_records`, `Asset.attribute_sources`, issue evidence, assurance evidence | `test_every_read_endpoint_responds` (shape only) |
| 11 | Unsupported capabilities are identified | `CapabilityUnsupported`, capability matrix, checks become *not applicable* | connector tests |
| 12 | Completeness and health are separate | `engines/assurance.py` vs `engines/checks.py`; separate API areas | `test_baseline…`, `test_assurance_unverifiable_without_independent_count` |
| 13 | Production data is genuine | no seeding of infrastructure data; demo loader is dev-only and outside the image | `devtools/demo.py` guard (not unit-tested) |
| 14 | Enterprise reliability, security, growth | see architecture, security and schema docs | partially - no load or penetration testing yet |
