from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from careeros.db.base import utc_now
from careeros.db.models import Company, Job, JobSkill, JobStatus, Skill
from careeros.models.api import (
    CanonicalSkillRef,
    CooccurringSkillItem,
    SkillCooccurrenceResponse,
    SkillTrendPoint,
    SkillTrendSeries,
    SkillTrendsResponse,
    TrendBucketSummary,
)
from careeros.models.job import RoleFamily, SeniorityLevel, WorkMode
from careeros.models.skill import RequirementLevel, SkillCategory
from careeros.services.skill_ontology import SkillOntologyIndex, load_skill_ontology


@dataclass
class _CooccurrenceAcc:
    slug: str
    name: str
    category: SkillCategory
    count: int = 0
    required_together: int = 0


async def get_skill_cooccurrence(
    session: AsyncSession,
    skill_term: str,
    *,
    query: str | None = None,
    company: str | None = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: int = 20,
    ontology: SkillOntologyIndex | None = None,
) -> SkillCooccurrenceResponse | None:
    resolved_ontology = ontology or load_skill_ontology()
    resolved_skill = resolved_ontology.resolve(skill_term)
    target_slug = (
        resolved_skill.slug if resolved_skill is not None else skill_term.strip().casefold()
    )

    base_skill = await session.scalar(select(Skill).where(Skill.slug == target_slug))
    if base_skill is None:
        return None

    base_link = aliased(JobSkill)
    base_stmt = (
        select(Job.id, base_link.requirement)
        .join(base_link, base_link.job_id == Job.id)
        .where(Job.status == JobStatus.ACTIVE, base_link.skill_id == base_skill.id)
    )

    normalized_query = query.strip() if query and query.strip() else None
    normalized_company = company.strip() if company and company.strip() else None
    joined_company = False
    if normalized_query:
        pattern = f"%{normalized_query}%"
        base_stmt = base_stmt.join(Job.company).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
        joined_company = True
    if normalized_company:
        if not joined_company:
            base_stmt = base_stmt.join(Job.company)
        base_stmt = base_stmt.where(Company.name.ilike(f"%{normalized_company}%"))
    if work_mode is not None:
        base_stmt = base_stmt.where(Job.work_mode == work_mode)
    if seniority is not None:
        base_stmt = base_stmt.where(Job.seniority == seniority)
    if role_family is not None:
        base_stmt = base_stmt.where(Job.role_family == role_family)

    base_rows = (await session.execute(base_stmt)).all()
    base_req_by_job: dict[UUID, RequirementLevel] = {row.id: row.requirement for row in base_rows}
    base_job_count = len(base_req_by_job)
    base_ref = CanonicalSkillRef(
        slug=base_skill.slug, name=base_skill.name, category=base_skill.category
    )
    if base_job_count == 0:
        return SkillCooccurrenceResponse(
            base_skill=base_ref,
            base_job_count=0,
            related_skills=[],
        )

    related_rows = (
        await session.execute(
            select(
                JobSkill.job_id,
                JobSkill.requirement,
                Skill.slug,
                Skill.name,
                Skill.category,
            )
            .join(Skill, Skill.id == JobSkill.skill_id)
            .where(
                JobSkill.job_id.in_(base_req_by_job.keys()),
                JobSkill.skill_id != base_skill.id,
            )
        )
    ).all()

    accumulators: dict[str, _CooccurrenceAcc] = {}
    for row in related_rows:
        acc = accumulators.get(row.slug)
        if acc is None:
            acc = _CooccurrenceAcc(slug=row.slug, name=row.name, category=row.category)
            accumulators[row.slug] = acc
        acc.count += 1
        if (
            base_req_by_job[row.job_id] == RequirementLevel.REQUIRED
            and row.requirement == RequirementLevel.REQUIRED
        ):
            acc.required_together += 1

    sorted_acc = sorted(
        accumulators.values(),
        key=lambda item: (-item.count, -item.required_together, item.name),
    )[:limit]

    return SkillCooccurrenceResponse(
        base_skill=base_ref,
        base_job_count=base_job_count,
        related_skills=[
            CooccurringSkillItem(
                slug=item.slug,
                name=item.name,
                category=item.category,
                cooccurrence_count=item.count,
                conditional_probability=item.count / base_job_count,
                required_together_count=item.required_together,
            )
            for item in sorted_acc
        ],
    )


