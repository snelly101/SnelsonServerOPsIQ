"""When was a device last seen alive by a platform that talks to it?

Used to tell "out of date although it has been online" from "out of date because it is switched
off". A device counts as live when either its security agent or its RMM agent has been in
contact - the two platforms that hold a live connection to the machine itself.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import SourceRecord

LIVE_PLATFORMS = ("trend_vision_one", "ninjaone")
CONTACT_FIELDS = ("last_connected_at", "last_contact_at")
VIRTUAL_FIELD = "@last_live_at"
_TTL_SECONDS = 60
_cache: dict[str, Any] = {"at": 0.0, "bind": None, "map": {}}


def _parse(v: Any) -> datetime | None:
    from app.engines.checks import parse_ts
    return parse_ts(v)


def last_live_map(s: Session, fresh: bool = False) -> dict[uuid.UUID, datetime]:
    """asset id -> most recent contact reported by any live-contact platform record on that asset."""
    bind = str(s.get_bind().url)
    if not fresh and _cache["bind"] == bind and time.monotonic() - _cache["at"] < _TTL_SECONDS:
        return _cache["map"]
    contact = func.coalesce(*[func.jsonb_extract_path_text(SourceRecord.attributes, k) for k in CONTACT_FIELDS])
    out: dict[uuid.UUID, datetime] = {}
    for aid, raw in s.execute(select(SourceRecord.asset_id, contact).where(
            SourceRecord.asset_id.is_not(None), SourceRecord.missing_since.is_(None),
            SourceRecord.integration_type.in_(LIVE_PLATFORMS), contact.is_not(None))):
        ts = _parse(raw)
        if ts is not None and (aid not in out or ts > out[aid]):
            out[aid] = ts
    _cache.update(at=time.monotonic(), bind=bind, map=out)
    return out


def reset_cache() -> None:
    _cache.update(at=0.0, bind=None, map={})


def last_live_at(s: Session | None, record: SourceRecord) -> datetime | None:
    own = next((t for t in (_parse((record.attributes or {}).get(k)) for k in CONTACT_FIELDS) if t), None)
    other = last_live_map(s).get(record.asset_id) if s is not None and record.asset_id else None
    return max((t for t in (own, other) if t), default=None)
