from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from careeros.db.models import (
    Company,
    IngestionRun,
    IngestionRunStatus,
    Job,
    JobSkill,
    JobSource,
    JobStatus,
    Skill,
)
from careeros.db.session import get_session
from careeros.models.api import (
    HealthResponse,
    JobDetail,
    JobListItem,
    JobSkillResponse,
    ReadinessRequest,
    ReadinessResponse,
    SkillCatalogItem,
    SkillFrequencyResponse,
    SourceSummaryResponse,
)
from careeros.models.skill import RequirementLevel, SkillCategory
from careeros.services.readiness import analyze_role_readiness
from careeros.services.skill_ontology import load_skill_ontology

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
    job_status: Annotated[
        JobStatus | Literal["all"] | None, Query(alias="status")
    ] = JobStatus.ACTIVE,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    skill: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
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
    if job_status is not None and job_status != "all":
        statement = statement.where(Job.status == job_status)
    if query and query.strip():
        pattern = f"%{query.strip()}%"
        statement = statement.join(Job.company).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
    if skill and skill.strip():
        resolved = load_skill_ontology().resolve(skill)
        target_slug = resolved.slug if resolved is not None else skill.strip().casefold()
        statement = statement.where(
            Job.skill_links.any(JobSkill.skill.has(Skill.slug == target_slug))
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


@router.get("/v1/skills", response_model=list[SkillCatalogItem], tags=["market"])
async def list_skills() -> list[SkillCatalogItem]:
    ontology = load_skill_ontology().ontology
    ordered = sorted(ontology.skills, key=lambda item: (item.category.value, item.name.casefold()))
    return [
        SkillCatalogItem(
            slug=item.slug,
            name=item.name,
            category=item.category,
            aliases=list(item.aliases),
        )
        for item in ordered
    ]


@router.get("/v1/skills/stats", response_model=list[SkillFrequencyResponse], tags=["market"])
async def skill_stats(
    session: SessionDependency,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    category: SkillCategory | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[SkillFrequencyResponse]:
    normalized_query = query.strip() if query and query.strip() else None
    count_statement = select(func.count()).select_from(Job).where(Job.status == JobStatus.ACTIVE)
    if normalized_query:
        pattern = f"%{normalized_query}%"
        count_statement = count_statement.join(Job.company).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
    active_job_count = int(await session.scalar(count_statement) or 0)

    stats_statement = (
        select(
            Skill.slug,
            Skill.name,
            Skill.category,
            func.count(JobSkill.job_id).label("job_count"),
            func.sum(
                case((JobSkill.requirement == RequirementLevel.REQUIRED, 1), else_=0)
            ).label("required_count"),
            func.sum(
                case((JobSkill.requirement == RequirementLevel.PREFERRED, 1), else_=0)
            ).label("preferred_count"),
            func.sum(
                case((JobSkill.requirement == RequirementLevel.MENTIONED, 1), else_=0)
            ).label("mentioned_count"),
        )
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .join(Job, Job.id == JobSkill.job_id)
        .where(Job.status == JobStatus.ACTIVE)
    )
    if normalized_query:
        pattern = f"%{normalized_query}%"
        stats_statement = stats_statement.join(Company, Job.company_id == Company.id).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
    if category is not None:
        stats_statement = stats_statement.where(Skill.category == category)

    rows = (
        await session.execute(
            stats_statement.group_by(Skill.id, Skill.slug, Skill.name, Skill.category)
            .order_by(func.count(JobSkill.job_id).desc(), Skill.name)
            .limit(limit)
        )
    ).all()
    return [
        SkillFrequencyResponse(
            slug=row.slug,
            name=row.name,
            category=row.category,
            job_count=int(row.job_count or 0),
            active_job_count=active_job_count,
            frequency=(int(row.job_count or 0) / active_job_count if active_job_count else 0.0),
            required_count=int(row.required_count or 0),
            preferred_count=int(row.preferred_count or 0),
            mentioned_count=int(row.mentioned_count or 0),
        )
        for row in rows
    ]


@router.get("/v1/sources", response_model=list[SourceSummaryResponse], tags=["sources"])
async def list_sources(session: SessionDependency) -> list[SourceSummaryResponse]:
    sources = list(
        await session.scalars(
            select(JobSource).order_by(JobSource.source_type, JobSource.source_key)
        )
    )
    count_rows = (
        await session.execute(
            select(Job.source_id, func.count(Job.id).label("active_count"))
            .where(Job.status == JobStatus.ACTIVE)
            .group_by(Job.source_id)
        )
    ).all()
    active_counts = {row.source_id: int(row.active_count or 0) for row in count_rows}

    run_rows = (
        await session.execute(
            select(
                IngestionRun.source_id,
                IngestionRun.status,
                IngestionRun.finished_at,
            ).order_by(IngestionRun.started_at.desc())
        )
    ).all()
    latest_runs: dict[UUID, tuple[IngestionRunStatus, datetime | None]] = {}
    for row in run_rows:
        if row.source_id not in latest_runs:
            latest_runs[row.source_id] = (row.status, row.finished_at)

    return [
        SourceSummaryResponse(
            id=source.id,
            source_type=source.source_type,
            source_key=source.source_key,
            display_name=source.display_name,
            base_url=source.base_url,
            is_enabled=source.is_enabled,
            active_job_count=active_counts.get(source.id, 0),
            last_run_status=latest_runs[source.id][0] if source.id in latest_runs else None,
            last_run_finished_at=latest_runs[source.id][1] if source.id in latest_runs else None,
        )
        for source in sources
    ]


@router.post("/v1/readiness", response_model=ReadinessResponse, tags=["readiness"])
async def role_readiness(
    request: ReadinessRequest,
    session: SessionDependency,
) -> ReadinessResponse:
    return await analyze_role_readiness(session, request)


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
