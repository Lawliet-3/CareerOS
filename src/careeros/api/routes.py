from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import and_, case, func, select, text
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
from careeros.db.search import job_text_search_clause, session_dialect_name
from careeros.db.session import get_session
from careeros.models.api import (
    HealthResponse,
    IngestionRunResponse,
    JobDetail,
    JobListItem,
    JobSkillResponse,
    ReadinessRequest,
    ReadinessResponse,
    SkillCatalogItem,
    SkillCompensationItem,
    SkillCooccurrenceResponse,
    SkillFrequencyResponse,
    SkillTrendsResponse,
    SourceSummaryResponse,
    TextReadinessRequest,
    TextReadinessResponse,
    TransitionRequest,
    TransitionResponse,
)
from careeros.models.job import RoleFamily, SeniorityLevel, WorkMode
from careeros.models.skill import RequirementLevel, SkillCategory
from careeros.services.analytics import (
    get_skill_compensation,
    get_skill_cooccurrence,
    get_skill_trends,
)
from careeros.services.readiness import (
    analyze_readiness_from_text,
    analyze_role_readiness,
)
from careeros.services.skill_ontology import load_skill_ontology
from careeros.services.transitions import analyze_role_transition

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
    response: Response,
    session: SessionDependency,
    job_status: Annotated[
        JobStatus | Literal["all"] | None, Query(alias="status")
    ] = JobStatus.ACTIVE,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    company: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    location: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    skill: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    requirement: RequirementLevel | None = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[JobListItem]:
    dialect = session_dialect_name(session)
    statement = select(Job).options(
        selectinload(Job.company),
        selectinload(Job.skill_links).selectinload(JobSkill.skill),
    )
    count_statement = select(func.count(Job.id))

    joined_company = False
    if job_status is not None and job_status != "all":
        statement = statement.where(Job.status == job_status)
        count_statement = count_statement.where(Job.status == job_status)
    if query and query.strip():
        clause = job_text_search_clause(dialect, query)
        statement = statement.join(Job.company).where(clause)
        count_statement = count_statement.join(Job.company).where(clause)
        joined_company = True
    if company and company.strip():
        company_pattern = f"%{company.strip()}%"
        if not joined_company:
            statement = statement.join(Job.company)
            count_statement = count_statement.join(Job.company)
        statement = statement.where(Company.name.ilike(company_pattern))
        count_statement = count_statement.where(Company.name.ilike(company_pattern))
    if location and location.strip():
        location_pattern = f"%{location.strip()}%"
        statement = statement.where(Job.location_text.ilike(location_pattern))
        count_statement = count_statement.where(Job.location_text.ilike(location_pattern))
    if work_mode is not None:
        statement = statement.where(Job.work_mode == work_mode)
        count_statement = count_statement.where(Job.work_mode == work_mode)
    if seniority is not None:
        statement = statement.where(Job.seniority == seniority)
        count_statement = count_statement.where(Job.seniority == seniority)
    if role_family is not None:
        statement = statement.where(Job.role_family == role_family)
        count_statement = count_statement.where(Job.role_family == role_family)

    skill_filters = []
    if skill and skill.strip():
        resolved = load_skill_ontology().resolve(skill)
        target_slug = resolved.slug if resolved is not None else skill.strip().casefold()
        skill_filters.append(JobSkill.skill.has(Skill.slug == target_slug))
    if requirement is not None:
        skill_filters.append(JobSkill.requirement == requirement)
    if skill_filters:
        criterion = Job.skill_links.any(and_(*skill_filters))
        statement = statement.where(criterion)
        count_statement = count_statement.where(criterion)

    total_count = int(await session.scalar(count_statement) or 0)
    response.headers["X-Total-Count"] = str(total_count)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)

    jobs = list(
        await session.scalars(
            statement.order_by(Job.published_at.desc().nullslast(), Job.first_seen_at.desc())
            .limit(limit)
            .offset(offset)
        )
    )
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
    company: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    category: SkillCategory | None = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[SkillFrequencyResponse]:
    dialect = session_dialect_name(session)
    normalized_query = query.strip() if query and query.strip() else None
    normalized_company = company.strip() if company and company.strip() else None

    count_statement = select(func.count()).select_from(Job).where(Job.status == JobStatus.ACTIVE)
    joined_count_company = False
    if normalized_query:
        count_statement = count_statement.join(Job.company).where(
            job_text_search_clause(dialect, normalized_query)
        )
        joined_count_company = True
    if normalized_company:
        if not joined_count_company:
            count_statement = count_statement.join(Job.company)
        count_statement = count_statement.where(Company.name.ilike(f"%{normalized_company}%"))
    if work_mode is not None:
        count_statement = count_statement.where(Job.work_mode == work_mode)
    if seniority is not None:
        count_statement = count_statement.where(Job.seniority == seniority)
    if role_family is not None:
        count_statement = count_statement.where(Job.role_family == role_family)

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
    joined_stats_company = False
    if normalized_query:
        stats_statement = stats_statement.join(Company, Job.company_id == Company.id).where(
            job_text_search_clause(dialect, normalized_query)
        )
        joined_stats_company = True
    if normalized_company:
        if not joined_stats_company:
            stats_statement = stats_statement.join(Company, Job.company_id == Company.id)
        stats_statement = stats_statement.where(Company.name.ilike(f"%{normalized_company}%"))
    if work_mode is not None:
        stats_statement = stats_statement.where(Job.work_mode == work_mode)
    if seniority is not None:
        stats_statement = stats_statement.where(Job.seniority == seniority)
    if role_family is not None:
        stats_statement = stats_statement.where(Job.role_family == role_family)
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


