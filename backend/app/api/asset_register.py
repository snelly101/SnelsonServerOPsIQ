"""File uploads for integrations that have no API, and the screens built on the asset list."""
from __future__ import annotations

import hashlib
import os
import re
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import Page, get_or_404, row
from app.core import audit
from app.core.db import get_db, utcnow
from app.core.security import actor, require
from app.engines import asset_register, reporting
from app.integrations.base import UploadRejected, get_connector_class
from app.models import IntegrationInstance, IntegrationUpload, User

router = APIRouter()
read = require("read")
admin = require("integrations.write")

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
UPLOAD_FIELDS = ("id", "category", "filename", "sha256", "size_bytes", "uploaded_at", "uploaded_by_name", "data_rows",
                 "row_count", "columns", "warnings", "superseded_at")


def _upload(u: IntegrationUpload) -> dict:
    """An upload's details - never its rows."""
    return row(u, *UPLOAD_FIELDS, current=u.superseded_at is None)


def _safe_filename(name: str | None) -> str:
    base = os.path.basename((name or "").replace("\\", "/"))
    return re.sub(r"[\x00-\x1f\x7f]", "", base).strip()[:255] or "upload"


@router.post("/integrations/{iid}/uploads", tags=["integrations"])
def upload_file(iid: uuid.UUID, file: UploadFile = File(...), category: str = Form(""),
                user: User = Depends(admin), db: Session = Depends(get_db)):
    """Upload the file an integration without an API is read from (the asset list workbook).

    The file is read, the rows the connector needs are kept and the file itself is discarded. The rows
    replace those of the previous upload, and a collection run then applies them: assets no longer in the
    list are flagged as gone, exactly as for a collection from an API. A file that cannot be read, or that
    holds no usable rows, changes nothing."""
    inst = get_or_404(db, IntegrationInstance, iid, "integration")
    cls = get_connector_class(inst.type_key)
    uploaded = [c.key for c in cls.categories if c.uploaded]
    if not uploaded:
        raise HTTPException(400, f"{cls.display_name} is collected from its API; it does not take file uploads")
    category = category or uploaded[0]
    if category not in uploaded:
        raise HTTPException(400, f"unknown upload category '{category}'")
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. Nothing was changed.")
    if not content:
        raise HTTPException(400, "The file is empty. Nothing was changed.")
    filename = _safe_filename(file.filename)
    try:
        parsed = cls.parse_upload(category, filename, content, cls.config_model(**(inst.config or {})))
    except UploadRejected as e:
        raise HTTPException(422, str(e)) from e
    usable = [r for r in parsed.rows if not r.get("problem")]
    if not usable:
        # an empty list would flag every asset as gone: far more likely the wrong file than an empty estate
        raise HTTPException(422, "The sheet has a heading row but no rows that can be used. Nothing was changed.")
    now = utcnow()
    for old in db.execute(select(IntegrationUpload).where(
            IntegrationUpload.instance_id == iid, IntegrationUpload.category == category,
            IntegrationUpload.superseded_at.is_(None))).scalars():
        old.superseded_at, old.rows = now, None  # its details stay as history; its rows do not
    up = IntegrationUpload(
        instance_id=iid, category=category, filename=filename, sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content), uploaded_at=now, uploaded_by_id=user.id, uploaded_by_name=actor(user).name,
        data_rows=parsed.data_rows, row_count=len(usable), columns=parsed.columns, warnings=parsed.warnings, rows=parsed.rows)
    db.add(up)
    db.flush()
    audit.record(db, actor(user), "integration.upload", "integration_instance", iid, None,
                 {"category": category, "filename": filename, "sha256": up.sha256, "size_bytes": up.size_bytes,
                  "rows_in_file": parsed.data_rows, "rows_kept": len(usable), "rows_with_a_problem": len(parsed.rows) - len(usable)})
    out = _upload(up)
    db.commit()  # the worker must be able to see the upload before it is asked to apply it
    from app.worker.tasks import collect
    collect.apply_async(args=[str(iid), category], kwargs={"force_full": True, "trigger": "upload"})
    return {"upload": out, "queued": category, "rows_with_a_problem": len(parsed.rows) - len(usable)}


