"""Collection scheduler and periodic housekeeping.

A single Celery beat entry calls :func:`tick` every 30 seconds. All real schedules live in
the database (per instance+category collection intervals, report cron expressions with
their own timezone), so they are configurable at runtime and survive restarts: anything
due while the scheduler was down simply fires on the next tick.
"""
from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.db import session_scope, utcnow
from app.integrations.base import is_uploaded
from app.models import CollectionSchedule, IntegrationInstance, JobFailure, SystemSetting

log = structlog.get_logger("scheduler")


def next_daily(at: str, after: datetime) -> datetime:
    """The next time the clock reads ``at`` ("HH:MM") in the application's timezone - 10:00 is 10:00 local in
    winter and in summer."""
    from app.core.config import get_settings
    from app.engines.reporting import next_fire
    hh, mm = at.split(":")
    return next_fire(f"{int(mm)} {int(hh)} * * *", get_settings().timezone, after)


def dispatch_due_collections(now: datetime, enqueue: Callable[[str, str, bool], None]) -> int:
    n = 0
    with session_scope() as s:
        q = (select(CollectionSchedule, IntegrationInstance)
             .join(IntegrationInstance, IntegrationInstance.id == CollectionSchedule.instance_id)
             .where(CollectionSchedule.enabled.is_(True), IntegrationInstance.enabled.is_(True),
                    IntegrationInstance.deleted_at.is_(None),
                    (CollectionSchedule.next_run_at.is_(None)) | (CollectionSchedule.next_run_at <= now))
             .with_for_update(of=CollectionSchedule, skip_locked=True))
        for sched, inst in s.execute(q):
            if is_uploaded(inst.type_key, sched.category):
                # data arrives when a file is uploaded: re-reading the same file on a timer would make old
                # data look freshly collected
                sched.enabled, sched.next_run_at = False, None
                continue
            if sched.daily_at:
                nxt = next_daily(sched.daily_at, now)
                if sched.next_run_at is None:
                    sched.next_run_at = nxt  # just given a time of day: wait for it, do not collect now
                    continue
                sched.next_run_at = nxt
                enqueue(str(inst.id), sched.category, False)
                n += 1
                continue
            # small jitter spreads load; overlap is still prevented by the per-category lock
            sched.next_run_at = now + timedelta(minutes=sched.interval_minutes, seconds=random.uniform(0, 20))  # noqa: S311
            enqueue(str(inst.id), sched.category, False)
            n += 1
    return n


def _gated(name: str, every: timedelta, now: datetime, fn: Callable[[], object]) -> None:
    key = f"scheduler.last.{name}"
    with session_scope() as s:
        row = s.get(SystemSetting, key)
        last = datetime.fromisoformat(row.value) if row and row.value else None
        if last is not None and now - last < every:
            return
        s.execute(pg_insert(SystemSetting).values(key=key, value=now.isoformat())
                  .on_conflict_do_update(index_elements=["key"], set_={"value": now.isoformat(), "updated_at": now}))
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - one failing job must not stop the others
        log.exception("scheduled_job_failed", job=name)
        with session_scope() as s:
            s.add(JobFailure(task=f"scheduler.{name}", args={}, error=f"{type(e).__name__}: {e}"[:2000]))


def _in_session(fn: Callable) -> Callable[[], None]:
    def run() -> None:
        with session_scope() as s:
            fn(s)
    return run


def tick(now: datetime | None = None, enqueue: Callable[[str, str, bool], None] | None = None) -> dict:
    from app.core import audit
    from app.engines import (
        assurance,
        checks,
        collection,
        correlation,
        coverage,
        issues,
        notifications,
        reporting,
        retention,
    )

    now = now or utcnow()
    if enqueue is None:
        from app.worker.tasks import collect
        def enqueue(i: str, c: str, full: bool) -> None:  # noqa: E306
            collect.apply_async(args=[i, c], kwargs={"force_full": full})
    dispatched = dispatch_due_collections(now, enqueue)
    m = timedelta(minutes=1)
    _gated("reports", m / 2, now, _in_session(lambda s: reporting.run_due_reports(s, now)))
    _gated("expiry", m, now, _in_session(lambda s: issues.expire_sweep(s, now)))
    _gated("notify", m / 2, now, _in_session(lambda s: notifications.deliver_pending(s, now)))
    _gated("digest", m, now, _in_session(lambda s: notifications.digest_sweep(s, now)))
    _gated("escalation", 5 * m, now, _in_session(lambda s: notifications.escalation_sweep(s, now)))
    _gated("reaper", 2 * m, now, _in_session(lambda s: collection.reap_abandoned(s, now)))
    _gated("freshness", 5 * m, now, _in_session(lambda s: assurance.freshness_sweep(s, now)))
    _gated("check_sweep", 15 * m, now, _in_session(lambda s: checks.sweep(s, now)))
    # keep matching independent of the order integrations were collected in, and the review queue current
    _gated("recorrelate", 5 * m, now, _in_session(
        lambda s: (correlation.sync_asset_presence(s), correlation.apply_rules(s, audit.SYSTEM, audit_when_idle=False))))
    _gated("coverage", 5 * m, now, _in_session(lambda s: coverage.evaluate_coverage(s, now)))
    _gated("partitions", timedelta(hours=12), now, _in_session(lambda s: retention.ensure_partitions(s, now)))
    _gated("rollups", timedelta(hours=1), now, _in_session(lambda s: retention.rollup_metrics(s, now)))
    _gated("retention", timedelta(hours=24), now, _in_session(lambda s: retention.run_retention(s, now)))
    _gated("daily_stats", timedelta(hours=1), now,
           _in_session(lambda s: reporting.record_daily_stats(s, reporting.build_summary(s, now), now)))
    _gated("review_reminder", timedelta(hours=1), now, _in_session(lambda s: _review_reminder(s, now)))
    return {"dispatched": dispatched}


def _review_reminder(s, now: datetime) -> None:
    """Notify if the daily review is still open in the afternoon (operational timezone)."""
    from zoneinfo import ZoneInfo

    from app.core.config import get_settings
    from app.engines import notifications, reporting
    from app.models import DailyReview

    local = now.astimezone(ZoneInfo(get_settings().timezone))
    row = s.get(SystemSetting, "daily_review")
    hour = (row.value or {}).get("reminder_hour") if row and isinstance(row.value, dict) else None
    if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
        hour = 14  # nothing usable stored: the default, never an error that stops the scheduler tick
    if local.hour < hour:
        return
    day = reporting.operational_date(now)
    from sqlalchemy import func

    from app.models import Issue, IssueTicket
    unticketed = s.execute(select(func.count()).select_from(Issue).where(
        Issue.technical_state == "open", Issue.id.not_in(select(IssueTicket.issue_id)))).scalar_one()
    if unticketed:
        notifications.emit(s, "issues_without_ticket", f"{unticketed} open issue(s) have no helpdesk ticket reference",
                           {"count": unticketed, "url": get_settings().public_url + "/issues?has_ticket=false"},
                           dedupe_key=f"issues_without_ticket:{day}", severity="warning", now=now)
    rev = s.execute(select(DailyReview).where(DailyReview.operational_date == day)).scalar_one_or_none()
    if rev is None or not rev.state.startswith("completed"):
        notifications.emit(s, "daily_review_incomplete", f"Daily review for {day} has not been completed",
                           {"operational_date": day.isoformat(), "url": get_settings().public_url + "/daily-checks"},
                           dedupe_key=f"daily_review_incomplete:{day}", severity="warning", now=now)
