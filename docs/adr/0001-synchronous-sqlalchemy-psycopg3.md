# ADR 0001: Synchronous SQLAlchemy 2 with psycopg 3 everywhere

- Status: accepted
- Date: 2026-11-27

## Context

The API, workers and scheduler all need database access. Async SQLAlchemy would give two code paths (async in FastAPI, sync in Celery) or force an event loop into every worker task.

## Decision

Use synchronous SQLAlchemy 2 sessions with psycopg 3 in every process. FastAPI runs sync route functions in its thread pool. Connectors are async (httpx) and are driven with `asyncio.run` inside the worker task.

## Consequences

One persistence code path and simple transactional tests. API concurrency is bounded by threads and the connection pool (4 processes × up to 30 connections), which is ample for 100 users. Long-running API queries occupy a thread; heavy work is therefore kept on workers.
