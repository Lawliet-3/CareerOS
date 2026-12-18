import pytest
from sqlalchemy import select

from careeros.db.models import Job
from careeros.ingestion.service import IngestionService
from careeros.models.job import RoleFamily, SeniorityLevel, WorkMode
from careeros.services.job_normalization import (
    JobNormalizationService,
    classify_job,
    classify_role_family,
    classify_seniority,
    classify_work_mode,
)
from tests.helpers import SequenceCollector, make_database, make_job


@pytest.mark.parametrize(
    ("title", "location", "description", "raw", "expected"),
    [
        (
            "AI Engineer",
            "San Francisco",
            "Build systems.",
            {"workplaceType": "Remote"},
            WorkMode.REMOTE,
        ),
        ("AI Engineer", "Berlin", "Build systems.", {"workplaceType": "hybrid"}, WorkMode.HYBRID),
        ("AI Engineer", "NYC", "Build systems.", {"workplaceType": "OnSite"}, WorkMode.ONSITE),
        ("AI Engineer", "New York", "Build systems.", {"isRemote": True}, WorkMode.REMOTE),
        ("AI Engineer (Hybrid)", "London", "Join our office.", None, WorkMode.HYBRID),
        ("Backend Engineer", "Remote - US", "Build APIs.", None, WorkMode.REMOTE),
        ("Backend Engineer", "Bangkok", "This is a 100% remote role.", None, WorkMode.REMOTE),
        ("Backend Engineer", "Austin, TX", "On-site collaboration daily.", None, WorkMode.ONSITE),
        ("Backend Engineer", "Bangkok", "Build reliable systems.", None, WorkMode.UNKNOWN),
    ],
)
def test_classify_work_mode(
    title: str,
    location: str,
    description: str,
    raw: dict[str, object] | None,
    expected: WorkMode,
) -> None:
    assert classify_work_mode(title, location, description, raw) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Software Engineering Intern", SeniorityLevel.INTERN),
        ("Junior Backend Engineer", SeniorityLevel.JUNIOR),
        ("Software Engineer II", SeniorityLevel.MID),
        ("Senior AI Engineer", SeniorityLevel.SENIOR),
        ("Sr. Platform Engineer", SeniorityLevel.SENIOR),
        ("Senior Staff Software Engineer", SeniorityLevel.STAFF_PLUS),
        ("Principal ML Architect", SeniorityLevel.STAFF_PLUS),
        ("Engineering Manager, Core", SeniorityLevel.LEAD_MANAGER),
        ("Tech Lead, Data", SeniorityLevel.LEAD_MANAGER),
        ("Software Engineer", SeniorityLevel.UNKNOWN),
    ],
)
def test_classify_seniority(title: str, expected: SeniorityLevel) -> None:
    assert classify_seniority(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Application Security Engineer", RoleFamily.SECURITY),
        ("Senior AI Engineer", RoleFamily.AI_ML),
        ("Machine Learning Scientist", RoleFamily.AI_ML),
        ("Staff Data Engineer", RoleFamily.DATA),
        ("Platform SRE Engineer", RoleFamily.DEVOPS_INFRA),
        ("iOS Mobile Engineer", RoleFamily.MOBILE),
        ("Full-Stack Engineer", RoleFamily.FULLSTACK),
        ("Frontend Engineer", RoleFamily.FRONTEND),
        ("Backend Systems Engineer", RoleFamily.BACKEND),
        ("Product Software Engineer", RoleFamily.SOFTWARE),
        ("Technical Recruiter", RoleFamily.OTHER),
    ],
)
def test_classify_role_family(title: str, expected: RoleFamily) -> None:
    assert classify_role_family(title) == expected


@pytest.mark.asyncio
async def test_ingestion_auto_classifies_and_normalization_service_backfills() -> None:
    session_factory, engine = await make_database()
    ingestion = IngestionService(session_factory)
    job_input = make_job("1", description="Fully remote AI platform engineering.").model_copy(
        update={
            "title": "Senior AI Engineer",
            "location_text": "Remote - Global",
        }
    )

    await ingestion.ingest(SequenceCollector([job_input]))

    async with session_factory() as session:
        job = await session.scalar(select(Job))
        assert job is not None
        assert job.work_mode == WorkMode.REMOTE
        assert job.seniority == SeniorityLevel.SENIOR
        assert job.role_family == RoleFamily.AI_ML

    async with session_factory() as session, session.begin():
        stored = await session.scalar(select(Job))
        assert stored is not None
        stored.work_mode = WorkMode.UNKNOWN
        stored.seniority = SeniorityLevel.UNKNOWN
        stored.role_family = RoleFamily.OTHER

    backfill = await JobNormalizationService(session_factory).normalize_jobs(only_unknown=True)
    assert backfill.jobs_scanned == 1
    assert backfill.jobs_updated == 1

    async with session_factory() as session:
        repaired = await session.scalar(select(Job))
        assert repaired is not None
        expected = classify_job(
            title=repaired.title,
            location_text=repaired.location_text,
            description_text=repaired.description_text,
        )
        assert repaired.work_mode == expected.work_mode
        assert repaired.seniority == expected.seniority
        assert repaired.role_family == expected.role_family

    await engine.dispose()
