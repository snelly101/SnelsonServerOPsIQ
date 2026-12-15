# Security configuration guide

S.A.M. holds read credentials for most of the organisation's infrastructure and an inventory of
its weaknesses. Treat the host as a tier-0 management system.

## Threat model (summary)

| Threat | Main controls |
|---|---|
| Unauthorised access to the UI/API | Entra ID SSO only, tenant-restricted, default-deny roles, backend-enforced permissions, server-side sessions |
| Theft of integration credentials | Encrypted at rest with a key outside the database, never returned by the API, redacted from logs and audit |
| S.A.M. used to reach or change other systems (SSRF, write-back) | Per-instance host allowlist, CIDR policy, HTTPS only, no redirects, read-only HTTP client, collection only on workers |
| Tampering with evidence | Append-only triggers, hash chains, separate corrections, audit log |
| Malicious internal network traffic | TLS everywhere outbound with certificate verification, TLS at the edge, internal Docker networks |
| Browser attacks (XSS, CSRF, clickjacking) | CSP, CSRF token header, SameSite cookies, frame denial, JSON-only API |
| Abuse / brute force | Rate limiting at nginx and in the API |
| Vulnerable dependencies | Pinned versions, CI scanning |

## Authentication

* OpenID Connect authorisation-code flow with PKCE, `state` and `nonce`
  (`backend/app/core/security.py`). The ID token's RS256 signature (tenant JWKS), issuer,
  audience, `tid` and nonce are validated. Only `OPSIQ_ENTRA_TENANT_ID` is accepted.
* MFA and Conditional Access are enforced by Entra, not S.A.M.
* Local passwords are **off by default**. They can be enabled explicitly with
  `OPSIQ_LOCAL_AUTH_ENABLED=true` (scrypt hashes, forced change of one-time passwords, lockout
  after 5 failures, uniform failure responses, sessions ended on password change/reset); see
  [local-accounts.md](local-accounts.md). Local accounts are outside your tenant's MFA and
  Conditional Access - a residual risk to accept consciously.
* Active Directory sign-in is **off by default** (`OPSIQ_AD_AUTH_ENABLED=true`); see
  [active-directory-sign-in.md](active-directory-sign-in.md). The person's own user name and
  password are used for one LDAPS bind to a domain controller (`backend/app/core/ad.py`):
  LDAPS only, the certificate chain and host name always verified against `OPSIQ_CA_BUNDLE`,
  TLS 1.2 or newer, no service account, read-only, referrals not followed. The password is
  never stored, logged or audited, and an empty password is refused before the directory is
  contacted (it would be an anonymous bind). Only members - nested membership included - of an
  AD group mapped to a role get a session; everyone else receives the same refusal as a wrong
  password, with the real reason in the audit trail only. Attempts are counted per user name
  and per address *before* the directory is asked, atomically, so S.A.M. cannot by itself
  lock a domain account (`OPSIQ_AD_MAX_FAILURES`, default 3 in 30 minutes - keep it below the
  domain's lockout threshold). Like local accounts, this path is outside MFA and Conditional
  Access, and the password passes through S.A.M. on its way to the directory - a residual
  risk to accept consciously.
* `POST /api/auth/dev-login` exists for development and tests only: it
  returns 404 unless `OPSIQ_DEV_AUTH_ENABLED=true` **and** the environment is not production,
  and the application refuses to start in production with it enabled.
* Start-up validation (`Settings.validate_for_runtime`) also requires a ≥32-character session
  secret, at least one credential key, a way to sign in (Entra settings, Active Directory
  sign-in or local accounts) and an `https://` public URL. With Active Directory sign-in on it
  also requires at least one `ldaps://` domain controller and the domain's DNS name, and
  refuses any `ldap://` address.

## Authorisation

Enforced on every API route with `require("<permission>")`; the frontend merely hides what a
role cannot use.

| Permission | Viewer | Auditor | Engineer | IT Manager | Administrator |
|---|:-:|:-:|:-:|:-:|:-:|
| `read` (dashboards, inventory, issues, reports) | ✓ | ✓ | ✓ | ✓ | ✓ |
| `evidence.read` | | ✓ | ✓ | ✓ | ✓ |
| `audit.read` (audit log, chain verification) | | ✓ | | ✓ | ✓ |
| `issues.write` (acknowledge, assign, notes, tickets, accept risk) | | | ✓ | ✓ | ✓ |
| `reviews.write` (daily review sign-off) | | | ✓ | ✓ | ✓ |
| `assets.correlate` (confirm/reject, link, merge, split, revert) | | | ✓ | ✓ | ✓ |
| `collect.trigger` (collect now) | | | ✓ | ✓ | ✓ |
| `policies.write` (checks, thresholds, maintenance, exclusions) | | | | ✓ | ✓ |
| `reports.manage` (generate, schedules, corrections) | | | | ✓ | ✓ |
| `notifications.write` | | | | ✓ | ✓ |
| `correlation.rules` (rules, dry-run, apply, precedence) | | | | ✓ | ✓ |
| `integrations.write` (instances, credentials, schedules, test) | | | | | ✓ |
| `users.write`, `settings.write`, `retention.write` | | | | | ✓ |

Administrative resolution of an issue additionally requires the IT Manager or Administrator
role. Notes: assurance evidence detail (`/api/assurance/{id}`) and collection run detail
(`/api/runs/{id}`) require `evidence.read`, which the Viewer role does not have; the assurance
summary table is visible to every signed-in user, as is the list of user display names
(needed to assign issues).

## Sessions and CSRF

* Opaque random session id in an `HttpOnly`, `SameSite=Lax` cookie; `Secure` and the `__Host-`
  prefix when the public URL is HTTPS. Session data lives in Redis under a hash of the id.
* Absolute lifetime `OPSIQ_SESSION_TTL_MINUTES` (480), sliding idle timeout
  `OPSIQ_SESSION_IDLE_MINUTES` (60).
* Every non-GET request must carry `X-CSRF-Token` equal to the session's token (constant-time
  comparison). The API accepts JSON bodies only.
