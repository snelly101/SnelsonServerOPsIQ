"""Guarded outbound HTTP client used by all connectors.

* SSRF protection - a request may only go to hosts on the instance allowlist, and the
  resolved addresses must not be loopback / link-local / metadata / multicast and must be
  either inside the configured private CIDRs or (for declared vendor cloud hosts) public.
* Read-only - only GET/HEAD, plus POST to paths the connector declared as query/token.
* Bounded retries with exponential backoff + full jitter; honours ``Retry-After``.
* Concurrency limit per instance; request / retry / status statistics for assurance.
* TLS verification on by default, with support for a private CA bundle.
"""
from __future__ import annotations

import asyncio
import ipaddress
import random
import re
import socket
import ssl
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import get_settings
from app.integrations.base import (
    AuthenticationFailed,
    CollectionTimeout,
    ConnectionFailed,
    DestinationNotAllowed,
    PermissionDenied,
    RateLimited,
    SchemaMismatch,
    UpstreamError,
)

_BLOCKED_NETS = [
    ipaddress.ip_network(n)
    for n in ("127.0.0.0/8", "169.254.0.0/16", "0.0.0.0/8", "224.0.0.0/4", "::1/128", "fe80::/10", "ff00::/8")
]


def check_destination(host: str, allowed_hosts: set[str], cloud_hosts: set[str] | None = None) -> None:
    """Raise DestinationNotAllowed unless ``host`` is permitted and resolves somewhere safe."""
    s = get_settings()
    host = host.lower().rstrip(".")
    cloud_hosts = {h.lower() for h in (cloud_hosts or set())}
    allowed = {h.lower().rstrip(".") for h in allowed_hosts} | cloud_hosts
    if host not in allowed:
        raise DestinationNotAllowed(f"Host '{host}' is not on the allowlist for this integration instance")
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise ConnectionFailed(f"DNS resolution failed for {host}: {e}") from e
    private_nets = [ipaddress.ip_network(c) for c in s.outbound_allow_cidrs]
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip in n for n in _BLOCKED_NETS):
            raise DestinationNotAllowed(f"{host} resolves to a blocked address ({ip})")
        if any(ip in n for n in private_nets):
            continue
        if ip.is_private:
            raise DestinationNotAllowed(
                f"{host} resolves to {ip}, outside the approved internal ranges (OPSIQ_OUTBOUND_ALLOW_CIDRS)"
            )
        if not s.outbound_allow_public:
            raise DestinationNotAllowed(f"{host} resolves to a public address and public egress is disabled")


def build_ssl_context(verify: bool, ca_bundle_path: str | None) -> ssl.SSLContext | bool:
    if not verify:
        return False
    bundle = ca_bundle_path or get_settings().ca_bundle
    if bundle:
        try:
            return ssl.create_default_context(cafile=bundle)
        except OSError as e:  # the bare OS error does not name the file
            raise OSError(f"CA bundle {bundle} cannot be read by the S.A.M. service ({e.strerror or e}); "
                          "check that the file exists and is world-readable (chmod 0644)") from e
    return True


