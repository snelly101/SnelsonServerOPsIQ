"""Scale test (development only): pushes N synthetic devices from two sources through the real
pipeline and times collection, re-collection, correlation, check evaluation and API queries.

    createdb opsiq_perf
    OPSIQ_ENVIRONMENT=development OPSIQ_DATABASE_URL=postgresql+psycopg://opsiq:opsiq@localhost/opsiq_perf \\
      python -m devtools.loadtest 25000
"""
from __future__ import annotations

import sys
import time

import httpx
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.db import get_engine, session_scope, utcnow
from app.integrations.base import (
    BaseConfig,
    CategoryResult,
    CategorySpec,
    ConnectionTestResult,
    Connector,
    Record,
    register,
)

N = int(sys.argv[1]) if len(sys.argv) > 1 else 25000


@register
class LoadConnector(Connector):
    type_key = "loadtest"
    display_name = "Load test"
    vendor = "dev"
    config_model = BaseConfig
    categories = (CategorySpec("devices", "Devices", kinds=("device",), is_inventory=True),)
    default_checks = (
        {"key": "loadtest.device.offline", "name": "Offline", "category": "devices", "record_kind": "device",
         "evaluator": "threshold", "spec": {"field": "last_contact_at", "value_type": "age_minutes", "operator": "gt"},
         "warning": 30, "critical": 60},
        {"key": "loadtest.device.disk", "name": "Disk", "category": "devices", "record_kind": "device",
         "evaluator": "threshold", "spec": {"field": "free_pct", "value_type": "number", "operator": "lt"},
         "warning": 20, "critical": 10},
    )
    result: CategoryResult = CategoryResult()

    async def authenticate(self):
        return None

    async def test_connection(self):
        return ConnectionTestResult(True, True, True)

    async def collect(self, category, cursor, full):
        return LoadConnector.result


def records(n: int, bump: int = 0) -> CategoryResult:
    now = utcnow().isoformat()
    recs = [Record(kind="device", source_id=str(i), name=f"LOAD-{i:06d}", asset_type="windows_laptop",
                   identifiers={"serial_number": f"LD{i:07d}", "hostname": f"load-{i:06d}"},
                   attributes={"last_contact_at": now, "free_pct": 5.0 if i % 50 == 0 else 60.0 + (i + bump) % 30,
                               "os_name": "Windows 11", "model": f"Model {i % 20}"}) for i in range(n)]
    return CategoryResult(records=recs, source_reported_count=n)


def timed(label: str, fn):
    t = time.perf_counter()
    out = fn()
    print(f"{label:58s} {time.perf_counter() - t:8.2f}s")
    return out


def main() -> None:
    if get_settings().environment != "development" or "perf" not in get_settings().database_url:
        sys.exit("Refusing: needs OPSIQ_ENVIRONMENT=development and a database whose name contains 'perf'.")
    from alembic.config import Config

    from alembic import command
    from app.engines import bootstrap, collection, coverage, reporting
    from app.models import Asset, AssetMatchingRule, IntegrationInstance, Issue

    with get_engine().begin() as c:
        c.execute(text("drop schema public cascade; create schema public;"))
    command.upgrade(Config("alembic.ini"), "head")
    ids = []
    with session_scope() as s:
        bootstrap.seed(s)
        s.add(AssetMatchingRule(name="serial", source_type="loadtest", target_type="loadtest", confidence=0.95,
                                conditions=[{"anchor": "serial_number", "transforms": ["normalise_serial"], "required": True}]))
        for n in ("Load A", "Load B"):
            i = IntegrationInstance(type_key="loadtest", name=n, config={})
            s.add(i)
            s.flush()
            bootstrap.sync_schedules(s, i)
            ids.append(i.id)
    tr = httpx.MockTransport(lambda r: httpx.Response(404))
    LoadConnector.result = records(N)
    timed(f"first collection of {N} records (source A)", lambda: collection.run_collection(ids[0], "devices", transport=tr))
    timed(f"first collection of {N} records (source B, correlates)", lambda: collection.run_collection(ids[1], "devices", transport=tr))
    timed("re-collection, nothing changed", lambda: collection.run_collection(ids[0], "devices", transport=tr))
    LoadConnector.result = records(N, bump=1)
    timed("re-collection, every record changed", lambda: collection.run_collection(ids[0], "devices", transport=tr))
    with session_scope() as s:
        timed("coverage evaluation", lambda: coverage.evaluate_coverage(s))
        timed("dashboard summary", lambda: reporting.build_summary(s))
        timed("daily report snapshot", lambda: reporting.generate_daily_report(s))
        print("assets:", s.execute(select(func.count()).select_from(Asset).where(Asset.status == "active")).scalar_one(),
              "issues:", s.execute(select(func.count()).select_from(Issue)).scalar_one())
    import os
    os.environ.setdefault("OPSIQ_DEV_AUTH_ENABLED", "true")
    get_settings().dev_auth_enabled = True
    get_settings().session_secret = "p" * 40
    get_settings().credential_keys = get_settings().credential_keys or "M0s1dGVzdGtleS10ZXN0a2V5LXRlc3RrZXktdGVzdGs="
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    with TestClient(create_app()) as c:
        r = c.post("/api/auth/dev-login", json={"email": "perf@example.test", "role": "administrator"})
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        for path in ("/api/assets?page_size=100", "/api/assets?q=load-0123&page_size=50", "/api/assets?page=200&page_size=100&sort=-updated_at",
                     "/api/records?page_size=100&sort=-attr.free_pct", "/api/records?f.model=model 7&page_size=100",
                     "/api/issues?page_size=100", "/api/search?q=LD0012345", "/api/assets/coverage", "/api/daily/checks",
                     "/api/assurance", "/api/dashboard/summary"):
            timed(f"GET {path}", lambda p=path: c.get(p).raise_for_status())


if __name__ == "__main__":
    main()
