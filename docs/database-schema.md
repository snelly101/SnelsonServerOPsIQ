# Database schema

PostgreSQL 16. Models: `backend/app/models/__init__.py`. Migration:
`backend/alembic/versions/20261127_0001_initial_schema.py`. All timestamps are UTC
`timestamptz`. JSON is `jsonb`.

## Users and access

| Table | Purpose | Key columns / indexes |
|---|---|---|
| `users` | People who have signed in | `entra_oid` (unique; the Entra object id, `local:<e-mail>` for a local account, `ad:<objectGUID>` for an Active Directory account), `auth_source` (`entra`/`local`/`ad`), `email` (indexed), `role`, `role_source` (`entra` = follows the mapping / `override`), `is_active`, `preferences`. An AD account never has a password hash. |
| `role_mappings` | Entra app-role value or group object id (`app_role`, `group`), or an Active Directory group by name or distinguished name (`ad_group`) → S.A.M. role | unique (`claim_type`, `claim_value`); `claim_value` up to 512 characters |
| `saved_views` | Saved table filters per user/page | `user_id` (indexed), `page`, `state`, `is_shared` |

Roles are a fixed list (`administrator, it_manager, engineer, auditor, viewer`) held in code,
not a table.

## Integrations and collection

| Table | Purpose | Key columns / indexes |
|---|---|---|
| `integration_instances` | One configured connection (many per type) | `type_key` (indexed), `name` (unique), `config` (non-secret), `secrets_encrypted`, `secrets_fields` (names only), `timeout_seconds`, `stale_after_minutes`, `expected_counts`, `count_change_tolerance_pct`, `deleted_at` (soft delete) |
| `integration_capabilities` | Per-instance discovered capability status | unique (`instance_id`, `key`) |
| `collection_schedules` | Interval - or `daily_at`, a time of day to collect once a day at (migration `0004`) - next run, incremental cursor per instance + category | unique (`instance_id`, `category`); `next_run_at` indexed |
| `integration_uploads` | A file uploaded for an integration with no API: who, when, file name and hash, the columns found, and the rows read from it (`rows`, cleared when a newer upload replaces it). The file itself is never stored | `instance_id` indexed; migration `0003` |
| `collection_runs` | One row per attempt with every statistic used by assurance | index (`instance_id`, `category`, `started_at`), `status` |
| `collection_errors` | Run failures and each rejected / skipped / duplicate record | `run_id`, `instance_id` indexed |

`collection_runs.status`: `running, success, partial, failed, unsupported, abandoned`.

## Source data

| Table | Purpose | Key columns / indexes |
|---|---|---|
| `source_records` | Current normalised state of every object from every source. Never deleted by collection; `missing_since` marks disappearance | unique (`instance_id`, `kind`, `source_id`); indexes on (`integration_type`, `kind`), (`instance_id`, `category`), `lower(name)`, GIN on `identifiers`, `asset_id`, `last_seen_run_id` |
| `source_record_changes` | Change history: `created / updated / missing / returned` with attribute diff. Written only when the content hash changes | `source_record_id`, `changed_at` |
| `record_relationships` | Source-declared relations (vm → host …) | unique on the full tuple; reverse index on target |

## Unified inventory

| Table | Purpose | Key columns / indexes |
|---|---|---|
| `assets` | Canonical asset. `id` (UUID) is the immutable S.A.M. identifier; `ref` is a human number (`AST-…`) | `asset_type`, `status` (`active/retired/merged`), `merged_into_id`, `group_labels`, resolved `attributes` + `attribute_sources`, `lower(display_name)` index |
| `asset_identifiers` | Every identifier contributed by each source record | unique (`source_record_id`, `anchor`); index (`anchor`, `lower(value)`) |
| `asset_matching_rules` | Configurable correlation rules (versioned) | `source_type`, `target_type`, `conditions`, `filters`, `priority`, `confidence`, `auto_link` |
| `asset_matching_decisions` | Every automatic and manual decision with reason, rule version, confidence, actor; `pending` rows are suggestions | `source_record_id`, `asset_id`, (`status`, `decision`) |
| `attribute_precedence` | Authoritative source order per canonical attribute | PK `attribute` |

## Checks

| Table | Purpose | Key columns / indexes |
|---|---|---|
| `check_definitions` | Check Library entries (`threshold`, `state`, `coverage` evaluators) | `key` (unique), `integration_type`, `category`, `record_kind`, `spec`, `warning`, `critical`, `applicability`, `freshness_minutes`, `version` |
| `check_policies` | Scoped threshold overrides | unique (`check_id`, `scope_type`, `scope_ref`) |
| `check_policy_versions` | Immutable snapshot of definition + policies per version (**append-only**) | unique (`check_id`, `version`) |
| `check_states` | Latest result per check × instance (dashboard reads) | PK (`check_id`, `instance_id`) |
| `check_results` | Result history (**partitioned** by month on `evaluated_at`) | index (`check_id`, `instance_id`, `evaluated_at`) |
| `metric_observations` | Raw numeric time series (**partitioned** by month on `ts`) | PK (`ts`, `instance_id`, `record_kind`, `source_id`, `metric`) |
| `metric_rollups` | Hourly and daily min/max/avg | PK incl. `granularity` |
| `daily_stats` | One value per day per key for trend charts, with numerator/denominator detail | PK (`day`, `key`, `scope`) |

Policy precedence: asset > asset group > asset type > instance > integration > organisation >
definition default.

## Issues

