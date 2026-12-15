# Backup and restore

## What to back up

| Item | Where | How |
|---|---|---|
| Database (all operational data, history, audit, encrypted credentials) | `pgdata` volume | `deploy/scripts/backup.sh` |
| **Credential encryption key** | `deploy/secrets/credential_keys` | Manually, to a location **separate from the database backups** (password vault). Without it, stored integration credentials and Teams URLs cannot be decrypted and must be re-entered |
| Configuration | `deploy/.env`, `deploy/secrets/*`, `deploy/certs/*`, any edits to `docker-compose.yml` / nginx config | Your configuration backup / vault |

Redis holds sessions, queues and heartbeats only; it does not need backing up.

## Scheduled backup

```cron
15 1 * * * /opt/opsiq/deploy/scripts/backup.sh /var/backups/opsiq >> /var/log/opsiq-backup.log 2>&1
```

The script runs `pg_dump --format=custom` inside the `postgres` container, checks the archive
is readable (`pg_restore --list`), writes a SHA-256 file, deletes dumps older than `KEEP_DAYS`
(default 14) and records the success time so Administration → Application Health can show
"last successful backup" (warning after 36 hours).

The dump lands on the same host. Copy `/var/backups/opsiq` off the host (Veeam file-level
job, object storage, etc.) - a backup that only exists on the machine it protects is not a
backup. VM-level image backups of the host are a useful addition, not a replacement for a
consistent `pg_dump`.

## Restore

```bash
cd /opt/opsiq/deploy
./scripts/restore.sh /var/backups/opsiq/opsiq-<stamp>.dump
```

The script verifies the checksum, asks for confirmation, stops `api`/`worker`/`scheduler`,
recreates the database, restores, runs `migrate` (so an older dump is upgraded to the current
schema), restarts the services and runs:

* `python -m app.cli verify-audit` - audit hash chain
* `python -m app.cli verify-snapshots` - daily snapshot integrity hashes

Both exit non-zero on failure. The audit chain is verified from the oldest *retained* record
onwards (records older than the audit retention period are removed by the retention job, and
the oldest survivor then anchors the chain).

**Restoring to a new host:** install as in [installation.md](installation.md) but copy the
original `secrets/` (at minimum `credential_keys`) and `.env` before `docker compose up`, start
`postgres` only, then run `restore.sh`.

After a restore, collection resumes from the restored schedules. Data between the backup and
the restore is lost; issues will show their state as of the backup until the next collections
complete, and the assurance page will show the affected categories as stale until then.

## Restore drill

Quarterly, on a scratch VM: restore the latest dump with a copy of the secrets, confirm
sign-in, run both verify commands, open yesterday's daily report and run **Test connection**
on one integration (proves the credential key matches). Record the elapsed time as your
measured RTO.

## RPO / RTO guidance

* RPO equals the backup interval (24 h with the cron above). S.A.M.'s data is largely
  re-collectable - the irreplaceable parts are issue history, notes, ticket references, daily
  reviews, snapshots and the audit log. Run the script more often if a day of those matters.
* RTO is dominated by restore time; expect minutes for a few GB. Measure it in the drill.
* PostgreSQL WAL archiving / point-in-time recovery is not configured in the supplied Compose
  file.
