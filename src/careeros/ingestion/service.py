from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from careeros.db.base import utc_now
from careeros.db.models import (
    Company,
    IngestionRun,
    IngestionRunStatus,
    Job,
    JobSource,
    JobStatus,
    RawJobPayload,
)
from careeros.ingestion.base import JobCollector
from careeros.models.job import CollectedJob, RoleFamily, SeniorityLevel, WorkMode
from careeros.services.compensation import extract_compensation
from careeros.services.deduplication import compute_canonical_fingerprint
from careeros.services.job_normalization import classify_job


@dataclass(frozen=True)
class IngestionResult:
    run_id: UUID
    source_id: UUID
    jobs_seen: int
    jobs_created: int
    jobs_updated: int
    jobs_unchanged: int
    jobs_closed: int

    def as_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["run_id"] = str(self.run_id)
        result["source_id"] = str(self.source_id)
        return result


class IngestionService:
    """Persist one complete collector snapshot with an auditable run record."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock

    async def ingest(
        self, collector: JobCollector, *, close_missing: bool = True
    ) -> IngestionResult:
        source_id, run_id = await self._start_run(collector)
        try:
            return await self._ingest_snapshot(
                collector, source_id=source_id, run_id=run_id, close_missing=close_missing
            )
        except Exception as exc:
            try:
                await self._fail_run(run_id, exc)
            except Exception as recording_error:
                exc.add_note(f"could not record failed ingestion run: {recording_error}")
            raise

    async def _start_run(self, collector: JobCollector) -> tuple[UUID, UUID]:
        async with self._session_factory() as session, session.begin():
            source = await session.scalar(
                select(JobSource).where(
                    JobSource.source_type == collector.source_type,
                    JobSource.source_key == collector.source_key,
                )
            )
            if source is None:
                source = JobSource(
                    source_type=collector.source_type,
                    source_key=collector.source_key,
                    display_name=collector.display_name,
                    base_url=collector.base_url,
                    is_enabled=True,
                )
                session.add(source)
                await session.flush()
            else:
                source.display_name = collector.display_name
                source.base_url = collector.base_url
                source.is_enabled = True

            run = IngestionRun(
                source_id=source.id,
                status=IngestionRunStatus.STARTED,
                started_at=self._clock(),
                finished_at=None,
                jobs_seen=0,
                jobs_created=0,
                jobs_updated=0,
                jobs_unchanged=0,
                jobs_closed=0,
                error_message=None,
            )
            session.add(run)
            await session.flush()
            return source.id, run.id

    async def _ingest_snapshot(
        self,
        collector: JobCollector,
        *,
        source_id: UUID,
        run_id: UUID,
        close_missing: bool,
    ) -> IngestionResult:
        collected_jobs: list[CollectedJob] = []
        seen_external_ids: set[str] = set()
        async for collected in collector.collect():
            self._validate_source(collector, collected)
            if collected.external_id in seen_external_ids:
                continue
            seen_external_ids.add(collected.external_id)
            collected_jobs.append(collected)

        created = updated = unchanged = 0
        async with self._session_factory() as session, session.begin():
            run = await session.get(IngestionRun, run_id)
            if run is None:
                raise RuntimeError(f"ingestion run {run_id} disappeared")

            companies_by_norm = await self._preload_companies(session, collected_jobs)
            jobs_by_external_id = await self._preload_jobs(
                session, source_id=source_id, external_ids=seen_external_ids
            )
            existing_payloads = await self._preload_payload_keys(
                session, [job.id for job in jobs_by_external_id.values()]
            )

            for collected in collected_jobs:
                outcome = await self._upsert_job(
                    session,
                    collected=collected,
                    source_id=source_id,
                    run_id=run_id,
                    companies_by_norm=companies_by_norm,
                    jobs_by_external_id=jobs_by_external_id,
                    existing_payloads=existing_payloads,
                )
                if outcome == "created":
                    created += 1
                elif outcome == "updated":
                    updated += 1
                else:
                    unchanged += 1

            closed = 0
            if close_missing and not getattr(collector, "was_not_modified", False):
                closed = await self._close_missing_jobs(
                    session, source_id=source_id, seen_external_ids=seen_external_ids
                )

            source = await session.get(JobSource, source_id)
            if source is not None:
                response_etag = getattr(collector, "response_etag", None)
                response_last_modified = getattr(collector, "response_last_modified", None)
                if isinstance(response_etag, str) and response_etag:
                    source.last_etag = response_etag
                if isinstance(response_last_modified, str) and response_last_modified:
                    source.last_modified_header = response_last_modified

            run.status = IngestionRunStatus.SUCCEEDED
            run.finished_at = self._clock()
            run.jobs_seen = len(seen_external_ids)
            run.jobs_created = created
            run.jobs_updated = updated
            run.jobs_unchanged = unchanged
            run.jobs_closed = closed

        return IngestionResult(
            run_id=run_id,
            source_id=source_id,
            jobs_seen=len(seen_external_ids),
            jobs_created=created,
            jobs_updated=updated,
            jobs_unchanged=unchanged,
            jobs_closed=closed,
        )

    async def _preload_companies(
        self, session: AsyncSession, collected_jobs: list[CollectedJob]
    ) -> dict[str, Company]:
        normalized_names = {_normalize_company_name(job.company_name) for job in collected_jobs}
        if not normalized_names:
            return {}
        companies = await session.scalars(
            select(Company).where(Company.normalized_name.in_(normalized_names))
        )
        return {company.normalized_name: company for company in companies}

    async def _preload_jobs(
        self, session: AsyncSession, *, source_id: UUID, external_ids: set[str]
    ) -> dict[str, Job]:
        if not external_ids:
            return {}
        jobs = await session.scalars(
            select(Job).where(Job.source_id == source_id, Job.external_id.in_(external_ids))
        )
        return {job.external_id: job for job in jobs}

    async def _preload_payload_keys(
        self, session: AsyncSession, job_ids: list[UUID]
    ) -> set[tuple[UUID, str]]:
        if not job_ids:
            return set()
        rows = await session.execute(
            select(RawJobPayload.job_id, RawJobPayload.payload_hash).where(
                RawJobPayload.job_id.in_(job_ids)
            )
        )
        return {(row.job_id, row.payload_hash) for row in rows}

    async def _upsert_job(
        self,
        session: AsyncSession,
        *,
        collected: CollectedJob,
        source_id: UUID,
        run_id: UUID,
        companies_by_norm: dict[str, Company],
        jobs_by_external_id: dict[str, Job],
        existing_payloads: set[tuple[UUID, str]],
    ) -> str:
        now = self._clock()
        company = await self._get_or_create_company(
            session, collected.company_name, companies_by_norm
        )
        content_hash = _stable_hash(_job_hash_payload(collected))
        classification = classify_job(
            title=collected.title,
            location_text=collected.location_text,
            description_text=collected.description_text,
            raw_payload=collected.raw_payload,
        )
        compensation = extract_compensation(
            collected.description_text,
            collected.raw_payload,
        )
        fingerprint = compute_canonical_fingerprint(
            collected.company_name,
            collected.title,
            collected.location_text,
        )
        job = jobs_by_external_id.get(collected.external_id)

        if job is None:
            job = Job(
                source_id=source_id,
                company_id=company.id,
                external_id=collected.external_id,
                title=collected.title,
                location_text=collected.location_text,
                description_html=collected.description_html,
                description_text=collected.description_text,
                application_url=str(collected.application_url),
                status=JobStatus.ACTIVE,
                work_mode=classification.work_mode,
                seniority=classification.seniority,
                role_family=classification.role_family,
                salary_min=compensation.salary_min,
                salary_max=compensation.salary_max,
                salary_currency=compensation.salary_currency,
                salary_interval=compensation.salary_interval,
                published_at=collected.published_at,
                first_seen_at=now,
                last_seen_at=now,
                content_hash=content_hash,
                canonical_fingerprint=fingerprint,
            )
            session.add(job)
            await session.flush()
            jobs_by_external_id[collected.external_id] = job
            outcome = "created"
        else:
            changed = job.content_hash != content_hash or job.status != JobStatus.ACTIVE
            job.company_id = company.id
            job.last_seen_at = now
            job.status = JobStatus.ACTIVE
            if changed:
                job.title = collected.title
                job.location_text = collected.location_text
                job.description_html = collected.description_html
                job.description_text = collected.description_text
                job.application_url = str(collected.application_url)
                job.work_mode = classification.work_mode
                job.seniority = classification.seniority
                job.role_family = classification.role_family
                job.salary_min = compensation.salary_min
                job.salary_max = compensation.salary_max
                job.salary_currency = compensation.salary_currency
                job.salary_interval = compensation.salary_interval
                job.published_at = collected.published_at
                job.content_hash = content_hash
                job.canonical_fingerprint = fingerprint
                job.skills_extracted_from_hash = None
                job.skills_extractor_version = None
            else:
                if (
                    job.work_mode == WorkMode.UNKNOWN
                    and classification.work_mode != WorkMode.UNKNOWN
                ):
                    job.work_mode = classification.work_mode
                if (
                    job.seniority == SeniorityLevel.UNKNOWN
                    and classification.seniority != SeniorityLevel.UNKNOWN
                ):
                    job.seniority = classification.seniority
                if (
                    job.role_family == RoleFamily.OTHER
                    and classification.role_family != RoleFamily.OTHER
                ):
                    job.role_family = classification.role_family
                if job.salary_min is None and compensation.salary_min is not None:
                    job.salary_min = compensation.salary_min
                    job.salary_max = compensation.salary_max
                    job.salary_currency = compensation.salary_currency
                    job.salary_interval = compensation.salary_interval
                if job.canonical_fingerprint is None:
                    job.canonical_fingerprint = fingerprint
            outcome = "updated" if changed else "unchanged"

        self._store_raw_payload(
            session,
            job=job,
            run_id=run_id,
            payload=collected.raw_payload,
            existing_payloads=existing_payloads,
            collected_at=now,
        )
        return outcome

    async def _get_or_create_company(
        self,
        session: AsyncSession,
        name: str,
        companies_by_norm: dict[str, Company],
    ) -> Company:
        normalized_name = _normalize_company_name(name)
        company = companies_by_norm.get(normalized_name)
        if company is None:
            company = Company(name=name.strip(), normalized_name=normalized_name, website_url=None)
            session.add(company)
            await session.flush()
            companies_by_norm[normalized_name] = company
        return company

    def _store_raw_payload(
        self,
        session: AsyncSession,
        *,
        job: Job,
        run_id: UUID,
        payload: dict[str, Any],
        existing_payloads: set[tuple[UUID, str]],
        collected_at: datetime,
    ) -> None:
        payload_hash = _stable_hash(payload)
        payload_key = (job.id, payload_hash)
        if payload_key not in existing_payloads:
            session.add(
                RawJobPayload(
                    job_id=job.id,
                    ingestion_run_id=run_id,
                    payload=payload,
                    payload_hash=payload_hash,
                    collected_at=collected_at,
                )
            )
            existing_payloads.add(payload_key)

    async def _close_missing_jobs(
        self,
        session: AsyncSession,
        *,
        source_id: UUID,
        seen_external_ids: set[str],
    ) -> int:
        statement = update(Job).where(
            Job.source_id == source_id,
            Job.status == JobStatus.ACTIVE,
        )
        if seen_external_ids:
            statement = statement.where(Job.external_id.not_in(seen_external_ids))
        result = await session.execute(statement.values(status=JobStatus.CLOSED))
        return int(getattr(result, "rowcount", 0) or 0)

    async def _fail_run(self, run_id: UUID, exc: Exception) -> None:
        async with self._session_factory() as session, session.begin():
            run = await session.get(IngestionRun, run_id)
            if run is not None:
                run.status = IngestionRunStatus.FAILED
                run.finished_at = self._clock()
                run.error_message = str(exc)[:4000]

    @staticmethod
    def _validate_source(collector: JobCollector, job: CollectedJob) -> None:
        if job.source_type != collector.source_type or job.source_key != collector.source_key:
            raise ValueError(
                "collector emitted a job whose source identity does not match the collector"
            )


def _normalize_company_name(value: str) -> str:
    return " ".join(value.casefold().split())


def _job_hash_payload(job: CollectedJob) -> dict[str, object]:
    return {
        "company_name": _normalize_company_name(job.company_name),
        "title": job.title,
        "location_text": job.location_text,
        "description_html": job.description_html,
        "description_text": job.description_text,
        "application_url": str(job.application_url),
        "published_at": job.published_at.isoformat() if job.published_at else None,
    }


def _stable_hash(payload: object) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode()
    return hashlib.sha256(encoded).hexdigest()
