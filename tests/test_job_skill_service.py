from sqlalchemy import func, select

from careeros.db.models import Job, JobSkill
from careeros.ingestion.service import IngestionService
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from tests.test_ingestion_service import SequenceCollector, make_database, make_job


async def test_extracts_only_stale_jobs_and_refreshes_after_content_change() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)
    extraction = JobSkillService(session_factory)

    await ingestion.ingest(
        SequenceCollector(
            [make_job("1", description="Strong Python and FastAPI experience required")]
        )
    )
    first = await extraction.extract_stale_jobs()
    second = await extraction.extract_stale_jobs()
    await ingestion.ingest(
        SequenceCollector([make_job("1", description="Python required; Docker is preferred")])
    )
    third = await extraction.extract_stale_jobs()

    async with session_factory() as session:
        job = await session.scalar(select(Job))
        links = list(await session.scalars(select(JobSkill)))
        link_count = await session.scalar(select(func.count()).select_from(JobSkill))

    assert first.jobs_processed == 1
    assert first.mentions_written == 2
    assert second.jobs_processed == 0
    assert third.jobs_processed == 1
    assert third.mentions_written == 2
    assert link_count == 2
    assert job is not None
    assert job.skills_extracted_from_hash == job.content_hash
    assert {link.extraction_method for link in links} == {"ontology_alias"}
    await engine.dispose()
