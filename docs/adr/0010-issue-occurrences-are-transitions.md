# ADR 0010: Issue occurrences record transitions, not every re-detection

- Status: accepted
- Date: 2026-11-27

## Context

A persistent fault is re-detected on every collection cycle.

## Decision

One issue per fingerprint (check key + instance + kind + source id). Each re-detection increments `detection_count` and updates `last_detected_at` and evidence. `issue_occurrences` gets a row only for detected, severity change, recurrence, resolution, unknown and re-detection after unknown.

## Consequences

No duplicate issues and a compact history. The evidence stored on the issue is the most recent; earlier evidence values are available only where a transition recorded them.
