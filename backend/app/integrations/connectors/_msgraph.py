"""Shared Microsoft Graph plumbing for the Intune / Entra ID / Microsoft 365 connectors.

Not a connector itself (leading underscore = not auto-loaded).

* OAuth 2.0 client-credentials flow against ``login.microsoftonline.com`` (application
  permissions, admin consented). Global cloud only; national clouds are not implemented.
* ``@odata.nextLink`` paging to the end, with ``$count=true`` + ``ConsistencyLevel: eventual``
  on directory-object collections that document support for it.
* 403 responses are re-raised naming the application permission the endpoint requires;
  licence-gated endpoints raise ``CapabilityUnsupported``.

Retry / backoff / 429 ``Retry-After`` handling lives in ``GuardedClient``.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import urlsplit

from app.integrations.base import (
    AuthenticationFailed,
    BaseConfig,
    Capability,
    CapabilityStatus,
    CapabilityUnsupported,
    ConnectionTestResult,
    Connector,
    IntegrationError,
    PermissionDenied,
    SchemaMismatch,
    UpstreamError,
)

LOGIN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
GRAPH = f"https://{GRAPH_HOST}"

_GUID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_LICENCE_MARKERS = (
    "nonpremiumtenant", "premium license", "premium licence", "requires a license", "license is required",
    "not licensed", "does not have a premium", "requestfromnonpremium", "tenant is not licensed",
    "aadpremium", "does not have premium",
)
_PLACEHOLDER_SERIALS = {
    "", "0", "unknown", "none", "n/a", "na", "default string", "to be filled by o.e.m.", "system serial number",
    "not specified", "not available", "invalid", "chassis serial number",
}


class GraphConfig(BaseConfig):
    tenant_id: str
    client_id: str
    page_size: int = 500


@dataclass(frozen=True)
class Probe:
    """One cheap read used to verify a permission / capability."""

    capability_key: str
    path: str
    permission: str
    params: dict[str, str] | None = None
    eventual: bool = False


def ts(value: Any) -> str | None:
    """Normalise a Graph DateTimeOffset to ``YYYY-MM-DDTHH:MM:SSZ``; sentinel/invalid -> None."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    if dt.year < 1971 or dt.year > 9000:  # 0001-01-01 / 9999-12-31 sentinels
        return None
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: Any) -> datetime | None:
    s = ts(value)
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) if s else None


