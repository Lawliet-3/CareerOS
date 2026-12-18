import hmac
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import and_, case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from careeros.config import get_settings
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
from careeros.db.session import get_session, get_sync_session_factory
from careeros.ingestion.base import JobCollector
from careeros.ingestion.registry import build_collector
from careeros.ingestion.sync import (
    SourceSpec,
    SourceSyncService,
    load_starter_source_specs,
)
from careeros.models.api import (
    HealthResponse,
    IngestionRunResponse,
    JobDetail,
    JobListItem,
    JobSkillResponse,
    ReadinessRequest,
    ReadinessResponse,
    RoadmapRequest,
    RoadmapResponse,
    SkillCatalogItem,
    SkillCompensationItem,
    SkillCooccurrenceResponse,
    SkillExtractionSummaryResponse,
    SkillFrequencyResponse,
    SkillTrendsResponse,
    SourceCreateRequest,
    SourceSummaryResponse,
    SourceSyncItemResponse,
    SourceSyncTriggerRequest,
    SourceSyncTriggerResponse,
    SourceUpdateRequest,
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
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.readiness import (
    analyze_readiness_from_text,
    analyze_role_readiness,
)
from careeros.services.resume_parser import (
    MAX_RESUME_BYTES,
    ResumeParseError,
    ResumeTooLargeError,
    extract_text_from_resume_bytes,
)
from careeros.services.roadmap import analyze_learning_roadmap
from careeros.services.skill_ontology import load_skill_ontology
from careeros.services.transitions import analyze_role_transition

router = APIRouter()
SessionDependency = Annotated[AsyncSession, Depends(get_session)]


def get_collector_factory() -> Callable[..., JobCollector]:
    return build_collector


async def require_admin_api_key(
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    expected = get_settings().admin_api_key
    if not expected or not expected.strip():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin API is disabled; configure CAREEROS_ADMIN_API_KEY.",
        )
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), expected.strip().encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key header.",
        )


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
    deduplicate: bool = False,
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

    ordered_statement = statement.order_by(
        Job.published_at.desc().nullslast(), Job.first_seen_at.desc()
    )
    if deduplicate:
        candidates = list(await session.scalars(ordered_statement.limit(1000)))
        deduped: list[Job] = []
        seen_fingerprints: set[str] = set()
        for job in candidates:
            fp_key = job.canonical_fingerprint or f"id:{job.id}"
            if fp_key in seen_fingerprints:
                continue
            seen_fingerprints.add(fp_key)
            deduped.append(job)
        response.headers["X-Total-Count"] = str(len(deduped))
        response.headers["X-Limit"] = str(limit)
        response.headers["X-Offset"] = str(offset)
        return [_job_list_item(job) for job in deduped[offset : offset + limit]]

    total_count = int(await session.scalar(count_statement) or 0)
    response.headers["X-Total-Count"] = str(total_count)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)

    jobs = list(await session.scalars(ordered_statement.limit(limit).offset(offset)))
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
    normalize_currency: bool = False,
    query: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
) -> list[SkillCompensationItem]:
    return await get_skill_compensation(
        session,
        currency=currency,
        normalize_currency=normalize_currency,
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
            last_etag=source.last_etag,
            last_modified_header=source.last_modified_header,
        )
        for source in sources
    ]


async def _single_source_summary(
    session: AsyncSession, source: JobSource
) -> SourceSummaryResponse:
    active_count = int(
        await session.scalar(
            select(func.count(Job.id)).where(
                Job.source_id == source.id, Job.status == JobStatus.ACTIVE
            )
        )
        or 0
    )
    latest_run = (
        await session.execute(
            select(IngestionRun.status, IngestionRun.finished_at)
            .where(IngestionRun.source_id == source.id)
            .order_by(IngestionRun.started_at.desc())
            .limit(1)
        )
    ).first()
    return SourceSummaryResponse(
        id=source.id,
        source_type=source.source_type,
        source_key=source.source_key,
        display_name=source.display_name,
        base_url=source.base_url,
        is_enabled=source.is_enabled,
        active_job_count=active_count,
        last_run_status=latest_run.status if latest_run is not None else None,
        last_run_finished_at=latest_run.finished_at if latest_run is not None else None,
        last_etag=source.last_etag,
        last_modified_header=source.last_modified_header,
    )


