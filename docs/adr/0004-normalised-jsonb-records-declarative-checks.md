# ADR 0004: Normalised JSONB source records and declarative checks

- Status: accepted
- Date: 2026-11-27

## Context

Nine very different platforms now, many more later; checks must be configurable without code or frontend changes.

## Decision

Connectors emit generic `Record`s (kind, source id, typed identifiers, snake_case attributes) stored in one `source_records` table as JSONB. Checks are data: a `threshold` or `state` evaluator over an attribute path with applicability conditions, shipped by connectors as `default_checks` and editable in the Check Library. Vendor alerts are records too, surfaced through `state` checks flagged `origin: native`.

## Consequences

A new integration needs no schema migration and no new UI. Attribute naming is a convention, not a schema, so a typo in a connector yields `unknown` rather than a compile error (connector tests assert every default check references a produced attribute). JSONB attribute filters and sorts are not indexed. Cross-record logic (e.g. per-job baselines) does not fit the per-record evaluators.
