import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from careeros.api.routes import router
from careeros.api.web import web_router
from careeros.config import get_settings
from careeros.db.session import dispose_engine
from careeros.logging import configure_logging
from careeros.observability import (
    MetricsRegistry,
    SlidingWindowRateLimiter,
    apply_security_headers,
)

_REQUEST_LOGGER = logging.getLogger("careeros.http")
_RATE_LIMIT_EXEMPT_PATHS = frozenset({"/health", "/ready", "/metrics"})


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await dispose_engine()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    return request.client.host if request.client is not None else "unknown"


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)

    metrics = MetricsRegistry()
    rate_limiter = (
        SlidingWindowRateLimiter(
            settings.rate_limit_requests,
            settings.rate_limit_window_seconds,
        )
        if settings.rate_limit_requests > 0
        else None
    )

    application = FastAPI(
        title=settings.app_name,
        version="0.2.0",
        description="Career intelligence grounded in auditable job-market data.",
        lifespan=lifespan,
    )
    application.state.metrics = metrics
    application.state.rate_limiter = rate_limiter

    if settings.cors_allow_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allow_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
            allow_headers=["*"],
        )

    @application.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        path = request.url.path
        started = time.perf_counter()

        rate_remaining: int | None = None
        is_exempt = path in _RATE_LIMIT_EXEMPT_PATHS or path.startswith("/assets/")
        if rate_limiter is not None and not is_exempt and request.method != "OPTIONS":
            allowed, remaining, retry_after = rate_limiter.check(_client_key(request))
            if not allowed:
                metrics.inc_rate_limited()
                elapsed = time.perf_counter() - started
                metrics.record_request(request.method, path, 429, elapsed)
                limited_response = JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Try again later."},
                    headers={
                        "Retry-After": str(retry_after),
                        "X-RateLimit-Limit": str(rate_limiter.max_requests),
                        "X-RateLimit-Remaining": "0",
                        "X-Request-ID": request_id,
                    },
                )
                apply_security_headers(limited_response, path=path)
                return limited_response
            rate_remaining = remaining

        metrics.inc_in_flight()
        try:
            response = await call_next(request)
        finally:
            metrics.dec_in_flight()

        elapsed = time.perf_counter() - started
        duration_ms = round(elapsed * 1000.0, 2)
        response.headers["X-Request-ID"] = request_id
        if rate_limiter is not None and rate_remaining is not None:
            response.headers["X-RateLimit-Limit"] = str(rate_limiter.max_requests)
            response.headers["X-RateLimit-Remaining"] = str(rate_remaining)
        apply_security_headers(response, path=path)
        metrics.record_request(request.method, path, response.status_code, elapsed)

        _REQUEST_LOGGER.info(
            "http_request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    @application.get("/metrics", tags=["system"])
    async def prometheus_metrics() -> PlainTextResponse:
        return PlainTextResponse(
            metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    application.include_router(router)
    application.include_router(web_router)
    return application


app = create_app()
