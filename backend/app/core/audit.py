"""Append-only, hash chained audit log."""
from __future__ import annotations

import contextvars
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import AuditLog

_SECRET_KEY = re.compile(r"(secret|password|passwd|token|api[_-]?key|credential|private[_-]?key|webhook)", re.I)

request_ctx: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar("request_ctx", default={})  # noqa: B039


@dataclass
class Actor:
    id: Any | None
    name: str
    type: str = "user"


SYSTEM = Actor(None, "system", "service")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("***" if _SECRET_KEY.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def record(
    s: Session,
    actor: Actor,
    action: str,
    object_type: str,
    object_id: Any = "",
    before: dict | None = None,
    after: dict | None = None,
) -> AuditLog:
    ctx = request_ctx.get()
    # serialise writers so the chain is linear
    s.execute(text("select pg_advisory_xact_lock(748301)"))
    prev = s.execute(select(AuditLog.sha256).order_by(AuditLog.id.desc()).limit(1)).scalar()
    at = utcnow()
    before, after = redact(before) if before is not None else None, redact(after) if after is not None else None
    body = {
        "at": at.isoformat(), "actor_id": str(actor.id) if actor.id else None, "actor_name": actor.name,
        "action": action, "object_type": object_type, "object_id": str(object_id),
        "before": before, "after": after, "request_id": ctx.get("request_id", ""), "prev": prev,
    }
    row = AuditLog(
        at=at, actor_id=actor.id, actor_name=actor.name, actor_type=actor.type, action=action,
        object_type=object_type, object_id=str(object_id), before=json.loads(canonical(before)) if before is not None else None,
        after=json.loads(canonical(after)) if after is not None else None,
        request_id=ctx.get("request_id", ""), ip=ctx.get("ip", ""),
        sha256=hashlib.sha256(canonical(body).encode()).hexdigest(), prev_sha256=prev,
    )
    s.add(row)
    s.flush()
    return row


def verify_chain(s: Session, limit: int | None = None) -> dict[str, Any]:
    """Recompute the chain; returns the first broken record id if any.

    The oldest *retained* record anchors the chain (records older than the retention period
    are removed by the retention job, so its ``prev_sha256`` cannot be re-derived)."""
    q = select(AuditLog).order_by(AuditLog.id)
    prev = None
    n = 0
    for row in s.execute(q).scalars().yield_per(1000):
        if n == 0:
            prev = row.prev_sha256
        body = {
            "at": row.at.isoformat(), "actor_id": str(row.actor_id) if row.actor_id else None,
            "actor_name": row.actor_name, "action": row.action, "object_type": row.object_type,
            "object_id": row.object_id, "before": row.before, "after": row.after,
            "request_id": row.request_id, "prev": prev,
        }
        if row.prev_sha256 != prev or hashlib.sha256(canonical(body).encode()).hexdigest() != row.sha256:
            return {"ok": False, "checked": n, "broken_at_id": row.id}
        prev = row.sha256
        n += 1
        if limit and n >= limit:
            break
    return {"ok": True, "checked": n, "broken_at_id": None}