async def get_skill_trends(
    session: AsyncSession,
    *,
    bucket: Literal["week", "month"] = "week",
    days: int = 90,
    skill_term: str | None = None,
    query: str | None = None,
    role_family: RoleFamily | None = None,
    limit: int = 10,
    now: datetime | None = None,
    ontology: SkillOntologyIndex | None = None,
) -> SkillTrendsResponse:
    reference_now = now or utc_now()
    if reference_now.tzinfo is None:
        reference_now = reference_now.replace(tzinfo=UTC)
    else:
        reference_now = reference_now.astimezone(UTC)
    cutoff = reference_now - timedelta(days=days)
    sql_cutoff = cutoff - timedelta(days=1)

    target_slug: str | None = None
    if skill_term and skill_term.strip():
        resolved_skill = (ontology or load_skill_ontology()).resolve(skill_term)
        target_slug = (
            resolved_skill.slug if resolved_skill is not None else skill_term.strip().casefold()
        )

    effective_ts = func.coalesce(Job.published_at, Job.first_seen_at)
    statement = (
        select(Job)
        .where(effective_ts >= sql_cutoff)
        .options(selectinload(Job.skill_links).selectinload(JobSkill.skill))
    )
    normalized_query = query.strip() if query and query.strip() else None
    if normalized_query:
        pattern = f"%{normalized_query}%"
        statement = statement.join(Job.company).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
    if role_family is not None:
        statement = statement.where(Job.role_family == role_family)

    jobs = list(await session.scalars(statement))

    bucket_totals: dict[date, int] = defaultdict(int)
    skill_meta: dict[str, tuple[str, SkillCategory]] = {}
    skill_bucket_counts: dict[str, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    skill_totals: dict[str, int] = defaultdict(int)

    for job in jobs:
        raw_dt = job.published_at or job.first_seen_at
        effective_dt = (
            raw_dt.replace(tzinfo=UTC) if raw_dt.tzinfo is None else raw_dt.astimezone(UTC)
        )
        if effective_dt < cutoff:
            continue

        day = effective_dt.date()
        bucket_start = (
            day - timedelta(days=day.weekday()) if bucket == "week" else day.replace(day=1)
        )
        bucket_totals[bucket_start] += 1

        for link in job.skill_links:
            skill = link.skill
            if target_slug is not None and skill.slug != target_slug:
                continue
            skill_meta[skill.slug] = (skill.name, skill.category)
            skill_bucket_counts[skill.slug][bucket_start] += 1
            skill_totals[skill.slug] += 1

    sorted_buckets = sorted(bucket_totals.keys())
    ranked_slugs = sorted(
        skill_totals.keys(),
        key=lambda slug: (-skill_totals[slug], skill_meta[slug][0]),
    )[:limit]

    series = [
        SkillTrendSeries(
            slug=slug,
            name=skill_meta[slug][0],
            category=skill_meta[slug][1],
            total_mentions=skill_totals[slug],
            points=[
                SkillTrendPoint(
                    bucket_start=bucket_start,
                    job_count=skill_bucket_counts[slug].get(bucket_start, 0),
                    total_jobs=bucket_totals[bucket_start],
                    frequency=(
                        skill_bucket_counts[slug].get(bucket_start, 0)
                        / bucket_totals[bucket_start]
                        if bucket_totals[bucket_start]
                        else 0.0
                    ),
                )
                for bucket_start in sorted_buckets
            ],
        )
        for slug in ranked_slugs
    ]

    return SkillTrendsResponse(
        bucket=bucket,
        days=days,
        buckets=[
            TrendBucketSummary(bucket_start=bucket_start, total_jobs=bucket_totals[bucket_start])
            for bucket_start in sorted_buckets
        ],
        series=series,
    )
