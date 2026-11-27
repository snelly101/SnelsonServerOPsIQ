"""Reusable connector template.

Copy this file to ``app/integrations/connectors/<vendor>.py`` (no leading underscore),
fill it in, and it is discovered automatically. See docs/integration-development.md.
This module is not loaded at runtime (leading underscore).
"""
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
    IntegrationError,
    Record,
    RecordIssue,
    register,
)


class ExampleConfig(BaseConfig):
    base_url: str  # e.g. https://appliance.corp.example
    page_size: int = 200


# @register   <- uncomment in a real connector
class ExampleConnector(Connector):
    type_key = "example"
    display_name = "Example Platform"
    vendor = "Example Corp"
    config_model = ExampleConfig
    secret_fields = ("api_token",)
    categories = (
        CategorySpec("devices", "Devices", kinds=("device",), is_inventory=True),
    )
    capability_matrix = (
        Capability("devices", "Device inventory", CapabilityStatus.SUPPORTED),
        Capability("patching", "Patch status", CapabilityStatus.UNSUPPORTED, "Not exposed by the API"),
    )
    docs_verified = "Example API v2 reference (YYYY-MM-DD)"

    def allowed_hosts(self) -> list[str]:
        from urllib.parse import urlsplit

        return [urlsplit(self.config.base_url).hostname or ""]

    async def authenticate(self) -> None:
        self._headers = {"Authorization": f"Bearer {self.secrets['api_token']}"}

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
            info = await self.http.get_json(f"{self.config.base_url}/api/v2/about", headers=self._headers)
        except IntegrationError as e:
            return ConnectionTestResult(
                connection_ok=e.error_class not in ("connection_failed", "timeout", "destination_not_allowed"),
                auth_ok=False if e.error_class == "authentication_failed" else None,
                message=str(e),
            )
        return ConnectionTestResult(True, True, True, product_version=str(info.get("version")))

    async def collect(self, category: str, cursor: dict[str, Any] | None, full: bool) -> CategoryResult:
        result = CategoryResult()
        url: str | None = f"{self.config.base_url}/api/v2/devices?limit={self.config.page_size}"
        while url:
            page = await self.http.get_json(url, headers=self._headers)
            result.source_reported_count = page.get("total")  # only if authoritative
            for raw in page["items"]:
                if not raw.get("id"):
                    result.rejected.append(RecordIssue(ref=str(raw.get("name")), reason="missing id"))
                    continue
                result.records.append(
                    Record(
                        kind="device",
                        source_id=str(raw["id"]),
                        name=raw.get("hostname", ""),
                        asset_type="physical_server",
                        identifiers={"serial_number": raw.get("serial", ""), "hostname": raw.get("hostname", "")},
                        attributes={"os_name": raw.get("os"), "last_contact": raw.get("lastSeen")},
                    )
                )
            url = page.get("next")
        return result


_ = register  # keep import used in the template
