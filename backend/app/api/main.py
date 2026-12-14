from __future__ import annotations

import hashlib
import time
import uuid
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core import audit
from app.core.config import APP_NAME, APP_VERSION, get_settings
from app.core.db import session_scope
from app.core.logging import configure_logging
from app.core.security import cookie_name, rds

log = structlog.get_logger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    get_settings().validate_for_runtime()
    yield


def create_app() -> FastAPI:
    cfg = get_settings()
    app = FastAPI(title=APP_NAME, version=APP_VERSION, description="IT Operations & Infrastructure Assurance API",
                  # Swagger UI loads its assets from a CDN, which the production CSP forbids; the schema is
                  # shipped as docs/openapi.json and served at /api/openapi.json.
                  docs_url=None if cfg.is_production else "/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
                  lifespan=lifespan)

    @app.middleware("http")
    async def envelope(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
        token = audit.request_ctx.set({"request_id": rid[:64], "ip": ip[:64]})
        started = time.monotonic()
        path = request.url.path
        try:
            if path.startswith("/api/") and cfg.api_rate_limit_per_minute:
                ident = request.cookies.get(cookie_name()) or ip
                is_auth = path.startswith("/api/auth/") and path != "/api/auth/me"
                bucket = "auth" if is_auth else "api"  # sign-in endpoints have their own, stricter budget
                key = f"opsiq:rl:{bucket}:{hashlib.sha256((ip if is_auth else ident).encode()).hexdigest()[:24]}:{int(time.time() // 60)}"
                try:
                    n = rds().incr(key)
                    if n == 1:
                        rds().expire(key, 90)
                except Exception:  # noqa: BLE001 - deliberate: stay available if Redis is down (nginx still rate limits)
                    log.warning("rate_limit_backend_unavailable")
                    n = 0
                limit = 30 if is_auth else cfg.api_rate_limit_per_minute
                if n > limit:
                    return JSONResponse({"detail": "Too many requests"}, status_code=429, headers={"Retry-After": "30"})
            response = await call_next(request)
        except Exception:  # noqa: BLE001
            log.exception("unhandled_error", path=path, request_id=rid)
            response = JSONResponse({"detail": "Internal server error", "request_id": rid}, status_code=500)
        finally:
            audit.request_ctx.reset(token)
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        if path.startswith("/api/") and not path.startswith("/api/docs"):
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        if path not in ("/healthz", "/readyz"):
            log.info("request", method=request.method, path=path, status=response.status_code,
                     ms=int((time.monotonic() - started) * 1000), request_id=rid)
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok", "version": APP_VERSION}

    @app.get("/readyz", include_in_schema=False)
    def readyz():
        problems = {}
        try:
            with session_scope() as s:
                s.execute(text("select 1"))
        except Exception as e:  # noqa: BLE001
            problems["database"] = type(e).__name__
        try:
            rds().ping()
        except Exception as e:  # noqa: BLE001
            problems["redis"] = type(e).__name__
        return JSONResponse({"status": "ok" if not problems else "degraded", "problems": problems},
                            status_code=200 if not problems else 503)

    from app.api import asset_register, assets, auth, integrations, operations, platform
    for mod in (auth, platform, integrations, operations, assets, asset_register):
        app.include_router(mod.router, prefix="/api")
    return app


app = create_app()
