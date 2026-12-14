"""Assets: the organisation's asset list, uploaded as an Excel workbook.

The asset system has no API. An administrator exports its list and uploads the workbook; the rows read
from it take the place of a collection. This connector never contacts another system: there is nothing
to sign in to and nothing is ever sent anywhere.

What is kept from the workbook: Name, Type, Sub type, Location, Status and Compliance, and *whether* the
asset is with someone. Who it is with ("With") is personal data and is left out unless the instance
setting ``keep_assigned_person`` is switched on; job titles are never kept. The workbook itself is not
stored.

Identity. An asset is known by its Name. For Apple devices the Name is the device's serial number; for
other computers it is the computer name. The comparison with Microsoft Entra ID and Intune therefore
looks a device up by its serial number first and by its name second (see ``app.engines.asset_register``).
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime
from typing import Any

from pydantic import Field, field_validator

from app.integrations.base import (
    BaseConfig,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    ConnectionTestResult,
    Connector,
    NoUpload,
    ParsedUpload,
    Record,
    RecordIssue,
    UploadRejected,
    register,
)

TYPE_KEY = "asset_register"
CATEGORY = "assets"
MAX_UNCOMPRESSED_BYTES = 300 * 1024 * 1024  # a workbook is a zip: refuse one that unpacks to more than this
MAX_ROWS = 200_000
HEADER_SEARCH_ROWS = 25  # the heading row is looked for this far down a sheet
LOCATION_SEPARATOR = "›"  # "Prospect House In Store › Store Room"

# our field -> headings accepted, compared without letter case, spaces, hyphens or underscores
COLUMNS: dict[str, tuple[str, ...]] = {
    "name": ("name", "assetname", "asset", "assettag"),
    "type": ("type", "assettype"),
    "sub_type": ("subtype", "model"),
    "assigned_to": ("with", "assignedto"),
    "location": ("location",),
    "status": ("status",),
    "compliance": ("compliance",),
}
REQUIRED = ("name", "type")
HEADING_LABEL = {"name": "Name", "type": "Type", "sub_type": "Sub type", "assigned_to": "With", "location": "Location",
                 "status": "Status", "compliance": "Compliance"}


def asset_key(name: str) -> str:
    """How an asset's name is compared: letter case and spacing do not make two assets."""
    return re.sub(r"\s+", " ", name).strip().upper()


def location_group(location: str | None) -> str | None:
    """The top level of a location: 'Prospect House In Store › Store Room' -> 'Prospect House In Store'."""
    if not location:
        return None
    return location.split(LOCATION_SEPARATOR)[0].strip() or None


def stock_state(location: str | None, status: str | None) -> str | None:
    """Is the asset in store or in transit? The location says so ('Harrison House In Store', 'In Transit
    Prospect House'); where it does not, the Status column may. Anything else - in use, disposed, in a
    comms room - is neither."""
    where = (location or "").lower()
    if "in transit" in where:
        return "in_transit"
    if "in store" in where:
        return "in_store"
    state = re.sub(r"\s+", " ", (status or "").strip().lower())
    return {"in transit": "in_transit", "in store": "in_store"}.get(state)


def _heading(v: Any) -> str:
    return re.sub(r"[\s\-_]+", "", str(v)).lower() if v is not None else ""


