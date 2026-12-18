import pytest
from httpx import ASGITransport, AsyncClient

from careeros.config import get_settings
from careeros.main import create_app
from careeros.observability import SlidingWindowRateLimiter


def test_sliding_window_rate_limiter_enforces_limit_and_window_reset() -> None:
    now = 100.0

    def clock() -> float:
        return now

    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=10, clock=clock)
    assert limiter.check("ip-1") == (True, 1, 0)
    assert limiter.check("ip-1") == (True, 0, 0)
    allowed, remaining, retry_after = limiter.check("ip-1")
    assert allowed is False
    assert remaining == 0
    assert retry_after == 10

    now = 111.0
    assert limiter.check("ip-1")[0] is True


@pytest.mark.asyncio
async def test_security_headers_rate_limiting_and_metrics_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAREEROS_RATE_LIMIT_REQUESTS", "2")
    monkeypatch.setenv("CAREEROS_RATE_LIMIT_WINDOW_SECONDS", "60")
    get_settings.cache_clear()
    try:
        app = create_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            root_resp = await client.get("/")
            docs_resp = await client.get("/docs")
            limited_1 = await client.get("/v1/skills")
            limited_2 = await client.get("/v1/skills")
            health_resp = await client.get("/health")
            metrics_resp = await client.get("/metrics")
    finally:
        get_settings.cache_clear()

    assert root_resp.status_code == 200
    assert root_resp.headers["X-Content-Type-Options"] == "nosniff"
    assert root_resp.headers["X-Frame-Options"] == "DENY"
    assert root_resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "Content-Security-Policy" in root_resp.headers

    assert docs_resp.status_code == 200
    assert docs_resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in docs_resp.headers

    # GET / and GET /docs each consumed 1 unit from the non-exempt limit of 2
    assert limited_1.status_code == 429
    assert int(limited_1.headers["Retry-After"]) >= 1
    assert limited_1.headers["X-RateLimit-Limit"] == "2"
    assert limited_1.headers["X-RateLimit-Remaining"] == "0"
    assert limited_2.status_code == 429

    # Health and metrics stay exempt from rate limiting
    assert health_resp.status_code == 200
    assert metrics_resp.status_code == 200
    body = metrics_resp.text
    assert "careeros_http_requests_total" in body
    assert "careeros_rate_limited_requests_total 2" in body
    assert "careeros_http_requests_in_flight" in body
