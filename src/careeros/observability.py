from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable

from fastapi import Response

_CSP_EXEMPT_PREFIXES = ("/docs", "/redoc")
_DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsRegistry:
    """Minimal in-memory Prometheus exposition registry for HTTP telemetry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_total: dict[tuple[str, str, int], int] = defaultdict(int)
        self._duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._duration_count: dict[tuple[str, str], int] = defaultdict(int)
        self._in_flight = 0
        self._rate_limited_total = 0

    def inc_in_flight(self) -> None:
        with self._lock:
            self._in_flight += 1

    def dec_in_flight(self) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)

    def inc_rate_limited(self) -> None:
        with self._lock:
            self._rate_limited_total += 1

    def record_request(
        self,
        method: str,
        path: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        norm_method = method.upper()
        with self._lock:
            self._requests_total[(norm_method, path, status_code)] += 1
            self._duration_sum[(norm_method, path)] += max(0.0, duration_seconds)
            self._duration_count[(norm_method, path)] += 1

    def render_prometheus(self) -> str:
        with self._lock:
            requests_snapshot = dict(self._requests_total)
            duration_sum_snapshot = dict(self._duration_sum)
            duration_count_snapshot = dict(self._duration_count)
            in_flight = self._in_flight
            rate_limited = self._rate_limited_total

        lines = [
            "# HELP careeros_http_requests_total Total HTTP requests processed.",
            "# TYPE careeros_http_requests_total counter",
        ]
        for (method, path, status_code), count in sorted(requests_snapshot.items()):
            lines.append(
                f'careeros_http_requests_total{{method="{_escape_label(method)}",'
                f'path="{_escape_label(path)}",status="{status_code}"}} {count}'
            )

        lines.extend(
            [
                "# HELP careeros_http_request_duration_seconds_sum "
                "Cumulative HTTP request duration in seconds.",
                "# TYPE careeros_http_request_duration_seconds_sum counter",
            ]
        )
        for (method, path), total_duration in sorted(duration_sum_snapshot.items()):
            lines.append(
                f'careeros_http_request_duration_seconds_sum{{method="{_escape_label(method)}",'
                f'path="{_escape_label(path)}"}} {total_duration:.6f}'
            )

        lines.extend(
            [
                "# HELP careeros_http_request_duration_seconds_count "
                "Observed HTTP requests for duration.",
                "# TYPE careeros_http_request_duration_seconds_count counter",
            ]
        )
        for (method, path), count in sorted(duration_count_snapshot.items()):
            lines.append(
                f'careeros_http_request_duration_seconds_count{{method="{_escape_label(method)}",'
                f'path="{_escape_label(path)}"}} {count}'
            )

        lines.extend(
            [
                "# HELP careeros_http_requests_in_flight "
                "Current number of in-flight HTTP requests.",
                "# TYPE careeros_http_requests_in_flight gauge",
                f"careeros_http_requests_in_flight {in_flight}",
                "# HELP careeros_rate_limited_requests_total "
                "Total HTTP requests rejected by rate limiting.",
                "# TYPE careeros_rate_limited_requests_total counter",
                f"careeros_rate_limited_requests_total {rate_limited}",
            ]
        )
        return "\n".join(lines) + "\n"


class SlidingWindowRateLimiter:
    """Thread-safe per-key sliding-window rate limiter."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: int = 60,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 0:
            raise ValueError("max_requests must be non-negative")
        if window_seconds < 1:
            raise ValueError("window_seconds must be at least 1")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> tuple[bool, int, int]:
        if self.max_requests == 0:
            return True, 0, 0
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                return False, 0, retry_after
            bucket.append(now)
            remaining = max(0, self.max_requests - len(bucket))
            return True, remaining, 0


def apply_security_headers(response: Response, *, path: str) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    if path == "/openapi.json" or any(path.startswith(prefix) for prefix in _CSP_EXEMPT_PREFIXES):
        return
    response.headers.setdefault("Content-Security-Policy", _DEFAULT_CSP)