def _text(v: Any) -> str | None:
    """A cell as text. Excel hands back numbers for cells that look like numbers (a SIM's number)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float):
        v = int(v) if v.is_integer() else v
    if isinstance(v, datetime | date):
        return v.isoformat()
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


def _read_sheet(ws: Any, keep_person: bool) -> ParsedUpload | list[str]:
    """The sheet's rows - or, when it has no usable heading row, the headings that were seen instead."""
    index: dict[str, int] = {}
    headings: list[str] = []
    rows: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    data_rows = 0
    found = False
    for n, cells in enumerate(ws.iter_rows(values_only=True), start=1):
        if not found:
            if n > HEADER_SEARCH_ROWS:
                break
            here = [str(c).strip() for c in cells if c not in (None, "")]
            mapping: dict[str, int] = {}
            for i, c in enumerate(cells):
                for field, accepted in COLUMNS.items():
                    if field not in mapping and _heading(c) in accepted:
                        mapping[field] = i
            if all(f in mapping for f in REQUIRED):
                index, headings, found = mapping, here, True
            elif here and not headings:
                headings = here
            continue
        if not any(c not in (None, "") and str(c).strip() for c in cells):
            continue
        data_rows += 1
        if data_rows > MAX_ROWS:
            raise UploadRejected(f"The sheet has more than {MAX_ROWS:,} rows, which is more than an asset list is "
                                 "expected to hold. Nothing was changed.")

        got = {f: _text(cells[i]) if i < len(cells) else None for f, i in index.items()}
        name, person = got.get("name"), got.get("assigned_to")
        row: dict[str, Any] = {"name": name, "type": got.get("type"), "sub_type": got.get("sub_type"),
                               "location": got.get("location"), "status": got.get("status"),
                               "compliance": got.get("compliance"), "assigned": bool(person), "sheet_row": n}
        if keep_person and person:
            row["assigned_to"] = person
        if not name:
            row["problem"] = "no name in the Name column"
        elif asset_key(name) in seen:
            row["problem"] = f"same name as row {seen[asset_key(name)]}"
        else:
            seen[asset_key(name)] = n
        rows.append(row)
    if not found:
        return headings
    warnings: list[str] = []
    for field in ("location", "sub_type", "status", "compliance"):
        if field not in index:
            warnings.append(f"The sheet has no '{HEADING_LABEL[field]}' column"
                            + (": nothing can be shown as in store or in transit, and no asset is left out of the "
                               "comparison for having a location." if field == "location" else "."))
    unused = [h for h in headings if not any(_heading(h) in accepted for accepted in COLUMNS.values())]
    if unused:
        warnings.append("Columns not used and not kept: " + ", ".join(unused) + ".")
    if "assigned_to" in index and not keep_person:
        warnings.append("The 'With' column was read only to tell whether each asset is with someone. The names are not "
                        "kept (integration setting 'keep assigned person').")
    return ParsedUpload(rows=rows, columns=headings, data_rows=data_rows, warnings=warnings)


def read_workbook(content: bytes, keep_person: bool = False) -> ParsedUpload:
    """Read the asset list from an .xlsx workbook: the first sheet with a 'Name' and a 'Type' column."""
    import openpyxl

    if not zipfile.is_zipfile(io.BytesIO(content)):
        raise UploadRejected("This is not an Excel workbook. Export the asset list as an .xlsx file and upload that.")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            members = z.infolist()
            if len(members) > 5000 or sum(m.file_size for m in members) > MAX_UNCOMPRESSED_BYTES:
                raise UploadRejected("The workbook is too large to read safely. Nothing was changed.")
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except UploadRejected:
        raise
    except Exception as e:  # noqa: BLE001 - whatever is wrong with the file, the answer is the same
        raise UploadRejected("The file could not be read as an Excel workbook (.xlsx). Nothing was changed.") from e
    try:
        seen: list[str] = []
        for ws in wb.worksheets:
            found = _read_sheet(ws, keep_person)
            if isinstance(found, ParsedUpload):
                return found
            seen.append(f"'{ws.title}': {', '.join(found[:12]) if found else 'empty'}")
        raise UploadRejected("No sheet has both a 'Name' and a 'Type' column in its heading row, so the asset list "
                             "cannot be read. Headings found - " + "; ".join(seen[:5]) + ". Nothing was changed.")
    finally:
        wb.close()


class AssetRegisterConfig(BaseConfig):
    expect_new_file_every_days: int = Field(
        7, ge=1, le=365, description="A new file is expected at least this often. After that the asset list is reported "
                                     "as stale, on its screens and in Daily Assurance.")
    compare_excluded_types: list[str] = Field(
        default=["SIM", "eSIM", "Server"],
        description="Values of the Type column left out of the comparison with Entra ID and Intune.")
    compare_exclude_with_location: bool = Field(
        True, description="Leave assets that have a Location (in store, in transit, disposed, a comms room) out of the "
                          "comparison with Entra ID and Intune.")
    keep_assigned_person: bool = Field(
        False, description="Keep the name in the 'With' column. Off: only whether an asset is with someone is kept.")

    @field_validator("compare_excluded_types")
    @classmethod
    def _types(cls, v: list[str]) -> list[str]:
        out = sorted({re.sub(r"\s+", " ", w).strip() for w in v if isinstance(w, str) and w.strip()}, key=str.lower)
        if len(out) > 50 or any(len(w) > 64 for w in out):
            raise ValueError("compare_excluded_types: at most 50 values of at most 64 characters")
        return out


