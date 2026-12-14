# Integration developer guide

A connector is one Python module in `backend/app/integrations/connectors/` containing a
`Connector` subclass decorated with `@register`. It is discovered automatically; no core or
frontend change is needed. Start from `connectors/_template.py`.

Read `backend/app/integrations/base.py` first - it is the contract.

## Responsibilities

A connector **only reads from the vendor platform and normalises**. It does not touch the
database, decide health, create issues or correlate assets. Those are done by the engines
from the `Record`s it returns and from the declarative checks it ships.

| Method | Purpose |
|---|---|
| `allowed_hosts()` | hostnames derived from instance config; everything else is blocked (SSRF guard) |
| `authenticate()` | get a token/session; raise `AuthenticationFailed` / `ConnectionFailed` |
| `test_connection()` | connectivity, auth and permission probe; returns `ConnectionTestResult`, lists missing permissions |
| `discover_capabilities()` | per-instance capability matrix (version / licence dependent) |
| `collect(category, cursor, full)` | returns a `CategoryResult` for one category |
| `close()` | log out / release sessions |

## Hard rules

1. **Read-only.** `self.http.get(...)` only. `self.http.post_query(...)` is permitted solely
   for token endpoints and vendor *query/search* endpoints, each of which must be listed
   (regex on URL path) in `readonly_post_paths`. Anything else raises.
2. **Never fabricate or swallow.** Let typed errors propagate (the engine records them and
   retries). An item that cannot be normalised goes into `result.rejected` with a reason;
   an item deliberately not collected goes into `result.skipped` with a reason.
3. **Pagination honesty.** Follow the vendor pagination to the end. If you stop early for any
   reason set `pagination_complete=False`. Set `source_reported_count` only when the API gives
   an authoritative total independent of the page contents.
4. **Unsupported != healthy.** If the product version, licence or API cannot provide a
   category, raise `CapabilityUnsupported` from `collect` and report it in
   `discover_capabilities`. Do not return an empty result.
5. **No secrets in records, logs, exceptions or attributes.** Do not collect passwords,
   secret values, tokens or unnecessary personal data.
6. **Identifiers are typed.** Only put a value under an anchor from `ANCHORS` if it truly is
   that identifier. Omit empty/placeholder values (`""`, `"To be filled by O.E.M."`,
   `"Default string"`, all-zero UUIDs/MACs, ...).
7. All HTTP goes through `self.http` (retry, backoff, jitter, rate-limit handling, concurrency
   limit, request statistics, TLS/CA handling are provided there - do not re-implement). If a
   vendor SDK that cannot use `self.http` is unavoidable (e.g. pyVmomi/SOAP), call
   `app.integrations.http.check_destination(host, set(self.allowed_hosts()))` before
   connecting, run blocking calls in `asyncio.to_thread`, honour `verify_tls`/CA bundle, and
   map SDK exceptions to the typed errors.

## Record conventions

* `kind` - singular snake_case noun, unique within the connector (`vm`, `esxi_host`,
  `backup_job`, `managed_device`, `alert`).
* `source_id` - the vendor's stable id for that object *within this instance*.
* `asset_type` - set only on inventory records that represent a device/system
  (one of `app.models.ASSET_TYPES`); these participate in the unified inventory.
* `attributes` - flat-ish snake_case JSON. Conventions:
  * timestamps: ISO-8601 UTC strings (`2026-01-31T09:15:00Z`), names end in `_at`
  * percentages: 0-100 floats, names end in `_pct`; sizes in bytes, names end in `_bytes`
  * booleans are real booleans; enums keep the vendor's value (documented in the connector)
  * a value the source does not expose is `None`/absent - never a guessed default
* `relationships` - `(relation, to_kind, to_source_id)` within the same instance, e.g.
  `("runs_on", "esxi_host", "host-12")`, `("member_of", "cluster", "domain-c7")`.
* Vendor alerts/alarms/incidents are records too (`kind="alert"` etc.) with `severity` and
  `status` attributes; they surface as *native* issues via a `state` check with
  `"origin": "native"` and `"resolve_on_absent": true`.
* `metrics` - numeric time-series worth trending (utilisation, capacity, latency).

## Shipping default checks

Each connector exposes `default_checks: ClassVar[tuple[dict, ...]]`. These are seeded into the
Check Library as editable, versioned definitions (admins can change thresholds, scope,
enablement). Format:

