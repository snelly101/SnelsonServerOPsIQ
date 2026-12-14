"""Integration developer interface.

Every connector subclasses :class:`Connector` and is registered with
``@register``. The collection engine (``app.engines.collection``) drives it; a connector
never touches the database and never decides health - it only *reads* from the vendor
platform and returns normalised :class:`Record` objects plus honest collection statistics.

Rules connectors must follow (enforced where possible by the engine / HTTP client):

* READ-ONLY. Use ``self.http.get``. ``self.http.post_query`` exists only for vendor
  endpoints that are queries or token requests and must be declared in
  ``readonly_post_paths``.
* Never swallow errors. Raise the typed errors below, or return rejected/skipped records
  with a reason. Never return an empty result to "paper over" a failure.
* Report ``pagination_complete=False`` if you stopped before the source said you were done.
* Report ``source_reported_count`` only if the vendor API returns an authoritative total
  that is independent of the page contents (e.g. ``@odata.count``, ``total`` field).
* A capability that the API/licence cannot provide must be reported via
  ``discover_capabilities`` as unsupported/licence_required - never as healthy data.
"""
from __future__ import annotations

import abc
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import BaseModel, model_validator


# ----------------------------------------------------------------------------- errors
class IntegrationError(Exception):
    """Base class. ``error_class`` is persisted on the collection run."""

    error_class = "integration_error"
    retryable = False


class ConnectionFailed(IntegrationError):
    error_class = "connection_failed"
    retryable = True


class CollectionTimeout(IntegrationError):
    error_class = "timeout"
    retryable = True


class AuthenticationFailed(IntegrationError):
    error_class = "authentication_failed"


class PermissionDenied(IntegrationError):
    """Authenticated, but the API account lacks a required permission/scope/licence."""

    error_class = "permission_denied"


class RateLimited(IntegrationError):
    error_class = "rate_limited"
    retryable = True

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class UpstreamError(IntegrationError):
    error_class = "upstream_error"
    retryable = True

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class SchemaMismatch(IntegrationError):
    """The vendor response did not have the documented shape."""

    error_class = "schema_mismatch"


class DestinationNotAllowed(IntegrationError):
    error_class = "destination_not_allowed"


class NoUpload(IntegrationError):
    """An uploaded category was asked for before any file had been uploaded."""

    error_class = "no_upload"


class CapabilityUnsupported(IntegrationError):
    """Requested category cannot be collected from this product version / licence."""

    error_class = "capability_unsupported"


# ----------------------------------------------------------------------------- data
class CapabilityStatus(StrEnum):
    SUPPORTED = "supported"
    LIMITED = "limited"
    LICENCE_REQUIRED = "licence_required"
    SECONDARY_METHOD = "secondary_method"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Capability:
    key: str
    label: str
    status: CapabilityStatus
    note: str = ""


@dataclass(frozen=True)
class CategorySpec:
    """A data category a connector can collect (one scheduled job per category)."""

    key: str  # e.g. "vms", "backup_jobs"
    label: str
    kinds: tuple[str, ...]  # record kinds this category emits
    default_interval_minutes: int = 15
    supports_incremental: bool = False
    is_inventory: bool = False  # records carry asset_type + identifiers for correlation
    capability_key: str | None = None
    # The connector reads this category a part at a time and keeps its place in the cursor (what it has read,
    # and when). The cursor is then progress, not an "everything since" marker: it is handed back on every
    # run - including the first after a restart and a manual "Collect now" - and no run is a full collection.
    works_in_rounds: bool = False
    # Collected once a day at this local time ("HH:MM", the application's timezone) instead of every so
    # many minutes. The default for new instances; an administrator can change or clear it per schedule.
    default_daily_at: str | None = None
    # The source has no API: an administrator uploads a file and the connector reads the rows kept from
    # it. Such a category is never collected on a schedule or by "Collect now" - only when a file arrives -
    # so a run always means new data, and its age is the age of the file.
    uploaded: bool = False


@dataclass
class Record:
    """One normalised object from a source system.

    ``identifiers`` uses the shared anchor vocabulary (see ``ANCHORS``) so correlation
    rules can be configured without code. Only put a value under an anchor if it really
    is that kind of identifier - do not, for example, put a vendor device id under
    ``serial_number``.
    """

    kind: str
    source_id: str
    name: str = ""
    asset_type: str | None = None
    identifiers: dict[str, str] = field(default_factory=dict)
    attributes: dict[str, Any] = field(default_factory=dict)
    source_updated_at: datetime | None = None
    source_url: str | None = None
    # (relation, to_kind, to_source_id) e.g. ("runs_on", "esxi_host", "host-12")
    relationships: list[tuple[str, str, str]] = field(default_factory=list)


@dataclass
class Metric:
    record_kind: str
    source_id: str
    metric: str
    value: float
    ts: datetime | None = None


# Markers for a "<condition>_since" attribute, resolved by the collection engine when the record is stored:
FIRST_SEEN = "@first_seen"  # the condition holds now - carry the stored time forward, or start the clock now
KEEP_FIRST_SEEN = "@keep_first_seen"  # no verdict from the source this time - leave the stored time as it is