def clean_serial(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    v = value.strip()
    if v.lower() in _PLACEHOLDER_SERIALS or set(v) <= {"0"}:
        return None
    return v


def clean_guid(value: Any) -> str | None:
    if not isinstance(value, str) or not _GUID.match(value.strip()):
        return None
    v = value.strip().lower()
    return None if set(v) <= {"0", "-"} else v


def clean_mac(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    hexs = re.sub(r"[^0-9a-fA-F]", "", value)
    if len(hexs) != 12 or set(hexs) <= {"0"} or hexs.lower() == "f" * 12:
        return None
    return ":".join(hexs[i : i + 2] for i in range(0, 12, 2)).lower()


def pct(part: Any, whole: Any) -> float | None:
    if not isinstance(part, int | float) or not isinstance(whole, int | float) or whole <= 0:
        return None
    return round(100.0 * part / whole, 2)


def put(d: dict[str, str], key: str, value: str | None) -> None:
    if value:
        d[key] = value


class GraphConnector(Connector):
    """Base for Graph-backed connectors. Subclasses declare ``probes`` and implement ``collect``."""

    vendor = "Microsoft"
    nav_group = "modern_workplace"
    config_model: ClassVar[type[BaseConfig]] = GraphConfig
    secret_fields = ("client_secret",)
    cloud_hosts = (LOGIN_HOST, GRAPH_HOST)
    readonly_post_paths = (r"^/[0-9a-fA-F-]{36}/oauth2/v2\.0/token$",)
    probes: ClassVar[tuple[Probe, ...]] = ()

    _token: str | None = None
    _token_expires: float = 0.0

    # ------------------------------------------------------------------ auth
    async def authenticate(self) -> None:
        cfg = self.config
        if not _GUID.match(cfg.tenant_id):
            raise AuthenticationFailed("tenant_id must be the tenant GUID (not a domain name)")
        secret = self.secrets.get("client_secret")
        if not secret:
            raise AuthenticationFailed("No client secret is stored for this integration instance")
        url = f"https://{LOGIN_HOST}/{cfg.tenant_id}/oauth2/v2.0/token"
        try:
            body = await self.http.post_query_json(
                url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": cfg.client_id,
                    "client_secret": secret,
                    "scope": f"{GRAPH}/.default",
                },
            )
        except UpstreamError as e:
            # Entra returns 400/401 with an AADSTS code for bad client id / secret / tenant.
            m = re.search(r"AADSTS\d+", str(e))
            if e.status_code in (400, 401) or m:
                raise AuthenticationFailed(
                    f"Microsoft Entra token request was rejected ({m.group(0) if m else 'invalid request'})"
                ) from None
            raise
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            raise SchemaMismatch("Token response did not contain an access_token")
        self._token = token
        self._token_expires = time.monotonic() + max(60, int(body.get("expires_in", 3600)) - 120)

    async def _headers(self, eventual: bool) -> dict[str, str]:
        if not self._token or time.monotonic() >= self._token_expires:
            await self.authenticate()
        h = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if eventual:
            h["ConsistencyLevel"] = "eventual"
        return h

    # ------------------------------------------------------------------ requests
    async def graph_get(
        self,
        path_or_url: str,
        params: dict[str, str] | None = None,
        *,
        permission: str,
        eventual: bool = False,
    ) -> dict[str, Any]:
        url = path_or_url if path_or_url.startswith("https://") else f"{GRAPH}{path_or_url}"
        if urlsplit(url).hostname != GRAPH_HOST:
            raise SchemaMismatch("Graph returned a link to an unexpected host")
        try:
            body = await self.http.get_json(url, params=params, headers=await self._headers(eventual))
        except PermissionDenied as e:
            msg = str(e).lower()
            where = urlsplit(url).path
            if any(m in msg for m in _LICENCE_MARKERS):
                raise CapabilityUnsupported(
                    f"{where} requires additional Microsoft Entra / Microsoft 365 licensing: {e}"
                ) from None
            raise PermissionDenied(
                f"Microsoft Graph denied {where}. The app registration needs the application permission "
                f"'{permission}' with admin consent. ({e})"
            ) from None
        if not isinstance(body, dict):
            raise SchemaMismatch(f"Unexpected Graph response shape from {urlsplit(url).path}")
        return body

    async def graph_list(
        self,
        path: str,
        params: dict[str, str] | None = None,
        *,
        permission: str,
        count: bool = False,
    ) -> tuple[list[dict[str, Any]], int | None]:
        """Follow ``@odata.nextLink`` to the end. Returns ``(items, @odata.count or None)``.

        ``count=True`` adds ``$count=true`` + ``ConsistencyLevel: eventual``; only use it on
        collections documented to support it (directory objects).
        """
        p = dict(params or {})
        if count:
            p["$count"] = "true"
        items: list[dict[str, Any]] = []
        total: int | None = None
        body = await self.graph_get(path, p, permission=permission, eventual=count)
        seen: set[str] = set()
        while True:
            value = body.get("value")
            if not isinstance(value, list):
                raise SchemaMismatch(f"Graph collection {path} did not return a 'value' array")
            items.extend(v for v in value if isinstance(v, dict))
            bad = sum(1 for v in value if not isinstance(v, dict))
            if bad:
                raise SchemaMismatch(f"Graph collection {path} returned {bad} non-object items")
            c = body.get("@odata.count")
            if count and total is None and isinstance(c, int):
                total = c
            nxt = body.get("@odata.nextLink")
            if not nxt:
                return items, total
            if nxt in seen:
                raise SchemaMismatch(f"Graph collection {path} returned a repeating nextLink")
            seen.add(nxt)
            # nextLink already carries the query; ConsistencyLevel must be re-sent.
            body = await self.graph_get(nxt, permission=permission, eventual=count)

    # ------------------------------------------------------------------ probes
    async def _run_probes(self) -> dict[str, IntegrationError | None]:
        out: dict[str, IntegrationError | None] = {}
        for pr in self.probes:
            try:
                await self.graph_get(pr.path, pr.params, permission=pr.permission, eventual=pr.eventual)
                out.setdefault(pr.capability_key, None)
            except (PermissionDenied, CapabilityUnsupported) as e:
                out[pr.capability_key] = e
            except UpstreamError as e:
                if e.status_code == 404:  # singleton not configured - permission itself is fine
                    out.setdefault(pr.capability_key, None)
                else:
                    raise
        return out

    async def test_connection(self) -> ConnectionTestResult:
        try:
            await self.authenticate()
        except IntegrationError as e:
            unreachable = e.error_class in ("connection_failed", "timeout", "destination_not_allowed")
            return ConnectionTestResult(
                connection_ok=not unreachable,
                auth_ok=False if e.error_class == "authentication_failed" else None,
                message=str(e),
            )
        try:
            results = await self._run_probes()
        except IntegrationError as e:
            return ConnectionTestResult(True, True, None, message=f"Authenticated, but probing failed: {e}")
        perms = {p.capability_key: p.permission for p in self.probes}
        missing = sorted({perms[k] for k, e in results.items() if isinstance(e, PermissionDenied)})
        unlicensed = sorted(k for k, e in results.items() if isinstance(e, CapabilityUnsupported))
        msg = "Authenticated to Microsoft Graph."
        if missing:
            msg += " Missing application permissions: " + ", ".join(missing) + "."
        if unlicensed:
            msg += " Not available with current licensing: " + ", ".join(unlicensed) + "."
        return ConnectionTestResult(
            connection_ok=True,
            auth_ok=True,
            permissions_ok=not missing,
            product_version="Microsoft Graph v1.0",
            message=msg,
            missing_permissions=missing,
            detail={"licence_limited": unlicensed},
        )

    async def discover_capabilities(self) -> list[Capability]:
        results = await self._run_probes()
        out: list[Capability] = []
        for cap in self.capability_matrix:
            if cap.key not in results or cap.status in (
                CapabilityStatus.UNSUPPORTED, CapabilityStatus.SECONDARY_METHOD,
            ):
                out.append(cap)
                continue
            err = results[cap.key]
            if err is None:
                status = (
                    CapabilityStatus.SUPPORTED
                    if cap.status in (CapabilityStatus.LICENCE_REQUIRED, CapabilityStatus.UNKNOWN)
                    else cap.status
                )
                out.append(Capability(cap.key, cap.label, status, cap.note))
            elif isinstance(err, CapabilityUnsupported):
                out.append(Capability(cap.key, cap.label, CapabilityStatus.LICENCE_REQUIRED, str(err)))
            else:
                out.append(Capability(cap.key, cap.label, CapabilityStatus.UNKNOWN, str(err)))
        return out

    def _unknown_category(self, category: str) -> CapabilityUnsupported:
        return CapabilityUnsupported(f"{self.display_name} connector has no category '{category}'")