@router.get("/integrations/{iid}/uploads", tags=["integrations"])
def list_uploads(iid: uuid.UUID, user: User = Depends(read), db: Session = Depends(get_db)):
    """The files uploaded for this integration, newest first. Details only: the rows are not returned."""
    get_or_404(db, IntegrationInstance, iid, "integration")
    ups = db.execute(select(IntegrationUpload).where(IntegrationUpload.instance_id == iid)
                     .order_by(IntegrationUpload.uploaded_at.desc()).limit(25)).scalars().all()
    return [_upload(u) for u in ups]


# ----------------------------------------------------------------------------- asset list screens
COMPARISON_CSV = ["name", "in_assets", "in_entra", "in_intune", "missing_from", "asset_type", "asset_sub_type", "assigned",
                  "os", "manufacturer", "model", "serial_number", "intune_name", "entra_name", "intune_last_sync_at",
                  "entra_last_sign_in_at", "entra_enabled", "entra_join_type", "ownership", "matched_by"]


@router.get("/asset-register/comparison", tags=["assets"])
def comparison(page: Page = Depends(), q: str = "", missing: str = "", asset_type: str = "", exempt: bool = False,
               format: str = "json", user: User = Depends(read), db: Session = Depends(get_db)):
    """Devices that are not in all three of the asset list, Entra ID and Intune - one row each.

    ``in_assets`` / ``in_entra`` / ``in_intune`` are true (present), false (missing) or null (not known:
    that source has never been read or is not connected, so nothing is asserted about it). A device found
    in all three is not listed; ``summary.in_all_three`` counts them. Assets of an excluded type (SIM,
    eSIM and Server unless changed on the integration) and assets with a Location are not compared, and
    neither is what matches them in Entra ID or Intune. ``missing`` narrows to rows missing from
    ``assets``, ``entra`` or ``intune`` (comma separated: any of them).

    A device that an exclusion exempts from the comparison is left out, and counted in
    ``summary.exempt_hidden``; ``exempt=true`` lists those devices instead, each with who exempted it, why
    and until when (``POST /exemptions`` with scope ``asset_comparison`` and the row's ``record_id`` adds
    a time-limited one)."""
    if any(m.strip() not in ("assets", "entra", "intune") for m in missing.split(",") if m.strip()):
        raise HTTPException(400, "missing must be assets, entra or intune")
    data = asset_register.comparison(db)
    listed, exempted = asset_register.split_exempt(db, data["rows"])
    # the counts are of what is listed: an exempt device is not "missing" for as long as its exemption runs
    summary = {**data["summary"], "listed": len(listed), "exempt_hidden": len(exempted),
               **{f"missing_from_{k}": sum(1 for r in listed if k in r["missing"]) for k in ("assets", "entra", "intune")}}
    rows = asset_register.sort_rows(asset_register.filter_rows(exempted if exempt else listed, q, missing, asset_type), page.sort)
    if format == "csv":
        cols = COMPARISON_CSV + (["exempt_until", "exempt_reason", "exempt_by"] if exempt else [])
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-assets-entra-intune.csv"'})
    start = (page.page - 1) * page.page_size
    return {"items": asset_register.public(rows[start:start + page.page_size]), "total": len(rows), "page": page.page,
            "page_size": page.page_size, "summary": summary}


@router.get("/asset-register/stock", tags=["assets"])
def stock(user: User = Depends(read), db: Session = Depends(get_db)):
    """Assets in store or in transit, counted by type and sub type against where they are, with totals."""
    return asset_register.stock_pivot(db)


@router.get("/asset-register/stock/items", tags=["assets"])
def stock_items(column: str = Query("", max_length=300), state: str = "", asset_type: str | None = Query(None, max_length=200),
                sub_type: str | None = Query(None, max_length=200), format: str = "json",
                user: User = Depends(read), db: Session = Depends(get_db)):
    """The assets behind a number in the stock table. An empty ``asset_type`` or ``sub_type`` means "not
    set in the list"; leave the parameter out for "any"."""
    if state not in ("", "in_store", "in_transit"):
        raise HTTPException(400, "state must be in_store or in_transit")
    rows = asset_register.stock_items(db, column, state, asset_type, sub_type)
    if format == "csv":
        cols = ["name", "type", "sub_type", "location", "stock_state", "status", "compliance"]
        return PlainTextResponse(reporting.rows_csv(rows, cols), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="opsiq-assets-in-store-and-transit.csv"'})
    return {"items": rows, "total": len(rows)}
