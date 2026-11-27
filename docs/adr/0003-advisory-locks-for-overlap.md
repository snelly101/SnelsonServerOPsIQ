# ADR 0003: PostgreSQL advisory locks prevent overlapping collections

- Status: accepted
- Date: 2026-11-27

## Context

The same instance + category must never be collected by two jobs at once, and a crashed worker must not leave a permanent lock.

## Decision

`run_collection` takes a session-level `pg_try_advisory_lock` keyed on a hash of instance + category on a dedicated connection. If it cannot, the run is skipped. A `running` row found while holding the lock is by definition orphaned and is marked `abandoned`. A reaper also abandons rows stuck far beyond their timeout.

## Consequences

No lock table or TTL tuning; the database releases the lock when the connection dies. Each running collection holds one extra database connection. With `task_acks_late`, a task whose worker died is redelivered and simply runs again (collections are idempotent).