class GuardedClient:
    def __init__(
        self,
        allowed_hosts: set[str],
        cloud_hosts: set[str] | None = None,
        readonly_post_paths: tuple[str, ...] = (),
        timeout: float = 30.0,
        max_concurrency: int = 4,
        max_retries: int = 4,
        verify_tls: bool = True,
        ca_bundle_path: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        skip_dns_check: bool = False,
    ):
        self.allowed_hosts = {h.lower() for h in allowed_hosts}
        self.cloud_hosts = {h.lower() for h in (cloud_hosts or set())}
        self._post_ok = [re.compile(p) for p in readonly_post_paths]
        self.max_retries = max_retries
        self._sem = asyncio.Semaphore(max_concurrency)
        self._skip_dns = skip_dns_check
        self._checked: set[str] = set()
        self.request_count = 0
        self.retry_count = 0
        self.statuses: Counter[str] = Counter()
        self.verify_tls = verify_tls
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
            verify=build_ssl_context(verify_tls, ca_bundle_path) if transport is None else True,
            follow_redirects=False,  # a redirect could leave the allowlist
            transport=transport,
            headers={"User-Agent": "S.A.M.-Collector"},
        )

    # ------------------------------------------------------------------ public
    async def get(self, url: str, **kw: Any) -> httpx.Response:
        return await self._request("GET", url, **kw)

    async def get_json(self, url: str, **kw: Any) -> Any:
        return self._json(await self.get(url, **kw))

    async def post_query(self, url: str, **kw: Any) -> httpx.Response:
        """POST to a declared read-only endpoint (token request / search query)."""
        path = urlsplit(url).path
        if not any(p.search(path) for p in self._post_ok):
            raise DestinationNotAllowed(
                f"POST {path} is not declared read-only by the connector (S.A.M. integrations are read-only)"
            )
        return await self._request("POST", url, **kw)

    async def post_query_json(self, url: str, **kw: Any) -> Any:
        return self._json(await self.post_query(url, **kw))

    async def aclose(self) -> None:
        await self._client.aclose()

    def stats(self) -> dict[str, Any]:
        return {
            "request_count": self.request_count,
            "retry_count": self.retry_count,
            "http_statuses": dict(self.statuses),
        }

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _json(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError as e:
            raise SchemaMismatch(f"Non-JSON response from {resp.request.url.host}{resp.request.url.path}") from e

    def _guard(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise DestinationNotAllowed("Only https:// destinations are permitted")
        host = (parts.hostname or "").lower()
        if host in self._checked:
            return
        if self._skip_dns:
            if host not in self.allowed_hosts | self.cloud_hosts:
                raise DestinationNotAllowed(f"Host '{host}' is not on the allowlist for this integration instance")
        else:
            check_destination(host, self.allowed_hosts, self.cloud_hosts)
        self._checked.add(host)

    async def _request(self, method: str, url: str, *, retry: bool = True, **kw: Any) -> httpx.Response:
        self._guard(url)
        attempts = self.max_retries + 1 if retry else 1
        last: Exception | None = None
        for attempt in range(attempts):
            if attempt:
                self.retry_count += 1
            try:
                async with self._sem:
                    self.request_count += 1
                    resp = await self._client.request(method, url, **kw)
            except httpx.TimeoutException as e:
                last = CollectionTimeout(f"Timed out calling {urlsplit(url).hostname}")
                last.__cause__ = e
            except httpx.TransportError as e:
                last = ConnectionFailed(f"Cannot reach {urlsplit(url).hostname}: {type(e).__name__}: {e}")
                last.__cause__ = e
            else:
                self.statuses[str(resp.status_code)] += 1
                sc = resp.status_code
                if sc < 300:
                    return resp
                where = f"{urlsplit(url).hostname}{urlsplit(url).path}"
                if 300 <= sc < 400:
                    raise UpstreamError(f"Unexpected redirect ({sc}) from {where}; redirects are not followed", sc)
                if sc == 401:
                    raise AuthenticationFailed(f"401 Unauthorized from {where}")
                if sc == 403:
                    raise PermissionDenied(f"403 Forbidden from {where}: {_snip(resp)}")
                if sc == 429:
                    ra = _retry_after(resp)
                    last = RateLimited(f"429 Too Many Requests from {where}", ra)
                elif sc >= 500:
                    last = UpstreamError(f"{sc} from {where}: {_snip(resp)}", sc)
                    ra = _retry_after(resp)
                    if ra is not None:
                        last.retry_after = ra  # type: ignore[attr-defined]
                else:
                    raise UpstreamError(f"{sc} from {where}: {_snip(resp)}", sc)
            if attempt + 1 < attempts:
                ra = getattr(last, "retry_after", None)
                delay = min(ra, 120.0) if ra is not None else random.uniform(0, min(60.0, 1.0 * 2**attempt))  # noqa: S311
                await asyncio.sleep(delay)
        assert last is not None
        raise last


def _retry_after(resp: httpx.Response) -> float | None:
    v = resp.headers.get("Retry-After")
    if not v:
        return None
    try:
        return max(0.0, float(v))
    except ValueError:
        return None


def _snip(resp: httpx.Response) -> str:
    """Short, single-line excerpt of an error body (vendor error bodies do not carry our secrets)."""
    return re.sub(r"\s+", " ", resp.text[:300])
