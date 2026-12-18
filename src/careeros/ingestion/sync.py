from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from careeros.db.models import JobSource
from careeros.ingestion.base import JobCollector
from careeros.ingestion.registry import build_collector
from careeros.ingestion.service import IngestionResult, IngestionService
from careeros.services.job_skill_service import JobSkillService, SkillExtractionResult


class SourceSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_type: Literal["greenhouse", "lever", "ashby", "smartrecruiters", "workable"]
    source_key: str = Field(min_length=1, max_length=255)
    company_name: str | None = None
    region: Literal["us", "eu"] = "us"


@dataclass(frozen=True)
class SourceSyncItem:
    source_type: str
    source_key: str
    status: Literal["succeeded", "failed"]
    result: IngestionResult | None
    error: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "source_type": self.source_type,
            "source_key": self.source_key,
            "status": self.status,
            "result": self.result.as_dict() if self.result is not None else None,
            "error": self.error,
        }


@dataclass(frozen=True)
class SyncSummary:
    sources_attempted: int
    sources_succeeded: int
    sources_failed: int
    items: tuple[SourceSyncItem, ...]
    skill_extraction: SkillExtractionResult | None

    def as_dict(self) -> dict[str, object]:
        return {
            "sources_attempted": self.sources_attempted,
            "sources_succeeded": self.sources_succeeded,
            "sources_failed": self.sources_failed,
            "items": [item.as_dict() for item in self.items],
            "skill_extraction": (
                self.skill_extraction.as_dict() if self.skill_extraction is not None else None
            ),
        }


def _parse_source_specs(payload: object) -> tuple[SourceSpec, ...]:
    if isinstance(payload, dict):
        raw_sources = payload.get("sources")
    elif isinstance(payload, list):
        raw_sources = payload
    else:
        raw_sources = None
    if not isinstance(raw_sources, list):
        raise ValueError("source manifest must be a JSON list or an object with a 'sources' list")
    return tuple(SourceSpec.model_validate(item) for item in raw_sources)


def load_source_specs(path: Path) -> tuple[SourceSpec, ...]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return _parse_source_specs(payload)


def load_starter_source_specs() -> tuple[SourceSpec, ...]:
    manifest = files("careeros.data").joinpath("starter_sources.json")
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    return _parse_source_specs(payload)


class SourceSyncService:
    """Sync multiple configured job boards with rate limiting and error isolation."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        ingestion_service: IngestionService | None = None,
        skill_service: JobSkillService | None = None,
        collector_factory: Callable[..., JobCollector] = build_collector,
        timeout_seconds: float = 20.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._session_factory = session_factory
        self._ingestion_service = ingestion_service or IngestionService(session_factory)
        self._skill_service = skill_service or JobSkillService(session_factory)
        self._collector_factory = collector_factory
        self._timeout_seconds = timeout_seconds
        self._sleep = sleep

    async def sync_sources(
        self,
        specs: Sequence[SourceSpec] | None = None,
        *,
        delay_seconds: float = 0.5,
        extract_skills: bool = True,
        extract_limit: int = 500,
    ) -> SyncSummary:
        if delay_seconds < 0:
            raise ValueError("delay_seconds must be non-negative")
        if extract_limit < 1:
            raise ValueError("extract_limit must be at least 1")

        collectors = await self._resolve_collectors(specs)
        items: list[SourceSyncItem] = []
        succeeded = failed = 0

        for index, (source_type, source_key, collector) in enumerate(collectors):
            if index > 0 and delay_seconds > 0:
                await self._sleep(delay_seconds)
            try:
                result = await self._ingestion_service.ingest(collector)
                items.append(
                    SourceSyncItem(
                        source_type=source_type,
                        source_key=source_key,
                        status="succeeded",
                        result=result,
                        error=None,
                    )
                )
                succeeded += 1
            except Exception as exc:
                items.append(
                    SourceSyncItem(
                        source_type=source_type,
                        source_key=source_key,
                        status="failed",
                        result=None,
                        error=str(exc) or type(exc).__name__,
                    )
                )
                failed += 1

        extraction_result: SkillExtractionResult | None = None
        if extract_skills and succeeded > 0:
            extraction_result = await self._skill_service.extract_stale_jobs(limit=extract_limit)

        return SyncSummary(
            sources_attempted=len(collectors),
            sources_succeeded=succeeded,
            sources_failed=failed,
            items=tuple(items),
            skill_extraction=extraction_result,
        )

    async def _resolve_collectors(
        self, specs: Sequence[SourceSpec] | None
    ) -> list[tuple[str, str, JobCollector]]:
        async with self._session_factory() as session:
            all_sources = list(
                await session.scalars(
                    select(JobSource).order_by(JobSource.source_type, JobSource.source_key)
                )
            )
        cache_by_key = {
            (src.source_type, src.source_key): (src.last_etag, src.last_modified_header)
            for src in all_sources
        }

        if specs is not None:
            resolved: list[tuple[str, str, JobCollector]] = []
            for spec in specs:
                cached_etag, cached_last_modified = cache_by_key.get(
                    (spec.source_type, spec.source_key.strip().casefold()),
                    (None, None),
                )
                collector = self._collector_factory(
                    spec.source_type,
                    spec.source_key,
                    company_name=spec.company_name,
                    region=spec.region,
                    etag=cached_etag,
                    last_modified=cached_last_modified,
                    timeout_seconds=self._timeout_seconds,
                )
                resolved.append((collector.source_type, collector.source_key, collector))
            return resolved

        resolved = []
        for source in all_sources:
            if not source.is_enabled:
                continue
            company_name = source.display_name if source.display_name != source.source_key else None
            collector = self._collector_factory(
                source.source_type,
                source.source_key,
                company_name=company_name,
                base_url=source.base_url,
                etag=source.last_etag,
                last_modified=source.last_modified_header,
                timeout_seconds=self._timeout_seconds,
            )
            resolved.append((collector.source_type, collector.source_key, collector))
        return resolved
