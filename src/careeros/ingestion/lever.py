import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from html import escape
from typing import Any, Literal

import httpx

from careeros.ingestion.base import JobCollector
from careeros.ingestion.html import html_to_text
from careeros.ingestion.http import fetch_json_with_retry
from careeros.models.job import CollectedJob

LEVER_US_API_ROOT = "https://api.lever.co/v0/postings"
LEVER_EU_API_ROOT = "https://api.eu.lever.co/v0/postings"


class LeverCollector(JobCollector):
    """Collector for Lever's unauthenticated public Postings API."""

    source_type = "lever"

    def __init__(
        self,
        site_slug: str,
        *,
        company_name: str | None = None,
        region: Literal["us", "eu"] = "us",
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
        etag: str | None = None,
        last_modified: str | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not site_slug or not site_slug.replace("-", "").replace("_", "").isalnum():
            raise ValueError(
                "site_slug must contain only letters, numbers, hyphens, or underscores"
            )
        if region not in ("us", "eu"):
            raise ValueError("region must be 'us' or 'eu'")
        self.source_key = site_slug.casefold()
        self.company_name = company_name
        self.region: Literal["us", "eu"] = region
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
        return self.company_name or self.source_key

    @property
    def base_url(self) -> str:
        host = "jobs.eu.lever.co" if self.region == "eu" else "jobs.lever.co"
        return f"https://{host}/{self.source_key}"

    async def collect(self) -> AsyncIterator[CollectedJob]:
        self.was_not_modified = False
        api_root = LEVER_EU_API_ROOT if self.region == "eu" else LEVER_US_API_ROOT
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        try:
            result = await fetch_json_with_retry(
                client,
                f"{api_root}/{self.source_key}",
                params={"mode": "json"},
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
            if not isinstance(payload, list):
                raise ValueError("Lever response did not contain a postings list")
            for raw_job in payload:
                if not isinstance(raw_job, dict):
                    continue
                yield self._normalize(raw_job)
        finally:
            if owns_client:
                await client.aclose()

    def _normalize(self, raw_job: dict[str, Any]) -> CollectedJob:
        description_html, description_text = self._build_description(raw_job)
        return CollectedJob(
            source_type=self.source_type,
            source_key=self.source_key,
            external_id=str(raw_job["id"]),
            company_name=self.company_name or self.source_key,
            title=str(raw_job["text"]).strip(),
            location_text=self._extract_location(raw_job),
            description_html=description_html,
            description_text=description_text,
            application_url=str(raw_job.get("hostedUrl") or raw_job["applyUrl"]),
            published_at=self._parse_datetime(raw_job.get("createdAt")),
            raw_payload=raw_job,
        )

    @staticmethod
    def _extract_location(raw_job: dict[str, Any]) -> str | None:
        categories = raw_job.get("categories")
        if not isinstance(categories, dict):
            return None
        primary = str(categories.get("location") or "").strip()
        if primary:
            return primary
        all_locations = categories.get("allLocations")
        if isinstance(all_locations, list):
            joined = ", ".join(
                item.strip() for item in all_locations if isinstance(item, str) and item.strip()
            )
            if joined:
                return joined
        return None

    @staticmethod
    def _build_description(raw_job: dict[str, Any]) -> tuple[str | None, str]:
        html_parts: list[str] = []
        text_parts: list[str] = []

        intro_html = str(raw_job.get("description") or "").strip()
        intro_plain = str(raw_job.get("descriptionPlain") or "").strip()
        if intro_html:
            html_parts.append(intro_html)
        if intro_plain:
            cleaned_intro = _clean_plain_text(intro_plain)
            if cleaned_intro:
                text_parts.append(cleaned_intro)
        elif intro_html:
            rendered_intro = html_to_text(intro_html)
            if rendered_intro:
                text_parts.append(rendered_intro)

        lists = raw_job.get("lists")
        if isinstance(lists, list):
            for section in lists:
                if not isinstance(section, dict):
                    continue
                heading = str(section.get("text") or "").strip()
                content_html = str(section.get("content") or "").strip()
                if heading:
                    html_parts.append(f"<h3>{escape(heading)}</h3>")
                    text_parts.append(heading)
                if content_html:
                    html_parts.append(content_html)
                    rendered_section = html_to_text(content_html)
                    if rendered_section:
                        text_parts.append(rendered_section)

        extra_html = str(raw_job.get("additional") or "").strip()
        extra_plain = str(raw_job.get("additionalPlain") or "").strip()
        if extra_html:
            html_parts.append(extra_html)
        if extra_plain:
            cleaned_extra = _clean_plain_text(extra_plain)
            if cleaned_extra:
                text_parts.append(cleaned_extra)
        elif extra_html:
            rendered_extra = html_to_text(extra_html)
            if rendered_extra:
                text_parts.append(rendered_extra)

        return ("\n".join(html_parts) or None), ("\n".join(text_parts) or "Description unavailable")

    @staticmethod
    def _parse_datetime(value: object) -> datetime | None:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        if isinstance(value, str) and value.strip():
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        return None


def _clean_plain_text(value: str) -> str:
    lines = (" ".join(line.split()) for line in value.splitlines())
    return "\n".join(line for line in lines if line)
