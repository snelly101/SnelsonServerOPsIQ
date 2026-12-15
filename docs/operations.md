# Operations and troubleshooting

## Where to look

| Question | Place |
|---|---|
| Is S.A.M. itself healthy? | Administration → Application Health (`GET /api/app-health`) |
| Did a collection work? | Administration → Integrations → instance → runs (`GET /api/runs`, `/api/runs/{id}` with itemised errors) |
| Can I trust the data? | Daily Assurance (`GET /api/assurance`, drill-down `/api/assurance/{id}`) |
| Who changed what? | Reporting → Audit History |
| Container logs | `docker compose logs -f api worker scheduler web` |

## Collection errors by `error_class`

| error_class | Meaning | Usual fix |
|---|---|---|
| `configuration_error` | Instance configuration invalid, or stored credentials cannot be decrypted with the configured key | Correct the instance config; check `credential_keys` matches the database (after a restore) |
| `destination_not_allowed` | Host is not on the instance allowlist, is not HTTPS, resolves to a blocked/unapproved address, or a connector attempted a non-read-only call | Check the instance URL/host; add the network to `OPSIQ_OUTBOUND_ALLOW_CIDRS`; public hosts need `OPSIQ_OUTBOUND_ALLOW_PUBLIC=true` |
| `connection_failed` | DNS failure, refused/unreachable, TLS handshake or certificate verification failure | Firewall/routing; append the issuing CA to `certs/ca-bundle.pem` and recreate containers |
| `timeout` | A request or the whole collection exceeded the instance timeout | Raise the instance timeout; check the source system's load |
| `authentication_failed` | 401 / login rejected | Rotate credentials; check account lockout or expiry |
| `permission_denied` | Authenticated but missing a role, scope or licence | Compare with the permissions in the integration guide; run Test connection for the list of missing permissions where the connector reports them |
| `rate_limited` | 429 persisted beyond the bounded retries | Lower the instance's max concurrency or collect less often |
| `upstream_error` | 5xx, unexpected redirect or other non-success status from the vendor | Check vendor/service status; the message has the status and a short body excerpt |
| `schema_mismatch` | Response was not the documented shape | Likely a product version the connector does not handle - report it with the run details |
| `capability_unsupported` | Category not available on this product version/licence (run status `unsupported`, not a failure) | None needed; related checks show *not applicable* |
| `connector_error` | Unhandled exception in a connector (a bug) | Report with the worker log entry `connector_unhandled_error` |
| `persistence_error` | Database write failed; the whole batch was rolled back | Check PostgreSQL logs and disk space; the next run retries cleanly |
| `worker_lost` | Run was `abandoned`: the worker stopped mid-run | Check for container restarts / OOM; nothing from that run was applied |
| `postprocess_error` | Correlation, checks, assurance or notifications failed after data was stored | See the stage in the error row; results for that run are incomplete and assurance records an exception |

Record-level rows: `record_rejected` (failed validation, with reason), `record_skipped`
(connector deliberately skipped, with reason), `duplicates`, `detail_truncated` (more than 500
itemised rows; totals on the run remain complete).

Retryable failures (`connection_failed`, `timeout`, `rate_limited`, `upstream_error`,
`persistence_error`) are retried up to twice (after 1 and 2 minutes); each attempt is a
separate run with trigger `retry`.

## Common situations

**Checks show Stale / assurance shows Stale.** No usable collection within the freshness
limit (check `freshness_minutes`; instance `stale_after_minutes`). Look at the latest runs for
the category. If there are no recent runs at all, the scheduler or worker is not running, or
the schedule/instance is disabled.

**Checks show Unknown although collection succeeded.** The latest run was `partial`
(pagination incomplete, source count mismatch, rejected records, unexpectedly empty response),
or records lack the attribute the check evaluates. The check's explanation says which.

**"Independent verification unavailable".** Expected where the vendor API gives no
authoritative total. It is not an error. See ADR 0011.

**An unexpectedly empty response.** Treated as incomplete: nothing is marked missing and the
run is `partial`. If the source really is now empty, the state clears only when the source
confirms a zero total; otherwise disable the category's schedule.

**Issues in state Unknown.** The affected object is no longer returned by the source (or lost
the evaluated attribute). S.A.M. will not assume it is fixed. Either it returns and is
re-evaluated, or an IT Manager/Administrator resolves it administratively with a
justification, or an exclusion is recorded.

