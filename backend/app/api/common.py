"""Shared API helpers: pagination, sorting, safe filtering, serialisation."""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from fastapi import HTTPException, Query
from sqlalchemy import Select, asc, desc, func, select
from sqlalchemy.orm import Session

MAX_PAGE = 500
_ATTR = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){0,3}$")


class Page:
    def __init__(self, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=MAX_PAGE),
                 sort: str = Query("", max_length=256)):
        self.page, self.page_size, self.sort = page, page_size, sort


def ser(v: Any) -> Any:
    if isinstance(v, datetime | date):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, bytes):
        return None
    return v


def row(obj: Any, *fields: str, **extra: Any) -> dict:
    cols = fields or [c.key for c in obj.__table__.columns]
    out = {f: ser(getattr(obj, f)) for f in cols if not f.endswith("_encrypted")}
    out.update(extra)
    return out


def attr_expr(model_col, path: str):
    """JSONB text accessor for a validated dotted attribute path (never string-interpolated)."""
    if not _ATTR.match(path):
        raise HTTPException(400, f"invalid attribute name '{path}'")
    return func.jsonb_extract_path_text(model_col, *path.split("."))


def apply_sort(q: Select, sort: str, columns: dict[str, Any], default: list, json_col=None) -> Select:
    """Multi-column sort: ``sort=-severity,name``. ``attr.<path>`` sorts on a JSON attribute."""
    order = []
    for part in [p for p in sort.split(",") if p.strip()][:5]:
        direction = desc if part.startswith("-") else asc
        key = part.lstrip("-+").strip()
        if key in columns:
            order.append(direction(columns[key]).nulls_last())
        elif key.startswith("attr.") and json_col is not None:
            order.append(direction(attr_expr(json_col, key[5:])).nulls_last())
        else:
            raise HTTPException(400, f"cannot sort by '{key}'")
    return q.order_by(*(order or default))


def paginate(db: Session, q: Select, page: Page, mapper) -> dict:
    total = db.execute(select(func.count()).select_from(q.order_by(None).subquery())).scalar_one()
    rows = db.execute(q.limit(page.page_size).offset((page.page - 1) * page.page_size)).all()
    return {"items": [mapper(*r) for r in rows], "total": total, "page": page.page, "page_size": page.page_size}


def get_or_404(db: Session, model, ident: Any, name: str = "object"):
    try:
        obj = db.get(model, ident)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(404, f"{name} not found") from e
    if obj is None:
        raise HTTPException(404, f"{name} not found")
    return obj


def like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").lower() + "%"
