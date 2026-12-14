"""Data assurance engine.

Answers a different question from the health checks: *can the data be trusted?*
For each collection it reconciles every stage -

    source reported -> received -> unique -> processed -> persisted -> evaluated (+ excluded)

and compares against the previous collection, 7/30 day baselines and configured
expectations. "Verified" is only awarded when an independent authoritative source count
exists and every stage reconciles. A clean run without an independent count is reported as
"independent verification unavailable" - never as verified.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import AssuranceResult, CollectionRun, CollectionSchedule, IntegrationInstance, SourceRecord

STATUSES = ("verified", "verified_with_exceptions", "partial", "failed", "stale", "not_collected", "unverifiable")
STATUS_LABELS = {
    "verified": "Verified", "verified_with_exceptions": "Verified with exceptions", "partial": "Partial",
    "failed": "Failed", "stale": "Stale", "not_collected": "Not yet collected",
    "unverifiable": "Independent verification unavailable",
}


def _baseline(s: Session, instance_id, category: str, since: datetime) -> float | None:
    v = s.execute(select(func.avg(CollectionRun.unique_count)).where(
        CollectionRun.instance_id == instance_id, CollectionRun.category == category,
        CollectionRun.status == "success", CollectionRun.is_full.is_(True), CollectionRun.started_at >= since)).scalar()
    return float(v) if v is not None else None


def _store(s: Session, r: AssuranceResult) -> AssuranceResult:
    s.execute(update(AssuranceResult).where(
        AssuranceResult.instance_id == r.instance_id, AssuranceResult.category == r.category,
        AssuranceResult.is_latest.is_(True)).values(is_latest=False))
    r.is_latest = True
    s.add(r)
    s.flush()
    return r


def evaluate_run(s: Session, run_id: uuid.UUID, evaluated: dict[str, int] | None = None) -> AssuranceResult:
    run = s.get(CollectionRun, run_id)
    inst = s.get(IntegrationInstance, run.instance_id)
    now = utcnow()
    last_success = s.execute(select(func.max(CollectionRun.finished_at)).where(
        CollectionRun.instance_id == run.instance_id, CollectionRun.category == run.category,
        CollectionRun.status == "success")).scalar()
    exceptions: list[dict[str, Any]] = []

    def exc(code: str, message: str, **kw: Any) -> None:
        exceptions.append({"code": code, "message": message, **kw})

    if run.source_reported_count is not None:
        expected, basis = run.source_reported_count, "source"
    elif run.expected_count is not None:
        expected, basis = run.expected_count, "configured"
    elif run.previous_count:
        expected, basis = run.previous_count, "historical"
    else:
        expected, basis = None, "none"

    res = AssuranceResult(
        run_id=run.id, instance_id=run.instance_id, category=run.category, evaluated_at=now,
        expected_count=expected, expected_basis=basis, previous_count=run.previous_count,
        last_success_at=last_success,
        baseline_7d=_baseline(s, run.instance_id, run.category, now - timedelta(days=7)),
        baseline_30d=_baseline(s, run.instance_id, run.category, now - timedelta(days=30)),
    )
    evidence: dict[str, Any] = {
        "run_id": str(run.id), "run_status": run.status, "trigger": run.trigger, "is_full": run.is_full,
        "started_at": run.started_at.isoformat(), "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "duration_ms": run.duration_ms, "connection_ok": run.connection_ok, "auth_ok": run.auth_ok,
        "permissions_ok": run.permissions_ok, "request_count": run.request_count, "retry_count": run.retry_count,
        "http_statuses": run.http_statuses, "pagination_complete": run.pagination_complete,
        "source_reported_count": run.source_reported_count, "configured_expected_count": run.expected_count,
        "rejected": run.rejected_count, "skipped": run.skipped_count, "duplicates": run.duplicate_count,
        "new": run.new_count, "changed": run.changed_count, "missing": run.missing_count,
        "warnings": run.warnings, "error_class": run.error_class, "error_message": run.error_message,
    }

    if run.status in ("failed", "abandoned"):
        res.status = "failed"
        exc("collection_failed", f"{run.error_class}: {run.error_message}", stage=run.stage)
    elif run.status == "unsupported":
        res.status = "not_collected"
        exc("capability_unsupported", run.error_message or "category not supported by this instance")
    else:
        res.received_count, res.unique_count = run.received_count, run.unique_count
        res.processed_count, res.persisted_count = run.processed_count, run.persisted_count
        # independent re-count of what the database now holds for this category
        db_present = s.execute(select(func.count()).select_from(SourceRecord).where(
            SourceRecord.instance_id == run.instance_id, SourceRecord.category == run.category,
            SourceRecord.missing_since.is_(None))).scalar_one()
        evidence["database_present_count"] = db_present
        if evaluated is not None:
            res.evaluated_count, res.excluded_count = evaluated.get("evaluated"), evaluated.get("excluded")
            evidence["evaluation"] = evaluated
        else:
            exc("evaluation_missing", "Health check evaluation did not complete for this run")
        reconciles = True
        if run.received_count != run.unique_count + run.duplicate_count + run.rejected_count:
            reconciles = False
            exc("stage_mismatch", "received != unique + duplicates + rejected")
        if run.persisted_count != run.processed_count:
            reconciles = False
            exc("persistence_mismatch", f"{run.processed_count} processed but {run.persisted_count} persisted")
        if run.is_full and run.status == "success" and db_present != run.unique_count:
            reconciles = False
            exc("database_mismatch", f"database holds {db_present} current records, collection returned {run.unique_count}")
        if evaluated is not None and evaluated.get("population") is not None and \
                evaluated["population"] != (evaluated.get("evaluated", 0) + evaluated.get("excluded", 0)):
            reconciles = False
            exc("evaluation_mismatch", "evaluated + excluded != records present")
        # Records a connector deliberately left out (stale duplicates, non-device entries) were retrieved
        # from the source too: they count towards its total, exactly as the collection itself counts them.
        retrieved = (run.received_count or 0) + (run.skipped_count or 0)
        if run.source_reported_count is not None and run.is_full and retrieved != run.source_reported_count:
            exc("source_count_mismatch",
                f"source reports {run.source_reported_count} records, {retrieved} retrieved"
                + (f" ({run.skipped_count} of them deliberately skipped)" if run.skipped_count else ""))
        if run.pagination_complete is False:
            exc("pagination_incomplete", "pagination did not reach the end of the source data")
        if run.rejected_count:
            exc("records_rejected", f"{run.rejected_count} record(s) failed validation", count=run.rejected_count)
        if run.skipped_count:
            exc("records_skipped", f"{run.skipped_count} record(s) deliberately skipped", count=run.skipped_count)
        if run.duplicate_count:
            exc("duplicates", f"{run.duplicate_count} duplicate record(s) returned by source", count=run.duplicate_count)
        if run.expected_count is not None and run.is_full and run.unique_count != run.expected_count:
            exc("configured_expectation", f"configured expectation is {run.expected_count}, collected {run.unique_count}")
        if run.is_full and run.previous_count:
            res.pct_change = round((run.unique_count - run.previous_count) * 100.0 / run.previous_count, 2)
            tol = inst.count_change_tolerance_pct
            if abs(res.pct_change) > tol:
                direction = "reduction" if res.pct_change < 0 else "increase"
                exc(f"unexpected_{direction}",
                    f"record count changed {res.pct_change:+.1f}% vs previous collection (tolerance ±{tol:g}%)")
        if run.missing_count:
            exc("records_missing", f"{run.missing_count} previously known record(s) no longer returned by source "
                                   "(flagged missing, not deleted)", count=run.missing_count)
        for w in run.warnings or []:
            # A disabled TLS check is a security notice about the connection, not evidence that
            # records were lost or altered in collection: it stays on the run and in this
            # evidence as a warning, but does not lower the data assurance status.
            if "Post-processing" in w:
                exc("warning", w)
        notices = [w for w in run.warnings or [] if "TLS" in w]
        if notices:
            evidence["notices"] = notices
        if run.status == "partial" or not reconciles:
            res.status = "partial"
        elif basis != "source":
            res.status = "unverifiable"
        elif exceptions:
            res.status = "verified_with_exceptions"
        else:
            res.status = "verified"
    res.exceptions, res.evidence = exceptions, evidence
    return _store(s, res)


def freshness_sweep(s: Session, now: datetime | None = None) -> int:
    """Flag categories whose last successful collection is older than the instance's stale
    threshold, and categories that have never been collected."""
    now = now or utcnow()
    n = 0
    q = select(CollectionSchedule, IntegrationInstance).join(
        IntegrationInstance, IntegrationInstance.id == CollectionSchedule.instance_id
    ).where(IntegrationInstance.deleted_at.is_(None))
    for sched, inst in s.execute(q):
        latest = s.execute(select(AssuranceResult).where(
            AssuranceResult.instance_id == inst.id, AssuranceResult.category == sched.category,
            AssuranceResult.is_latest.is_(True))).scalar_one_or_none()
        last_ok = s.execute(select(func.max(CollectionRun.finished_at)).where(
            CollectionRun.instance_id == inst.id, CollectionRun.category == sched.category,
            CollectionRun.status.in_(("success", "partial")))).scalar()
        if latest is None:
            _store(s, AssuranceResult(
                instance_id=inst.id, category=sched.category, evaluated_at=now, status="not_collected",
                exceptions=[{"code": "not_collected", "message": "integration disabled" if not inst.enabled
                             else "no collection has completed yet"}], evidence={}))
            n += 1
            continue
        if latest.status in ("stale", "not_collected", "failed"):
            continue
        ref = last_ok or latest.evaluated_at
        from app.engines.checks import freshness_limit
        from app.integrations.base import upload_stale_minutes
        by_upload = upload_stale_minutes(inst.type_key, sched.category, inst.config)
        # an uploaded category is as old as its latest file; anything else is relative to its schedule
        limit = by_upload or freshness_limit(sched.interval_minutes, inst.stale_after_minutes)
        if now - ref > timedelta(minutes=limit):
            age = int((now - ref).total_seconds() // 60)
            why = (f"the latest file was uploaded {age // 1440} days ago (a new one is expected every {limit // 1440} days)"
                   if by_upload else f"last usable collection was {age} minutes ago "
                                     f"(threshold {limit}; collected every {sched.interval_minutes} minutes)")
            _store(s, AssuranceResult(
                run_id=latest.run_id, instance_id=inst.id, category=sched.category, evaluated_at=now, status="stale",
                expected_count=latest.expected_count, expected_basis=latest.expected_basis,
                received_count=latest.received_count, unique_count=latest.unique_count,
                processed_count=latest.processed_count, persisted_count=latest.persisted_count,
                evaluated_count=latest.evaluated_count, excluded_count=latest.excluded_count,
                previous_count=latest.previous_count, pct_change=latest.pct_change, last_success_at=last_ok,
                exceptions=[{"code": "stale", "message": f"{why}{'' if inst.enabled else '; integration is disabled'}"}],
                evidence={"previous_status": latest.status, "previous_result_id": latest.id}))
            if inst.enabled:
                from app.engines import notifications
                notifications.emit(s, "data_stale", f"Stale data: {inst.name} / {sched.category}",
                                   {"instance": inst.name, "category": sched.category, "minutes_since_last_collection": age},
                                   dedupe_key=f"data_stale:{inst.id}:{sched.category}", severity="warning",
                                   integration_type=inst.type_key, now=now)
            n += 1
    return n


def overall_status(statuses: list[str]) -> str:
    """Worst-of roll-up used for summaries. Order documents the methodology."""
    order = ["failed", "partial", "stale", "not_collected", "unverifiable", "verified_with_exceptions", "verified"]
    for st in order:
        if st in statuses:
            return st
    return "not_collected"


def completeness(rows: list[AssuranceResult]) -> dict[str, Any]:
    """Data collection completeness = categories with a usable current collection / all scheduled categories."""
    total = len(rows)
    usable = sum(1 for r in rows if r.status in ("verified", "verified_with_exceptions", "unverifiable"))
    return {"usable": usable, "total": total, "pct": round(usable * 100.0 / total, 1) if total else None,
            "method": "categories whose latest collection is complete and current ÷ all scheduled categories"}
