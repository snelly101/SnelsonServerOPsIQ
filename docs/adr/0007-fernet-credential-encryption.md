# ADR 0007: Fernet (MultiFernet) credential encryption with the key outside the database

- Status: accepted
- Date: 2026-11-27

## Context

Integration credentials must be encrypted at rest, rotatable, and useless to someone holding only a database backup. No external secrets manager is assumed.

## Decision

All secrets of an instance are serialised to one JSON blob and encrypted with Fernet (AES-128-CBC + HMAC-SHA256). Keys come from `OPSIQ_CREDENTIAL_KEYS` (a Docker secret file in production). The first key encrypts; all keys decrypt, enabling rotation via `python -m app.cli rotate-keys`. The API only ever returns the names of stored secret fields.

## Consequences

Database backups do not contain usable credentials; the key must be backed up separately or credentials must be re-entered after a restore. Any process with the key and database access (api, worker, scheduler) can decrypt. There is no HSM or external vault integration yet.
