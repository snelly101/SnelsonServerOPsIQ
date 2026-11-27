from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import row
from app.core import audit, security
from app.core.config import APP_VERSION, get_settings
from app.core.db import get_db
from app.models import ROLES, SavedView, User

router = APIRouter(tags=["auth"])


def _set_cookie(resp: Response, sid: str) -> None:
    cfg = get_settings()
    resp.set_cookie(security.cookie_name(), sid, httponly=True, secure=cfg.public_url.startswith("https://"),
                    samesite="lax", path="/", max_age=cfg.session_ttl_minutes * 60)


@router.get("/auth/config")
def auth_config():
    cfg = get_settings()
    return {"sso_enabled": bool(cfg.entra_tenant_id and cfg.entra_client_id),
            "dev_auth_enabled": cfg.dev_auth_enabled and not cfg.is_production, "version": APP_VERSION,
            "environment": cfg.environment}


@router.get("/auth/login")
def login(next: str = "/"):
    cfg = get_settings()
    if not (cfg.entra_tenant_id and cfg.entra_client_id):
        raise HTTPException(503, "Microsoft Entra ID sign-in is not configured")
    return RedirectResponse(security.begin_login(next), status_code=302)


@router.get("/auth/callback")
def callback(code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    if error or not code or not state:
        return RedirectResponse("/login?error=sign_in_cancelled", status_code=302)
    user, nxt = security.complete_login(db, code, state)
    sid, _ = security.create_session(user)
    resp = RedirectResponse(nxt, status_code=302)
    _set_cookie(resp, sid)
    return resp


class DevLogin(BaseModel):
    email: str = Field(max_length=200)
    role: str


@router.post("/auth/dev-login")
def dev_login(body: DevLogin, response: Response, db: Session = Depends(get_db)):
    """Development/test only. Disabled unless OPSIQ_DEV_AUTH_ENABLED=true and never in production."""
    cfg = get_settings()
    if not cfg.dev_auth_enabled or cfg.is_production:
        raise HTTPException(404, "Not found")
    if body.role not in ROLES:
        raise HTTPException(400, "unknown role")
    oid = f"dev-{body.email.lower()}"
    user = db.execute(select(User).where(User.entra_oid == oid)).scalar_one_or_none()
    if user is None:
        user = User(entra_oid=oid, email=body.email, display_name=body.email.split("@")[0], role=body.role,
                    role_source="override")
        db.add(user)
        db.flush()
    user.role = body.role
    audit.record(db, security.actor(user), "auth.sign_in", "user", user.id, None, {"role": user.role, "method": "dev"})
    db.commit()
    sid, csrf = security.create_session(user)
    _set_cookie(response, sid)
    return {"csrf_token": csrf}


@router.post("/auth/logout")
def logout(request: Request, response: Response, user: User = Depends(security.current_user), db: Session = Depends(get_db)):
    security.destroy_session(request.cookies.get(security.cookie_name()))
    audit.record(db, security.actor(user), "auth.sign_out", "user", user.id)
    response.delete_cookie(security.cookie_name(), path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(request: Request, user: User = Depends(security.current_user)):
    return {**row(user, "id", "email", "display_name", "role", "preferences"),
            "permissions": sorted(security.PERMISSIONS.get(user.role, set())), "csrf_token": request.state.csrf}


class Prefs(BaseModel):
    preferences: dict


@router.put("/me/preferences")
def set_prefs(body: Prefs, user: User = Depends(security.current_user), db: Session = Depends(get_db)):
    import json
    if len(json.dumps(body.preferences)) > 64_000:
        raise HTTPException(413, "preferences too large")
    user.preferences = body.preferences
    db.add(user)
    return {"preferences": user.preferences}


class ViewIn(BaseModel):
    page: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=128)
    state: dict
    is_shared: bool = False


@router.get("/views")
def list_views(page: str, user: User = Depends(security.current_user), db: Session = Depends(get_db)):
    q = select(SavedView).where(SavedView.page == page, (SavedView.user_id == user.id) | SavedView.is_shared.is_(True))
    return [row(v, own=v.user_id == user.id) for v in db.execute(q.order_by(SavedView.name)).scalars()]


@router.post("/views")
def create_view(body: ViewIn, user: User = Depends(security.current_user), db: Session = Depends(get_db)):
    v = SavedView(user_id=user.id, **body.model_dump())
    db.add(v)
    db.flush()
    return row(v, own=True)


@router.delete("/views/{view_id}")
def delete_view(view_id: uuid.UUID, user: User = Depends(security.current_user), db: Session = Depends(get_db)):
    v = db.get(SavedView, view_id)
    if v is None or (v.user_id != user.id and not security.has(user, "settings.write")):
        raise HTTPException(404, "view not found")
    db.delete(v)
    return {"ok": True}
