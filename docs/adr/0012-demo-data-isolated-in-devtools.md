# ADR 0012: Demonstration data lives in a development-only tool outside the application

- Status: accepted
- Date: 2026-11-27

## Context

UI development needs data; production must never show simulated infrastructure.

## Decision

`backend/devtools/demo.py` refuses to run unless `OPSIQ_ENVIRONMENT=development`, names everything `DEMO`, and is neither imported by the application nor copied into the production image. It feeds synthetic records through the real pipeline by substituting the connector at runtime.

## Consequences

There is no demo mode or flag in the product to misconfigure. Demo values are synthesised from check definitions, so they exercise checks but are not realistic vendor payloads; they are not a substitute for live validation.
