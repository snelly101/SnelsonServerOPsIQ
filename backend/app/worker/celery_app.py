from __future__ import annotations

from celery import Celery

from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()
configure_logging()

celery = Celery("opsiq", broker=settings.redis_url, backend=None, include=["app.worker.tasks"])
celery.conf.update(
    task_acks_late=True,  # a task is re-delivered if its worker dies mid-run (collections are idempotent)
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=3600,
    task_default_queue="collect",
    task_routes={"opsiq.tick": {"queue": "system"}, "opsiq.heartbeat": {"queue": "system"}},
    broker_transport_options={"visibility_timeout": 7200},
    timezone="UTC",
    beat_schedule={
        "tick": {"task": "opsiq.tick", "schedule": 30.0, "options": {"expires": 25}},
    },
    broker_connection_retry_on_startup=True,
)
