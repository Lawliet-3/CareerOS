import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from careeros.ingestion.base import JobCollector
from careeros.ingestion.html import html_to_text
from careeros.ingestion.http import fetch_json_with_retry
from careeros.models.job import CollectedJob

WORKABLE_API_ROOT = "https://apply.workable.com/api/v1/widget/accounts"
_ACCOUNT_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class WorkableCollector(JobCollector):
    """Collector for Workable's unauthenticated public Widget API."""

    source_type = "workable"

    def __init__(
        self,
        account_slug: str,
        *,
        company_name: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
        etag: str | None = None,
        last_modified: str | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        cleaned = account_slug.strip()
        if not cleaned or ".." in cleaned or not _ACCOUNT_SLUG_RE.match(cleaned):
            raise ValueError(
                "account_slug must start with a letter or number and contain only "
                "letters, numbers, dots, hyphens, or underscores"
            )
        self.account_slug = cleaned
        self.source_key = cleaned.casefold()
        self.company_name = company_name
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._etag = etag
        self._last_modified = last_modified
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep
        self.was_not_modified = False
        self.response_etag: str | None = etag
        self.response_last_modified: str | None = last_modified

    @property
    def display_name(self) -> str:
        return self.company_name or self.account_slug

    @property
    def base_url(self) -> str:
        return f"https://apply.workable.com/{self.account_slug}"

    async def collect(self) -> AsyncIterator[CollectedJob]:
        self.was_not_modified = False
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        try:
            result = await fetch_json_with_retry(
                client,
                f"{WORKABLE_API_ROOT}/{self.account_slug}",
                params={"details": "true"},
                headers={"User-Agent": "CareerOS/0.1 (+public-job-market-research)"},
                etag=self._etag,
                last_modified=self._last_modified,
                max_retries=self._max_retries,
                backoff_base_seconds=self._backoff_base_seconds,
                sleep=self._sleep,
            )
            self.response_etag = result.etag
            self.response_last_modified = result.last_modified
            if result.not_modified:
                self.was_not_modified = True
                return

            payload = result.payload
            jobs = payload.get("jobs") if isinstance(payload, dict) else None
            if not isinstance(jobs, list):
                raise ValueError("Workable response did not contain a jobs list")

            board_company = (
                str(payload.get("name")).strip()
                if isinstance(payload, dict) and payload.get("name")
                else self.display_name
            )
            for raw_job in jobs:
                if not isinstance(raw_job, dict):
                    continue
                yield self._normalize(raw_job, board_company)
        finally:
            if owns_client:
                await client.aclose()

    def _normalize(self, raw_job: dict[str, Any], board_company: str) -> CollectedJob:
        external_id = str(raw_job.get("shortcode") or raw_job.get("id") or "").strip()
        title = str(raw_job.get("title") or "Untitled Role").strip()
        company_name = self.company_name or board_company

        parts = [
            str(raw_job.get(key)).strip()
            for key in ("city", "state", "country")
            if isinstance(raw_job.get(key), str) and str(raw_job.get(key)).strip()
        ]
        joined_loc = ", ".join(parts)
        if raw_job.get("telecommuting") is True and "remote" not in joined_loc.casefold():
            location_text: str | None = f"{joined_loc} (Remote)" if joined_loc else "Remote"
        else:
            location_text = joined_loc or None

        html_parts: list[str] = []
        text_parts: list[str] = []
        for field_name, heading in (
            ("description", "Overview"),
            ("requirements", "Requirements"),
            ("benefits", "Benefits"),
        ):
            raw_html = str(raw_job.get(field_name) or "").strip()
            if raw_html:
                html_parts.append(f"<h3>{heading}</h3>{raw_html}")
                text_parts.append(f"{heading}\n{html_to_text(raw_html)}")

        description_html = "\n".join(html_parts) if html_parts else None
        description_text = (
            "\n\n".join(part for part in text_parts if part) if text_parts else title
        )
        app_url = (
            str(raw_job.get("url") or "").strip()
            or str(raw_job.get("shortlink") or "").strip()
            or f"https://apply.workable.com/{self.account_slug}/j/{external_id}/"
        )
        published_at = _parse_workable_date(
            raw_job.get("published_on") or raw_job.get("created_at")
        )

        return CollectedJob(
            source_type=self.source_type,
            source_key=self.source_key,
            external_id=external_id or title,
            company_name=company_name,
            title=title,
            location_text=location_text,
            description_html=description_html,
            description_text=description_text,
            application_url=app_url,  # type: ignore[arg-type]
            published_at=published_at,
            raw_payload=raw_job,
        )


def _parse_workable_date(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = value.strip()
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    except ValueError:
        return None