* The post-login redirect target is restricted to local paths.

## HTTP security headers

API middleware (`backend/app/api/main.py`) sets on every response: `X-Content-Type-Options:
nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, `Cache-Control: no-store`,
`X-Request-ID`, and for `/api/*` (except the docs UI) `Content-Security-Policy: default-src
'none'; frame-ancestors 'none'`.

nginx (`deploy/nginx/opsiq.conf`) adds HSTS, `Permissions-Policy`,
`Cross-Origin-Opener-Policy` and the application CSP:

    default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;
    font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self';
    form-action 'self' https://login.microsoftonline.com; object-src 'none'

`style-src 'unsafe-inline'` is present because the charting library sets inline styles; scripts
are strictly same-origin. Fonts and all assets are self-hosted. TLS 1.2/1.3 only.

The interactive API documentation (`/api/docs`) loads its UI assets from a public CDN and is
therefore disabled in production; use `docs/openapi.json` with your own tooling, or see
[api.md](api.md).

## Outbound controls (SSRF and read-only enforcement)

All connector HTTP goes through `GuardedClient` (`backend/app/integrations/http.py`):

* **Host allowlist** per instance: the host(s) from that instance's configuration plus the
  connector's fixed vendor cloud hosts. Anything else raises `destination_not_allowed`.
* **Address policy**: resolved addresses must not be loopback, link-local (incl. cloud metadata
  `169.254.169.254`), unspecified or multicast; private addresses must be inside
  `OPSIQ_OUTBOUND_ALLOW_CIDRS`; public addresses are allowed only if
  `OPSIQ_OUTBOUND_ALLOW_PUBLIC=true`. **Narrow the CIDR list to your management networks.**
* **HTTPS only**, redirects are never followed.
* **Read-only**: only GET, plus POST to URL paths a connector has declared as token or query
  endpoints (`readonly_post_paths`). The client has no PUT/PATCH/DELETE methods.
* Connection tests run on workers through the same client, so an administrator cannot use
  "test connection" to probe arbitrary addresses from the API tier.
* Teams notification URLs must be HTTPS on a host matching
  `OPSIQ_TEAMS_WEBHOOK_HOST_SUFFIXES`.

Exception to know about: the VMware connector uses pyVmomi (SOAP) rather than `GuardedClient`.
It calls the same destination check before connecting and only issues property-collector and
query calls, but the read-only guarantee there rests on the connector's code and on the
**read-only vCenter role** you assign, not on the HTTP client. Always use least-privilege,
read-only service accounts for every integration (see each integration guide) - that is the
control that still holds if S.A.M. itself is compromised.

The allowlist check resolves DNS before the request; the HTTP library resolves again when
connecting. A hostile DNS server for an allowlisted name could exploit that gap (DNS
rebinding). Use trusted internal DNS.

## Uploaded files

One integration (Assets) has no API and is fed by an Excel workbook an administrator uploads
(`POST /api/integrations/{id}/uploads`, `integrations.write`, CSRF-protected like every other
change, audited as `integration.upload` with the file name, size and SHA-256).

* The file is read in memory and discarded: only the rows the product needs are kept, and who an
  asset is with is not kept unless an administrator switches that on. Job titles are never kept.
* Size is limited twice (nginx 26 MB on that one path, the API 25 MB); a workbook that unpacks to
  more than 300 MB, has more than 200,000 rows or is not a readable `.xlsx` is refused and
  changes nothing. XML is parsed with `defusedxml`; formulas are never evaluated (cached values
  only); the file name is never used as a path.
* Values from the workbook that later appear in a CSV export go through the same formula-injection
  guard as every other export.

## Credential handling

* Encrypted with Fernet under keys from `OPSIQ_CREDENTIAL_KEYS` (Docker secret file), never
  stored in plaintext, never returned after saving (`secrets_fields` lists names only).
* Structured logs scrub keys matching secret/password/token/authorization/api-key/cookie;
  audit `before`/`after` values are redacted the same way. httpx request logging is disabled.
* Connectors are instructed not to place secrets in records or exception text; vendor error
  bodies (first 300 characters) can appear in collection error messages.
* Rotation: [credential-rotation.md](credential-rotation.md).
* No external secrets manager integration yet; `*_FILE` variables allow any tool that can
  render secrets to files.

## TLS and private certificate authorities

* Outbound verification is on by default and uses `OPSIQ_CA_BUNDLE`
  (`deploy/certs/ca-bundle.pem`) - append enterprise CAs there. A per-instance
  `ca_bundle_path` is also supported.
* `verify_tls: false` can be set per instance as a temporary measure. It is recorded as a
  warning on every collection run and as an assurance exception. Do not leave it set.

## Container and network hardening (Compose)

* Backend and nginx containers run as non-root, `read_only` root filesystems with tmpfs,
  `cap_drop: ALL`, `no-new-privileges`.
* Networks: `data` is internal (PostgreSQL and Redis have no route off the host and publish no
  ports); `edge` joins nginx and the API; `egress` is attached to `api` (Entra sign-in),
  `worker` and `scheduler`. Only `web` publishes ports (443, 80).
* Redis requires a password. Secrets are mounted as files, not environment variables.
* `devtools/` and `tests/` are excluded from the image.

Add host-level controls yourself: host firewall restricting 443 to user networks and egress to
the table in [installation.md](installation.md), OS patching, restricted SSH, disk encryption
if required by policy.

## Rate limiting

* nginx: 30 requests/s per client IP for `/api/` (burst 120), 2 requests/s for `/api/auth/`,
  60 concurrent connections per IP.
* API: per session (or IP when unauthenticated) `OPSIQ_API_RATE_LIMIT_PER_MINUTE` (600), and
  30/minute for `/api/auth/*`, counted in Redis. If Redis is unreachable this limiter logs a
  warning and lets requests through (authenticated requests fail anyway, as sessions are in
  Redis).

## Audit

Sign-ins and denials, integration changes, credential rotations, check/policy/threshold
changes, correlation actions, issue workflow actions, ticket links, accepted risks,
maintenance windows, exclusions, daily sign-offs, report generation and corrections,
notification configuration, role changes, settings and retention changes. Each record carries
actor, timestamp, action, object, redacted before/after, request id and client IP, and is hash
chained. See [database-schema.md](database-schema.md).

## Dependency and image scanning

`.github/workflows/ci.yml`: `pip-audit` on backend requirements, `npm audit` (high and above,
production dependencies), Trivy on the backend image (critical/high, fixable). Versions are
pinned in `requirements.txt` and `package-lock.json`. Rebuild images regularly to pick up
base-image fixes.

## Not covered / residual risks

* No penetration test or independent security review has been performed.
* A user with database owner access can disable the append-only triggers; hash chains detect
  changes to retained rows but are not anchored outside the database.
* Any process holding the credential key and database access can decrypt integration
  credentials. Compromise of the host is compromise of those (read-only) accounts.
* Existing sessions are not ended when a user is disabled in Entra (only at next sign-in);
  deactivate the user in S.A.M. too.
* The Entra "groups overage" case is not handled (see
  [entra-app-registration.md](entra-app-registration.md)).
* The API trusts `X-Real-IP`/forwarded headers; it must only be reachable through nginx (it is
  not published by the supplied Compose file).
* CSV exports neutralise formula injection for report/record/issue exports; treat exported
  data as sensitive.
* No built-in malware scanning, WAF or DDoS protection; none is expected on an internal
  network, but add them if exposure changes.
