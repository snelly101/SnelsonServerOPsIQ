# API

All endpoints are under `/api` and return JSON (CSV/PDF where stated). The machine-readable
contract is [openapi.json](openapi.json) (also served at `/api/openapi.json`). An interactive
viewer is served at `/api/docs` in development only: it loads its assets from a public CDN, which
the production Content Security Policy forbids, so it is disabled when `OPSIQ_ENVIRONMENT=production`.
Use the JSON with your own tooling there. Regenerate the committed file
after API changes (see [development.md](development.md)).

## Authentication model

The API is designed for the S.A.M. web application: cookie session established by Entra ID
sign-in. There are no API keys or bearer tokens, so unattended API clients are not supported
at present.

1. `GET /api/auth/login?next=/…` → redirect to Microsoft; callback sets the session cookie.
   Where they are switched on, `POST /api/auth/local-login` (`email`, `password`) and
   `POST /api/auth/ad-login` (`username`, `password` - an Active Directory account in a mapped
   group) set the same cookie and return `csrf_token`. Both answer 404 when switched off and
   401 with one uniform message for every refusal; `ad-login` answers 503 when no domain
   controller could be reached and verified.
2. `GET /api/auth/me` → user, role, permissions and `csrf_token`.
3. Send `X-CSRF-Token: <csrf_token>` on every non-GET request.

`401` = not signed in / session expired; `403` = role lacks the permission or CSRF token
missing; `422` = validation or business-rule failure with a `detail` message; `429` = rate
limited. Every response carries `X-Request-ID`.

## List conventions (`backend/app/api/common.py`)

* **Pagination:** `page` (from 1), `page_size` (1–500, default 50). Response:
  `{"items": [...], "total": n, "page": p, "page_size": s}`.
* **Sorting:** `sort=-severity,title` - comma-separated, `-` for descending, up to five keys.
  Sortable keys are fixed per endpoint; an unknown key returns 400. On records and assets,
  `attr.<path>` sorts on a JSON attribute, e.g. `sort=-attr.free_pct` (text ordering).
* **Search:** `q=` is a case-insensitive substring match (wildcards are escaped).
* **Multiple values:** comma-separated in one parameter (`severity=critical,warning`).
* **Export:** `format=csv` on `/api/records`, `/api/issues`, `/api/assets` (up to 50,000 rows,
  current filters applied).

### Attribute filters on `/api/records`

Any normalised attribute can be filtered with `f.<path>` (dotted path, letters/digits/
underscore only; anything else returns 400):

| Form | Meaning |
|---|---|
| `f.compliance_state=noncompliant` | equals (case-insensitive); `a\|b` for any of |
| `f.power_state__ne=poweredOn` | not equal (includes records without the attribute) |
| `f.os_name__contains=server` | substring |
| `f.free_pct__lt=10` (`__gt`, `__gte`, `__lte`) | numeric comparison |
| `f.serial_number__null=true` | attribute absent (`false` = present) |

Other record parameters: `integration_type`, `instance_id`, `kind`, `category`, `asset_type`,
`presence=present|missing|all`, `unlinked=true`.

## Endpoint map

