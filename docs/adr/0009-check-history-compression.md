# ADR 0009: Check history is written on change plus a 24-hour heartbeat

- Status: accepted
- Date: 2026-11-27

## Context

1,000 checks evaluated every 15 minutes for 36 months is roughly 100 million rows if every evaluation is stored.

## Decision

`check_states` always holds the latest evaluation. A `check_results` history row is written only when state or counts change, or when 24 hours have passed since the last row. The daily report snapshot independently freezes the state of every check each day.

## Consequences

History is compact and still shows every transition. The absence of a history row does not mean the check was not evaluated - `check_states.evaluated_at` and collection runs show that. Charts built on `check_results` must treat a row as valid until the next one.
