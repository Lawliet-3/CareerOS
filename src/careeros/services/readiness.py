from __future__ import annotations

from collections import defaultdict

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from careeros.db.models import Company, Job, JobSkill, JobStatus, Skill
from careeros.db.search import job_text_search_clause, session_dialect_name
from careeros.models.api import (
    CanonicalSkillRef,
    JobReadinessItem,
    JobSkillResponse,
    ReadinessRequest,
    ReadinessResponse,
    SkillEvidenceExample,
    SkillGapItem,
    TextReadinessRequest,
    TextReadinessResponse,
)
from careeros.models.job import RoleFamily, SeniorityLevel, WorkMode
from careeros.models.skill import RequirementLevel
from careeros.services.skill_extraction import RuleBasedSkillExtractor
from careeros.services.skill_ontology import SkillOntologyIndex, load_skill_ontology

_REQUIREMENT_WEIGHTS: dict[RequirementLevel, float] = {
    RequirementLevel.REQUIRED: 2.0,
    RequirementLevel.PREFERRED: 1.0,
    RequirementLevel.MENTIONED: 0.5,
}
_REQUIREMENT_PRIORITY: dict[RequirementLevel, int] = {
    RequirementLevel.REQUIRED: 3,
    RequirementLevel.PREFERRED: 2,
    RequirementLevel.MENTIONED: 1,
}


