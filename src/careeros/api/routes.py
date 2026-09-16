from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from careeros.db.models import Company, Job, JobSkill, JobStatus, Skill
from careeros.db.session import get_session
from careeros.models.api import (
    HealthResponse,
    JobDetail,
    JobListItem,
    JobSkillResponse,
    SkillFrequencyResponse,
)

router = APIRouter()
SessionDependency = Annotated[AsyncSession, Depends(get_session)]


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get("/ready", response_model=HealthResponse, tags=["system"])
async def readiness(session: SessionDependency) -> HealthResponse:
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable",
        ) from exc
    return HealthResponse(status="ok")


@router.get("/v1/jobs", response_model=list[JobListItem], tags=["jobs"])
async def list_jobs(
    session: SessionDependency,
    job_status: Annotated[JobStatus | None, Query(alias="status")] = JobStatus.ACTIVE,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[JobListItem]:
    statement = (
        select(Job)
        .options(
            selectinload(Job.company),
            selectinload(Job.skill_links).selectinload(JobSkill.skill),
        )
        .order_by(Job.published_at.desc().nullslast(), Job.first_seen_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if job_status is not None:
        statement = statement.where(Job.status == job_status)
    if query:
        pattern = f"%{query.strip()}%"
        statement = statement.join(Job.company).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
    jobs = list(await session.scalars(statement))
    return [_job_list_item(job) for job in jobs]


@router.get("/v1/jobs/{job_id}", response_model=JobDetail, tags=["jobs"])
async def get_job(job_id: UUID, session: SessionDependency) -> JobDetail:
    job = await session.scalar(
        select(Job)
        .where(Job.id == job_id)
        .options(
            selectinload(Job.company),
            selectinload(Job.skill_links).selectinload(JobSkill.skill),
        )
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    summary = _job_list_item(job)
    return JobDetail(
        **summary.model_dump(),
        description_text=job.description_text,
        first_seen_at=job.first_seen_at,
        last_seen_at=job.last_seen_at,
    )


@router.get("/v1/skills/stats", response_model=list[SkillFrequencyResponse], tags=["market"])
async def skill_stats(
    session: SessionDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[SkillFrequencyResponse]:
    active_job_count = int(
        await session.scalar(
            select(func.count()).select_from(Job).where(Job.status == JobStatus.ACTIVE)
        )
        or 0
    )
    rows = (
        await session.execute(
            select(
                Skill.slug,
                Skill.name,
                Skill.category,
                func.count(JobSkill.job_id).label("job_count"),
            )
            .join(JobSkill, JobSkill.skill_id == Skill.id)
            .join(Job, Job.id == JobSkill.job_id)
            .where(Job.status == JobStatus.ACTIVE)
            .group_by(Skill.id, Skill.slug, Skill.name, Skill.category)
            .order_by(func.count(JobSkill.job_id).desc(), Skill.name)
            .limit(limit)
        )
    ).all()
    return [
        SkillFrequencyResponse(
            slug=row.slug,
            name=row.name,
            category=row.category,
            job_count=row.job_count,
            active_job_count=active_job_count,
            frequency=(row.job_count / active_job_count if active_job_count else 0.0),
        )
        for row in rows
    ]


def _job_list_item(job: Job) -> JobListItem:
    return JobListItem(
        id=job.id,
        title=job.title,
        company_name=job.company.name,
        location_text=job.location_text,
        application_url=job.application_url,
        status=job.status,
        published_at=job.published_at,
        skills=[
            JobSkillResponse(
                slug=link.skill.slug,
                name=link.skill.name,
                requirement=link.requirement,
                evidence_text=link.evidence_text,
                confidence=link.confidence,
            )
            for link in sorted(job.skill_links, key=lambda item: item.skill.name)
        ],
    )
