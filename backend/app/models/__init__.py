"""S.A.M. data model.

Conventions
-----------
* All timestamps are timezone aware UTC.
* Source data is never destructively overwritten: ``source_records`` keeps the current
  normalised state and ``source_record_changes`` the change history. Records that vanish
  from a source get ``missing_since`` set - they are never deleted by collection.
* ``audit_logs`` and ``daily_snapshots`` are append-only (enforced by database triggers
  created in the initial migration) and hash chained.
* ``check_results`` and ``metric_observations`` are range partitioned by month.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

TS = DateTime(timezone=True)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _now() -> Mapped[datetime]:
    return mapped_column(TS, server_default=func.now(), nullable=False)


def _json(default: str = "{}") -> Mapped[Any]:
    return mapped_column(JSONB, server_default=text(f"'{default}'::jsonb"), nullable=False)


# --------------------------------------------------------------------------- users
ROLES = ("administrator", "it_manager", "engineer", "auditor", "viewer")


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _uuid_pk()
    entra_oid: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    display_name: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(32))
    # entra = follows the mapping (Entra claims, or AD groups for an AD account) | override = set by an administrator
    role_source: Mapped[str] = mapped_column(String(32), default="entra")
    # Local accounts (opt-in, OPSIQ_LOCAL_AUTH_ENABLED). Entra users never have a password hash.
    auth_source: Mapped[str] = mapped_column(String(8), default="entra", server_default="entra")  # entra | local | ad
    password_hash: Mapped[str | None] = mapped_column(Text)
    password_changed_at: Mapped[datetime | None] = mapped_column(TS)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(TS)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    preferences: Mapped[dict] = _json()
    last_login_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = _now()


class RoleMapping(Base):
    """Maps an Entra app role value or security group object id - or, for Active Directory sign-in, an AD
    group given by name or distinguished name - to an S.A.M. role."""

    __tablename__ = "role_mappings"
    id: Mapped[uuid.UUID] = _uuid_pk()
    claim_type: Mapped[str] = mapped_column(String(16))  # app_role | group | ad_group
    claim_value: Mapped[str] = mapped_column(String(512))
    role: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = _now()
    __table_args__ = (UniqueConstraint("claim_type", "claim_value"),)


class SavedView(Base):
    __tablename__ = "saved_views"
    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    page: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128))
    state: Mapped[dict] = _json()
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _now()


# --------------------------------------------------------------------------- integrations
class IntegrationInstance(Base):
    __tablename__ = "integration_instances"
    id: Mapped[uuid.UUID] = _uuid_pk()
    type_key: Mapped[str] = mapped_column(String(48), index=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict] = _json()  # non-secret settings only
    secrets_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    secrets_fields: Mapped[list] = _json("[]")  # names of stored secret fields (never values)
    secrets_rotated_at: Mapped[datetime | None] = mapped_column(TS)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=300)
    stale_after_minutes: Mapped[int] = mapped_column(Integer, default=60)
    max_concurrency: Mapped[int] = mapped_column(Integer, default=4)
    expected_counts: Mapped[dict] = _json()  # {category: int} admin-configured expectation
    count_change_tolerance_pct: Mapped[float] = mapped_column(Float, default=20.0)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class IntegrationUpload(Base):
    """A file an administrator uploaded for a source that has no API. The file itself is never kept:
    only the rows the connector read from it, and only for the latest upload of each category - the
    rows of an older upload are cleared when a newer one arrives, leaving its details as history."""

    __tablename__ = "integration_uploads"
    id: Mapped[uuid.UUID] = _uuid_pk()
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_instances.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(64))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    uploaded_at: Mapped[datetime] = _now()
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    uploaded_by_name: Mapped[str] = mapped_column(String(255), default="")
    data_rows: Mapped[int] = mapped_column(Integer, default=0)  # rows in the file that held anything
    row_count: Mapped[int] = mapped_column(Integer, default=0)  # rows kept
    columns: Mapped[list] = _json("[]")
    warnings: Mapped[list] = _json("[]")
    rows: Mapped[Any] = mapped_column(JSONB, nullable=True)  # null once a newer upload has replaced this one
    superseded_at: Mapped[datetime | None] = mapped_column(TS)


class IntegrationCapability(Base):
    __tablename__ = "integration_capabilities"
    id: Mapped[uuid.UUID] = _uuid_pk()
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_instances.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(96))
    label: Mapped[str] = mapped_column(String(256))
    # supported | limited | licence_required | secondary_method | unsupported | unknown
    status: Mapped[str] = mapped_column(String(24))
    note: Mapped[str] = mapped_column(Text, default="")
    discovered_at: Mapped[datetime] = _now()
    __table_args__ = (UniqueConstraint("instance_id", "key"),)


class CollectionSchedule(Base):
    __tablename__ = "collection_schedules"
    id: Mapped[uuid.UUID] = _uuid_pk()
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_instances.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(64))
    interval_minutes: Mapped[int] = mapped_column(Integer, default=15)
    full_every_hours: Mapped[int] = mapped_column(Integer, default=24)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # "HH:MM" in the application's timezone: collect once a day at that time instead of every interval_minutes
    daily_at: Mapped[str | None] = mapped_column(String(5))
    next_run_at: Mapped[datetime | None] = mapped_column(TS, index=True)
    last_full_at: Mapped[datetime | None] = mapped_column(TS)
    cursor: Mapped[dict] = _json()  # incremental collection state
    __table_args__ = (UniqueConstraint("instance_id", "category"),)


class CollectionRun(Base):
    __tablename__ = "collection_runs"
    id: Mapped[uuid.UUID] = _uuid_pk()
    instance_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("integration_instances.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(64))
    trigger: Mapped[str] = mapped_column(String(16), default="schedule")  # schedule | manual | reconcile
    # running | success | partial | failed | skipped | abandoned
    status: Mapped[str] = mapped_column(String(16), default="running")
    stage: Mapped[str] = mapped_column(String(24), default="connect")
    is_full: Mapped[bool] = mapped_column(Boolean, default=True)
    started_at: Mapped[datetime] = _now()
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    connection_ok: Mapped[bool | None] = mapped_column(Boolean)
    auth_ok: Mapped[bool | None] = mapped_column(Boolean)
    permissions_ok: Mapped[bool | None] = mapped_column(Boolean)
    request_count: Mapped[int] = mapped_column(Integer, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    http_statuses: Mapped[dict] = _json()
    pagination_complete: Mapped[bool | None] = mapped_column(Boolean)
    expected_count: Mapped[int | None] = mapped_column(Integer)
    source_reported_count: Mapped[int | None] = mapped_column(Integer)
    received_count: Mapped[int] = mapped_column(Integer, default=0)
    unique_count: Mapped[int] = mapped_column(Integer, default=0)
    processed_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    persisted_count: Mapped[int | None] = mapped_column(Integer)  # independently re-counted
    new_count: Mapped[int] = mapped_column(Integer, default=0)
    changed_count: Mapped[int] = mapped_column(Integer, default=0)
    missing_count: Mapped[int] = mapped_column(Integer, default=0)
    previous_count: Mapped[int | None] = mapped_column(Integer)
    error_class: Mapped[str | None] = mapped_column(String(48))
    error_message: Mapped[str | None] = mapped_column(Text)
    warnings: Mapped[list] = _json("[]")
    worker: Mapped[str | None] = mapped_column(String(128))
    __table_args__ = (
        Index("ix_collection_runs_instance_category_started", "instance_id", "category", "started_at"),
        Index("ix_collection_runs_status", "status"),
    )


class CollectionError(Base):
    __tablename__ = "collection_errors"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("collection_runs.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    stage: Mapped[str] = mapped_column(String(24))
    error_class: Mapped[str] = mapped_column(String(48))
    message: Mapped[str] = mapped_column(Text)
    record_ref: Mapped[str | None] = mapped_column(String(512))  # rejected / skipped record id
    detail: Mapped[dict] = _json()
    created_at: Mapped[datetime] = _now()


# --------------------------------------------------------------------------- source data
class SourceRecord(Base):
    __tablename__ = "source_records"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("integration_instances.id", ondelete="CASCADE"))
    integration_type: Mapped[str] = mapped_column(String(48))
    category: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(64))
    source_id: Mapped[str] = mapped_column(String(512))
    name: Mapped[str] = mapped_column(String(512), default="")
    asset_type: Mapped[str | None] = mapped_column(String(32))
    identifiers: Mapped[dict] = _json()
    attributes: Mapped[dict] = _json()
    content_hash: Mapped[str] = mapped_column(String(64))
    source_url: Mapped[str | None] = mapped_column(Text)
    source_updated_at: Mapped[datetime | None] = mapped_column(TS)
    first_seen_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()
    last_changed_at: Mapped[datetime] = _now()
    last_seen_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    missing_since: Mapped[datetime | None] = mapped_column(TS)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    match_excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (
        UniqueConstraint("instance_id", "kind", "source_id"),
        Index("ix_source_records_type_kind", "integration_type", "kind"),
        Index("ix_source_records_instance_category", "instance_id", "category"),
        Index("ix_source_records_name_lower", text("lower(name)")),
        Index("ix_source_records_identifiers", "identifiers", postgresql_using="gin"),
    )


class SourceRecordChange(Base):
    __tablename__ = "source_record_changes"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_record_id: Mapped[int] = mapped_column(
        ForeignKey("source_records.id", ondelete="CASCADE"), index=True
    )
    instance_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    changed_at: Mapped[datetime] = _now()
    change_type: Mapped[str] = mapped_column(String(16))  # created | updated | missing | returned
    diff: Mapped[dict] = _json()
    __table_args__ = (Index("ix_source_record_changes_at", "changed_at"),)


class RecordRelationship(Base):
    """Source-declared relationships (vm -> host, host -> cluster, ...), used for drill-down."""

    __tablename__ = "record_relationships"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_instances.id", ondelete="CASCADE"), index=True
    )
    from_kind: Mapped[str] = mapped_column(String(64))
    from_source_id: Mapped[str] = mapped_column(String(512))
    relation: Mapped[str] = mapped_column(String(48))
    to_kind: Mapped[str] = mapped_column(String(64))
    to_source_id: Mapped[str] = mapped_column(String(512))
    __table_args__ = (
        UniqueConstraint("instance_id", "from_kind", "from_source_id", "relation", "to_kind", "to_source_id"),
        Index("ix_record_relationships_to", "instance_id", "to_kind", "to_source_id"),
    )


# --------------------------------------------------------------------------- assets
ASSET_TYPES = (
    "windows_laptop", "windows_desktop", "physical_server", "virtual_machine", "vmware_host",
    "iphone", "ipad", "firewall", "network_device", "storage_system", "cloud_workload", "other",
)


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[uuid.UUID] = _uuid_pk()  # immutable S.A.M. asset identifier
    ref: Mapped[int] = mapped_column(BigInteger, unique=True, server_default=text("nextval('asset_ref_seq')"))
    asset_type: Mapped[str] = mapped_column(String(32), index=True)
    display_name: Mapped[str] = mapped_column(String(512), default="")
    # active | absent (no source reports it any more; automatic, reversible) | retired (manual) | merged
    status: Mapped[str] = mapped_column(String(16), default="active")
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    group_labels: Mapped[list[str]] = mapped_column(ARRAY(String(64)), server_default=text("'{}'"))
    attributes: Mapped[dict] = _json()  # resolved by precedence: {attr: value}
    attribute_sources: Mapped[dict] = _json()  # {attr: {type, instance_id, record_id, at}}
    match_confidence: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    source_records: Mapped[list[SourceRecord]] = relationship(lazy="select", viewonly=True)
    __table_args__ = (Index("ix_assets_display_name_lower", text("lower(display_name)")),)


class AssetIdentifier(Base):
    __tablename__ = "asset_identifiers"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    source_record_id: Mapped[int] = mapped_column(
        ForeignKey("source_records.id", ondelete="CASCADE"), index=True
    )
    integration_type: Mapped[str] = mapped_column(String(48))
    anchor: Mapped[str] = mapped_column(String(48))
    value: Mapped[str] = mapped_column(String(512))  # raw value; normalisation is rule specific
    __table_args__ = (
        UniqueConstraint("source_record_id", "anchor"),
        Index("ix_asset_identifiers_anchor_value", "anchor", text("lower(value)")),
    )


class AssetMatchingRule(Base):
    __tablename__ = "asset_matching_rules"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    source_type: Mapped[str] = mapped_column(String(48))  # integration type of the record being matched
    target_type: Mapped[str | None] = mapped_column(String(48))  # integration type it may match to
    instance_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    asset_types: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    # [{"anchor": "serial_number", "target_anchor": "serial_number", "transforms": [...],
    #   "required": true}], all ``required`` conditions must match; others add confidence
    conditions: Mapped[list] = _json("[]")
    filters: Mapped[list] = _json("[]")  # applicability on record attributes (os, classification…)
    priority: Mapped[int] = mapped_column(Integer, default=100)  # lower = evaluated first
    confidence: Mapped[float] = mapped_column(Float, default=0.9)
    auto_link: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    built_in: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = _now()


class AssetMatchingDecision(Base):
    __tablename__ = "asset_matching_decisions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("source_records.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    previous_asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # created | auto_linked | suggested | confirmed | rejected | manual_link | manual_merge |
    # manual_split | excluded | ambiguous | reverted | auto_merged
    decision: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | pending | reverted
    rule_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    rule_version: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[float | None] = mapped_column(Float)
    reason: Mapped[dict] = _json()  # exact anchors/values that matched
    actor: Mapped[str] = mapped_column(String(256), default="system")
    reverts_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _now()
    __table_args__ = (Index("ix_asset_matching_decisions_status", "status", "decision"),)


class AttributePrecedence(Base):
    __tablename__ = "attribute_precedence"
    attribute: Mapped[str] = mapped_column(String(64), primary_key=True)
    sources: Mapped[list] = _json("[]")  # ordered integration type keys, most authoritative first
    updated_at: Mapped[datetime] = _now()


# --------------------------------------------------------------------------- checks
class CheckDefinition(Base):
    __tablename__ = "check_definitions"
    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str] = mapped_column(String(128), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    group_label: Mapped[str] = mapped_column(String(96), default="General")
    integration_type: Mapped[str] = mapped_column(String(48), index=True)
    category: Mapped[str] = mapped_column(String(64))
    record_kind: Mapped[str] = mapped_column(String(64))
    asset_types: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    capability_key: Mapped[str | None] = mapped_column(String(96))
    evaluator: Mapped[str] = mapped_column(String(16))  # threshold | state | coverage
    spec: Mapped[dict] = _json()
    warning: Mapped[Any] = mapped_column(JSONB)
    critical: Mapped[Any] = mapped_column(JSONB)
    applicability: Mapped[list] = _json("[]")
    freshness_minutes: Mapped[int] = mapped_column(Integer, default=60)
    frequency_minutes: Mapped[int] = mapped_column(Integer, default=15)
    maintenance_behaviour: Mapped[str] = mapped_column(String(24), default="suppress_notifications")
    remediation: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    built_in: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class CheckPolicyVersion(Base):
    """Immutable snapshot of a check definition + its policies each time either changes."""

    __tablename__ = "check_policy_versions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    check_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("check_definitions.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = _json()
    actor: Mapped[str] = mapped_column(String(256), default="system")
    created_at: Mapped[datetime] = _now()
    __table_args__ = (UniqueConstraint("check_id", "version"),)


POLICY_SCOPES = ("organisation", "integration", "instance", "asset_type", "asset_group", "asset")


class CheckPolicy(Base):
    """Threshold override. Most specific scope wins (asset > group > type > instance > integration > org)."""

    __tablename__ = "check_policies"
    id: Mapped[uuid.UUID] = _uuid_pk()
    check_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("check_definitions.id", ondelete="CASCADE"), index=True
    )
    scope_type: Mapped[str] = mapped_column(String(16))
    scope_ref: Mapped[str] = mapped_column(String(128), default="")
    warning: Mapped[Any] = mapped_column(JSONB)
    critical: Mapped[Any] = mapped_column(JSONB)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)  # False = check not applicable in scope
    reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = _now()
    __table_args__ = (UniqueConstraint("check_id", "scope_type", "scope_ref"),)


class CheckResult(Base):
    __tablename__ = "check_results"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    evaluated_at: Mapped[datetime] = mapped_column(TS, primary_key=True, server_default=func.now())
    check_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    check_version: Mapped[int] = mapped_column(Integer)
    instance_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # healthy | warning | critical | unknown | stale | not_applicable
    state: Mapped[str] = mapped_column(String(16))
    assessed_count: Mapped[int] = mapped_column(Integer, default=0)
    affected_count: Mapped[int] = mapped_column(Integer, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, default=0)
    critical_count: Mapped[int] = mapped_column(Integer, default=0)
    unknown_count: Mapped[int] = mapped_column(Integer, default=0)
    excluded_count: Mapped[int] = mapped_column(Integer, default=0)
    in_maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    thresholds: Mapped[dict] = _json()
    evidence: Mapped[dict] = _json()
    __table_args__ = (
        Index("ix_check_results_check_instance_at", "check_id", "instance_id", "evaluated_at"),
        {"postgresql_partition_by": "RANGE (evaluated_at)"},
    )


class CheckState(Base):
    """Latest result per check+instance (fast dashboard reads; history lives in check_results)."""

    __tablename__ = "check_states"
    check_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("check_definitions.id", ondelete="CASCADE"), primary_key=True
    )
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_instances.id", ondelete="CASCADE"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(16))
    previous_state: Mapped[str | None] = mapped_column(String(16))
    state_since: Mapped[datetime] = _now()
    evaluated_at: Mapped[datetime] = _now()
    last_valid_at: Mapped[datetime | None] = mapped_column(TS)  # last evaluation on current, complete data
    recorded_at: Mapped[datetime | None] = mapped_column(TS)  # last time a history row was written
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    assessed_count: Mapped[int] = mapped_column(Integer, default=0)
    affected_count: Mapped[int] = mapped_column(Integer, default=0)
    excluded_count: Mapped[int] = mapped_column(Integer, default=0)
    unknown_count: Mapped[int] = mapped_column(Integer, default=0)
    in_maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence: Mapped[dict] = _json()


class MetricObservation(Base):
    __tablename__ = "metric_observations"
    ts: Mapped[datetime] = mapped_column(TS, primary_key=True)
    instance_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    record_kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    metric: Mapped[str] = mapped_column(String(96), primary_key=True)
    value: Mapped[float] = mapped_column(Float)
    __table_args__ = ({"postgresql_partition_by": "RANGE (ts)"},)


class MetricRollup(Base):
    __tablename__ = "metric_rollups"
    bucket: Mapped[datetime] = mapped_column(TS, primary_key=True)
    granularity: Mapped[str] = mapped_column(String(8), primary_key=True)  # hour | day
    instance_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    record_kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    metric: Mapped[str] = mapped_column(String(96), primary_key=True)
    min: Mapped[float] = mapped_column(Float)
    max: Mapped[float] = mapped_column(Float)
    avg: Mapped[float] = mapped_column(Float)
    samples: Mapped[int] = mapped_column(Integer)


class DailyStat(Base):
    """One row per day per metric key - powers trend charts without scanning raw history."""

    __tablename__ = "daily_stats"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    scope: Mapped[str] = mapped_column(String(96), primary_key=True, default="")
    value: Mapped[float | None] = mapped_column(Float)
    detail: Mapped[dict] = _json()  # numerator/denominator/coverage so no opaque scores


# --------------------------------------------------------------------------- issues
WORKFLOW_STATES = ("new", "acknowledged", "assigned", "investigating", "accepted_risk", "suppressed")


class Issue(Base):
    __tablename__ = "issues"
    id: Mapped[uuid.UUID] = _uuid_pk()
    ref: Mapped[int] = mapped_column(BigInteger, unique=True, server_default=text("nextval('issue_ref_seq')"))
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    check_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("check_definitions.id", ondelete="SET NULL"))
    origin: Mapped[str] = mapped_column(String(16), default="opsiq")  # opsiq | native (vendor alert) | assurance
    integration_type: Mapped[str] = mapped_column(String(48), index=True)
    instance_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    source_record_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    title: Mapped[str] = mapped_column(String(512))
    description: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(12))  # critical | warning | info
    # Technical state is independent from the human workflow state.
    technical_state: Mapped[str] = mapped_column(String(12), default="open")  # open | resolved | unknown
    workflow_state: Mapped[str] = mapped_column(String(16), default="new")
    recurrence_count: Mapped[int] = mapped_column(Integer, default=0)
    first_detected_at: Mapped[datetime] = _now()
    last_detected_at: Mapped[datetime] = _now()
    opened_at: Mapped[datetime] = _now()  # start of the current open episode
    detection_count: Mapped[int] = mapped_column(Integer, default=1)
    assigned_to_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    acknowledged_at: Mapped[datetime | None] = mapped_column(TS)
    acknowledged_by_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    suppressed_until: Mapped[datetime | None] = mapped_column(TS)
    evidence: Mapped[dict] = _json()
    source_url: Mapped[str | None] = mapped_column(Text)
    unknown_reason: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(TS)
    resolution_method: Mapped[str | None] = mapped_column(String(32))  # verified_by_collection | administrative
    resolution_note: Mapped[str | None] = mapped_column(Text)
    last_notified_at: Mapped[datetime | None] = mapped_column(TS)
    in_maintenance: Mapped[bool] = mapped_column(Boolean, default=False)
    tickets: Mapped[list[HelpdeskTicket]] = relationship(secondary="issue_tickets", lazy="selectin")
    __table_args__ = (
        Index("ix_issues_state", "technical_state", "severity"),
        Index("ix_issues_last_detected", "last_detected_at"),
    )


class IssueOccurrence(Base):
    """State transitions of an issue (not every 15 minute re-detection - see detection_count)."""

    __tablename__ = "issue_occurrences"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = _now()
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    event: Mapped[str] = mapped_column(String(24))  # detected|severity_changed|recurred|resolved|unknown|redetected
    severity: Mapped[str | None] = mapped_column(String(12))
    evidence: Mapped[dict] = _json()


class IssueActivity(Base):
    __tablename__ = "issue_activity"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = _now()
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    actor_name: Mapped[str] = mapped_column(String(256), default="system")
    action: Mapped[str] = mapped_column(String(48))
    detail: Mapped[dict] = _json()


class HelpdeskTicket(Base):
    __tablename__ = "helpdesk_tickets"
    id: Mapped[uuid.UUID] = _uuid_pk()
    number: Mapped[str] = mapped_column(String(64), unique=True)
    url: Mapped[str | None] = mapped_column(Text)
    logged_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    logged_by_name: Mapped[str] = mapped_column(String(256), default="")
    logged_at: Mapped[datetime] = _now()
    notes: Mapped[str] = mapped_column(Text, default="")


class IssueTicket(Base):
    __tablename__ = "issue_tickets"
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("helpdesk_tickets.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    linked_at: Mapped[datetime] = _now()
    linked_by_name: Mapped[str] = mapped_column(String(256), default="")


class AcceptedRisk(Base):
    __tablename__ = "accepted_risks"
    id: Mapped[uuid.UUID] = _uuid_pk()
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    owner_name: Mapped[str] = mapped_column(String(256), default="")
    starts_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(TS, index=True)
    ticket_number: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | expired | revoked
    created_by_name: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = _now()


# --------------------------------------------------------------------------- maintenance / exclusions
class MaintenanceWindow(Base):
    __tablename__ = "maintenance_windows"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(160))
    reason: Mapped[str] = mapped_column(Text, default="")
    scope_type: Mapped[str] = mapped_column(String(16))  # all | integration | instance | asset | check
    scope_refs: Mapped[list] = _json("[]")
    starts_at: Mapped[datetime] = mapped_column(TS)
    ends_at: Mapped[datetime] = mapped_column(TS)  # one-time: end. recurring: end of first occurrence
    recurrence_cron: Mapped[str | None] = mapped_column(String(64))  # start times; duration = ends-starts
    recurrence_until: Mapped[datetime | None] = mapped_column(TS)
    timezone: Mapped[str] = mapped_column(String(48), default="Europe/London")
    suppress_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    owner_name: Mapped[str] = mapped_column(String(256), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _now()


EXCLUSION_KINDS = (
    "retired", "test_system", "standby_vm", "intentionally_powered_off", "no_backup_required",
    "no_endpoint_protection_required", "unused_interface", "disabled_vpn", "specialist_device", "other",
)


class Exclusion(Base):
    __tablename__ = "exclusions"
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(48))
    # target: exactly one of asset / source record / pattern
    asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    source_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("source_records.id", ondelete="CASCADE"), index=True
    )
    instance_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    record_kind: Mapped[str | None] = mapped_column(String(64))
    name_pattern: Mapped[str | None] = mapped_column(String(256))  # glob, case-insensitive
    # which checks it applies to: empty = derived from ``kind`` (see engines.checks)
    check_keys: Mapped[list] = _json("[]")
    reason: Mapped[str] = mapped_column(Text)
    owner_name: Mapped[str] = mapped_column(String(256))
    expires_at: Mapped[datetime | None] = mapped_column(TS)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_name: Mapped[str] = mapped_column(String(256), default="")
    created_at: Mapped[datetime] = _now()


# --------------------------------------------------------------------------- notifications
class NotificationChannel(Base):
    __tablename__ = "notification_channels"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(128), unique=True)
    type: Mapped[str] = mapped_column(String(16))  # email | teams
    config: Mapped[dict] = _json()  # email: {"recipients": [...]}
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)  # teams workflow URL
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _now()


class NotificationRule(Base):
    __tablename__ = "notification_rules"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(160))
    event_types: Mapped[list] = _json("[]")
    min_severity: Mapped[str] = mapped_column(String(12), default="warning")
    integration_types: Mapped[list] = _json("[]")  # empty = all
    channel_ids: Mapped[list] = _json("[]")
    mode: Mapped[str] = mapped_column(String(12), default="immediate")  # immediate | digest
    digest_cron: Mapped[str | None] = mapped_column(String(64))
    digest_next_at: Mapped[datetime | None] = mapped_column(TS)
    cooldown_minutes: Mapped[int] = mapped_column(Integer, default=240)
    escalate_after_minutes: Mapped[int | None] = mapped_column(Integer)
    escalation_channel_ids: Mapped[list] = _json("[]")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _now()


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rule_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    channel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    channel_name: Mapped[str] = mapped_column(String(128), default="")
    event_type: Mapped[str] = mapped_column(String(48))
    dedupe_key: Mapped[str] = mapped_column(String(256), index=True)
    subject: Mapped[str] = mapped_column(String(512))
    body: Mapped[dict] = _json()
    # pending | digest_queued | sent | failed (will retry) | dead | suppressed_maintenance
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(TS)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    sent_at: Mapped[datetime | None] = mapped_column(TS)


# --------------------------------------------------------------------------- reporting / assurance
class ReportSchedule(Base):
    __tablename__ = "report_schedules"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(160))
    cron: Mapped[str] = mapped_column(String(64), default="0 9 * * *")
    timezone: Mapped[str] = mapped_column(String(48), default="Europe/London")
    channel_ids: Mapped[list] = _json("[]")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(TS)
    last_run_at: Mapped[datetime | None] = mapped_column(TS)


class DailySnapshot(Base):
    """Append-only, hash chained evidence (daily report / assurance snapshot)."""

    __tablename__ = "daily_snapshots"
    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(24))  # daily_report | assurance
    operational_date: Mapped[date] = mapped_column(Date, index=True)
    cutoff_at: Mapped[datetime] = mapped_column(TS)
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    payload: Mapped[dict] = _json()
    sha256: Mapped[str] = mapped_column(String(64))
    prev_sha256: Mapped[str | None] = mapped_column(String(64))
    generated_by: Mapped[str] = mapped_column(String(256), default="scheduler")
    created_at: Mapped[datetime] = _now()


class SnapshotCorrection(Base):
    """Authorised corrections are recorded beside the original snapshot, never over it."""

    __tablename__ = "snapshot_corrections"
    id: Mapped[uuid.UUID] = _uuid_pk()
    snapshot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("daily_snapshots.id"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    correction: Mapped[dict] = _json()
    actor_name: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = _now()


class AssuranceResult(Base):
    __tablename__ = "assurance_results"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_instances.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(64))
    evaluated_at: Mapped[datetime] = _now()
    # verified | verified_with_exceptions | partial | failed | stale | not_collected | unverifiable
    status: Mapped[str] = mapped_column(String(32))
    is_latest: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    expected_count: Mapped[int | None] = mapped_column(Integer)
    expected_basis: Mapped[str] = mapped_column(String(24), default="none")  # source|configured|historical|none
    received_count: Mapped[int | None] = mapped_column(Integer)
    unique_count: Mapped[int | None] = mapped_column(Integer)
    processed_count: Mapped[int | None] = mapped_column(Integer)
    persisted_count: Mapped[int | None] = mapped_column(Integer)
    evaluated_count: Mapped[int | None] = mapped_column(Integer)
    excluded_count: Mapped[int | None] = mapped_column(Integer)
    previous_count: Mapped[int | None] = mapped_column(Integer)
    pct_change: Mapped[float | None] = mapped_column(Float)
    baseline_7d: Mapped[float | None] = mapped_column(Float)
    baseline_30d: Mapped[float | None] = mapped_column(Float)
    last_success_at: Mapped[datetime | None] = mapped_column(TS)
    exceptions: Mapped[list] = _json("[]")
    evidence: Mapped[dict] = _json()


class DailyReview(Base):
    __tablename__ = "daily_reviews"
    id: Mapped[uuid.UUID] = _uuid_pk()
    operational_date: Mapped[date] = mapped_column(Date, unique=True)
    # awaiting_review | in_progress | completed | completed_with_outstanding | incomplete_collection_failures
    state: Mapped[str] = mapped_column(String(40), default="awaiting_review")
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewer_name: Mapped[str] = mapped_column(String(256), default="")
    started_at: Mapped[datetime | None] = mapped_column(TS)
    completed_at: Mapped[datetime | None] = mapped_column(TS)
    notes: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[dict] = _json()  # frozen at sign-off: outstanding / ticketed / accepted / exceptions


# --------------------------------------------------------------------------- audit / system
class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = _now()
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    actor_name: Mapped[str] = mapped_column(String(256))
    actor_type: Mapped[str] = mapped_column(String(16), default="user")  # user | service
    action: Mapped[str] = mapped_column(String(96), index=True)
    object_type: Mapped[str] = mapped_column(String(64))
    object_id: Mapped[str] = mapped_column(String(128), default="")
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    sha256: Mapped[str] = mapped_column(String(64))
    prev_sha256: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (Index("ix_audit_logs_object", "object_type", "object_id"), Index("ix_audit_logs_at", "at"))


class RetentionPolicy(Base):
    __tablename__ = "retention_policies"
    data_class: Mapped[str] = mapped_column(String(48), primary_key=True)
    description: Mapped[str] = mapped_column(String(256), default="")
    retain_days: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(TS)
    last_deleted: Mapped[int | None] = mapped_column(BigInteger)


class SystemSetting(Base):
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = _now()


class JobFailure(Base):
    __tablename__ = "job_failures"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = _now()
    task: Mapped[str] = mapped_column(String(128))
    args: Mapped[dict] = _json()
    error: Mapped[str] = mapped_column(Text)
