from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from careeros.db.base import Base
from careeros.db.models import (
    IngestionRun,
    IngestionRunStatus,
    Job,
    JobStatus,
    RawJobPayload,
)
from careeros.ingestion.base import JobCollector
from careeros.ingestion.service import IngestionService
from careeros.models.job import CollectedJob


class SequenceCollector(JobCollector):
    source_type = "test"
    source_key = "example"

    def __init__(self, jobs: list[CollectedJob], error: Exception | None = None) -> None:
        self.jobs = jobs
        self.error = error

    async def collect(self) -> AsyncIterator[CollectedJob]:
        if self.error is not None:
            raise self.error
        for job in self.jobs:
            yield job


def make_job(external_id: str, *, description: str = "Build reliable systems") -> CollectedJob:
    return CollectedJob(
        source_type="test",
        source_key="example",
        external_id=external_id,
        company_name="Example Co",
        title="AI Engineer",
        location_text="Bangkok",
        description_html=f"<p>{description}</p>",
        description_text=description,
        application_url=f"https://example.com/jobs/{external_id}",
        published_at=datetime(2026, 9, 17, tzinfo=UTC),
        raw_payload={"id": external_id, "description": description},
    )


async def make_database() -> tuple[async_sessionmaker[AsyncSession], AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False), engine


@pytest.mark.asyncio
async def test_ingestion_is_idempotent_and_closes_missing_jobs() -> None:
    session_factory, engine = await make_database()
    service = IngestionService(session_factory)

    first = await service.ingest(SequenceCollector([make_job("1"), make_job("2")]))
    second = await service.ingest(SequenceCollector([make_job("1")]))

    assert first.jobs_created == 2
    assert first.jobs_seen == 2
    assert second.jobs_unchanged == 1
    assert second.jobs_closed == 1

    async with session_factory() as session:
        jobs = list((await session.scalars(select(Job).order_by(Job.external_id))).all())
        payload_count = await session.scalar(select(func.count()).select_from(RawJobPayload))
    assert [job.status for job in jobs] == [JobStatus.ACTIVE, JobStatus.CLOSED]
    assert payload_count == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_changed_job_updates_content_and_preserves_payload_history() -> None:
    session_factory, engine = await make_database()
    service = IngestionService(session_factory)
    await service.ingest(SequenceCollector([make_job("1")]))

    result = await service.ingest(
        SequenceCollector([make_job("1", description="Build evaluated RAG systems")])
    )

    async with session_factory() as session:
        job = await session.scalar(select(Job))
        payload_count = await session.scalar(select(func.count()).select_from(RawJobPayload))
    assert result.jobs_updated == 1
    assert job is not None
    assert job.description_text == "Build evaluated RAG systems"
    assert payload_count == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_collection_is_recorded() -> None:
    session_factory, engine = await make_database()
    service = IngestionService(session_factory)

    with pytest.raises(RuntimeError, match="source unavailable"):
        await service.ingest(SequenceCollector([], error=RuntimeError("source unavailable")))

    async with session_factory() as session:
        run = await session.scalar(select(IngestionRun))
    assert run is not None
    assert run.status == IngestionRunStatus.FAILED
    assert run.error_message == "source unavailable"
    assert run.finished_at is not None
    await engine.dispose()
