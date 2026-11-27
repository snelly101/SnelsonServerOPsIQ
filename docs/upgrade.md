# Upgrade and migration procedure

## Upgrading a deployment

1. Read the release notes / commit history for migration or configuration changes
   (new `.env` keys are documented in `deploy/.env.example`).
2. **Back up**: `./scripts/backup.sh` and confirm the dump and checksum exist
   ([backup-restore.md](backup-restore.md)).
3. Fetch the new version and build:
   ```bash
   cd /opt/opsiq && git fetch && git checkout <tag>
   cd deploy && docker compose build
   ```
4. Apply:
   ```bash
   docker compose up -d
   docker compose logs migrate
   ```
   `api`, `worker` and `scheduler` wait for `migrate` to complete successfully. `migrate`
   validates configuration, runs `alembic upgrade head` and seeds reference data. Seeding only
   adds check definitions that do not exist yet; it never overwrites definitions, thresholds
   or matching rules you have edited, and does not add matching rules once any exist.
5. Verify: `/readyz`, Application Health, a manual **Collect now** on one integration, sign-in.

In-flight collections interrupted by the restart are recorded as `abandoned` and re-run on
their next schedule; no partial data is applied.

There is a brief outage while containers are recreated. Rolling/zero-downtime upgrades are not
supported by the supplied single-host Compose file.

## Rollback

Schema downgrades are not the supported rollback path. To roll back: check out the previous
tag, rebuild, and **restore the pre-upgrade backup** with `./scripts/restore.sh`. Data
collected since the backup is lost (it is re-collected on the next cycles; issue notes and
reviews made in between are not).

## Conventions for future migrations

* One Alembic revision per change in `backend/alembic/versions/`, generated with
  `alembic revision --autogenerate -m "<message>"` against a database at the previous head,
  then reviewed by hand. CI runs `alembic upgrade head`, `alembic check` (models and
  migrations must agree) and `alembic downgrade base`.
* Write a working `downgrade()` (it is exercised in CI) even though production rollback is by
  restore.
* Monthly partitions (`check_results_YYYY_MM`, `metric_observations_YYYY_MM`) are created at
  runtime and are excluded from autogenerate (`alembic/env.py::include_object`). To add a
  column or index to a partitioned table, alter the parent - PostgreSQL propagates it to
  partitions. A new partitioned table needs its initial partitions created in the migration
  and an entry in `retention.PARTITIONED`.
* Append-only tables (`audit_logs`, `daily_snapshots`, `snapshot_corrections`,
  `check_policy_versions`): never rewrite rows in a data migration - stored hashes would no
  longer verify. Add columns as nullable; a new append-only table needs the two triggers.
* Prefer additive, backwards-compatible changes (add nullable column → backfill → enforce) so
  a failed deployment can be re-run. Avoid long table rewrites on `source_records`,
  `check_results` and `metric_observations`.
* New default checks are added by connectors' `default_checks`; changing a shipped default
  does not alter an existing deployment's definition (document such changes for operators).
* New retention classes: add to `retention.DEFAULT_POLICIES` and the delete map.