@register
class AssetRegisterConnector(Connector):
    type_key = TYPE_KEY
    display_name = "Assets"
    vendor = "Asset list (file upload)"
    description = ("The organisation's asset list, uploaded as an Excel workbook. Compared with Microsoft Entra ID and "
                   "Intune, and summarised for what is in store or in transit.")
    nav_group = "workplace"
    config_model = AssetRegisterConfig
    secret_fields = ()
    hidden_config_fields = ("verify_tls", "ca_bundle_path")
    categories = (
        # the interval is not a schedule (an uploaded category has none); see expect_new_file_every_days
        CategorySpec(CATEGORY, "Asset list", kinds=("asset",), default_interval_minutes=10080, uploaded=True,
                     capability_key="assets.list"),
    )
    capability_matrix = (
        Capability("assets.list", "Asset list from an uploaded workbook", CapabilityStatus.SUPPORTED,
                   "Read from the .xlsx file an administrator uploads. The list is only as current as the latest "
                   "upload; its age is shown wherever it is used."),
        Capability("assets.api", "Automatic collection from the asset system", CapabilityStatus.UNSUPPORTED,
                   "The asset system offers no API."),
    )
    default_checks = ()
    docs_verified = ("Built against the asset system's Excel export (sheet 'Assets': Name, Type, Sub type, With, "
                     "Job title, Location, Status, Compliance).")
    live_validated = True  # read from a real export of the asset list

    async def authenticate(self) -> None:
        return None  # nothing to sign in to

    async def test_connection(self) -> ConnectionTestResult:
        return ConnectionTestResult(connection_ok=True, auth_ok=None, permissions_ok=None,
                                    message="There is no system to connect to: this integration reads the workbook "
                                            "you upload on its page.")

    @classmethod
    def parse_upload(cls, category: str, filename: str, content: bytes, config: BaseConfig) -> ParsedUpload:
        if category != CATEGORY:
            raise UploadRejected(f"Unknown category '{category}' for {cls.display_name}.")
        if filename.lower().endswith(".xls"):
            raise UploadRejected("Old-format .xls workbooks cannot be read. Save or export the list as .xlsx.")
        return read_workbook(content, keep_person=bool(getattr(config, "keep_assigned_person", False)))

    @classmethod
    def upload_stale_after_minutes(cls, category: str, config: dict[str, Any]) -> int | None:
        try:
            days = int(config.get("expect_new_file_every_days") or 7)
        except (TypeError, ValueError):
            days = 7
        return max(days, 1) * 1440

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        if category != CATEGORY:
            raise CapabilityUnsupported(f"Unknown category '{category}' for {self.display_name}")
        up = self.upload
        if up is None:
            raise NoUpload("No asset list has been uploaded yet. Upload the workbook on this integration's page.")
        res = CategoryResult(source_reported_count=up.data_rows)
        for row in up.rows:
            name = row.get("name")
            if row.get("problem") or not name:
                res.rejected.append(RecordIssue(ref=str(name or f"row {row.get('sheet_row')}"),
                                                reason=f"row {row.get('sheet_row')}: {row.get('problem') or 'no name'}"))
                continue
            location = row.get("location")
            attrs: dict[str, Any] = {
                "type": row.get("type"),
                "sub_type": row.get("sub_type"),
                "location": location,
                "location_group": location_group(location),
                "stock_state": stock_state(location, row.get("status")),
                "status": row.get("status"),
                "compliance": row.get("compliance"),
                "assigned": bool(row.get("assigned")),
            }
            if row.get("assigned_to"):
                attrs["assigned_to"] = row["assigned_to"]
            # no asset type and no identifiers: the list is compared with other platforms by its own
            # screen, and its rows do not become canonical assets of their own
            res.records.append(Record(kind="asset", source_id=asset_key(name), name=name, asset_type=None,
                                      identifiers={}, attributes=attrs))
        return res
