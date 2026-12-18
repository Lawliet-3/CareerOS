from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_DELAY_SECONDS = 60.0


@dataclass(frozen=True)
class FetchResult:
    not_modified: bool
    payload: object
    etag: str | None
    last_modified: str | None


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        numeric = float(stripped)
        if math.isfinite(numeric):
            return max(0.0, min(numeric, MAX_RETRY_DELAY_SECONDS))
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(stripped)
    except (TypeError, ValueError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    reference = now or datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    delta = (target - reference).total_seconds()
    return max(0.0, min(delta, MAX_RETRY_DELAY_SECONDS))


async def fetch_json_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    max_retries: int = 3,
    backoff_base_seconds: float = 0.5,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> FetchResult:
    if max_retries < 0:
        raise ValueError("max_retries must be non-negative")

    request_headers = dict(headers or {})
    if etag:
        request_headers["If-None-Match"] = etag
    if last_modified:
        request_headers["If-Modified-Since"] = last_modified

    for attempt in range(max_retries + 1):
        try:
            response = await client.get(url, params=params, headers=request_headers)
        except httpx.TransportError:
            if attempt >= max_retries:
                raise
            delay = backoff_base_seconds * (2**attempt)
            if delay > 0:
                await sleep(delay)
            continue

        if response.status_code == 304:
            return FetchResult(
                not_modified=True,
                payload=None,
                etag=response.headers.get("etag") or etag,
                last_modified=response.headers.get("last-modified") or last_modified,
            )

        if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
            delay = parse_retry_after(response.headers.get("retry-after"))
            if delay is None:
                delay = backoff_base_seconds * (2**attempt)
            if delay > 0:
                await sleep(delay)
            continue

        response.raise_for_status()
        return FetchResult(
            not_modified=False,
            payload=response.json(),
            etag=response.headers.get("etag"),
            last_modified=response.headers.get("last-modified"),
        )

    raise RuntimeError("unreachable retry state")