```python
{
  "key": "vmware.datastore.free_space",        # globally unique, <type>.<object>.<what>
  "name": "Datastore free space",
  "description": "...",
  "group_label": "Storage",                    # grouping on the Daily Checks page
  "category": "datastores",                    # CategorySpec.key that supplies the records
  "record_kind": "datastore",
  "capability_key": "storage.capacity",        # optional: check is n/a when capability unsupported
  "evaluator": "threshold",
  "spec": {
    "field": "free_pct",                       # dotted path into attributes
    "value_type": "number",                    # number | age_minutes | age_days | days_until | version
    "operator": "lt",                          # lt | lte | gt | gte  (value <op> threshold => breach)
    "unit": "%",
    "missing": "unknown",                      # unknown | not_applicable when the field is absent
    "title": "Datastore {name} has {value}% free"   # optional issue title template
  },
  "warning": 20, "critical": 10,               # either may be None
  "applicability": [{"field": "accessible", "op": "eq", "value": True}],
  "freshness_minutes": 60,
  "remediation": "..."
}
```

`value_type` semantics: `age_minutes`/`age_days` = now − timestamp field; `days_until` =
timestamp field − now (use operator `lt`); `version` compares dotted versions.

State evaluator (enum / boolean fields):

```python
{"evaluator": "state",
 "spec": {"field": "connection_state", "healthy": ["connected"], "warning": ["maintenance"],
          "critical": ["disconnected", "notResponding"], "missing": "unknown",
          "origin": "native", "resolve_on_absent": True},   # last two only for vendor alert kinds
 "warning": None, "critical": None}
```
A value in none of the lists evaluates to **unknown** (never healthy).

Applicability ops: `eq, ne, in, not_in, exists, not_exists, contains, gt, gte, lt, lte`.

Cross-platform coverage checks (e.g. "VM without backup", "device without Trend agent") are
defined centrally in `app/engines/coverage_defaults.py`, not in connectors.

Thresholds shipped are *starting examples*; keep them conservative and do not equate
"an update is available" with a fault.

**Categories filled by a file upload.** For a source with no API, declare the category with
`uploaded=True` and implement `parse_upload` (file bytes -> the rows to keep; raise `UploadRejected`
with a message for the person uploading). `collect` then builds its records from `self.upload`, which
the engine sets to the latest upload. Such a category is never scheduled and "Collect now" does not
apply: a run happens only when a file arrives (`POST /api/integrations/{id}/uploads`), so the age of
its data is the age of the file - return the allowed age from `upload_stale_after_minutes`. Keep only
what the product needs: the file itself is never stored. See `connectors/asset_register.py`.

**Categories read in rounds.** A category that costs one request per object and cannot finish in one
run (Trend's *Component versions*) reads a part each time and keeps its place in the cursor. Declare it
with `works_in_rounds=True` on its `CategorySpec`: the cursor is then handed back on every run and no
run is treated as a full collection. Without it the engine treats the cursor as an "everything since"
marker and withholds it whenever a full run is due - which, for a category that never completes a full
run, is always. Test such a category through `run_collection`, not only by calling the connector.
When a round has not reached everything, set `more=True` on its `CategoryResult`: the worker then runs
the next round straight away, so one scheduled or manual run reads the whole estate (the connector must
know where its pass began - keep that in the cursor - and must not ask for more after a round that read
nothing, or the rounds would chase each other; the worker stops after 25 in any case).

**Collected once a day.** `default_daily_at="10:00"` on a `CategorySpec` collects the category once a
day at that time (the application's timezone, daylight saving included) instead of every so many
minutes; an administrator can change or clear the time per schedule. `GET
/api/integrations/{id}/collection-status?category=` says when a category was last collected, whether it
is being collected now and when it is next due - the screens of such a category show that beside a
*Run now* button (`pages/domain/CollectionNote.tsx`).

**Changing a shipped check.** A definition that is already installed is only updated when its
`"revision"` number is raised. Name, description and remediation always follow the new revision.
The spec and conditions follow it too unless an administrator has changed what the check tests -
decided from the check's version history, so adding a policy or switching the check off does not
count as an edit. An edited check keeps the administrator's definition and receives only what the
new revision marks as needed for correctness:

* `"ensure_conditions"` - applicability conditions added unless they already have one on that field;
* `"ensure_spec"` - spec fields set where they are absent or still hold an earlier built-in value
  (list those under `"superseded_spec"`), and left alone where the administrator set their own.

Rehearse the change on a database built by the previous release before shipping it: a freshly
seeded test database never exercises this path.

## Testing

Tests live in `backend/tests/connectors/test_<type>.py` and use `httpx.MockTransport`:

```python
client = GuardedClient({"vc.corp.example"}, transport=httpx.MockTransport(handler), skip_dns_check=True,
                       readonly_post_paths=MyConnector.readonly_post_paths)
conn = MyConnector(MyConnector.config_model(...), {"password": "x"}, client)
```
Cover at least: auth failure, pagination across pages, 429 handling, permission error,
malformed item -> rejected, normalisation of every kind, and that every `default_checks`
entry references a real category/kind/attribute.

Fixture payloads must be shaped per the vendor documentation and clearly synthetic
(`example`/`test` names). Set `docs_verified` to the exact documentation + product versions
checked. `live_validated` stays `False` until the connector has run against a real system.
