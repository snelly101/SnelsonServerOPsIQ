from __future__ import annotations

import uuid

import redis
import structlog

from app.core.config import get_settings
from app.core.db import session_scope
from app.models import JobFailure
from app.worker.celery_app import celery

log = structlog.get_logger("worker")
MAX_RUN_RETRIES = 2


def _redis() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, socket_timeout=5)


MAX_ROUNDS = 25  # a pass in rounds that has not finished by then waits for the next scheduled run


@celery.task(name="opsiq.collect", bind=True, max_retries=MAX_RUN_RETRIES)
def collect(self, instance_id: str, category: str, force_full: bool = False, trigger: str = "schedule", round_no: int = 1) -> dict:
    from app.engines.collection import run_collection

    try:
        outcome = run_collection(uuid.UUID(instance_id), category, trigger=trigger, force_full=force_full)
    except Exception as e:  # noqa: BLE001 - engine bug: record it; other integrations keep running
        log.exception("collect_task_crashed", instance_id=instance_id, category=category)
        with session_scope() as s:
            s.add(JobFailure(task="opsiq.collect", args={"instance_id": instance_id, "category": category},
                             error=f"{type(e).__name__}: {e}"[:2000]))
        return {"status": "crashed"}
    if outcome.status == "failed" and outcome.retryable and self.request.retries < MAX_RUN_RETRIES:
        # bounded retry with exponential backoff; each attempt is its own audited collection run
        raise self.retry(countdown=60 * 2 ** self.request.retries, kwargs={"force_full": force_full, "trigger": "retry"})
    if outcome.more:
        # One round does not reach every object (a time budget per run): follow it with the next until the
        # whole pass is done, so a once-a-day or manual run reads everything and not just the first part.
        if round_no < MAX_ROUNDS:
            collect.apply_async(args=[instance_id, category], kwargs={"trigger": trigger, "round_no": round_no + 1})
        else:
            log.warning("collect_rounds_limit_reached", instance_id=instance_id, category=category, rounds=round_no)
    return {"status": outcome.status, "run_id": str(outcome.run_id) if outcome.run_id else None, "more": outcome.more}


@celery.task(name="opsiq.tick")
def tick() -> dict:
    from app.worker.scheduler import tick as run_tick

    r = _redis()
    r.setex("opsiq:hb:scheduler", 180, "1")
    return run_tick()


@celery.task(name="opsiq.test_connection")
def test_connection(instance_id: str, job_id: str) -> None:
    """Connectivity / authentication / permission probe, run on a worker (never in the API)."""
    import asyncio
    import dataclasses
    import json

    from sqlalchemy import delete

    from app.core.db import utcnow
    from app.engines.collection import build_connector
    from app.models import IntegrationCapability, IntegrationInstance

    key = f"opsiq:test:{job_id}"
    r = _redis()
    r.setex(key, 600, json.dumps({"status": "running"}))
    try:
        with session_scope() as s:
            inst = s.get(IntegrationInstance, uuid.UUID(instance_id))
            conn, client = build_connector(inst)
            timeout = min(inst.timeout_seconds, 120)

        async def run():
            try:
                res = await asyncio.wait_for(conn.test_connection(), timeout)
                caps = []
                if res.connection_ok and res.auth_ok:
                    try:
                        caps = await asyncio.wait_for(conn.discover_capabilities(), timeout)
                    except Exception as e:  # noqa: BLE001
                        res.detail["capability_discovery_error"] = f"{type(e).__name__}: {e}"[:300]
                return res, caps
            finally:
                try:
                    await conn.close()
                finally:
                    await client.aclose()

        res, caps = asyncio.run(run())
        if caps:
            with session_scope() as s:
                s.execute(delete(IntegrationCapability).where(IntegrationCapability.instance_id == uuid.UUID(instance_id)))
                for c in caps:
                    s.add(IntegrationCapability(instance_id=uuid.UUID(instance_id), key=c.key, label=c.label,
                                                status=c.status.value, note=c.note, discovered_at=utcnow()))
        out = {"status": "finished", "result": dataclasses.asdict(res),
               "capabilities": [{"key": c.key, "label": c.label, "status": c.status.value, "note": c.note} for c in caps]}
    except Exception as e:  # noqa: BLE001 - report the failure to the administrator, without secrets
        out = {"status": "finished", "result": {"connection_ok": False, "auth_ok": None, "permissions_ok": None,
                                                "message": f"{type(e).__name__}: {e}"[:500]}}
    r.setex(key, 600, json.dumps(out, default=str))