@router.get("/v1/skills/trends", response_model=SkillTrendsResponse, tags=["market"])
async def skill_trends(
    session: SessionDependency,
    bucket: Literal["week", "month"] = "week",
    days: Annotated[int, Query(ge=7, le=365)] = 90,
    skill: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    role_family: RoleFamily | None = None,
    limit: Annotated[int, Query(ge=1, le=25)] = 10,
) -> SkillTrendsResponse:
    return await get_skill_trends(
        session,
        bucket=bucket,
        days=days,
        skill_term=skill,
        query=query,
        role_family=role_family,
        limit=limit,
    )


@router.get("/v1/skills/compensation", response_model=list[SkillCompensationItem], tags=["market"])
async def skill_compensation(
    session: SessionDependency,
    currency: Annotated[str, Query(min_length=3, max_length=10)] = "USD",
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
) -> list[SkillCompensationItem]:
    return await get_skill_compensation(
        session,
        currency=currency,
        query=query,
        work_mode=work_mode,
        seniority=seniority,
        role_family=role_family,
        limit=limit,
    )


@router.get(
    "/v1/skills/{skill_slug}/cooccurrence",
    response_model=SkillCooccurrenceResponse,
    tags=["market"],
)
async def skill_cooccurrence(
    skill_slug: str,
    session: SessionDependency,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    company: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> SkillCooccurrenceResponse:
    result = await get_skill_cooccurrence(
        session,
        skill_slug,
        query=query,
        company=company,
        work_mode=work_mode,
        seniority=seniority,
        role_family=role_family,
        limit=limit,
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return result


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


@router.get("/v1/ingestion-runs", response_model=list[IngestionRunResponse], tags=["sources"])
async def list_ingestion_runs(
    response: Response,
    session: SessionDependency,
    source_type: str | None = None,
    source_key: str | None = None,
    run_status: Annotated[IngestionRunStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[IngestionRunResponse]:
    statement = (
        select(IngestionRun)
        .join(IngestionRun.source)
        .options(selectinload(IngestionRun.source))
    )
    count_statement = select(func.count(IngestionRun.id)).join(IngestionRun.source)

    if source_type and source_type.strip():
        normalized_type = source_type.strip().casefold()
        statement = statement.where(JobSource.source_type == normalized_type)
        count_statement = count_statement.where(JobSource.source_type == normalized_type)
    if source_key and source_key.strip():
        normalized_key = source_key.strip().casefold()
        statement = statement.where(JobSource.source_key == normalized_key)
        count_statement = count_statement.where(JobSource.source_key == normalized_key)
    if run_status is not None:
        statement = statement.where(IngestionRun.status == run_status)
        count_statement = count_statement.where(IngestionRun.status == run_status)

    total_count = int(await session.scalar(count_statement) or 0)
    response.headers["X-Total-Count"] = str(total_count)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)

    runs = list(
        await session.scalars(
            statement.order_by(IngestionRun.started_at.desc()).limit(limit).offset(offset)
        )
    )
    return [
        IngestionRunResponse(
            id=run.id,
            source_id=run.source_id,
            source_type=run.source.source_type,
            source_key=run.source.source_key,
            source_display_name=run.source.display_name,
            status=run.status,
            started_at=run.started_at,
            finished_at=run.finished_at,
            jobs_seen=run.jobs_seen,
            jobs_created=run.jobs_created,
            jobs_updated=run.jobs_updated,
            jobs_unchanged=run.jobs_unchanged,
            jobs_closed=run.jobs_closed,
            error_message=run.error_message,
        )
        for run in runs
    ]


@router.post("/v1/readiness", response_model=ReadinessResponse, tags=["readiness"])
async def role_readiness(
    request: ReadinessRequest,
    session: SessionDependency,
) -> ReadinessResponse:
    return await analyze_role_readiness(session, request)


@router.post(
    "/v1/readiness/from-text",
    response_model=TextReadinessResponse,
    tags=["readiness"],
)
async def role_readiness_from_text(
    request: TextReadinessRequest,
    session: SessionDependency,
) -> TextReadinessResponse:
    return await analyze_readiness_from_text(session, request)


@router.post("/v1/transitions", response_model=TransitionResponse, tags=["transitions"])
async def role_transition(
    request: TransitionRequest,
    session: SessionDependency,
) -> TransitionResponse:
    return await analyze_role_transition(session, request)


def _job_list_item(job: Job) -> JobListItem:
    return JobListItem(
        id=job.id,
        title=job.title,
        company_name=job.company.name,
        location_text=job.location_text,
        application_url=job.application_url,
        status=job.status,
        work_mode=job.work_mode,
        seniority=job.seniority,
        role_family=job.role_family,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        salary_currency=job.salary_currency,
        salary_interval=job.salary_interval,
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
