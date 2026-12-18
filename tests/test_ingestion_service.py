import pytest
from sqlalchemy import func, select

from careeros.db.models import (
    IngestionRun,
    IngestionRunStatus,
    Job,
    JobStatus,
    RawJobPayload,
)
from careeros.ingestion.service import IngestionService
from tests.helpers import SequenceCollector, make_database, make_job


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
