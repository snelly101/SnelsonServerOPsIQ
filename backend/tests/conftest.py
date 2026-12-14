"""Test fixtures. Tests run against a real PostgreSQL + Redis (see docs/development.md).
All infrastructure data here is synthetic and produced by the in-test FakeConnector."""
from __future__ import annotations

import os

os.environ.update({
    "OPSIQ_ENVIRONMENT": "test",
    "OPSIQ_DATABASE_URL": os.environ.get("OPSIQ_TEST_DATABASE_URL", "postgresql+psycopg://opsiq:opsiq@localhost:5432/opsiq_test"),
    "OPSIQ_REDIS_URL": os.environ.get("OPSIQ_TEST_REDIS_URL", "redis://localhost:6379/15"),
    "OPSIQ_SESSION_SECRET": "t" * 40,
    "OPSIQ_CREDENTIAL_KEYS": "M0s1dGVzdGtleS10ZXN0a2V5LXRlc3RrZXktdGVzdGs=",
    "OPSIQ_DEV_AUTH_ENABLED": "true",
    "OPSIQ_PUBLIC_URL": "http://testserver",
    "OPSIQ_API_RATE_LIMIT_PER_MINUTE": "0",
})

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.db import get_engine, session_scope  # noqa: E402
from tests.helpers import FakeConnector  # noqa: E402

APPEND_ONLY = ("audit_logs", "daily_snapshots", "snapshot_corrections", "check_policy_versions")


@pytest.fixture(scope="session", autouse=True)
def _schema():
    from alembic.config import Config

    from alembic import command

    eng = get_engine()
    with eng.begin() as c:
        c.execute(text("drop schema public cascade; create schema public;"))
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _clean():
    import redis

    from app.core.config import get_settings
    FakeConnector.script, FakeConnector.auth_error = {}, None
    redis.Redis.from_url(get_settings().redis_url).flushdb()
    eng = get_engine()
    with eng.begin() as c:
        tables = [r[0] for r in c.execute(text(
            "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'public' and c.relkind in ('r', 'p') and c.relname <> 'alembic_version' "
            "and not c.relispartition"))]
        for t in APPEND_ONLY:
            c.execute(text(f"alter table {t} disable trigger user"))
        c.execute(text("truncate " + ", ".join(tables) + " restart identity cascade"))
        for t in APPEND_ONLY:
            c.execute(text(f"alter table {t} enable trigger user"))
    with session_scope() as s:
        from app.engines import bootstrap
        from app.models import AssetMatchingRule
        bootstrap.seed(s)
        # The shipped platform-independent rules would also join the stand-in test platforms and
        # mask what each test sets up. They are off unless a test turns them on (any_platform_rules).
        for r in s.query(AssetMatchingRule).filter(AssetMatchingRule.source_type == "*"):
            r.enabled = False
    from app.engines import asset_register, vulnerabilities
    vulnerabilities.reset_cache()  # process-wide read caches: never carried from one test to the next
    asset_register.reset_cache()
    yield


@pytest.fixture
def any_platform_rules():
    from app.core.db import session_scope
    from app.models import AssetMatchingRule
    with session_scope() as s:
        for r in s.query(AssetMatchingRule).filter(AssetMatchingRule.source_type == "*"):
            r.enabled = True


@pytest.fixture
def instance():
    from app.core.crypto import encrypt_secrets
    from app.engines import bootstrap
    from app.models import IntegrationInstance
    with session_scope() as s:
        inst = IntegrationInstance(type_key="fake", name="Fake A", config={"base_url": "https://fake.corp.example"},
                                   secrets_encrypted=encrypt_secrets({"token": "s3cr3t-token-value"}), secrets_fields=["token"])
        s.add(inst)
        s.flush()
        bootstrap.sync_schedules(s, inst)
        return inst.id


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    with TestClient(create_app()) as c:
        yield c