@dataclass
class RecordIssue:
    """A raw item the connector could not turn into a Record (never silently dropped)."""

    ref: str
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class CategoryResult:
    records: list[Record] = field(default_factory=list)
    metrics: list[Metric] = field(default_factory=list)
    rejected: list[RecordIssue] = field(default_factory=list)  # malformed at source
    skipped: list[RecordIssue] = field(default_factory=list)  # deliberately not collected (with reason)
    source_reported_count: int | None = None
    pagination_complete: bool = True
    is_full: bool = True  # False = incremental delta; missing-record detection is skipped
    cursor: dict[str, Any] | None = None  # new incremental state, stored only if the run commits
    warnings: list[str] = field(default_factory=list)
    # A category read in rounds: this round did not reach everything, so the next one should follow straight
    # away instead of waiting for the schedule. False once the whole pass is done.
    more: bool = False


class UploadRejected(Exception):
    """The uploaded file cannot be used. The message is shown to the person who uploaded it."""


@dataclass
class ParsedUpload:
    """What a connector read from an uploaded file. Only these rows are kept - never the file."""

    rows: list[dict[str, Any]]
    columns: list[str]  # the columns found in the file, as written there
    data_rows: int  # rows in the file that held anything at all
    warnings: list[str] = field(default_factory=list)


@dataclass
class UploadedData:
    """The latest upload for a category, handed to the connector by the collection engine."""

    rows: list[dict[str, Any]]
    data_rows: int
    filename: str
    uploaded_at: datetime
    uploaded_by: str = ""


@dataclass
class ConnectionTestResult:
    connection_ok: bool
    auth_ok: bool | None = None
    permissions_ok: bool | None = None
    product_version: str | None = None
    message: str = ""
    missing_permissions: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)


# Shared anchor vocabulary for asset correlation.
ANCHORS: dict[str, str] = {
    "serial_number": "Hardware serial number",
    "entra_device_id": "Entra device ID (deviceId GUID)",
    "intune_device_id": "Intune managed device ID",
    "hardware_uuid": "Hardware / SMBIOS UUID",
    "bios_uuid": "BIOS UUID",
    "vmware_instance_uuid": "VMware instance UUID",
    "vmware_bios_uuid": "VMware BIOS UUID",
    "vmware_moref": "VMware managed object reference (scoped to one vCenter)",
    "vm_name": "Virtual machine inventory (display) name",
    "ninjaone_device_id": "NinjaOne device ID",
    "trend_endpoint_id": "Trend Vision One endpoint/agent GUID",
    "mac_address": "MAC address",
    "fqdn": "Fully qualified domain name",
    "hostname": "Hostname",
    "imei": "IMEI",
    "udid": "Apple UDID",
    "vendor_id": "Other stable vendor identifier",
}
# Anchors too weak to ever justify an automatic merge on their own.
WEAK_ANCHORS = frozenset({"ip_address", "username", "user_principal_name", "primary_user"})


_VMWARE_SERIAL = re.compile(r"^vmware-((?:[0-9a-f]{2}[ -]?){16})$", re.I)


def vmware_bios_uuid_from_serial(serial: Any) -> str | None:
    """A VMware guest reports its BIOS UUID as its serial number, in the form
    ``VMware-42 34 cf 9c 4f 9d 17 ba-10 22 b4 2c a7 60 fe c2``. Returns it as the UUID vCenter
    shows for the VM (``4234cf9c-4f9d-17ba-1022-b42ca760fec2``), or None for any other serial."""
    m = _VMWARE_SERIAL.match(str(serial or "").strip())
    if not m:
        return None
    h = re.sub(r"[^0-9a-f]", "", m.group(1).lower())
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}" if len(h) == 32 else None


class BaseConfig(BaseModel):
    """Non-secret per-instance settings. Subclass per connector."""

    model_config = {"extra": "forbid"}
    verify_tls: bool = True  # may only be disabled temporarily; surfaced as a warning everywhere
    ca_bundle_path: str | None = None  # private enterprise CA bundle (PEM)

    # Port appended to ``base_url`` when the administrator leaves it out (None = scheme default).
    default_port: ClassVar[int | None] = None

    @model_validator(mode="before")
    @classmethod
    def _normalise_urls(cls, data: Any) -> Any:
        """Accept what administrators actually type ("server.corp.example", trailing slashes)
        and store a canonical https URL; refuse anything that is not https."""
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for key, value in data.items():
            if not (key == "base_url" or key.endswith("_base_url")) or not isinstance(value, str):
                continue
            v = value.strip().rstrip("/")
            if not v:
                continue
            if "://" not in v:
                v = "https://" + v
            parts = urlsplit(v)
            if parts.scheme.lower() != "https":
                raise ValueError(f"{key}: only https:// addresses are supported")
            if not parts.hostname:
                raise ValueError(f"{key}: enter the server address, e.g. https://server.corp.example")
            try:
                port = parts.port
            except ValueError as e:
                raise ValueError(f"{key}: invalid port") from e
            if port is None and cls.default_port and key == "base_url":
                v = f"https://{parts.hostname}:{cls.default_port}{parts.path}"
            out[key] = v
        return out