| Table | Purpose | Key columns / indexes |
|---|---|---|
| `issues` | One row per fingerprint (check + instance + source object) | `fingerprint` (unique), `ref` (`ISS-…`), `severity`, `technical_state`, `workflow_state`, `recurrence_count`, `detection_count`, first/last detected; indexes (`technical_state`, `severity`), `last_detected_at`, instance, asset, record |
| `issue_occurrences` | State transitions (detected, severity_changed, recurred, resolved, unknown, redetected) | `issue_id` |
| `issue_activity` | Human and system activity, notes | `issue_id` |
| `helpdesk_tickets` / `issue_tickets` | Ticket references; many issues per ticket | `number` unique; link table PK (`issue_id`, `ticket_id`) |
| `accepted_risks` | Reason, owner, start, expiry, status | `issue_id`, `expires_at` |

## Maintenance, exclusions, notifications

| Table | Purpose |
|---|---|
| `maintenance_windows` | One-off or cron-recurring windows scoped to all / integration / instance / asset / check |
| `exclusions` | Asset, source record or name-pattern exclusions with kind, reason, owner, expiry. Ended (`active=false`), never deleted |
| `notification_channels` | E-mail recipients or encrypted Teams workflow URL |
| `notification_rules` | Events, severity, integrations, channels, immediate/digest, cooldown, escalation |
| `notification_deliveries` | Delivery history with attempts, next attempt, last error, status |

## Reporting and assurance

| Table | Purpose |
|---|---|
| `report_schedules` | Cron + time zone + channels for daily reports |
| `daily_snapshots` | Frozen report payload with `sha256` and `prev_sha256` (**append-only**) |
| `snapshot_corrections` | Authorised annotations beside a snapshot (**append-only**) |
| `assurance_results` | Reconciliation per run and per freshness sweep; `is_latest` marks the current row per instance + category |
| `daily_reviews` | One per operational date: state, reviewer, notes, frozen summary |

## Audit and system

| Table | Purpose |
|---|---|
| `audit_logs` | Actor, action, object, before/after (secrets redacted), request id, hash chain (**append-only**) |
| `retention_policies` | Retention days per data class |
| `system_settings` | Key/value settings and scheduler last-run markers |
| `job_failures` | Background job crashes |

## Partitioning

`check_results` and `metric_observations` are `PARTITION BY RANGE` on their timestamp, one
partition per month named `<table>_YYYY_MM`. The migration creates the previous month through
three months ahead; the scheduler (`retention.ensure_partitions`, every 12 hours, and
`app.cli seed`) keeps three months ahead. As a safety net every
collection worker also ensures the partitions exist once per day before collecting, so a long
scheduler outage cannot make history inserts fail.

## Append-only tables and integrity

Triggers created in the migration (`opsiq_append_only`) reject `UPDATE`, `DELETE` and
`TRUNCATE` on `audit_logs`, `daily_snapshots`, `snapshot_corrections` and
`check_policy_versions`. The only exception: `DELETE` when the transaction-local setting
`opsiq.allow_retention = 'on'` is set, which only `retention.run_retention` does (for
`audit_logs` and `daily_snapshots`).

* `audit_logs.sha256` = SHA-256 over the record content plus the previous record's hash.
  `python -m app.cli verify-audit` or `GET /api/audit/verify` recomputes the chain.
* `daily_snapshots.sha256` = SHA-256 over the canonical payload plus the previous snapshot's
  hash. `python -m app.cli verify-snapshots`.

Limits to be aware of: a database superuser or the table owner can disable triggers. The hash
chain then detects modification of retained rows. Verification starts at the oldest retained
row, whose `prev_sha256` is taken as the anchor, so removal of the oldest rows (which is what
retention legitimately does) is not itself detectable. There is no external anchoring of the
chain head; export `GET /api/audit/verify` results or ship audit rows to a SIEM if that is required.

## Retention classes

Defaults (`retention.DEFAULT_POLICIES`), editable under Administration → Data Retention
(7–3,660 days). 36 months = 1,096 days.

| Data class | Default | Mechanism |
|---|---|---|
| `check_results` | 1,096 d | drop monthly partitions |
| `metric_observations` | 30 d | drop monthly partitions |
| `metric_rollups_hour` / `_day` | 400 d / 1,096 d | delete |
| `collection_runs` (+ errors by cascade) | 1,096 d | delete |
| `assurance_results` | 1,096 d | delete (never the latest row) |
| `source_record_changes` | 1,096 d | delete |
| `issues_resolved` | 1,096 d after resolution | delete (history cascades) |
| `notification_deliveries` | 400 d | delete |
| `daily_snapshots` | 1,096 d | delete, except snapshots that have corrections |
| `daily_stats` | 1,096 d | delete |
| `audit_logs` | 1,096 d | delete |
| `job_failures` | 180 d | delete |
| `missing_source_records` | 1,096 d after going missing | delete unless an unresolved issue references the record |

Partition retention has month granularity: a partition is dropped once its whole month is
older than the cutoff.

## Avoiding growth

* Inventory payloads are not re-stored when unchanged (content hash).
* Check history is written on change plus one heartbeat row per 24 hours per check × instance.
* Issue occurrences are transitions; repeat detections only increment `detection_count`.
* Raw metrics are kept 30 days; hourly/daily roll-ups are kept longer.

## Growth estimate

`retention.growth_estimate` (Administration → Data Retention / Application Health,
`GET /api/retention`) reports actual database and table sizes and estimates growth as

    rows written in the last 24 h (runs, check results, metrics, changes) × an approximate row size

(600 / 450 / 120 / 350 bytes respectively, including indexes), then multiplies by 1,096 for a
36-month figure. It is deliberately an upper bound - raw metrics are dropped after 30 days -
and is only meaningful once real collections have been running for a day or more.