| Area | Endpoints |
|---|---|
| Auth and preferences | `/auth/config`, `/auth/login`, `/auth/callback`, `/auth/local-login`, `/auth/ad-login`, `/auth/change-password`, `/auth/logout`, `/auth/me`, `/me/preferences`, `/views` |
| Metadata | `/meta` (integration types, config schemas, categories, anchors, enumerations) |
| Dashboard | `/dashboard/summary`, `/dashboard/trends`, `/timeline`, `/search` |
| Integrations | `/integrations` (CRUD), `/integrations/{id}/credentials`, `/test`, `/collect`, `/integrations/test-jobs/{job}`, `/schedules/{id}`, `/capability-matrix` |
| Collection runs | `/runs`, `/runs/{id}` |
| Source records | `/records`, `/records/facets`, `/records/breakdown`, `/records/{id}`, `/metrics` |
| Check library | `/checks` (list, create), `/checks/{id}` (get, patch), `/checks/{id}/policies`, `/checks/{id}/history` |
| Daily checks and review | `/daily/checks?day=`, `/daily/review/start`, `/daily/review/complete`, `/daily/reviews` |
| Assurance | `/assurance`, `/assurance/{id}`, `/assurance/history` |
| Issues | `/issues`, `/issues/{id}`, `/issues/{id}/actions`, `/issues/bulk`, `/issues/{id}/tickets/{ticket}`, `/tickets` |
| Reports | `/reports`, `/reports/generate`, `/reports/{id}`, `/reports/{id}/pdf`, `/reports/{id}/csv`, `/reports/{id}/corrections`, `/report-schedules` |
| Assets and correlation | `/assets`, `/assets/coverage`, `/assets/duplicates`, `/assets/{id}`, `/assets/{id}/merge`, `/records/{id}/link`, `/split`, `/match-exclusion`, `/correlation/decisions` (+ `confirm`, `reject`, `revert`), `/correlation/rules`, `/correlation/dry-run`, `/correlation/apply`, `/correlation/precedence`, `/inventory/changes` |
| Security screens | `/security/trend-agents`, `/security/trend-components`, `/security/trend-vulnerabilities/by-device` (one row per device with a high-risk CVE, for a device class), `/security/trend-vulnerabilities` (one row per CVE), `/security/trend-vulnerabilities/devices` (one row per device and CVE; `record_id=` for one device, `cve_id=` for one CVE) |
| Collection status | `/integrations/{id}/collection-status?category=` (last collected, collecting now, next due - for a *Run now* button), `PATCH /schedules/{id}` with `daily_at` (`"HH:MM"` = once a day at that time, `""` = back to an interval) |
| Asset list | `/integrations/{id}/uploads` (POST a workbook for an integration with no API; GET its upload history), `/asset-register/comparison` (devices not in all three of the asset list, Entra ID and Intune), `/asset-register/stock` (in store and in transit, by type against place), `/asset-register/stock/items` |
| Notifications | `/notifications/channels` (+ `/test`), `/notifications/rules`, `/notifications/deliveries` |
| Maintenance and exclusions | `/maintenance-windows`, `/exclusions`, `/exemptions` (GET: every exemption in one list - `covers=device` for those that name one device, `status=active|ending|past`, `exempt_from=` one of `summary.exempt_from_options` (what the listed exemptions are exempt from, with a count each) - with what each covers in words; POST: exempt specific devices from a check or list until a date, at most a year ahead) |
| Administration | `/users`, `/role-mappings`, `/retention`, `/settings`, `/app-health` |
| Audit | `/audit`, `/audit/verify` |

Unauthenticated: `/healthz`, `/readyz` (outside `/api`), `/api/auth/config`, `/api/auth/login`,
`/api/auth/callback`, and the sign-in requests `/api/auth/local-login` and `/api/auth/ad-login`.

## Behaviours worth knowing

* Issue actions are one endpoint with an `action` field: `acknowledge`, `assign`, `workflow`,
  `note`, `ticket`, `accept_risk`, `revoke_risk`, `resolve`. `resolve` and `accept_risk` are not
  available in bulk.
* `/issues?state=active` (default) means not resolved, i.e. open **and** unknown.
* `/daily/checks` returns live states for today and the frozen report snapshot for past days;
  past days are never recomputed.
* Test connection and Collect now are asynchronous (queued to workers); poll the test job or
  the runs list.
* Integration responses never include secrets, only `secrets_fields`.
* `PUT /settings/{key}` changes only the values it names; the rest of the stored setting is kept. A value of
  the wrong type or an unknown name is refused with 400 and nothing is saved. An entered latest version is
  cleared by sending an empty string for it.
* Deleting an integration or ending an exclusion is a soft operation; history is kept.
