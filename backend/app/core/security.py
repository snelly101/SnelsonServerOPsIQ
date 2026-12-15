"""Sessions, CSRF, role based access control and Entra ID (OIDC) sign-in.

* Authorization-code flow with PKCE, state and nonce; ID token signature, issuer, audience,
  tenant and nonce are validated. Only the configured tenant is accepted.
* Server-side sessions in Redis; the browser only holds an opaque, HttpOnly, Secure,
  SameSite=Lax cookie. Absolute and idle timeouts.
* CSRF: per-session token that must be echoed in ``X-CSRF-Token`` on state-changing requests.
* Authorisation is enforced here, on the backend, for every route via ``require(...)``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import uuid
from typing import Any

import httpx
import jwt
import redis
import structlog
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.db import get_db, utcnow
from app.models import ROLES, RoleMapping, User

log = structlog.get_logger("auth")
ROLE_RANK = {r: i for i, r in enumerate(reversed(ROLES))}  # viewer=0 … administrator=4

PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"read"},
    "auditor": {"read", "audit.read", "evidence.read"},
    "engineer": {"read", "evidence.read", "issues.write", "reviews.write", "assets.correlate", "collect.trigger"},
    "it_manager": {"read", "evidence.read", "audit.read", "issues.write", "reviews.write", "assets.correlate",
                   "collect.trigger", "policies.write", "reports.manage", "notifications.write"},
}
PERMISSIONS["administrator"] = PERMISSIONS["it_manager"] | {
    "integrations.write", "users.write", "settings.write", "retention.write", "correlation.rules"}
PERMISSIONS["it_manager"] |= {"correlation.rules"}

_redis: redis.Redis | None = None


def rds() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = redis.Redis.from_url(get_settings().redis_url, decode_responses=True, socket_timeout=5)
    return _redis


def cookie_name() -> str:
    return "__Host-opsiq_session" if get_settings().public_url.startswith("https://") else "opsiq_session"


# ----------------------------------------------------------------------------- sessions
def create_session(user: User) -> tuple[str, str]:
    cfg = get_settings()
    sid, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    now = time.time()  # sub-second: compared with password_changed_at to end older sessions
    rds().setex(f"opsiq:sess:{hashlib.sha256(sid.encode()).hexdigest()}", cfg.session_idle_minutes * 60,
                json.dumps({"user_id": str(user.id), "csrf": csrf, "created": now}))
    return sid, csrf


def load_session(sid: str | None) -> dict | None:
    if not sid:
        return None
    cfg = get_settings()
    key = f"opsiq:sess:{hashlib.sha256(sid.encode()).hexdigest()}"
    raw = rds().get(key)
    if not raw:
        return None
    data = json.loads(raw)
    if time.time() - data["created"] > cfg.session_ttl_minutes * 60:
        rds().delete(key)
        return None
    rds().expire(key, cfg.session_idle_minutes * 60)  # sliding idle timeout
    return data


def destroy_session(sid: str | None) -> None:
    if sid:
        rds().delete(f"opsiq:sess:{hashlib.sha256(sid.encode()).hexdigest()}")


PASSWORD_CHANGE_PATHS = ("/api/auth/me", "/api/auth/logout", "/api/auth/change-password")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    data = load_session(request.cookies.get(cookie_name()))
    if data is None:
        raise HTTPException(401, "Not authenticated")
    user = db.get(User, uuid.UUID(data["user_id"]))
    if user is None or not user.is_active:
        raise HTTPException(401, "Account is disabled")
    if user.auth_source == "ad" and not get_settings().ad_auth_enabled:
        raise HTTPException(401, "Active Directory sign-in is disabled")
    if user.auth_source == "local":
        if not get_settings().local_auth_enabled:
            raise HTTPException(401, "Local accounts are disabled")
        # a password change or reset invalidates every older session of that account
        if user.password_changed_at and data["created"] < user.password_changed_at.timestamp():
            raise HTTPException(401, "Session ended by a password change")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("x-csrf-token", "")
        if not secrets.compare_digest(sent, data["csrf"]):
            raise HTTPException(403, "CSRF token missing or invalid")
    if user.must_change_password and request.url.path not in PASSWORD_CHANGE_PATHS:
        raise HTTPException(403, "password_change_required")
    request.state.user = user
    request.state.csrf = data["csrf"]
    return user


def has(user: User, permission: str) -> bool:
    return permission in PERMISSIONS.get(user.role, set())


def require(permission: str):
    def dep(user: User = Depends(current_user)) -> User:
        if not has(user, permission):
            raise HTTPException(403, f"Your role ({user.role}) does not permit this action")
        return user
    return dep


def actor(user: User) -> audit.Actor:
    return audit.Actor(user.id, user.display_name or user.email)


# ----------------------------------------------------------------------------- local accounts
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}
_DUMMY_HASH = ""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, dklen=32, maxmem=128 * 1024 * 1024, **_SCRYPT)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${b64(salt)}${b64(dk)}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        scheme, n, r, p, salt, dk = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(dk)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(expected), maxmem=128 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(got, expected)


def check_password_policy(password: str, email: str = "") -> None:
    cfg = get_settings()
    if len(password) < cfg.local_auth_min_password_length:
        raise HTTPException(422, f"Password must be at least {cfg.local_auth_min_password_length} characters")
    if len(password) > 256:
        raise HTTPException(422, "Password is too long")
    if len(set(password)) < 5:
        raise HTTPException(422, "Password is too repetitive")
    local_part = email.split("@")[0].lower()
    if len(local_part) >= 4 and local_part in password.lower():
        raise HTTPException(422, "Password must not contain your user name")


def generate_temporary_password() -> str:
    return secrets.token_urlsafe(15)  # 20 characters, ~120 bits


def local_oid(email: str) -> str:
    return f"local:{email.strip().lower()}"


def set_password(user: User, password: str, must_change: bool) -> None:
    user.password_hash = hash_password(password)
    user.password_changed_at = utcnow()
    user.must_change_password = must_change
    user.failed_logins, user.locked_until = 0, None


def create_local_user(db: Session, email: str, display_name: str, role: str, by: audit.Actor) -> tuple[User, str]:
    """Create a local account with a one-time temporary password (returned once, never stored in clear)."""
    if not get_settings().local_auth_enabled:
        raise HTTPException(400, "Local accounts are disabled (OPSIQ_LOCAL_AUTH_ENABLED)")
    email = email.strip().lower()
    if role not in ROLES:
        raise HTTPException(422, "unknown role")
    if db.execute(select(User).where(User.entra_oid == local_oid(email))).scalar_one_or_none():
        raise HTTPException(409, "a local account with this e-mail address already exists")
    temp = generate_temporary_password()
    user = User(entra_oid=local_oid(email), email=email, display_name=display_name.strip() or email.split("@")[0],
                role=role, role_source="override", auth_source="local")
    set_password(user, temp, must_change=True)
    db.add(user)
    db.flush()
    audit.record(db, by, "user.local_account_created", "user", user.id, None, {"email": email, "role": role})
    return user, temp


def local_login(db: Session, email: str, password: str) -> User:
    """Uniform failure response and timing whether or not the account exists; lockout after repeated failures."""
    global _DUMMY_HASH
    cfg = get_settings()
    if not cfg.local_auth_enabled:
        raise HTTPException(404, "Not found")
    failure = HTTPException(401, "Invalid e-mail address or password, or the account is temporarily locked")
    user = db.execute(select(User).where(User.entra_oid == local_oid(email), User.auth_source == "local")).scalar_one_or_none()
    now = utcnow()
    if user is None or not user.is_active or not user.password_hash:
        _DUMMY_HASH = _DUMMY_HASH or hash_password("timing-equaliser")
        verify_password(password, _DUMMY_HASH)
        audit.record(db, audit.Actor(None, "anonymous", "service"), "auth.local_sign_in_failed", "user", "", None,
                     {"reason": "unknown or inactive account"})
        db.commit()
        raise failure
    if user.locked_until and user.locked_until > now:
        audit.record(db, actor(user), "auth.local_sign_in_failed", "user", user.id, None, {"reason": "locked"})
        db.commit()
        raise failure
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        detail: dict[str, Any] = {"reason": "wrong password", "failed_logins": user.failed_logins}
        if user.failed_logins >= cfg.local_auth_max_failures:
            from datetime import timedelta
            user.locked_until = now + timedelta(minutes=cfg.local_auth_lockout_minutes)
            user.failed_logins = 0
            detail["locked_until"] = user.locked_until.isoformat()
        audit.record(db, actor(user), "auth.local_sign_in_failed", "user", user.id, None, detail)
        db.commit()
        raise failure
    user.failed_logins, user.locked_until, user.last_login_at = 0, None, now
    audit.record(db, actor(user), "auth.sign_in", "user", user.id, None, {"role": user.role, "method": "local"})
    return user


# ----------------------------------------------------------------------------- Active Directory
def ad_group_roles(db: Session) -> dict[str, str]:
    """AD group (name or distinguished name) -> role: the configured map, then the mappings administrators added."""
    mapping = {g: r for g, r in get_settings().ad_role_map.items() if r in ROLES}
    for m in db.execute(select(RoleMapping).where(RoleMapping.claim_type == "ad_group")).scalars():
        if m.role in ROLES:
            mapping[m.claim_value] = m.role
    return mapping


def ad_login(db: Session, username: str, password: str, address: str = "") -> User:
    """Sign in with a domain user name and password. Only members of a mapped AD group get in, with the
    role of the highest-ranking group they belong to. One uniform refusal whatever went wrong on the
    person's side - a wrong password, an unknown name, a disabled account, no mapped group membership
    is told apart only in the audit trail."""
    from app.core import ad

    cfg = get_settings()
    if not cfg.ad_auth_enabled:
        raise HTTPException(404, "Not found")
    refused = HTTPException(401, "That user name and password were not accepted, or the account may not sign in here. "
                                 "After several attempts, wait before trying again.")
    anonymous = audit.Actor(None, "anonymous", "service")

    def fail(reason: str, **detail: Any) -> None:
        audit.record(db, anonymous, "auth.ad_sign_in_failed", "user", "", None, {"reason": reason, **detail})
        db.commit()

    mapping = ad_group_roles(db)
    if not mapping:
        fail("no AD group is mapped to a role: nobody can sign in, so Active Directory was not asked")
        raise refused
    if not ad.begin_attempt(rds(), username, address, cfg):
        fail("too many refused attempts: Active Directory was not asked")
        raise refused
    try:
        found = ad.authenticate(username, password, list(mapping), cfg)
    except ad.AdError as e:
        if e.kind == "credentials":  # stays counted
            fail(e.detail, **({"username": e.account} if e.account else {}))
            raise refused from e
        # the directory, not the person: say so, and do not count it against them
        ad.not_a_refusal(rds(), username, address)
        log.warning("ad_sign_in_unavailable", kind=e.kind, detail=e.detail)
        fail(f"directory {e.kind}", detail=e.detail[:300])
        raise HTTPException(503, "Active Directory could not be reached to check your sign-in. Try again shortly; "
                                 "if it continues, tell an administrator.") from e
    except Exception:
        ad.not_a_refusal(rds(), username, address)
        raise
    ad.accepted(rds(), username, address)
    roles = [mapping[g] for g in found.groups]
    oid = f"ad:{found.guid}"
    user = db.execute(select(User).where(User.entra_oid == oid)).scalar_one_or_none()
    who = audit.Actor(user.id if user else None, found.display_name or found.username, "user")
    if not roles:
        # the right password, but not in a group that grants access: the same answer as a wrong one
        audit.record(db, who, "auth.sign_in_denied", "user", user.id if user else oid, None,
                     {"reason": "not a member of an AD group that is mapped to a role", "username": found.username})
        db.commit()
        raise refused
    role = max(roles, key=lambda r: ROLE_RANK[r])
    email = (found.email or found.upn or f"{found.username}@{cfg.ad_domain}")[:320]
    name = (found.display_name or found.username)[:256]
    if user is None:
        user = User(entra_oid=oid, email=email, display_name=name, role=role, role_source="entra", auth_source="ad")
        db.add(user)
        db.flush()
    else:
        if not user.is_active:
            audit.record(db, actor(user), "auth.sign_in_denied", "user", user.id, None, {"reason": "account disabled in S.A.M."})
            db.commit()
            raise refused
        user.email, user.display_name = email, name
        # group membership always decides whether they get in; a role an administrator set by hand is kept
        if user.role_source != "override" and role != user.role:
            audit.record(db, audit.SYSTEM, "user.role_change", "user", user.id, {"role": user.role}, {"role": role, "source": "ad"})
            user.role = role
    user.last_login_at = utcnow()
    audit.record(db, actor(user), "auth.sign_in", "user", user.id, None,
                 {"role": user.role, "method": "ad", "groups": found.groups, "domain_controller": found.server})
    return user


# ----------------------------------------------------------------------------- OIDC
def _authority() -> str:
    return f"https://login.microsoftonline.com/{get_settings().entra_tenant_id}"


def begin_login(next_path: str = "/") -> str:
    cfg = get_settings()
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    if not next_path.startswith("/") or next_path.startswith("//"):
        next_path = "/"  # open-redirect protection
    rds().setex(f"opsiq:oidc:{state}", 600, json.dumps({"nonce": nonce, "verifier": verifier, "next": next_path}))
    q = httpx.QueryParams({
        "client_id": cfg.entra_client_id, "response_type": "code", "redirect_uri": f"{cfg.public_url}/api/auth/callback",
        "response_mode": "query", "scope": "openid profile email", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    return f"{_authority()}/oauth2/v2.0/authorize?{q}"


_jwks: jwt.PyJWKClient | None = None


def validate_id_token(token: str, nonce: str) -> dict[str, Any]:
    global _jwks
    cfg = get_settings()
    if _jwks is None:
        _jwks = jwt.PyJWKClient(f"{_authority()}/discovery/v2.0/keys", cache_keys=True)
    key = _jwks.get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=cfg.entra_client_id,
                        issuer=f"{_authority()}/v2.0", options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    if claims.get("tid") != cfg.entra_tenant_id:
        raise jwt.InvalidTokenError("token is not from the configured tenant")
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise jwt.InvalidTokenError("nonce mismatch")
    return claims


def complete_login(db: Session, code: str, state: str) -> tuple[User, str]:
    cfg = get_settings()
    raw = rds().getdel(f"opsiq:oidc:{state}")
    if not raw:
        raise HTTPException(400, "Sign-in request expired or was already used")
    ctx = json.loads(raw)
    try:
        resp = httpx.post(f"{_authority()}/oauth2/v2.0/token", timeout=20, data={
            "client_id": cfg.entra_client_id, "client_secret": cfg.entra_client_secret, "grant_type": "authorization_code",
            "code": code, "redirect_uri": f"{cfg.public_url}/api/auth/callback", "code_verifier": ctx["verifier"]})
        resp.raise_for_status()
        claims = validate_id_token(resp.json()["id_token"], ctx["nonce"])
    except (httpx.HTTPError, KeyError, jwt.PyJWTError) as e:
        audit.record(db, audit.Actor(None, "anonymous", "service"), "auth.sign_in_failed", "user", "", None,
                     {"reason": type(e).__name__})
        db.commit()
        raise HTTPException(401, "Sign-in could not be verified") from e
    user = upsert_user(db, claims)
    return user, ctx["next"]


def resolve_role(db: Session, claims: dict[str, Any]) -> str | None:
    cfg = get_settings()
    mapping: dict[str, str] = dict(cfg.entra_role_map)
    # an Active Directory group mapping is matched against AD membership only, never against Entra claims
    for m in db.execute(select(RoleMapping).where(RoleMapping.claim_type != "ad_group")).scalars():
        mapping[m.claim_value] = m.role
    candidates = [r for r in claims.get("roles", []) if r in ROLES]  # app role values equal to S.A.M. role names
    for v in [*claims.get("roles", []), *claims.get("groups", [])]:
        if v in mapping and mapping[v] in ROLES:
            candidates.append(mapping[v])
    if candidates:
        return max(candidates, key=lambda r: ROLE_RANK[r])
    return cfg.default_role if cfg.default_role in ROLES else None


def upsert_user(db: Session, claims: dict[str, Any]) -> User:
    oid = claims.get("oid") or claims["sub"]
    email = claims.get("preferred_username") or claims.get("email") or ""
    name = claims.get("name") or email
    user = db.execute(select(User).where(User.entra_oid == oid)).scalar_one_or_none()
    role = resolve_role(db, claims)
    if user is None:
        if role is None:
            audit.record(db, audit.Actor(None, email, "user"), "auth.sign_in_denied", "user", oid, None,
                         {"reason": "no application role or mapped group"})
            db.commit()
            raise HTTPException(403, "You have not been granted access to S.A.M. Ask an administrator to assign a role.")
        user = User(entra_oid=oid, email=email, display_name=name, role=role)
        db.add(user)
        db.flush()
    else:
        if not user.is_active:
            raise HTTPException(403, "Account is disabled")
        user.email, user.display_name = email, name
        if user.role_source != "override":
            if role is None:
                audit.record(db, actor(user), "auth.sign_in_denied", "user", user.id, None, {"reason": "role removed"})
                db.commit()
                raise HTTPException(403, "Your S.A.M. role has been removed.")
            if role != user.role:
                audit.record(db, audit.SYSTEM, "user.role_change", "user", user.id, {"role": user.role},
                             {"role": role, "source": "entra"})
                user.role = role
    user.last_login_at = utcnow()
    audit.record(db, actor(user), "auth.sign_in", "user", user.id, None, {"role": user.role})
    return user
