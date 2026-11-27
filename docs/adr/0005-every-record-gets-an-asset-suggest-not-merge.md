# ADR 0005: Every inventory record gets a canonical asset; uncertain matches are suggestions

- Status: accepted
- Date: 2026-11-27

## Context

Wrong merges are worse than missed merges: they hide devices and mis-attribute faults. Sources arrive in any order.

## Decision

An inventory record is linked automatically only when an enabled rule's required anchors match exactly one compatible asset, with confidence at or above the auto-link threshold (default 0.85), and that asset has no record of the same kind from the same instance. Otherwise the record gets its own asset and, if there was a candidate, a pending suggestion (`suggested` or `ambiguous`). Rules are symmetric. Weak identifiers (IP address, user) cannot be anchors. Placeholder values (e.g. "To be filled by O.E.M.") are ignored. Re-applying rules only adds links/suggestions; it never splits.

## Consequences

Nothing is invisible: unmatched devices appear as single-source assets. Engineers must work the suggestion queue. Every decision records the matched anchors, rule version and confidence, and link/merge/split/confirm/reject can be reverted. A re-enrolled device (new source id, same serial) is not auto-merged into the asset that still holds the old record from the same instance; it needs a manual merge.