class Connector(abc.ABC):
    type_key: ClassVar[str]
    display_name: ClassVar[str]
    vendor: ClassVar[str]
    description: ClassVar[str] = ""
    nav_group: ClassVar[str] = "infrastructure"
    config_model: ClassVar[type[BaseConfig]] = BaseConfig
    secret_fields: ClassVar[tuple[str, ...]] = ()
    categories: ClassVar[tuple[CategorySpec, ...]] = ()
    # Hosts this connector may contact besides the instance's configured host(s).
    cloud_hosts: ClassVar[tuple[str, ...]] = ()
    # Regexes of URL paths where POST is a read-only query / token request.
    readonly_post_paths: ClassVar[tuple[str, ...]] = ()
    # Static capability matrix (documented support); discover_capabilities refines per instance.
    capability_matrix: ClassVar[tuple[Capability, ...]] = ()
    # Declarative health checks seeded into the Check Library (see docs/integration-development.md).
    default_checks: ClassVar[tuple[dict, ...]] = ()
    docs_verified: ClassVar[str] = ""  # which vendor docs/version the implementation was checked against
    live_validated: ClassVar[bool] = False  # only True once exercised against a real system
    # Settings every connector inherits that mean nothing for this one (a file has no TLS to verify).
    hidden_config_fields: ClassVar[tuple[str, ...]] = ()

    def __init__(self, config: BaseConfig, secrets: dict[str, str], http: Any, instance_name: str = ""):
        self.config = config
        self.secrets = secrets
        self.http = http  # app.integrations.http.GuardedClient
        self.instance_name = instance_name
        self.upload: UploadedData | None = None  # set by the collection engine for an uploaded category

    # -- required ------------------------------------------------------------
    def allowed_hosts(self) -> list[str]:
        """Hostnames derived from this instance's configuration (e.g. the vCenter FQDN)."""
        return []

    @abc.abstractmethod
    async def authenticate(self) -> None:
        """Obtain a session/token. Raise AuthenticationFailed / ConnectionFailed."""

    @abc.abstractmethod
    async def test_connection(self) -> ConnectionTestResult:
        """Connectivity + authentication + permission probe. Must not raise for expected failures."""

    @abc.abstractmethod
    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        """Collect one category. ``cursor`` is the stored incremental state (None on first run)."""

    # -- optional ------------------------------------------------------------
    async def discover_capabilities(self) -> list[Capability]:
        return list(self.capability_matrix)

    @classmethod
    def parse_upload(cls, category: str, filename: str, content: bytes, config: BaseConfig) -> ParsedUpload:
        """Read an uploaded file for an ``uploaded`` category. Raise UploadRejected with a message for
        the person uploading when the file cannot be used. Keep only what the product needs."""
        raise UploadRejected("This integration does not take file uploads.")

    @classmethod
    def upload_stale_after_minutes(cls, category: str, config: dict[str, Any]) -> int | None:
        """How old the latest file of an ``uploaded`` category may be before its data counts as stale."""
        return None

    async def close(self) -> None:  # release sessions (e.g. vSphere logout)
        return None


_REGISTRY: dict[str, type[Connector]] = {}


def register(cls: type[Connector]) -> type[Connector]:
    if cls.type_key in _REGISTRY and _REGISTRY[cls.type_key] is not cls:
        raise RuntimeError(f"Duplicate connector type {cls.type_key}")
    _REGISTRY[cls.type_key] = cls
    return cls


def get_connector_class(type_key: str) -> type[Connector]:
    load_connectors()
    try:
        return _REGISTRY[type_key]
    except KeyError as e:
        raise KeyError(f"Unknown integration type '{type_key}'") from e


def all_connector_classes() -> dict[str, type[Connector]]:
    load_connectors()
    return dict(_REGISTRY)


def is_uploaded(type_key: str, category: str) -> bool:
    """Is this category fed by a file upload instead of a collection from the source's API?"""
    cls = all_connector_classes().get(type_key)
    return bool(cls) and any(c.key == category and c.uploaded for c in cls.categories)


def upload_stale_minutes(type_key: str, category: str, config: dict[str, Any] | None) -> int | None:
    """For an uploaded category: how old its latest file may be before the data counts as stale."""
    if not is_uploaded(type_key, category):
        return None
    return all_connector_classes()[type_key].upload_stale_after_minutes(category, config or {})


_loaded = False


def load_connectors() -> None:
    """Import every module in ``app.integrations.connectors`` (drop a file in to add one)."""
    global _loaded
    if _loaded:
        return
    import importlib
    import pkgutil

    import app.integrations.connectors as pkg

    for m in pkgutil.iter_modules(pkg.__path__):
        if not m.name.startswith("_"):
            importlib.import_module(f"{pkg.__name__}.{m.name}")
    _loaded = True
