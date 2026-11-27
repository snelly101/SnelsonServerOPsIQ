# ADR 0002: Database-driven schedules with a single Celery beat tick

- Status: accepted
- Date: 2026-11-27

## Context

Collection intervals are configurable per instance and category, report schedules are configurable with their own time zone, and schedules must survive restarts and be testable (including daylight saving).

## Decision

Celery beat has one static entry, `opsiq.tick`, every 30 seconds. `worker/scheduler.py` reads due rows from `collection_schedules` and `report_schedules` and gates housekeeping jobs on last-run markers in `system_settings`. Cron expressions are evaluated with croniter in the schedule's own zone.

## Consequences

Schedules change at runtime without restarting anything. Missed work runs on the next tick. Scheduling granularity is 30 seconds. Exactly one scheduler container must run; due-row selection uses `FOR UPDATE SKIP LOCKED` so a second one would not double-dispatch collections, but housekeeping gating is not designed for multiple schedulers.
