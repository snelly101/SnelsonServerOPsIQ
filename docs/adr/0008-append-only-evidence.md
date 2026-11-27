# ADR 0008: Append-only audit log and snapshots enforced by triggers and hash chains

- Status: accepted
- Date: 2026-11-27

## Context

Historical reports and audit records must not be silently rewritten, including by application bugs.

## Decision

Database triggers reject UPDATE/DELETE/TRUNCATE on `audit_logs`, `daily_snapshots`, `snapshot_corrections` and `check_policy_versions`. Each audit row and snapshot stores a SHA-256 chained to its predecessor. Retention deletes expired rows under a transaction-local flag. Corrections are separate rows.

## Consequences

Application code cannot alter evidence even by mistake; tampering by someone who disables triggers is detectable on retained rows. Audit writes are serialised by an advisory lock (one chain). The database owner can still disable triggers, and the chain is not anchored externally. After retention removes the oldest audit rows, chain verification reports a break at the first surviving row.
