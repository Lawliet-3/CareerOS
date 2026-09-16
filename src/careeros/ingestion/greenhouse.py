from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import httpx

from careeros.ingestion.base import JobCollector
from careeros.ingestion.html import html_to_text
from careeros.models.job import CollectedJob

GREENHOUSE_API_ROOT = "https://boards-api.greenhouse.io/v1/boards"


class GreenhouseCollector(JobCollector):
    """Collector for Greenhouse's unauthenticated public Job Board API."""

    source_type = "greenhouse"

    def __init__(
        self,
        board_token: str,
        *,
        company_name: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        if not board_token or not board_token.replace("-", "").replace("_", "").isalnum():
            raise ValueError(
                "board_token must contain only letters, numbers, hyphens, or underscores"
            )
        self.source_key = board_token.casefold()
        self.company_name = company_name
        self._client = client
        self._timeout_seconds = timeout_seconds

    @property
    def display_name(self) -> str:
        return self.company_name or self.source_key

    @property
    def base_url(self) -> str:
        return f"https://job-boards.greenhouse.io/{self.source_key}"

    async def collect(self) -> AsyncIterator[CollectedJob]:
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        try:
            response = await client.get(
                f"{GREENHOUSE_API_ROOT}/{self.source_key}/jobs",
                params={"content": "true"},
                headers={"User-Agent": "CareerOS/0.1 (+public-job-market-research)"},
            )
            response.raise_for_status()
            payload = response.json()
            jobs = payload.get("jobs")
            if not isinstance(jobs, list):
                raise ValueError("Greenhouse response did not contain a jobs list")
            for raw_job in jobs:
                if not isinstance(raw_job, dict):
                    continue
                yield self._normalize(raw_job)
        finally:
            if owns_client:
                await client.aclose()

    def _normalize(self, raw_job: dict[str, Any]) -> CollectedJob:
        description_html = str(raw_job.get("content") or "").strip()
        location = raw_job.get("location") or {}
        company_name = self.company_name or self._company_from_metadata(raw_job) or self.source_key
        return CollectedJob(
            source_type=self.source_type,
            source_key=self.source_key,
            external_id=str(raw_job["id"]),
            company_name=company_name,
            title=str(raw_job["title"]).strip(),
            location_text=str(location.get("name") or "").strip() or None,
            description_html=description_html or None,
            description_text=html_to_text(description_html) or "Description unavailable",
            application_url=str(raw_job["absolute_url"]),
            published_at=self._parse_datetime(raw_job.get("updated_at")),
            raw_payload=raw_job,
        )

    @staticmethod
    def _company_from_metadata(raw_job: dict[str, Any]) -> str | None:
        metadata = raw_job.get("metadata") or []
        for item in metadata:
            if isinstance(item, dict) and str(item.get("name", "")).casefold() == "company":
                value = item.get("value")
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    @staticmethod
    def _parse_datetime(value: object) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
