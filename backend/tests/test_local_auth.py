"""Opt-in local accounts: off by default, lockout, forced change of temporary passwords,
session invalidation, and clean switch-off."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core import audit, security
from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.models import AuditLog, User
from tests.helpers import login


@pytest.fixture
def local_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "local_auth_enabled", True)


def _create(email="ops@example.test", role="administrator"):
    with session_scope() as s:
        user, temp = security.create_local_user(s, email, "Ops Admin", role, audit.Actor(None, "cli", "service"))
        return str(user.id), temp


def _signin(client, email, password):
    r = client.post("/api/auth/local-login", json={"email": email, "password": password})
    if r.status_code == 200:
        client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r


def test_local_auth_is_off_by_default(client):
    assert Settings().local_auth_enabled is False
    assert client.get("/api/auth/config").json()["local_auth_enabled"] is False
    assert client.post("/api/auth/local-login", json={"email": "a@example.test", "password": "x" * 20}).status_code == 404
    from fastapi import HTTPException
    with pytest.raises(HTTPException), session_scope() as s:
        security.create_local_user(s, "a@example.test", "", "administrator", audit.SYSTEM)


def test_production_requires_entra_or_explicit_local_opt_in():
    base = dict(environment="production", session_secret="s" * 40, credential_keys="k", public_url="https://o.example",
                dev_auth_enabled=False)
    with pytest.raises(RuntimeError, match="LOCAL_AUTH"):
        Settings(**base, entra_tenant_id="", entra_client_id="", entra_client_secret="").validate_for_runtime()
    Settings(**base, entra_tenant_id="", entra_client_id="", entra_client_secret="", local_auth_enabled=True).validate_for_runtime()
    with pytest.raises(RuntimeError, match="partially"):
        Settings(**base, entra_tenant_id="t", entra_client_id="", entra_client_secret="", local_auth_enabled=True).validate_for_runtime()


def test_temporary_password_must_be_changed_before_anything_else(client, local_on):
    _, temp = _create()
    assert _signin(client, "wrong@example.test", temp).status_code == 401
    r = _signin(client, "OPS@example.test", temp)  # e-mail is case-insensitive
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    me = client.get("/api/auth/me").json()
    assert me["auth_source"] == "local" and me["must_change_password"] is True
    blocked = client.get("/api/dashboard/summary")
    assert blocked.status_code == 403 and blocked.json()["detail"] == "password_change_required"
    new = "correct horse battery staple 9"
    assert client.post("/api/auth/change-password", json={"current_password": "nope", "new_password": new}).status_code == 403
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        security.check_password_policy("engineer-password-1", "engineer@example.test")  # contains the user name
    for weak in ("short", "aaaaaaaaaaaaaaaa", temp):
        assert client.post("/api/auth/change-password", json={"current_password": temp, "new_password": weak}).status_code == 422
    r = client.post("/api/auth/change-password", json={"current_password": temp, "new_password": new})
    assert r.status_code == 200
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    assert client.get("/api/dashboard/summary").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert _signin(client, "ops@example.test", temp).status_code == 401  # temporary password is dead
    assert _signin(client, "ops@example.test", new).json()["must_change_password"] is False
    with session_scope() as s:
        u = s.execute(select(User)).scalar_one()
        assert u.password_hash.startswith("scrypt$") and new not in u.password_hash
        logged = " ".join(str(a.after) + str(a.before) for a in s.execute(select(AuditLog)).scalars())
        assert temp not in logged and new not in logged
        assert {"user.local_account_created", "auth.password_changed", "auth.sign_in"} <= set(s.execute(select(AuditLog.action)).scalars())


def test_lockout_after_repeated_failures_and_admin_reset(client, local_on):
    uid, temp = _create("eng@example.test", "engineer")
    for _ in range(5):
        assert _signin(client, "eng@example.test", "wrong-password-xx").status_code == 401
    assert _signin(client, "eng@example.test", temp).status_code == 401  # correct password, but locked
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    with TestClient(create_app()) as admin:
        login(admin, "administrator")
        users = {u["email"]: u for u in admin.get("/api/users").json()}
        assert users["eng@example.test"]["locked"] is True and users["eng@example.test"]["auth_source"] == "local"
        r = admin.post(f"/api/users/{uid}/reset-password")
        assert r.status_code == 200
        new_temp = r.json()["temporary_password"]
        assert new_temp != temp and "password" not in admin.get("/api/audit?action=user.password_reset").text.replace("password_reset", "")
        me_id = users["administrator@example.test"]["id"]
        assert admin.post(f"/api/users/{me_id}/reset-password").status_code == 400  # not a local account
    assert _signin(client, "eng@example.test", new_temp).status_code == 200  # reset also unlocks


def test_password_reset_ends_existing_sessions_and_only_admins_manage_accounts(client, local_on):
    uid, temp = _create("eng@example.test", "engineer")
    _signin(client, "eng@example.test", temp)
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/users", json={"email": "x@example.test", "role": "viewer"}).status_code == 403
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    with TestClient(create_app()) as admin:
        login(admin, "administrator")
        r = admin.post("/api/users", json={"email": "New.User@example.test", "display_name": "New User", "role": "auditor"})
        assert r.status_code == 200 and len(r.json()["temporary_password"]) >= 16 and r.json()["email"] == "new.user@example.test"
        assert admin.post("/api/users", json={"email": "new.user@example.test", "role": "viewer"}).status_code == 409
        assert admin.post(f"/api/users/{uid}/reset-password").status_code == 200
    assert client.get("/api/auth/me").status_code == 401  # old session ended by the reset


def test_switching_local_auth_off_refuses_local_accounts(client, local_on, monkeypatch):
    _, temp = _create()
    _signin(client, "ops@example.test", temp)
    assert client.get("/api/auth/me").status_code == 200
    monkeypatch.setattr(get_settings(), "local_auth_enabled", False)  # "we have Entra now"
    assert client.get("/api/auth/me").status_code == 401
    assert _signin(client, "ops@example.test", temp).status_code == 404


def test_entra_accounts_cannot_use_local_password_paths(client, local_on):
    login(client, "engineer")  # dev login creates a non-local account
    r = client.post("/api/auth/change-password", json={"current_password": "x", "new_password": "y" * 20})
    assert r.status_code == 400
    assert _signin(client, "engineer@example.test", "anything-at-all-123").status_code == 401
