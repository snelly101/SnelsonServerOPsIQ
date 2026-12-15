# Assets integration (`asset_register`)

The organisation's asset list, **uploaded as an Excel workbook**. The asset system has no API, so
there is nothing to connect to: an administrator exports the list and uploads it, and the rows
read from the file take the place of a collection. This connector never contacts another system.

Status: built against, and run on, a real export of the asset list (sheet `Assets`, columns
*Name, Type, Sub type, With, Job title, Location, Status, Compliance*).

## Setting it up

1. Administration → Integrations → **Add integration** → *Assets*. There are no credentials.
2. On the integration's page, choose the exported `.xlsx` file and select **Upload and apply**.
3. Upload a new export whenever you want S.A.M. to work from up-to-date information.

API: `POST /api/integrations/{id}/uploads` (multipart form, field `file`; needs
`integrations.write`), `GET /api/integrations/{id}/uploads` (history - details only, never rows).

## What is read, and what is kept

| Column | Required | Kept as |
|---|---|---|
| Name | yes | the asset's identity: for Apple devices the serial number, for other computers the computer name |
| Type | yes | `type` (Apple, Dell, SIM, Server, ...) |
| Sub type | no | `sub_type` (the model) |
| Location | no | `location`, its top level (`location_group`: the text before "›") and `stock_state` |
| Status | no | `status`; also decides `stock_state` where the location does not |
| Compliance | no | `compliance` |
| With | no | **only whether the asset is with someone** (`assigned`). The name is not kept unless `keep_assigned_person` is switched on |
| Job title, anything else | no | not kept |

* The heading row is found automatically (within the first 25 rows of the first sheet that has
  both a *Name* and a *Type* column); headings are matched whatever their case and spacing.
* **The workbook itself is not stored** - only the rows above, and only for the latest upload.
  Earlier uploads keep their details (file name, who, when, how many rows) as history.
* A row with no name, or a second row with the same name, is not used: it is listed on the run
  under *Recent runs* and the run is marked incomplete. Nothing is dropped silently.
* A file that cannot be read, has no *Name*/*Type* heading row, or holds no usable rows is
  refused with the reason and **changes nothing**. Limits: 25 MB, 200,000 rows.
* An asset that is no longer in a newer upload is flagged as gone (not deleted), exactly as for
  a collection from an API.

`stock_state` is `in_store` or `in_transit` when the Location says so ("Harrison House In
Store", "In Transit Prospect House") or, where it does not, when the Status is *In Store* or
*In Transit*. In use, disposed and comms-room assets are neither.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `expect_new_file_every_days` | 7 | After this the asset list is reported as stale - on its screens and in Daily Assurance. The list has no schedule; its age is the age of the latest file |
| `compare_excluded_types` | `SIM`, `eSIM`, `Server` | Values of *Type* left out of the comparison with Entra ID and Intune |
| `compare_exclude_with_location` | on | Leave assets that have a Location out of that comparison |
| `keep_assigned_person` | off | Keep the name in the *With* column (applies from the next upload) |

## Screens (Modern Workplace → Asset List)

**Entra ID & Intune match** - one row per device that is not in all three of the asset list,
Entra ID and Intune, with a dot for each: green (present), red (missing), hollow grey (not
known). A device found in all three is not listed.

* An asset is matched by its Name. A device from Intune is looked up by its **serial number**
  first (Apple assets are named by serial number) and by its **name** second. Entra ID holds no
  serial numbers, so a device there is tied to its Intune entry by the Entra device ID, and
  failing that matched to an asset by name.
* Assets of an excluded type and assets with a Location are not compared - and neither is what
  matches them in Entra ID or Intune.
* A source that has never been read, or is not connected, shows "not known" for every device:
  it is never shown as present and its absence is never asserted. Without the asset list or
  without Intune nothing is compared at all (Apple assets can only be matched through the serial
  numbers Intune holds). A stale or incomplete source is still compared, with a warning.

A device can be **exempted from the comparison until a date** (`policies.write`): tick it, choose
*Exempt until…*, give the end date (a year ahead at most) and a reason. It is then left out, counted
under the table, listed with *Show exempt* - who exempted it, why, until when, and a button to end it
early - and compared again by itself once the date has passed. An exclusion made under Thresholds &
Policies that covers the device as a whole (retired, test system, ...) leaves it out here too. Every
exemption is also on the *Exemptions* page.

**In store & in transit** - assets whose `stock_state` is set, counted by type (and sub type)
against the top level of their location, with totals both ways. Select a number to list the
assets behind it; both the table and the list can be exported.

**All assets** - every row of the latest upload.

API: `GET /api/asset-register/comparison`, `/api/asset-register/stock`,
`/api/asset-register/stock/items`.

## Limitations

* The list is only as current as the latest upload.
* An Apple device that is in Entra ID but not in Intune cannot be matched to its asset (Entra ID
  has no serial number, and its name there is whatever the user called it): it is listed as
  missing from the asset list and from Intune.
* There are no checks or issues for this integration: it feeds the screens above.
* Only `.xlsx` workbooks are read (not `.xls` or `.csv`).
