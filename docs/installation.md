# Installation (production)

Target: one Ubuntu Server 22.04/24.04 LTS virtual machine on the corporate network, Docker
Compose.

> The Compose stack was built and run end to end in the authoring environment (all containers
> healthy; TLS, security headers, API proxying and rate limiting checked through nginx), but
> with a self-signed certificate and placeholder Entra IDs. It has not been deployed on the
> target host: treat the first deployment as a commissioning exercise.

## 1. Host prerequisites

* Docker Engine 24+ with the Compose v2 plugin.
* `python3` (used by `init-secrets.sh` to generate random values).
* DNS name for the application (e.g. `opsiq.corp.example`) and a TLS certificate + key for it,
  issued by a CA your browsers trust.
* Your enterprise root/issuing CA certificates in PEM form (for internal systems such as
  vCenter, Veeam and FortiGate).
* Time synchronisation (NTP). OIDC token validation and freshness calculations depend on it.
* Outbound access as listed in [Network requirements](#6-network-requirements).

### Sizing guidance

Estimates, not measurements - no load test has been run.

| | Initial estate (~5,000 assets) | Growth target (25,000 assets, 100 instances) |
|---|---|---|
| vCPU | 4 | 8 |
| Memory | 8 GB | 16 GB |
| Disk (database volume) | 100 GB | 250 GB+, review with Administration → Data Retention growth estimate |

PostgreSQL is started with `shared_buffers=1GB`; adjust the `postgres` command in
`deploy/docker-compose.yml` if the host is larger or smaller. Use SSD-backed storage.

## 2. Get the code and configure

```bash
sudo mkdir -p /opt/opsiq && sudo chown "$USER" /opt/opsiq
git clone <repository url> /opt/opsiq && cd /opt/opsiq/deploy
cp .env.example .env
./scripts/init-secrets.sh
```

`init-secrets.sh` creates (never overwrites) `deploy/secrets/*`: database and Redis passwords
and URLs, the session secret, and the **credential encryption key** (`credential_keys`). It
also creates `certs/ca-bundle.pem` from the host trust store.

Then:

1. Edit `.env`: `OPSIQ_PUBLIC_URL` (must be `https://…`), `OPSIQ_ENTRA_TENANT_ID`,
   `OPSIQ_ENTRA_CLIENT_ID`, outbound CIDRs, SMTP settings. See comments in the file.
2. Put the Entra SSO client secret in `secrets/entra_client_secret`
   ([entra-app-registration.md](entra-app-registration.md)) and, if SMTP needs it, the password
   in `secrets/smtp_password`.
3. Place the TLS certificate (full chain) at `certs/server.crt` and key at `certs/server.key`.
   The nginx container runs unprivileged; the key must be readable by it
   (`chmod 0444 certs/server.key` on a host directory only root can enter, or adjust
   ownership to the container user).
4. Append your enterprise CA certificates to `certs/ca-bundle.pem`. This bundle is used for all
   outbound TLS from S.A.M. (integrations, SMTP, Active Directory sign-in).
5. Copy `secrets/credential_keys` to a safe place **separate from database backups**.

## 3. Start

```bash
docker compose build
docker compose up -d
docker compose ps
docker compose logs migrate      # config check, alembic upgrade, reference data seed
```

Start order: `postgres`, `redis` → `migrate` (one-shot) → `api`, `worker`, `scheduler` → `web`.
`migrate` fails fast with a clear message if the configuration is insecure or incomplete (for
example missing Entra settings, short session secret, non-HTTPS public URL).

## 4. First sign-in

If the Entra app registration is not ready yet, you can start with local accounts instead:
see [local-accounts.md](local-accounts.md) and switch to Entra later. To let people sign in
with their Active Directory user name and password instead - members of AD groups you choose -
see [active-directory-sign-in.md](active-directory-sign-in.md).

1. Assign yourself the `administrator` app role in Entra (or map a group) - access is
   **denied by default** for tenant users with no role.
2. Browse to `OPSIQ_PUBLIC_URL` and sign in with Microsoft.
3. Administration → Integrations: add instances
   ([integrations/README.md](integrations/README.md)). Run **Test connection** before enabling.

No infrastructure data exists until an integration has collected. Empty dashboards on a new
install are correct.

## 5. Health checks

| Check | Expected |
|---|---|
| `curl -k https://opsiq.corp.example/healthz` | `{"status":"ok",…}` (API liveness via nginx) |
| `curl -k https://opsiq.corp.example/readyz` | 200 `{"status":"ok"}`; 503 lists `database`/`redis` problems |
| `docker compose ps` | all services `healthy`; `migrate` exited 0 |
| Administration → Application Health | scheduler heartbeat, at least one worker, queue depth, disk |

Set up external monitoring as described in [operations.md](operations.md) - S.A.M. must not be
the only thing watching S.A.M.

Schedule backups: [backup-restore.md](backup-restore.md).

## 6. Network requirements

Inbound: TCP 443 (and 80 for the redirect) to the host from user networks.

Outbound from the host (the `worker`, `scheduler` and `api` containers):

| Purpose | Destination | Port | From |
|---|---|---|---|
| Entra sign-in (token, signing keys) | `login.microsoftonline.com` | 443 | api |
| Intune / Entra ID / Microsoft 365 data | `login.microsoftonline.com`, `graph.microsoft.com` | 443 | worker |
| VMware vCenter | each vCenter FQDN | 443 (configurable) | worker |
| Veeam Backup & Replication | each VBR server | 9419 (REST API) | worker |
| NinjaOne | your region host, e.g. `eu.ninjarmm.com` | 443 | worker |
| Trend Vision One | regional API host, e.g. `api.eu.xdr.trendmicro.com` | 443 | worker |
| WatchGuard Cloud | the regional API host configured on the instance | 443 | worker |
| FortiGate | management HTTPS interface | 443 or as configured | worker |
| E-mail notifications | SMTP relay | 587 (default) | scheduler |
| Teams notifications | your Workflows URL host (`*.logic.azure.com`, `*.api.powerplatform.com`) | 443 | scheduler |

S.A.M. also enforces its own outbound policy: an integration can only reach the host(s)
configured on that instance plus the connector's fixed vendor cloud hosts, and internal
addresses must fall inside `OPSIQ_OUTBOUND_ALLOW_CIDRS`. Narrow that setting to your management
networks. Only HTTPS destinations are permitted.

There is no proxy configuration option in S.A.M. itself; direct outbound HTTPS is assumed.
