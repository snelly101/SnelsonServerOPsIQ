"""Shared test helpers: scriptable FakeConnector and factories (synthetic data only)."""
from __future__ import annotations

from typing import Any

from app.integrations.base import (
    BaseConfig,
    Capability,
    CapabilityStatus,
    CategoryResult,
    CategorySpec,
    ConnectionTestResult,
    Connector,
    Record,
    register,
)


class FakeConfig(BaseConfig):
    base_url: str = "https://fake.corp.example"


@register
class FakeConnector(Connector):
    """Scriptable connector: tests set ``FakeConnector.script[category]`` to a CategoryResult,
    an Exception to raise, or a callable(cursor, full)."""

    type_key = "fake"
    display_name = "Fake Platform (tests)"
    vendor = "Test"
    config_model = FakeConfig
    secret_fields = ("token",)
    categories = (
        CategorySpec("devices", "Devices", kinds=("device",), is_inventory=True),
        CategorySpec("alerts", "Alerts", kinds=("alert",)),
        CategorySpec("volumes", "Volumes", kinds=("volume",)),
    )
    capability_matrix = (Capability("devices", "Devices", CapabilityStatus.SUPPORTED),)
    default_checks = (
        {"key": "fake.device.offline", "name": "Device offline", "category": "devices", "record_kind": "device",
         "evaluator": "threshold", "spec": {"field": "last_contact_at", "value_type": "age_minutes", "operator": "gt"},
         "warning": 30, "critical": 60, "freshness_minutes": 60},
        {"key": "fake.volume.free_space", "name": "Volume free space", "category": "volumes", "record_kind": "volume",
         "evaluator": "threshold", "spec": {"field": "free_pct", "value_type": "number", "operator": "lt"},
         "warning": 20, "critical": 10, "freshness_minutes": 60},
        {"key": "fake.alert.active", "name": "Active alerts", "category": "alerts", "record_kind": "alert",
         "evaluator": "state", "spec": {"field": "status", "healthy": ["cleared"], "critical": ["active"],
                                        "origin": "native", "resolve_on_absent": True},
         "warning": None, "critical": None, "freshness_minutes": 60},
    )
    script: dict[str, Any] = {}
    auth_error: Exception | None = None

    def allowed_hosts(self) -> list[str]:
        return ["fake.corp.example"]

    async def authenticate(self) -> None:
        if FakeConnector.auth_error:
            raise FakeConnector.auth_error

    async def test_connection(self) -> ConnectionTestResult:
        return ConnectionTestResult(True, True, True)

    async def collect(self, category: str, cursor, full: bool) -> CategoryResult:
        item = FakeConnector.script.get(category, CategoryResult())
        if callable(item):
            item = item(cursor, full)
        if isinstance(item, BaseException):
            raise item
        return item


def device(i: int, name: str | None = None, **attrs) -> Record:
    from app.core.db import utcnow
    name = name or f"test-dev-{i:04d}"
    a = {"last_contact_at": utcnow().isoformat(), "os_name": "TestOS", **attrs}
    ids = {"hostname": name, "serial_number": a.pop("serial", f"SN{i:06d}")}
    asset_type = a.pop("asset_type", "physical_server")
    return Record(kind="device", source_id=str(i), name=name, asset_type=asset_type, identifiers=ids, attributes=a)


def collect(instance_id, category="devices", **kw):
    import httpx

    from app.engines.collection import run_collection
    transport = httpx.MockTransport(lambda req: httpx.Response(404))
    return run_collection(instance_id, category, transport=transport, **kw)


def login(client, role="administrator", email=None):
    r = client.post("/api/auth/dev-login", json={"email": email or f"{role}@example.test", "role": role})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return client


@register
class FakeConnector2(FakeConnector):
    """A second platform type for cross-platform (coverage) tests; shares FakeConnector.script."""

    type_key = "fake2"
    display_name = "Fake Platform 2 (tests)"
    default_checks = ()
