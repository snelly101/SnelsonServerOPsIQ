# ADR 0011: Assurance "verified" requires an independent source count

- Status: accepted
- Date: 2026-11-27

## Context

A 200 OK and a consistent pipeline do not prove that the source returned everything.

## Decision

`verified` / `verified_with_exceptions` are only awarded when the connector reported an authoritative total independent of the page contents and all stages reconcile. A clean run without one is `unverifiable` ("independent verification unavailable"), with the basis of any expectation labelled `configured` or `historical`.

## Consequences

Several integrations (e.g. NinjaOne lists, most firewall data) will permanently show "independent verification unavailable" rather than green. That is intended. Administrators can add configured expected counts, which produce exceptions on mismatch but never upgrade the status to verified.
