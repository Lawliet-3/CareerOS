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

ASHBY_API_ROOT = "https://api.ashbyhq.com/posting-api/job-board"
_BOARD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class AshbyCollector(JobCollector):
    """Collector for Ashby's unauthenticated public Job Posting API."""

    source_type = "ashby"

    def __init__(
        self,
        board_name: str,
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
        cleaned = board_name.strip()
        if not cleaned or ".." in cleaned or not _BOARD_NAME_RE.match(cleaned):
            raise ValueError(
                "board_name must start with a letter or number and contain only "
                "letters, numbers, dots, hyphens, or underscores"
            )
        self.board_name = cleaned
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
        return self.company_name or self.board_name

    @property
    def base_url(self) -> str:
        return f"https://jobs.ashbyhq.com/{self.board_name}"

    async def collect(self) -> AsyncIterator[CollectedJob]:
        self.was_not_modified = False
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        try:
            result = await fetch_json_with_retry(
                client,
                f"{ASHBY_API_ROOT}/{self.board_name}",
                params={"includeCompensation": "true"},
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
            if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                raise ValueError("Ashby response did not contain a jobs list")
            for raw_job in payload["jobs"]:
                if not isinstance(raw_job, dict):
                    continue
                if raw_job.get("isListed") is False:
                    continue
                yield self._normalize(raw_job)
        finally:
            if owns_client:
                await client.aclose()

    def _normalize(self, raw_job: dict[str, Any]) -> CollectedJob:
        description_html = str(raw_job.get("descriptionHtml") or "").strip() or None
        description_plain = str(raw_job.get("descriptionPlain") or "").strip()
        if description_plain:
            description_text = _clean_plain_text(description_plain) or "Description unavailable"
        elif description_html:
            description_text = html_to_text(description_html) or "Description unavailable"
        else:
            description_text = "Description unavailable"

        return CollectedJob(
            source_type=self.source_type,
            source_key=self.source_key,
            external_id=str(raw_job.get("id") or raw_job["jobUrl"]),
            company_name=self.company_name or self.board_name,
            title=str(raw_job["title"]).strip(),
            location_text=self._extract_location(raw_job),
            description_html=description_html,
            description_text=description_text,
            application_url=str(raw_job.get("jobUrl") or raw_job["applyUrl"]),
            published_at=self._parse_datetime(raw_job.get("publishedAt")),
            raw_payload=raw_job,
        )

    @staticmethod
    def _extract_location(raw_job: dict[str, Any]) -> str | None:
        primary = str(raw_job.get("location") or "").strip()
        if primary:
            return primary
        address = raw_job.get("address")
        if isinstance(address, dict):
            postal = address.get("postalAddress")
            if isinstance(postal, dict):
                parts = [
                    str(postal.get(field) or "").strip()
                    for field in ("addressLocality", "addressRegion", "addressCountry")
                ]
                joined = ", ".join(part for part in parts if part)
                if joined:
                    return joined
        return None

    @staticmethod
    def _parse_datetime(value: object) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _clean_plain_text(value: str) -> str:
    lines = (" ".join(line.split()) for line in value.splitlines())
    return "\n".join(line for line in lines if line)