async def analyze_role_readiness(
    session: AsyncSession,
    request: ReadinessRequest,
    *,
    ontology: SkillOntologyIndex | None = None,
) -> ReadinessResponse:
    resolved_ontology = ontology or load_skill_ontology()
    matched_user_skills, user_slugs, unrecognized_skills = _resolve_user_skills(
        request.skills, resolved_ontology
    )

    dialect = session_dialect_name(session)
    normalized_query = request.query.strip() if request.query and request.query.strip() else None

    count_stmt = select(func.count(Job.id)).where(Job.status == JobStatus.ACTIVE)
    extracted_stmt = (
        select(func.count(func.distinct(JobSkill.job_id)))
        .join(Job, Job.id == JobSkill.job_id)
        .where(Job.status == JobStatus.ACTIVE)
    )
    agg_stmt = (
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
        clause = job_text_search_clause(dialect, normalized_query)
        count_stmt = count_stmt.join(Job.company).where(clause)
        extracted_stmt = extracted_stmt.join(Company, Job.company_id == Company.id).where(clause)
        agg_stmt = agg_stmt.join(Company, Job.company_id == Company.id).where(clause)
    if request.work_mode is not None:
        count_stmt = count_stmt.where(Job.work_mode == request.work_mode)
        extracted_stmt = extracted_stmt.where(Job.work_mode == request.work_mode)
        agg_stmt = agg_stmt.where(Job.work_mode == request.work_mode)
    if request.seniority is not None:
        count_stmt = count_stmt.where(Job.seniority == request.seniority)
        extracted_stmt = extracted_stmt.where(Job.seniority == request.seniority)
        agg_stmt = agg_stmt.where(Job.seniority == request.seniority)
    if request.role_family is not None:
        count_stmt = count_stmt.where(Job.role_family == request.role_family)
        extracted_stmt = extracted_stmt.where(Job.role_family == request.role_family)
        agg_stmt = agg_stmt.where(Job.role_family == request.role_family)

    matching_job_count = int(await session.scalar(count_stmt) or 0)
    if matching_job_count == 0:
        return ReadinessResponse(
            query=normalized_query,
            matching_job_count=0,
            extracted_job_count=0,
            readiness_score=0.0,
            required_skill_coverage=0.0,
            matched_user_skills=matched_user_skills,
            unrecognized_skills=unrecognized_skills,
            covered_skills=[],
            missing_skills=[],
            sample_jobs=[],
        )

    extracted_job_count = int(await session.scalar(extracted_stmt) or 0)
    agg_rows = (
        await session.execute(
            agg_stmt.group_by(Skill.id, Skill.slug, Skill.name, Skill.category)
        )
    ).all()

    total_weight = 0.0
    covered_weight = 0.0
    total_required_mentions = 0
    covered_required_mentions = 0
    covered_items: list[SkillGapItem] = []
    missing_items: list[SkillGapItem] = []

    for row in agg_rows:
        job_count = int(row.job_count or 0)
        req_count = int(row.required_count or 0)
        pref_count = int(row.preferred_count or 0)
        men_count = int(row.mentioned_count or 0)

        weight = (
            req_count * _REQUIREMENT_WEIGHTS[RequirementLevel.REQUIRED]
            + pref_count * _REQUIREMENT_WEIGHTS[RequirementLevel.PREFERRED]
            + men_count * _REQUIREMENT_WEIGHTS[RequirementLevel.MENTIONED]
        )
        total_weight += weight
        total_required_mentions += req_count

        if row.slug in user_slugs:
            covered_weight += weight
            covered_required_mentions += req_count

        gap_item = SkillGapItem(
            slug=row.slug,
            name=row.name,
            category=row.category,
            job_count=job_count,
            required_count=req_count,
            preferred_count=pref_count,
            mentioned_count=men_count,
            frequency=job_count / matching_job_count,
            sample_evidence=[],
        )
        if row.slug in user_slugs:
            covered_items.append(gap_item)
        else:
            missing_items.append(gap_item)

    covered_items.sort(key=lambda item: (-item.required_count, -item.job_count, item.name))
    missing_items.sort(key=lambda item: (-item.required_count, -item.job_count, item.name))
    top_covered = covered_items[: request.top_skills_limit]
    top_missing = missing_items[: request.top_skills_limit]

    needed_slugs = {item.slug for item in top_covered} | {item.slug for item in top_missing}
    evidence_by_slug = await _fetch_evidence_examples(
        session,
        needed_slugs=needed_slugs,
        normalized_query=normalized_query,
        work_mode=request.work_mode,
        seniority=request.seniority,
        role_family=request.role_family,
        dialect=dialect,
    )

    sample_jobs = await _fetch_sample_jobs(
        session,
        user_slugs=user_slugs,
        normalized_query=normalized_query,
        work_mode=request.work_mode,
        seniority=request.seniority,
        role_family=request.role_family,
        dialect=dialect,
        limit=request.sample_jobs_limit,
    )

    return ReadinessResponse(
        query=normalized_query,
        matching_job_count=matching_job_count,
        extracted_job_count=extracted_job_count,
        readiness_score=(covered_weight / total_weight if total_weight else 0.0),
        required_skill_coverage=(
            covered_required_mentions / total_required_mentions
            if total_required_mentions
            else 0.0
        ),
        matched_user_skills=matched_user_skills,
        unrecognized_skills=unrecognized_skills,
        covered_skills=[
            item.model_copy(update={"sample_evidence": evidence_by_slug.get(item.slug, [])})
            for item in top_covered
        ],
        missing_skills=[
            item.model_copy(update={"sample_evidence": evidence_by_slug.get(item.slug, [])})
            for item in top_missing
        ],
        sample_jobs=sample_jobs,
    )


async def analyze_readiness_from_text(
    session: AsyncSession,
    request: TextReadinessRequest,
    *,
    extractor: RuleBasedSkillExtractor | None = None,
) -> TextReadinessResponse:
    resolved_extractor = extractor or RuleBasedSkillExtractor()
    mentions = resolved_extractor.extract(request.resume_text)
    extracted_from_text: list[CanonicalSkillRef] = []
    seen_slugs: set[str] = set()
    for mention in mentions:
        if mention.skill_slug in seen_slugs:
            continue
        skill_def = resolved_extractor.ontology.resolve(mention.skill_slug)
        if skill_def is None:
            continue
        seen_slugs.add(skill_def.slug)
        extracted_from_text.append(
            CanonicalSkillRef(
                slug=skill_def.slug,
                name=skill_def.name,
                category=skill_def.category,
            )
        )

    combined_skills = [item.slug for item in extracted_from_text] + list(request.extra_skills)
    readiness = await analyze_role_readiness(
        session,
        ReadinessRequest(
            skills=combined_skills,
            query=request.query,
            work_mode=request.work_mode,
            seniority=request.seniority,
            role_family=request.role_family,
            top_skills_limit=request.top_skills_limit,
            sample_jobs_limit=request.sample_jobs_limit,
        ),
        ontology=resolved_extractor.ontology,
    )
    return TextReadinessResponse(
        query=readiness.query,
        matching_job_count=readiness.matching_job_count,
        extracted_job_count=readiness.extracted_job_count,
        readiness_score=readiness.readiness_score,
        required_skill_coverage=readiness.required_skill_coverage,
        matched_user_skills=readiness.matched_user_skills,
        unrecognized_skills=readiness.unrecognized_skills,
        covered_skills=readiness.covered_skills,
        missing_skills=readiness.missing_skills,
        sample_jobs=readiness.sample_jobs,
        extracted_from_text=extracted_from_text,
    )


async def _fetch_evidence_examples(
    session: AsyncSession,
    *,
    needed_slugs: set[str],
    normalized_query: str | None,
    work_mode: WorkMode | None,
    seniority: SeniorityLevel | None,
    role_family: RoleFamily | None,
    dialect: str,
) -> dict[str, list[SkillEvidenceExample]]:
    if not needed_slugs:
        return {}

    statement = (
        select(
            Skill.slug,
            Job.id,
            Job.title,
            Company.name.label("company_name"),
            Job.application_url,
            JobSkill.requirement,
            JobSkill.evidence_text,
        )
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .join(Job, Job.id == JobSkill.job_id)
        .join(Company, Job.company_id == Company.id)
        .where(Job.status == JobStatus.ACTIVE, Skill.slug.in_(needed_slugs))
        .order_by(Job.published_at.desc().nullslast(), Job.first_seen_at.desc())
    )
    if normalized_query:
        statement = statement.where(job_text_search_clause(dialect, normalized_query))
    if work_mode is not None:
        statement = statement.where(Job.work_mode == work_mode)
    if seniority is not None:
        statement = statement.where(Job.seniority == seniority)
    if role_family is not None:
        statement = statement.where(Job.role_family == role_family)

    rows = (await session.execute(statement)).all()
    grouped: dict[str, list[tuple[int, int, SkillEvidenceExample]]] = defaultdict(list)
    for idx, row in enumerate(rows):
        grouped[row.slug].append(
            (
                _REQUIREMENT_PRIORITY[row.requirement],
                idx,
                SkillEvidenceExample(
                    job_id=row.id,
                    job_title=row.title,
                    company_name=row.company_name,
                    application_url=row.application_url,
                    requirement=row.requirement,
                    evidence_text=row.evidence_text,
                ),
            )
        )

    return {
        slug: [entry[2] for entry in sorted(entries, key=lambda item: (-item[0], item[1]))[:3]]
        for slug, entries in grouped.items()
    }


async def _fetch_sample_jobs(
    session: AsyncSession,
    *,
    user_slugs: set[str],
    normalized_query: str | None,
    work_mode: WorkMode | None,
    seniority: SeniorityLevel | None,
    role_family: RoleFamily | None,
    dialect: str,
    limit: int,
) -> list[JobReadinessItem]:
    statement = (
        select(Job)
        .where(Job.status == JobStatus.ACTIVE)
        .options(
            load_only(
                Job.id,
                Job.company_id,
                Job.title,
                Job.location_text,
                Job.application_url,
                Job.work_mode,
                Job.seniority,
                Job.role_family,
                Job.salary_min,
                Job.salary_max,
                Job.salary_currency,
                Job.salary_interval,
                Job.published_at,
                Job.first_seen_at,
            ),
            selectinload(Job.company),
            selectinload(Job.skill_links).selectinload(JobSkill.skill),
        )
        .order_by(Job.published_at.desc().nullslast(), Job.first_seen_at.desc())
    )
    if normalized_query:
        statement = statement.join(Job.company).where(
            job_text_search_clause(dialect, normalized_query)
        )
    if work_mode is not None:
        statement = statement.where(Job.work_mode == work_mode)
    if seniority is not None:
        statement = statement.where(Job.seniority == seniority)
    if role_family is not None:
        statement = statement.where(Job.role_family == role_family)

    jobs = list(await session.scalars(statement))
    job_candidates: list[tuple[bool, float, int, int, JobReadinessItem]] = []
    for job_index, job in enumerate(jobs):
        sorted_links = sorted(
            job.skill_links,
            key=lambda link: (-_REQUIREMENT_PRIORITY[link.requirement], link.skill.name),
        )
        matched_skill_items: list[JobSkillResponse] = []
        missing_skill_items: list[JobSkillResponse] = []

        for link in sorted_links:
            skill_payload = JobSkillResponse(
                slug=link.skill.slug,
                name=link.skill.name,
                requirement=link.requirement,
                evidence_text=link.evidence_text,
                confidence=link.confidence,
            )
            if link.skill.slug in user_slugs:
                matched_skill_items.append(skill_payload)
            else:
                missing_skill_items.append(skill_payload)

        total_job_skills = len(sorted_links)
        match_ratio = len(matched_skill_items) / total_job_skills if total_job_skills else 0.0
        job_candidates.append(
            (
                total_job_skills > 0,
                match_ratio,
                len(matched_skill_items),
                -job_index,
                JobReadinessItem(
                    id=job.id,
                    title=job.title,
                    company_name=job.company.name,
                    location_text=job.location_text,
                    application_url=job.application_url,
                    work_mode=job.work_mode,
                    seniority=job.seniority,
                    role_family=job.role_family,
                    salary_min=job.salary_min,
                    salary_max=job.salary_max,
                    salary_currency=job.salary_currency,
                    salary_interval=job.salary_interval,
                    published_at=job.published_at,
                    match_ratio=match_ratio,
                    matched_skills=matched_skill_items,
                    missing_skills=missing_skill_items,
                ),
            )
        )

    job_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return [candidate[4] for candidate in job_candidates[:limit]]


def _resolve_user_skills(
    raw_skills: list[str], ontology: SkillOntologyIndex
) -> tuple[list[CanonicalSkillRef], set[str], list[str]]:
    matched: list[CanonicalSkillRef] = []
    seen_slugs: set[str] = set()
    unrecognized: list[str] = []
    seen_unrecognized: set[str] = set()

    for raw_term in raw_skills:
        cleaned = raw_term.strip()
        if not cleaned:
            continue
        skill_def = ontology.resolve(cleaned)
        if skill_def is None:
            folded = cleaned.casefold()
            if folded not in seen_unrecognized:
                seen_unrecognized.add(folded)
                unrecognized.append(cleaned)
            continue
        if skill_def.slug in seen_slugs:
            continue
        seen_slugs.add(skill_def.slug)
        matched.append(
            CanonicalSkillRef(
                slug=skill_def.slug,
                name=skill_def.name,
                category=skill_def.category,
            )
        )

    return matched, seen_slugs, unrecognized
