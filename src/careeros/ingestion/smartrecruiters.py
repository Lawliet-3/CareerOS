import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Any

import httpx

from careeros.ingestion.base import JobCollector
from careeros.ingestion.html import html_to_text
from careeros.ingestion.http import fetch_json_with_retry
from careeros.models.job import CollectedJob

SMARTRECRUITERS_API_ROOT = "https://api.smartrecruiters.com/v1/companies"
_COMPANY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class SmartRecruitersCollector(JobCollector):
    """Collector for SmartRecruiters' unauthenticated public Posting API."""

    source_type = "smartrecruiters"

    def __init__(
        self,
        company_id: str,
        *,
        company_name: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
        etag: str | None = None,
        last_modified: str | None = None,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        page_size: int = 100,
    ) -> None:
        cleaned = company_id.strip()
        if not cleaned or ".." in cleaned or not _COMPANY_ID_RE.match(cleaned):
            raise ValueError(
                "company_id must start with a letter or number and contain only "
                "letters, numbers, dots, hyphens, or underscores"
            )
        self.company_id = cleaned
        self.source_key = cleaned.casefold()
        self.company_name = company_name
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._etag = etag
        self._last_modified = last_modified
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep
        self._page_size = page_size
        self.was_not_modified = False
        self.response_etag: str | None = etag
        self.response_last_modified: str | None = last_modified

    @property
    def display_name(self) -> str:
        return self.company_name or self.company_id

    @property
    def base_url(self) -> str:
        return f"https://jobs.smartrecruiters.com/{self.company_id}"

    async def collect(self) -> AsyncIterator[CollectedJob]:
        self.was_not_modified = False
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        try:
            offset = 0
            for _page in range(50):
                result = await fetch_json_with_retry(
                    client,
                    f"{SMARTRECRUITERS_API_ROOT}/{self.company_id}/postings",
                    params={"limit": str(self._page_size), "offset": str(offset)},
                    headers={"User-Agent": "CareerOS/0.1 (+public-job-market-research)"},
                    etag=self._etag if offset == 0 else None,
                    last_modified=self._last_modified if offset == 0 else None,
                    max_retries=self._max_retries,
                    backoff_base_seconds=self._backoff_base_seconds,
                    sleep=self._sleep,
                )
                if offset == 0:
                    self.response_etag = result.etag
                    self.response_last_modified = result.last_modified
                    if result.not_modified:
                        self.was_not_modified = True
                        return

                payload = result.payload
                content = payload.get("content") if isinstance(payload, dict) else None
                if not isinstance(content, list):
                    raise ValueError("SmartRecruiters response did not contain a content list")
                if not content:
                    return

                for raw_job in content:
                    if not isinstance(raw_job, dict):
                        continue
                    yield self._normalize(raw_job)

                offset += len(content)
                total_found = payload.get("totalFound") if isinstance(payload, dict) else None
                if len(content) < self._page_size:
                    return
                if isinstance(total_found, int) and offset >= total_found:
                    return
        finally:
            if owns_client:
                await client.aclose()

    def _normalize(self, raw_job: dict[str, Any]) -> CollectedJob:
        external_id = str(raw_job.get("id") or "").strip()
        title = str(raw_job.get("name") or "Untitled Role").strip()
        company_obj = raw_job.get("company")
        company_name = (
            str(company_obj.get("name")).strip()
            if isinstance(company_obj, dict) and company_obj.get("name")
            else self.display_name
        )

        location_text = _format_location(raw_job.get("location"))
        description_html, description_text = _extract_sections(raw_job, title)
        app_url = (
            str(raw_job.get("postingUrl") or "").strip()
            or str(raw_job.get("applyUrl") or "").strip()
            or f"https://jobs.smartrecruiters.com/{self.company_id}/{external_id}"
        )
        published_at = _parse_iso_datetime(raw_job.get("releasedDate"))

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


def _format_location(raw_loc: object) -> str | None:
    if not isinstance(raw_loc, dict):
        return None
    parts = [
        str(raw_loc.get(key)).strip()
        for key in ("city", "region", "country")
        if isinstance(raw_loc.get(key), str) and str(raw_loc.get(key)).strip()
    ]
    joined = ", ".join(parts)
    is_remote = raw_loc.get("remote") is True
    if is_remote and "remote" not in joined.casefold():
        return f"{joined} (Remote)" if joined else "Remote"
    return joined or None


def _extract_sections(raw_job: dict[str, Any], title: str) -> tuple[str | None, str]:
    job_ad = raw_job.get("jobAd")
    sections = job_ad.get("sections") if isinstance(job_ad, dict) else None
    html_parts: list[str] = []
    text_parts: list[str] = []
    if isinstance(sections, dict):
        for key in (
            "companyDescription",
            "jobDescription",
            "qualifications",
            "additionalInformation",
        ):
            sec = sections.get(key)
            if not isinstance(sec, dict):
                continue
            sec_title = str(sec.get("title") or "").strip()
            sec_html = str(sec.get("text") or "").strip()
            if not sec_html:
                continue
            if sec_title:
                html_parts.append(f"<h3>{sec_title}</h3>{sec_html}")
                text_parts.append(f"{sec_title}\n{html_to_text(sec_html)}")
            else:
                html_parts.append(sec_html)
                text_parts.append(html_to_text(sec_html))

    if text_parts:
        return "\n".join(html_parts), "\n\n".join(part for part in text_parts if part)
    return None, title


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