@router.post(
    "/v1/sources",
    response_model=SourceSummaryResponse,
    dependencies=[Depends(require_admin_api_key)],
    tags=["sources"],
)
async def create_or_update_source(
    request: SourceCreateRequest,
    response: Response,
    session: SessionDependency,
    collector_factory: Annotated[Callable[..., JobCollector], Depends(get_collector_factory)],
) -> SourceSummaryResponse:
    try:
        collector = collector_factory(
            request.source_type,
            request.source_key,
            company_name=request.company_name,
            region=request.region,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    existing = await session.scalar(
        select(JobSource).where(
            JobSource.source_type == collector.source_type,
            JobSource.source_key == collector.source_key,
        )
    )
    if existing is None:
        source = JobSource(
            source_type=collector.source_type,
            source_key=collector.source_key,
            display_name=collector.display_name,
            base_url=collector.base_url,
            is_enabled=request.is_enabled,
        )
        session.add(source)
        response.status_code = status.HTTP_201_CREATED
    else:
        source = existing
        source.display_name = collector.display_name
        source.base_url = collector.base_url
        source.is_enabled = request.is_enabled
        response.status_code = status.HTTP_200_OK

    await session.commit()
    await session.refresh(source)
    return await _single_source_summary(session, source)


@router.patch(
    "/v1/sources/{source_id}",
    response_model=SourceSummaryResponse,
    dependencies=[Depends(require_admin_api_key)],
    tags=["sources"],
)
async def update_source(
    source_id: UUID,
    request: SourceUpdateRequest,
    session: SessionDependency,
) -> SourceSummaryResponse:
    source = await session.get(JobSource, source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")

    if request.is_enabled is not None:
        source.is_enabled = request.is_enabled
    if request.display_name is not None:
        source.display_name = request.display_name.strip()
    if request.clear_http_cache:
        source.last_etag = None
        source.last_modified_header = None

    await session.commit()
    await session.refresh(source)
    return await _single_source_summary(session, source)


@router.post(
    "/v1/sources/sync",
    response_model=SourceSyncTriggerResponse,
    dependencies=[Depends(require_admin_api_key)],
    tags=["sources"],
)
async def trigger_source_sync(
    request: SourceSyncTriggerRequest,
    session_factory: Annotated[
        async_sessionmaker[AsyncSession], Depends(get_sync_session_factory)
    ],
    collector_factory: Annotated[Callable[..., JobCollector], Depends(get_collector_factory)],
) -> SourceSyncTriggerResponse:
    specs: Sequence[SourceSpec] | None = None
    if request.source_id is not None:
        async with session_factory() as session:
            source = await session.get(JobSource, request.source_id)
        if source is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
        region = (
            "eu" if source.base_url and "eu.lever.co" in source.base_url.casefold() else "us"
        )
        specs = [
            SourceSpec.model_validate(
                {
                    "source_type": source.source_type,
                    "source_key": source.source_key,
                    "company_name": source.display_name,
                    "region": region,
                }
            )
        ]
    elif request.use_starter:
        specs = load_starter_source_specs()

    if request.extract_skills:
        await seed_skill_ontology(session_factory)

    sync_service = SourceSyncService(session_factory, collector_factory=collector_factory)
    summary = await sync_service.sync_sources(
        specs,
        delay_seconds=request.delay_seconds,
        extract_skills=request.extract_skills,
        extract_limit=request.extract_limit,
    )
    return SourceSyncTriggerResponse(
        sources_attempted=summary.sources_attempted,
        sources_succeeded=summary.sources_succeeded,
        sources_failed=summary.sources_failed,
        items=[
            SourceSyncItemResponse(
                source_type=item.source_type,
                source_key=item.source_key,
                status=item.status,
                jobs_seen=item.result.jobs_seen if item.result is not None else 0,
                jobs_created=item.result.jobs_created if item.result is not None else 0,
                jobs_updated=item.result.jobs_updated if item.result is not None else 0,
                jobs_unchanged=item.result.jobs_unchanged if item.result is not None else 0,
                jobs_closed=item.result.jobs_closed if item.result is not None else 0,
                error=item.error,
            )
            for item in summary.items
        ],
        skill_extraction=(
            SkillExtractionSummaryResponse(
                extractor_version=summary.skill_extraction.extractor_version,
                jobs_processed=summary.skill_extraction.jobs_processed,
                mentions_written=summary.skill_extraction.mentions_written,
                llm_escalations=summary.skill_extraction.llm_escalations,
                llm_errors=summary.skill_extraction.llm_errors,
            )
            if summary.skill_extraction is not None
            else None
        ),
    )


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


@router.post(
    "/v1/readiness/from-file",
    response_model=TextReadinessResponse,
    tags=["readiness"],
)
async def role_readiness_from_file(
    session: SessionDependency,
    file: Annotated[UploadFile, File()],
    extra_skills: Annotated[list[str] | None, Form()] = None,
    query: Annotated[str | None, Form()] = None,
    work_mode: Annotated[str | None, Form()] = None,
    seniority: Annotated[str | None, Form()] = None,
    role_family: Annotated[str | None, Form()] = None,
    top_skills_limit: Annotated[int, Form(ge=1, le=50)] = 15,
    sample_jobs_limit: Annotated[int, Form(ge=1, le=25)] = 10,
) -> TextReadinessResponse:
    content = await file.read(MAX_RESUME_BYTES + 1)
    try:
        extracted_text = extract_text_from_resume_bytes(file.filename, content)
    except ResumeTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)
        ) from exc
    except ResumeParseError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    parsed_extra: list[str] = []
    for raw_entry in extra_skills or []:
        parsed_extra.extend(part.strip() for part in raw_entry.split(",") if part.strip())

    cleaned_query = query.strip() if isinstance(query, str) and query.strip() else None
    if cleaned_query is not None and len(cleaned_query) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="query must be at least 2 characters",
        )

    try:
        parsed_work_mode = (
            WorkMode(work_mode.strip()) if work_mode and work_mode.strip() else None
        )
        parsed_seniority = (
            SeniorityLevel(seniority.strip()) if seniority and seniority.strip() else None
        )
        parsed_role_family = (
            RoleFamily(role_family.strip()) if role_family and role_family.strip() else None
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    text_request = TextReadinessRequest(
        resume_text=extracted_text[:50000],
        extra_skills=parsed_extra[:100],
        query=cleaned_query,
        work_mode=parsed_work_mode,
        seniority=parsed_seniority,
        role_family=parsed_role_family,
        top_skills_limit=top_skills_limit,
        sample_jobs_limit=sample_jobs_limit,
    )
    return await analyze_readiness_from_text(session, text_request)


@router.post("/v1/readiness/roadmap", response_model=RoadmapResponse, tags=["readiness"])
async def role_learning_roadmap(
    request: RoadmapRequest,
    session: SessionDependency,
) -> RoadmapResponse:
    return await analyze_learning_roadmap(session, request)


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
