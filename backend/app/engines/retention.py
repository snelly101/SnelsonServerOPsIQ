"""Partition maintenance, retention clean-up and metric roll-ups.

Operational history (issues, assurance evidence, snapshots, audit) defaults to 36 months.
High-frequency telemetry is aggregated to hourly roll-ups and the raw points dropped sooner.
Audit logs and daily snapshots are append-only; only this module's retention function may
remove them, by setting a transaction-local flag that the database triggers honour.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import RetentionPolicy

MONTHS_36 = 1096
DEFAULT_POLICIES = [
    ("check_results", "Historical check results (monthly partitions)", MONTHS_36),
    ("metric_observations", "Raw metric observations (monthly partitions)", 30),
    ("metric_rollups_hour", "Hourly metric roll-ups", 400),
    ("metric_rollups_day", "Daily metric roll-ups", MONTHS_36),
    ("collection_runs", "Collection runs and errors", MONTHS_36),
    ("assurance_results", "Assurance results and validation evidence", MONTHS_36),
    ("source_record_changes", "Inventory change history", MONTHS_36),
    ("issues_resolved", "Resolved issues and their history", MONTHS_36),
    ("notification_deliveries", "Notification delivery history", 400),
    ("daily_snapshots", "Daily report / assurance snapshots", MONTHS_36),
    ("daily_stats", "Daily trend statistics", MONTHS_36),
    ("audit_logs", "Audit log", MONTHS_36),
    ("job_failures", "Background job failures", 180),
    ("missing_source_records", "Source records missing from their source (kept for investigation)", MONTHS_36),
]
PARTITIONED = {"check_results": "evaluated_at", "metric_observations": "ts"}


def seed_policies(s: Session) -> None:
    have = set(s.execute(select(RetentionPolicy.data_class)).scalars())
    for dc, desc, days in DEFAULT_POLICIES:
        if dc not in have:
            s.add(RetentionPolicy(data_class=dc, description=desc, retain_days=days))


def _month_start(d: date, add: int = 0) -> date:
    y, m = d.year, d.month + add
    while m > 12:
        y, m = y + 1, m - 12
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def ensure_partitions(s: Session, now: datetime | None = None, months_ahead: int = 3) -> int:
    today = (now or utcnow()).date()
    n = 0
    for table in PARTITIONED:
        for k in range(-1, months_ahead + 1):
            start, end = _month_start(today, k), _month_start(today, k + 1)
            name = f"{table}_{start:%Y_%m}"
            exists = s.execute(text("select to_regclass(:n)"), {"n": name}).scalar()
            if exists is None:
                s.execute(text(  # identifiers are generated from constants + dates, never user input
                    f"create table {name} partition of {table} for values from ('{start}') to ('{end}')"))
                n += 1
    return n


def rollup_metrics(s: Session, now: datetime | None = None) -> None:
    now = now or utcnow()
    for gran, trunc, back in (("hour", "hour", timedelta(hours=3)), ("day", "day", timedelta(days=2))):
        s.execute(text(f"""
            insert into metric_rollups (bucket, granularity, instance_id, record_kind, source_id, metric, min, max, avg, samples)
            select date_trunc('{trunc}', ts), '{gran}', instance_id, record_kind, source_id, metric,
                   min(value), max(value), avg(value), count(*)
            from metric_observations where ts >= :since and ts < date_trunc('{trunc}', cast(:now as timestamptz))
            group by 1, 3, 4, 5, 6
            on conflict (bucket, granularity, instance_id, record_kind, source_id, metric)
            do update set min = excluded.min, max = excluded.max, avg = excluded.avg, samples = excluded.samples
        """), {"since": now - back, "now": now})  # noqa: S608 - constants only


def run_retention(s: Session, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    out: dict[str, int] = {}
    simple = {
        "metric_rollups_hour": ("delete from metric_rollups where granularity = 'hour' and bucket < :c", ),
        "metric_rollups_day": ("delete from metric_rollups where granularity = 'day' and bucket < :c", ),
        "collection_runs": ("delete from collection_runs where started_at < :c", ),
        "assurance_results": ("delete from assurance_results where evaluated_at < :c and not is_latest", ),
        "source_record_changes": ("delete from source_record_changes where changed_at < :c", ),
        "issues_resolved": ("delete from issues where technical_state = 'resolved' and resolved_at < :c", ),
        "notification_deliveries": ("delete from notification_deliveries where created_at < :c", ),
        "daily_stats": ("delete from daily_stats where day < cast(:c as date)", ),
        "job_failures": ("delete from job_failures where at < :c", ),
        "missing_source_records": (
            "delete from source_records where missing_since is not null and missing_since < :c "
            "and not exists (select 1 from issues i where i.source_record_id = source_records.id "
            "and i.technical_state <> 'resolved')", ),
    }
    protected = {
        "audit_logs": "delete from audit_logs where at < :c",
        "daily_snapshots": "delete from daily_snapshots where created_at < :c "
                           "and not exists (select 1 from snapshot_corrections c where c.snapshot_id = daily_snapshots.id)",
    }
    for pol in s.execute(select(RetentionPolicy).where(RetentionPolicy.enabled.is_(True))).scalars():
        cutoff = now - timedelta(days=pol.retain_days)
        deleted = 0
        if pol.data_class in PARTITIONED:
            table = pol.data_class
            parts = s.execute(text(
                "select c.relname from pg_inherits i join pg_class c on c.oid = i.inhrelid "
                "join pg_class p on p.oid = i.inhparent where p.relname = :t"), {"t": table}).scalars().all()
            for name in parts:
                try:
                    y, m = int(name[-7:-3]), int(name[-2:])
                except ValueError:
                    continue
                if _month_start(date(y, m, 1), 1) <= cutoff.date():
                    s.execute(text(f"drop table {name}"))  # noqa: S608 - name read from pg_catalog
                    deleted += 1
        elif pol.data_class in simple:
            deleted = s.execute(text(simple[pol.data_class][0]), {"c": cutoff}).rowcount
        elif pol.data_class in protected:
            s.execute(text("set local opsiq.allow_retention = 'on'"))
            deleted = s.execute(text(protected[pol.data_class]), {"c": cutoff}).rowcount
            s.execute(text("set local opsiq.allow_retention = 'off'"))
        pol.last_run_at, pol.last_deleted = now, deleted
        out[pol.data_class] = deleted
    return out


def growth_estimate(s: Session) -> dict:
    """Database growth estimate from actual table sizes and observed daily row volumes."""
    tables = s.execute(text("""
        select c.relname, pg_total_relation_size(c.oid) as bytes, c.reltuples::bigint as rows
        from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'public' and c.relkind in ('r','p') order by 2 desc limit 40""")).mappings().all()
    total = s.execute(text("select pg_database_size(current_database())")).scalar()
    daily = s.execute(text("""
        select (select count(*) from collection_runs where started_at > now() - interval '1 day') as runs,
               (select count(*) from check_results where evaluated_at > now() - interval '1 day') as check_results,
               (select count(*) from metric_observations where ts > now() - interval '1 day') as metrics,
               (select count(*) from source_record_changes where changed_at > now() - interval '1 day') as changes
    """)).mappings().one()
    est_row_bytes = {"runs": 600, "check_results": 450, "metrics": 120, "changes": 350}
    per_day = sum(int(daily[k]) * b for k, b in est_row_bytes.items())
    return {"database_bytes": total, "tables": [dict(t) for t in tables], "rows_last_24h": dict(daily),
            "estimated_growth_bytes_per_day": per_day, "estimated_growth_bytes_36_months": per_day * MONTHS_36,
            "method": "rows written in the last 24h × approximate average row size incl. indexes; "
                      "raw metrics are dropped per retention policy so the 36 month figure is an upper bound"}
