"""Collection engine: runs one (integration instance, data category) collection.

Guarantees
----------
* One run at a time per instance+category (PostgreSQL advisory lock - released by the
  database if the worker dies, so a crash can never leave a category permanently locked).
* All-or-nothing persistence: a failure while writing rolls the whole batch back and the run
  is recorded as failed. Re-running is idempotent (upsert on instance+kind+source_id).
* Nothing is silently dropped: every rejected / skipped / duplicate record is counted on the
  run and written to ``collection_errors``.
* Records absent from the source are only flagged ``missing_since`` - never deleted - and only
  when the run was a complete full collection.
* Persistence is independently re-counted from the database after commit.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secrets
from app.core.db import get_engine, session_scope, utcnow
from app.integrations.base import (
    FIRST_SEEN,
    KEEP_FIRST_SEEN,
    CapabilityUnsupported,
    CategoryResult,
    CategorySpec,
    Connector,
    IntegrationError,
    Record,
    UploadedData,
    get_connector_class,
    vmware_bios_uuid_from_serial,
)
from app.integrations.http import GuardedClient
from app.models import (
    CollectionError,
    CollectionRun,
    CollectionSchedule,
    IntegrationInstance,
    IntegrationUpload,
    MetricObservation,
    RecordRelationship,
    SourceRecord,
    SourceRecordChange,
)

log = structlog.get_logger("collection")
MAX_ERROR_ROWS = 500


@dataclass
class RunOutcome:
    run_id: uuid.UUID | None
    status: str
    retryable: bool = False
    message: str = ""
    more: bool = False  # a category read in rounds has not finished its pass: run the next round now


def build_connector(inst: IntegrationInstance, transport: Any = None) -> tuple[Connector, GuardedClient]:
    cls = get_connector_class(inst.type_key)
    config = cls.config_model(**(inst.config or {}))
    secrets = decrypt_secrets(inst.secrets_encrypted)
    conn = cls(config, secrets, None, instance_name=inst.name)
    client = GuardedClient(
        allowed_hosts={h for h in conn.allowed_hosts() if h},
        cloud_hosts=set(cls.cloud_hosts),
        readonly_post_paths=cls.readonly_post_paths,
        timeout=min(float(inst.timeout_seconds), 120.0),
        max_concurrency=inst.max_concurrency,
        verify_tls=config.verify_tls,
        ca_bundle_path=config.ca_bundle_path,
        transport=transport,
        skip_dns_check=transport is not None,
    )
    conn.http = client
    return conn, client


def latest_upload(s: Session, instance_id: uuid.UUID, category: str) -> UploadedData | None:
    """The rows of the newest file uploaded for this category, or None when nothing has been uploaded."""
    up = s.execute(select(IntegrationUpload).where(
        IntegrationUpload.instance_id == instance_id, IntegrationUpload.category == category,
        IntegrationUpload.superseded_at.is_(None), IntegrationUpload.rows.is_not(None))
        .order_by(IntegrationUpload.uploaded_at.desc()).limit(1)).scalar_one_or_none()
    if up is None:
        return None
    return UploadedData(rows=list(up.rows or []), data_rows=up.data_rows, filename=up.filename,
                        uploaded_at=up.uploaded_at, uploaded_by=up.uploaded_by_name)


def _category(cls: type[Connector], key: str) -> CategorySpec:
    for c in cls.categories:
        if c.key == key:
            return c
    raise KeyError(f"{cls.type_key} has no category '{key}'")


def _lock_key(instance_id: uuid.UUID, category: str) -> int:
    h = hashlib.sha256(f"collect:{instance_id}:{category}".encode()).digest()
    return int.from_bytes(h[:8], "big", signed=True)


def content_hash(r: Record) -> str:
    body = {"n": r.name, "t": r.asset_type, "i": r.identifiers, "a": r.attributes, "u": r.source_url}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _diff(old: dict, new: dict) -> dict:
    out = {}
    for k in set(old) | set(new):
        if old.get(k) != new.get(k):
            out[k] = {"old": old.get(k), "new": new.get(k)}
    return out


def _validate(records: list[Record], spec: CategorySpec) -> tuple[list[Record], list[tuple[str, str]], int]:
    """Schema validation + de-duplication. Returns (valid unique, rejected[(ref, reason)], duplicates)."""
    seen: set[tuple[str, str]] = set()
    valid: list[Record] = []
    rejected: list[tuple[str, str]] = []
    dups = 0
    for r in records:
        ref = f"{getattr(r, 'kind', '?')}:{getattr(r, 'source_id', '?')}"
        if not isinstance(r, Record):
            rejected.append((ref, "not a Record"))
            continue
        if r.kind not in spec.kinds:
            rejected.append((ref, f"kind '{r.kind}' is not declared for category '{spec.key}'"))
            continue
        if not isinstance(r.source_id, str) or not r.source_id.strip() or len(r.source_id) > 512:
            rejected.append((ref, "missing or invalid source_id"))
            continue
        if not isinstance(r.identifiers, dict) or not isinstance(r.attributes, dict):
            rejected.append((ref, "identifiers/attributes must be objects"))
            continue
        try:
            r.attributes = json.loads(json.dumps(r.attributes, default=_json_default))
        except (TypeError, ValueError) as e:
            rejected.append((ref, f"attributes not serialisable: {e}"))
            continue
        r.identifiers = {str(k): str(v).strip() for k, v in r.identifiers.items() if v not in (None, "") and str(v).strip()}
        # a VMware guest's "serial number" is its BIOS UUID in disguise: expose it as one, so the
        # record can be matched to the VM that vCenter reports (whatever platform it came from)
        if "bios_uuid" not in r.identifiers:
            derived = vmware_bios_uuid_from_serial(r.identifiers.get("serial_number"))
            if derived:
                r.identifiers["bios_uuid"] = derived
                # ...and proves the machine is a VM, whatever the agent platform guessed from its OS
                if r.asset_type in ("windows_laptop", "windows_desktop", "physical_server"):
                    r.asset_type = "virtual_machine"
        r.name = (r.name or "")[:512]
        key = (r.kind, r.source_id)
        if key in seen:
            dups += 1
            continue
        seen.add(key)
        valid.append(r)
    return valid, rejected, dups


def _latest_incarnation_only(valid: list[Record], prefixes: list[str]) -> tuple[list[Record], list[tuple[str, str]]]:
    """For name-identified devices (VDI): when a source returns several records of one kind with
    the same computer name - a re-provisioned desktop and its stale predecessor - keep only the
    one most recently in contact. Applied only when every record in the group reports a contact
    time; otherwise all are kept. The dropped ones are counted and itemised on the run."""
    if not prefixes:
        return valid, []
    from app.engines import naming
    from app.engines.correlation import CANONICAL_ATTRS, _parse_iso

    def contact(r: Record):
        for k in CANONICAL_ATTRS["last_contact_at"]:
            ts = _parse_iso(r.attributes.get(k))
            if ts is not None:
                return ts
        return None

    groups: dict[tuple[str, str], list[Record]] = {}
    for r in valid:
        if r.asset_type is not None and naming.matches(r.name, prefixes):
            groups.setdefault((r.kind, naming.norm(r.name)), []).append(r)
    drop: dict[int, tuple[str, str]] = {}
    for (kind, name), group in groups.items():
        if len(group) < 2:
            continue
        times = [contact(r) for r in group]
        if any(t is None for t in times):
            continue
        keep = group[max(range(len(group)), key=lambda i: times[i])]
        for r in group:
            if r is not keep:
                drop[id(r)] = (f"{kind}:{r.source_id}",
                               f"older incarnation of name-identified device '{name}': superseded by {keep.source_id}")
    return [r for r in valid if id(r) not in drop], list(drop.values())


def _json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    raise TypeError(f"{type(o).__name__} is not JSON serialisable")


def _post_persist_hook(s: Session, run_id: uuid.UUID) -> None:
    """Seam used by tests to inject a failure midway through database processing."""


async def _drive(conn: Connector, client: GuardedClient, category: str, cursor: dict | None, full: bool,
                 timeout: float, progress: dict) -> CategoryResult:
    async def inner() -> CategoryResult:
        progress["stage"] = "authenticate"
        await conn.authenticate()
        progress["auth_ok"] = True
        progress["stage"] = "collect"
        return await conn.collect(category, cursor, full)

    try:
        return await asyncio.wait_for(inner(), timeout=timeout)
    finally:
        try:
            await asyncio.wait_for(conn.close(), timeout=15)
        except Exception as e:  # noqa: BLE001 - logout failures must not mask the collection outcome
            log.warning("connector_close_failed", error=str(e))
        await client.aclose()


def run_collection(
    instance_id: uuid.UUID,
    category: str,
    trigger: str = "schedule",
    force_full: bool = False,
    transport: Any = None,
    postprocess: bool = True,
) -> RunOutcome:
    lock_conn = get_engine().connect()
    key = _lock_key(instance_id, category)
    try:
        if not lock_conn.execute(text("select pg_try_advisory_lock(:k)"), {"k": key}).scalar():
            log.info("collection_overlap_skipped", instance_id=str(instance_id), category=category)
            return RunOutcome(None, "skipped", message="a collection for this instance/category is already running")
        try:
            return _run_locked(instance_id, category, trigger, force_full, transport, postprocess)
        finally:
            lock_conn.execute(text("select pg_advisory_unlock(:k)"), {"k": key})
            lock_conn.commit()
    finally:
        lock_conn.close()


_partitions_checked: dict[str, object] = {}


def _ensure_partitions_daily() -> None:
    """Safety net: history partitions normally come from the scheduler, but a collection must
    never fail because the scheduler was down across a month boundary."""
    today = utcnow().date()
    if _partitions_checked.get("day") != today:
        from app.engines import retention
        with session_scope() as s:
            retention.ensure_partitions(s)
        _partitions_checked["day"] = today


def _run_locked(instance_id, category, trigger, force_full, transport, postprocess) -> RunOutcome:
    now = utcnow()
    _ensure_partitions_daily()
    with session_scope() as s:
        inst = s.get(IntegrationInstance, instance_id)
        if inst is None or inst.deleted_at is not None:
            return RunOutcome(None, "skipped", message="instance not found")
        if not inst.enabled and trigger == "schedule":
            return RunOutcome(None, "skipped", message="instance disabled")
        cls = get_connector_class(inst.type_key)
        spec = _category(cls, category)
        sched = s.execute(
            select(CollectionSchedule).where(
                CollectionSchedule.instance_id == instance_id, CollectionSchedule.category == category
            )
        ).scalar_one_or_none()
        cursor = dict(sched.cursor) if sched and sched.cursor else None
        # A category read in rounds never has a full run, so "no full run yet" must not make every run a full
        # one: that discarded the connector's place each time and it re-read the same part for ever.
        rounds = spec.works_in_rounds
        full = not rounds and (
            force_full or not spec.supports_incremental or cursor is None or sched is None
            or sched.last_full_at is None
            or now - sched.last_full_at >= timedelta(hours=sched.full_every_hours)
        )
        # any run left "running" for this key is orphaned: we hold the lock, so its worker is gone
        s.execute(
            update(CollectionRun)
            .where(CollectionRun.instance_id == instance_id, CollectionRun.category == category,
                   CollectionRun.status == "running")
            .values(status="abandoned", finished_at=now, error_class="worker_lost",
                    error_message="Worker stopped before the collection finished; no data from this run was applied")
        )
        previous = s.execute(
            select(func.count()).select_from(SourceRecord).where(
                SourceRecord.instance_id == instance_id, SourceRecord.category == category,
                SourceRecord.missing_since.is_(None))
        ).scalar_one()
        run = CollectionRun(
            instance_id=instance_id, category=category, trigger=trigger, is_full=full, started_at=now,
            previous_count=previous, expected_count=(inst.expected_counts or {}).get(category),
            worker=socket.gethostname(),
        )
        s.add(run)
        s.flush()
        run_id = run.id
        timeout = float(inst.timeout_seconds)
        try:
            conn, client = build_connector(inst, transport)
            if spec.uploaded:
                conn.upload = latest_upload(s, instance_id, category)
        except Exception as e:  # noqa: BLE001 - config/credential problems are a failed run, not a crash
            run.status, run.stage = "failed", "configure"
            run.error_class, run.error_message = "configuration_error", _safe_msg(e)
            run.finished_at = utcnow()
            conn = None
    if conn is None:
        _after_failure(run_id, postprocess)
        return RunOutcome(run_id, "failed", message="configuration error")

    progress: dict[str, Any] = {"stage": "connect"}
    result: CategoryResult | None = None
    err: BaseException | None = None
    try:
        result = asyncio.run(_drive(conn, client, category, cursor if rounds or not full else None, full, timeout, progress))
        if not isinstance(result, CategoryResult):
            raise IntegrationError("connector returned an invalid result object")
    except TimeoutError:
        err = IntegrationError(f"Collection exceeded the configured timeout of {int(timeout)}s")
        err.error_class = "timeout"  # type: ignore[attr-defined]
        err.retryable = True  # type: ignore[attr-defined]
    except IntegrationError as e:
        err = e
    except Exception as e:  # noqa: BLE001 - connector bug: record, never crash the worker
        log.exception("connector_unhandled_error", instance_id=str(instance_id), category=category)
        err = IntegrationError(f"Unhandled connector error: {type(e).__name__}: {e}")
        err.error_class = "connector_error"  # type: ignore[attr-defined]

    stats = client.stats()
    if err is not None:
        ec = getattr(err, "error_class", "integration_error")
        with session_scope() as s:
            run = s.get(CollectionRun, run_id)
            run.status = "unsupported" if isinstance(err, CapabilityUnsupported) else "failed"
            run.stage = progress["stage"]
            run.error_class, run.error_message = ec, _safe_msg(err)
            run.connection_ok = ec not in ("connection_failed", "timeout", "destination_not_allowed") or bool(
                stats["http_statuses"])
            run.auth_ok = False if ec == "authentication_failed" else progress.get("auth_ok")
            run.permissions_ok = False if ec == "permission_denied" else None
            _finish(run, stats)
            s.add(CollectionError(run_id=run_id, instance_id=instance_id, stage=run.stage,
                                  error_class=ec, message=run.error_message))
        _after_failure(run_id, postprocess)
        return RunOutcome(run_id, "failed", retryable=bool(getattr(err, "retryable", False)), message=str(err))

    assert result is not None
    valid, rejected, dups = _validate(result.records, spec)
    with session_scope() as s:
        from app.engines import naming
        vdi_prefixes = naming.settings(s)["name_prefixes"]
    valid, superseded_by_name = _latest_incarnation_only(valid, vdi_prefixes)
    dups += len(superseded_by_name)
    rejected_all = [(i.ref, i.reason) for i in result.rejected] + rejected
    warnings = list(result.warnings)
    received = len(result.records) + len(result.rejected)
    prev = None
    with session_scope() as s:
        prev = s.get(CollectionRun, run_id).previous_count or 0
    unexpected_empty = result.is_full and received == 0 and prev > 0 and result.source_reported_count != 0
    if unexpected_empty:
        warnings.append(
            f"Source returned no records but {prev} were present previously and the source did not confirm a "
            "zero total; treated as an incomplete collection (no records were marked missing)"
        )
    # Records the connector deliberately left out (stale duplicates, non-device entries) *were* retrieved:
    # they are accounted for as skipped, so they must not make the collection look incomplete.
    skipped_total = sum(_skipped_records(i) for i in result.skipped)
    count_mismatch = (
        result.is_full and result.source_reported_count is not None
        and received + skipped_total != result.source_reported_count
    )
    if count_mismatch:
        warnings.append(f"Source reports {result.source_reported_count} records but {received + skipped_total} were "
                        f"retrieved" + (f" ({skipped_total} of them deliberately skipped)" if skipped_total else ""))
    if not config_verify(conn):
        warnings.append("TLS certificate verification is disabled for this instance")
    complete = result.pagination_complete and not unexpected_empty and not count_mismatch

    # ---- persist (single transaction) ---------------------------------------
    try:
        with session_scope() as s:
            counts = _persist(s, run_id, instance_id, conn.type_key, spec, valid, result, complete)
            _post_persist_hook(s, run_id)
    except Exception as e:  # noqa: BLE001
        log.exception("collection_persist_failed", run_id=str(run_id))
        with session_scope() as s:
            run = s.get(CollectionRun, run_id)
            run.status, run.stage = "failed", "persist"
            run.error_class = "persistence_error"
            run.error_message = f"Database processing failed and was rolled back; no data from this run was applied ({type(e).__name__})"
            run.connection_ok = run.auth_ok = True
            run.received_count = received
            _finish(run, stats)
            s.add(CollectionError(run_id=run_id, instance_id=instance_id, stage="persist",
                                  error_class="persistence_error", message=_safe_msg(e)))
        _after_failure(run_id, postprocess)
        return RunOutcome(run_id, "failed", retryable=True, message="persistence failed")

    # ---- finalise + independent verification ---------------------------------
    with session_scope() as s:
        run = s.get(CollectionRun, run_id)
        persisted = s.execute(
            select(func.count()).select_from(SourceRecord).where(SourceRecord.last_seen_run_id == run_id)
        ).scalar_one()
        run.connection_ok = run.auth_ok = run.permissions_ok = True
        run.stage = "complete"
        run.pagination_complete = result.pagination_complete
        run.source_reported_count = result.source_reported_count
        run.received_count = received
        run.unique_count = len(valid)
        run.processed_count = len(valid)
        run.rejected_count = len(rejected_all)
        run.skipped_count = skipped_total  # records, not lines: one line can stand for many ("4 monitors left out")
        run.duplicate_count = dups
        run.persisted_count = persisted
        run.new_count, run.changed_count, run.missing_count = counts["new"], counts["changed"], counts["missing"]
        if persisted != len(valid):
            warnings.append(f"Persistence verification failed: {len(valid)} processed but {persisted} found in database")
            complete = False
        run.warnings = warnings
        run.status = "success" if complete and not rejected_all else "partial"
        _finish(run, stats)
        rows = [("validate", "record_rejected", ref, reason) for ref, reason in rejected_all]
        rows += [("collect", "record_skipped", i.ref, i.reason) for i in result.skipped]
        rows += [("validate", "superseded_by_name", ref, reason) for ref, reason in superseded_by_name]
        for stage, ec, ref, reason in rows[:MAX_ERROR_ROWS]:
            s.add(CollectionError(run_id=run_id, instance_id=instance_id, stage=stage, error_class=ec,
                                  message=reason, record_ref=str(ref)[:512]))
        if len(rows) > MAX_ERROR_ROWS:
            s.add(CollectionError(run_id=run_id, instance_id=instance_id, stage="validate",
                                  error_class="detail_truncated",
                                  message=f"{len(rows) - MAX_ERROR_ROWS} further rejected/skipped records not itemised; "
                                          "totals on the run are complete"))
        if dups - len(superseded_by_name) > 0:
            s.add(CollectionError(run_id=run_id, instance_id=instance_id, stage="validate", error_class="duplicates",
                                  message=f"{dups - len(superseded_by_name)} duplicate records returned by source"))
        status = run.status
    if postprocess:
        run_postprocess(run_id)
    return RunOutcome(run_id, status, more=bool(result.more) and spec.works_in_rounds)


def _skipped_records(issue: Any) -> int:
    """How many source records one 'skipped' line stands for (1 unless the connector says otherwise)."""
    n = (issue.detail or {}).get("count", 1)
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 1


def config_verify(conn: Connector) -> bool:
    return bool(getattr(conn.config, "verify_tls", True))


def _safe_msg(e: BaseException) -> str:
    return str(e)[:2000]


def _finish(run: CollectionRun, stats: dict) -> None:
    run.finished_at = utcnow()
    run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
    run.request_count = stats["request_count"]
    run.retry_count = stats["retry_count"]
    run.http_statuses = stats["http_statuses"]


def _persist(s: Session, run_id, instance_id, type_key: str, spec: CategorySpec, valid: list[Record],
             result: CategoryResult, complete: bool) -> dict[str, int]:
    now = utcnow()
    existing = {
        (k, sid): (rid, h, ms, name, attrs, idents)
        for rid, k, sid, h, ms, name, attrs, idents in s.execute(
            select(SourceRecord.id, SourceRecord.kind, SourceRecord.source_id, SourceRecord.content_hash,
                   SourceRecord.missing_since, SourceRecord.name, SourceRecord.attributes, SourceRecord.identifiers)
            .where(SourceRecord.instance_id == instance_id, SourceRecord.category == spec.key)
        )
    }
    new = changed = 0
    unchanged_ids: list[int] = []
    updates: list[dict] = []
    changes: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    for r in valid:
        key = (r.kind, r.source_id)
        seen_keys.add(key)
        cur = existing.get(key)
        # "<something>_since": FIRST_SEEN asks for the time this collector first saw the condition. It is
        # carried forward from the stored record while the condition lasts, and starts now otherwise.
        # KEEP_FIRST_SEEN is for a reading that says nothing either way (the source returned no verdict):
        # the stored time stays as it is, so one empty reading cannot restart the clock.
        for k, v in r.attributes.items():
            if v in (FIRST_SEEN, KEEP_FIRST_SEEN):
                prev = (cur[4] or {}).get(k) if cur is not None else None
                carried = prev if isinstance(prev, str) and prev not in (FIRST_SEEN, KEEP_FIRST_SEEN) else None
                r.attributes[k] = carried if carried or v == KEEP_FIRST_SEEN else now.strftime("%Y-%m-%dT%H:%M:%SZ")
        h = content_hash(r)
        if cur is None:
            stmt = pg_insert(SourceRecord).values(
                instance_id=instance_id, integration_type=type_key, category=spec.key, kind=r.kind,
                source_id=r.source_id, name=r.name, asset_type=r.asset_type, identifiers=r.identifiers,
                attributes=r.attributes, content_hash=h, source_url=r.source_url,
                source_updated_at=r.source_updated_at, first_seen_at=now, last_seen_at=now, last_changed_at=now,
                last_seen_run_id=run_id,
            ).on_conflict_do_update(  # same kind+id previously stored under another category
                index_elements=["instance_id", "kind", "source_id"],
                set_={"category": spec.key, "name": r.name, "asset_type": r.asset_type, "identifiers": r.identifiers,
                      "attributes": r.attributes, "content_hash": h, "last_seen_at": now, "last_changed_at": now,
                      "last_seen_run_id": run_id, "missing_since": None},
            ).returning(SourceRecord.id)
            rid = s.execute(stmt).scalar_one()
            changes.append({"source_record_id": rid, "instance_id": instance_id, "run_id": run_id,
                            "changed_at": now, "change_type": "created", "diff": {}})
            new += 1
            continue
        rid, old_hash, missing_since, old_name, old_attrs, old_idents = cur
        if old_hash != h:
            d = _diff(old_attrs or {}, r.attributes)
            idd = _diff(old_idents or {}, r.identifiers)
            if idd:
                d["_identifiers"] = idd
            if old_name != r.name:
                d["_name"] = {"old": old_name, "new": r.name}
            updates.append({"id": rid, "name": r.name, "asset_type": r.asset_type, "identifiers": r.identifiers,
                            "attributes": r.attributes, "content_hash": h, "source_url": r.source_url,
                            "source_updated_at": r.source_updated_at, "last_seen_at": now, "last_changed_at": now,
                            "last_seen_run_id": run_id, "missing_since": None})
            changes.append({"source_record_id": rid, "instance_id": instance_id, "run_id": run_id,
                            "changed_at": now, "change_type": "updated", "diff": d})
            changed += 1
        else:
            unchanged_ids.append(rid)
        if missing_since is not None:
            changes.append({"source_record_id": rid, "instance_id": instance_id, "run_id": run_id,
                            "changed_at": now, "change_type": "returned", "diff": {}})
    for i in range(0, len(updates), 2000):  # bulk UPDATE by primary key (executemany)
        s.execute(update(SourceRecord), updates[i:i + 2000])
    for i in range(0, len(unchanged_ids), 5000):
        s.execute(update(SourceRecord).where(SourceRecord.id.in_(unchanged_ids[i:i + 5000])).values(
            last_seen_at=now, last_seen_run_id=run_id, missing_since=None))

    missing = 0
    if result.is_full and complete:
        gone = [rid for key, (rid, _h, ms, *_x) in existing.items() if key not in seen_keys and ms is None]
        for i in range(0, len(gone), 5000):
            s.execute(update(SourceRecord).where(SourceRecord.id.in_(gone[i:i + 5000])).values(missing_since=now))
        changes += [{"source_record_id": rid, "instance_id": instance_id, "run_id": run_id, "changed_at": now,
                     "change_type": "missing", "diff": {}} for rid in gone]
        missing = len(gone)
    if changes:
        s.execute(insert(SourceRecordChange), changes)

    # relationships: replace those originating from the records seen in this run
    rel_rows = [
        {"instance_id": instance_id, "from_kind": r.kind, "from_source_id": r.source_id, "relation": rel,
         "to_kind": tk, "to_source_id": tid}
        for r in valid for (rel, tk, tid) in r.relationships
    ]
    if valid and (rel_rows or result.is_full):
        kinds = {r.kind for r in valid}
        ids = [r.source_id for r in valid]
        for i in range(0, len(ids), 5000):
            s.execute(text(
                "delete from record_relationships where instance_id = :i and from_kind = any(:k) "
                "and from_source_id = any(:ids)"), {"i": instance_id, "k": list(kinds), "ids": ids[i:i + 5000]})
        if rel_rows:
            s.execute(pg_insert(RecordRelationship).on_conflict_do_nothing(), rel_rows)

    if result.metrics:
        rows = {}
        for m in result.metrics:
            ts = m.ts or now
            rows[(ts, m.record_kind, m.source_id, m.metric)] = {
                "ts": ts, "instance_id": instance_id, "record_kind": m.record_kind, "source_id": m.source_id,
                "metric": m.metric, "value": float(m.value)}
        s.execute(pg_insert(MetricObservation).on_conflict_do_nothing(), list(rows.values()))

    sched = s.execute(select(CollectionSchedule).where(
        CollectionSchedule.instance_id == instance_id, CollectionSchedule.category == spec.key)).scalar_one_or_none()
    if sched is not None:
        if result.cursor is not None:
            sched.cursor = result.cursor
        if result.is_full and complete:
            sched.last_full_at = now
    return {"new": new, "changed": changed, "missing": missing}


def _after_failure(run_id: uuid.UUID, postprocess: bool) -> None:
    if postprocess:
        run_postprocess(run_id)


def run_postprocess(run_id: uuid.UUID) -> None:
    """Correlation -> checks/issues -> assurance -> notifications. Each stage is isolated so a
    failure in one is recorded and does not hide the others."""
    from app.engines import assurance, checks, correlation, notifications

    def stage(name: str, fn) -> Any:
        try:
            with session_scope() as s:
                return fn(s)
        except Exception as e:  # noqa: BLE001
            log.exception("postprocess_failed", stage=name, run_id=str(run_id))
            with session_scope() as s:
                run = s.get(CollectionRun, run_id)
                s.add(CollectionError(run_id=run_id, instance_id=run.instance_id, stage=f"postprocess:{name}",
                                      error_class="postprocess_error", message=_safe_msg(e)))
                run.warnings = [*run.warnings, f"Post-processing stage '{name}' failed: results for this run are incomplete"]
            return None

    with session_scope() as s:
        run = s.get(CollectionRun, run_id)
        ok = run.status in ("success", "partial")
    if ok:
        stage("correlation", lambda s: correlation.correlate_run(s, run_id))
        stage("presence", lambda s: correlation.sync_asset_presence(s))
    evaluated = stage("checks", lambda s: checks.evaluate_for_run(s, run_id))
    stage("assurance", lambda s: assurance.evaluate_run(s, run_id, evaluated))
    stage("notifications", lambda s: notifications.on_run_finished(s, run_id))


def reap_abandoned(s: Session, now: datetime | None = None) -> int:
    """Mark runs stuck in ``running`` far beyond their timeout as abandoned (worker/scheduler restart)."""
    now = now or utcnow()
    n = 0
    q = select(CollectionRun, IntegrationInstance.timeout_seconds).join(
        IntegrationInstance, IntegrationInstance.id == CollectionRun.instance_id
    ).where(CollectionRun.status == "running")
    for run, timeout in s.execute(q):
        if now - run.started_at > timedelta(seconds=timeout * 2 + 120):
            run.status, run.finished_at = "abandoned", now
            run.error_class = "worker_lost"
            run.error_message = "Worker stopped before the collection finished; no data from this run was applied"
            s.add(CollectionError(run_id=run.id, instance_id=run.instance_id, stage=run.stage,
                                  error_class="worker_lost", message=run.error_message))
            n += 1
    return n
