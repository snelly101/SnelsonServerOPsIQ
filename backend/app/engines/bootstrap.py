"""Idempotent reference-data seeding (check library, matching rules, retention policies,
default report schedule). Never creates infrastructure records - production data only ever
comes from connected sources."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.engines import checks, correlation, reporting, retention
from app.integrations.base import all_connector_classes
from app.models import CollectionSchedule, IntegrationInstance, ReportSchedule


def seed(s: Session) -> dict:
    retention.seed_policies(s)
    retention.ensure_partitions(s)
    n_checks = checks.seed_default_checks(s)
    n_rules = correlation.seed_default_rules(s)
    if not s.execute(select(func.count()).select_from(ReportSchedule)).scalar_one():
        sched = ReportSchedule(name="Daily operational and assurance report", cron="0 9 * * *", timezone="Europe/London")
        sched.next_run_at = reporting.next_fire(sched.cron, sched.timezone, utcnow())
        s.add(sched)
    for inst in s.execute(select(IntegrationInstance).where(IntegrationInstance.deleted_at.is_(None))).scalars():
        sync_schedules(s, inst)
    from app.engines import issues
    return {"checks_added": n_checks, "rules_added": n_rules, "issue_titles_reworded": issues.refresh_age_titles(s)}


def sync_schedules(s: Session, inst: IntegrationInstance) -> None:
    """Ensure one schedule row per category the connector declares."""
    cls = all_connector_classes().get(inst.type_key)
    if cls is None:
        return
    have = {c.category: c for c in s.execute(select(CollectionSchedule).where(CollectionSchedule.instance_id == inst.id)).scalars()}
    for cat in cls.categories:
        if cat.key not in have:
            # an uploaded category has a row like any other (its records, assurance and runs hang off it)
            # but is never scheduled: its data arrives when a file is uploaded
            # a once-a-day category still runs straight away the first time, then at its time of day
            s.add(CollectionSchedule(instance_id=inst.id, category=cat.key, daily_at=cat.default_daily_at,
                                     interval_minutes=1440 if cat.default_daily_at else cat.default_interval_minutes,
                                     enabled=not cat.uploaded, next_run_at=None if cat.uploaded else utcnow()))
