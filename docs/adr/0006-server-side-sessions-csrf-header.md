# ADR 0006: Server-side sessions in Redis with a CSRF header, not browser-held tokens

- Status: accepted
- Date: 2026-11-27

## Context

A browser application needs revocable sessions and protection from token theft and CSRF.

## Decision

After OIDC sign-in the server stores the session in Redis (keyed by a SHA-256 of a random id) and sets an opaque `HttpOnly`, `Secure`, `SameSite=Lax` cookie (`__Host-` prefixed over HTTPS). Idle and absolute timeouts apply. A per-session CSRF token is returned by `/api/auth/me` and must be sent as `X-CSRF-Token` on every state-changing request. Entra tokens are validated and discarded; they are never sent to the browser.

## Consequences

Sessions can be revoked centrally (delete the key / flush on secret rotation) and nothing sensitive is readable by JavaScript. The API is not usable by bearer token, so there is no service-to-service API authentication today. Redis availability is required for sign-in.