**Scheduler heartbeat missing.** `docker compose ps scheduler`, then its logs. Exactly one
scheduler must run. On restart, everything that fell due is dispatched on the next tick.

**Workers.** Application Health sends a live broadcast ping and lists the workers that answer
together with the queues they consume. `workers` is *error* when no worker consuming the
`collect` queue answers within 1.5 seconds - collection is then not running. The scheduler is
reported separately from its own tick heartbeat (a Redis key with a 3-minute lifetime). A
steadily growing `collect` queue depth means workers are alive but cannot keep up.

**Abandoned runs.** A worker died mid-run (OOM, host restart, deploy). Harmless to data. If
frequent, check memory limits and `OPSIQ_WORKER_CONCURRENCY`.

**Notification dead letters.** Delivery history status `dead` = five failed attempts (backoff
2, 4, 8, 16 minutes). `last_error` says why (SMTP not configured, Teams workflow returned an
error, URL host not approved). Fix the channel and use **Test** on it; dead deliveries are not
retried automatically.

**TLS / CA problems.** `connection_failed … CERTIFICATE_VERIFY_FAILED`: append the CA to
`deploy/certs/ca-bundle.pem`, then `docker compose up -d --force-recreate api worker
scheduler`. Do not leave `verify_tls: false` on an instance.

**Sign-in fails.** `auth.sign_in_denied` in the audit log = no role (see
[entra-app-registration.md](entra-app-registration.md)). "Sign-in could not be verified" =
token exchange/validation failed: check the client secret, redirect URI, tenant id, host clock
and outbound access to `login.microsoftonline.com`.

**Monthly partition missing** (insert errors mentioning "no partition of relation"): run
`docker compose exec api python -m app.cli seed`.

## External monitoring of S.A.M.

S.A.M. monitors itself on the Application Health page, but it cannot report its own total
failure. Monitor it from an independent system (NinjaOne or equivalent):

| Monitor | Check | Alert when |
|---|---|---|
| HTTPS content | `GET https://opsiq.corp.example/readyz` | status ≠ 200 or body lacks `"status":"ok"` (covers nginx, API, database, Redis) |
| HTTPS liveness | `GET https://opsiq.corp.example/healthz` | status ≠ 200 |
| TLS certificate | certificate on 443 | < 30 days to expiry |
| Host | CPU, memory, disk free on the Docker data volume | your normal thresholds; disk < 15 % |
| Containers | script: `docker compose -f /opt/opsiq/deploy/docker-compose.yml ps --format json` | any service not running/healthy (`migrate` exited 0 is normal) |
| Backup | newest file in `/var/backups/opsiq` | older than 26 hours |
| Daily report heartbeat | a recipient rule/mailbox monitor for the 09:00 report e-mail | not received by 09:30 - this catches a dead scheduler or worker that `/readyz` cannot see |

`/readyz` does not cover workers or the scheduler. The daily-report check (or a script that
calls the authenticated Application Health API) is what detects those.

## Logs

JSON lines on stdout from every backend container, e.g.

```json
{"event":"request","method":"GET","path":"/api/issues","status":200,"ms":41,"request_id":"…","level":"info","timestamp":"2026-11-27T09:00:00Z"}
```

Useful events: `request`, `unhandled_error`, `collection_overlap_skipped`,
`connector_unhandled_error`, `collection_persist_failed`, `postprocess_failed`,
`scheduled_job_failed`, `collect_task_crashed`. `request_id` matches the `X-Request-ID`
response header and the audit record. Values of keys that look like secrets are replaced with
`***`. Configure Docker log rotation on the host (`max-size`/`max-file`) or ship logs to your
log platform - the Compose file does not set a logging driver.

## Retention tuning

Administration → Data Retention shows policies, last run and the growth estimate. Retention
runs once a day. Shortening `metric_observations` or `check_results` frees space only when
whole monthly partitions fall out of range. See [database-schema.md](database-schema.md).

## Routine commands

```bash
docker compose exec api python -m app.cli check-config
docker compose exec api python -m app.cli seed               # idempotent; also creates partitions
docker compose exec api python -m app.cli verify-audit
docker compose exec api python -m app.cli verify-snapshots
```
