# Integration configuration guides

Every integration is read-only and supports multiple independently configured instances.
**None of the connectors has been validated against a live system yet** - follow the guide,
run *Test connection*, and compare the first collections with the source platform before
relying on the results. Capability detail: [../capability-matrix.md](../capability-matrix.md).

| Integration | Type key | Guide |
|---|---|---|
| VMware vCenter | `vmware_vcenter` | [vmware.md](vmware.md) |
| Veeam Backup & Replication | `veeam_vbr` | [veeam.md](veeam.md) |
| NinjaOne | `ninjaone` | [ninjaone.md](ninjaone.md) |
| Microsoft Intune | `microsoft_intune` | [intune.md](intune.md) |
| Microsoft Entra ID | `microsoft_entra` | [entra.md](entra.md) |
| Microsoft 365 | `microsoft_365` | [m365.md](m365.md) |
| Trend Vision One | `trend_vision_one` | [trend-vision-one.md](trend-vision-one.md) |
| Tintri Global Center | `tintri_tgc` | [tintri.md](tintri.md) |
| WatchGuard Cloud | `watchguard_cloud` | [watchguard.md](watchguard.md) |
| Fortinet FortiGate | `fortinet_fortigate` | [fortinet.md](fortinet.md) |
| Assets (uploaded asset list - no API) | `asset_register` | [assets.md](assets.md) |

Each guide lists the exact least-privilege account, role or API permissions required, the
instance settings, limitations and what could not be verified. The Microsoft collection app
registrations are separate from the sign-in app registration
([../entra-app-registration.md](../entra-app-registration.md)).

Writing a new connector: [../integration-development.md](../integration-development.md).

## Adding an instance (common procedure)

Administrator role required. UI: Administration → Integrations. API equivalents in brackets.

1. **Prepare the account** in the source platform exactly as the guide describes (read-only).
2. **Network**: the worker must reach the system over HTTPS; internal addresses must be inside
   `OPSIQ_OUTBOUND_ALLOW_CIDRS`; internal certificates must chain to a CA in
   `deploy/certs/ca-bundle.pem`.
3. **Create the instance** (`POST /api/integrations`): choose the type, give it a unique name,
   fill in the configuration fields and the secret fields. Secrets are encrypted on save and
   cannot be read back.
4. **Test connection** (`POST /api/integrations/{id}/test`, then poll the job). The result
   reports connectivity, authentication, permissions, product version where available, any
   missing permissions, and refreshes the instance's capability list. It runs on a worker.
5. **Review schedules.** One schedule per data category is created automatically (default
   every 15 minutes; some categories ship with longer defaults). Adjust the interval, the
   full-reconciliation period, or disable categories you do not need
   (`PATCH /api/schedules/{id}`).
6. **Collect now** (`POST /api/integrations/{id}/collect`) and check the runs list and Daily
   Assurance.
7. **Review the Check Library** entries for the type: thresholds shipped are starting
   examples. Add policies, exclusions and maintenance windows as needed.

### Instance settings

| Setting | Default | Effect |
|---|---|---|
| Enabled | on | Disabled instances are not scheduled. Their data ages to stale; their issues are **not** resolved |
| Timeout (s) | 300 | Overall limit for one category collection (10–3600) |
| Stale after (min) | 60 | Assurance marks a category *Stale* when its last usable collection is older than this. Set it comfortably above the longest category interval |
| Max concurrency | 4 | Parallel requests to this system |
| Expected counts | none | Optional administrator expectation per category, e.g. `{"devices": 2125}`. A mismatch raises an assurance exception. It is labelled *configured* and never counts as independent verification |
| Count change tolerance % | 20 | A larger change in record count between full collections raises an assurance exception and an inventory-change notification event |
| `verify_tls` | true | Only disable temporarily; it is flagged on every run |
| `ca_bundle_path` | global bundle | Per-instance CA bundle path inside the container |

Check freshness is separate: each check definition has its own `freshness_minutes` (default
60) after which its result becomes *Stale*.

### Rotating credentials, disabling, deleting

* Rotate: [../credential-rotation.md](../credential-rotation.md).
* Disable: collection stops; history, assets and issues remain.
* Delete: soft delete - credentials are destroyed, the instance is hidden and renamed, history
  is kept, issues are not resolved.
