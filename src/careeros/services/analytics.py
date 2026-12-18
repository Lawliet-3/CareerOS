from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from careeros.db.base import utc_now
from careeros.db.models import Company, Job, JobSkill, JobStatus, Skill
from careeros.db.search import job_text_search_clause, session_dialect_name
from careeros.models.api import (
    CanonicalSkillRef,
    CooccurringSkillItem,
    SkillCompensationItem,
    SkillCooccurrenceResponse,
    SkillTrendPoint,
    SkillTrendSeries,
    SkillTrendsResponse,
    TrendBucketSummary,
)
from careeros.models.job import RoleFamily, SalaryInterval, SeniorityLevel, WorkMode
from careeros.models.skill import RequirementLevel, SkillCategory
from careeros.services.currency import convert_currency, get_fx_rates_to_usd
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

    dialect = session_dialect_name(session)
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
        base_stmt = base_stmt.join(Job.company).where(
            job_text_search_clause(dialect, normalized_query)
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

    dialect = session_dialect_name(session)
    effective_ts = func.coalesce(Job.published_at, Job.first_seen_at)
    job_statement = select(Job.id, Job.published_at, Job.first_seen_at).where(
        effective_ts >= sql_cutoff
    )
    normalized_query = query.strip() if query and query.strip() else None
    if normalized_query:
        job_statement = job_statement.join(Job.company).where(
            job_text_search_clause(dialect, normalized_query)
        )
    if role_family is not None:
        job_statement = job_statement.where(Job.role_family == role_family)

    job_rows = (await session.execute(job_statement)).all()

    bucket_totals: dict[date, int] = defaultdict(int)
    job_buckets: dict[UUID, date] = {}
    for row in job_rows:
        raw_dt = row.published_at or row.first_seen_at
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
        job_buckets[row.id] = bucket_start

    skill_meta: dict[str, tuple[str, SkillCategory]] = {}
    skill_bucket_counts: dict[str, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    skill_totals: dict[str, int] = defaultdict(int)

    if job_buckets:
        link_statement = (
            select(JobSkill.job_id, Skill.slug, Skill.name, Skill.category)
            .join(Skill, Skill.id == JobSkill.skill_id)
            .where(JobSkill.job_id.in_(job_buckets.keys()))
        )
        if target_slug is not None:
            link_statement = link_statement.where(Skill.slug == target_slug)
        link_rows = (await session.execute(link_statement)).all()
        for link_row in link_rows:
            bucket_start = job_buckets[link_row.job_id]
            skill_meta[link_row.slug] = (link_row.name, link_row.category)
            skill_bucket_counts[link_row.slug][bucket_start] += 1
            skill_totals[link_row.slug] += 1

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


async def get_skill_compensation(
    session: AsyncSession,
    *,
    currency: str = "USD",
    normalize_currency: bool = False,
    query: str | None = None,
    work_mode: WorkMode | None = None,
    seniority: SeniorityLevel | None = None,
    role_family: RoleFamily | None = None,
    limit: int = 25,
) -> list[SkillCompensationItem]:
    normalized_currency = currency.strip().upper() or "USD"
    dialect = session_dialect_name(session)
    statement = (
        select(
            Skill.slug,
            Skill.name,
            Skill.category,
            Job.salary_min,
            Job.salary_max,
            Job.salary_currency,
        )
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .join(Job, Job.id == JobSkill.job_id)
        .where(
            Job.status == JobStatus.ACTIVE,
            Job.salary_interval == SalaryInterval.YEARLY,
            Job.salary_min.is_not(None) | Job.salary_max.is_not(None),
        )
    )
    if normalize_currency:
        statement = statement.where(Job.salary_currency.is_not(None))
    else:
        statement = statement.where(Job.salary_currency == normalized_currency)

    normalized_query = query.strip() if query and query.strip() else None
    if normalized_query:
        statement = statement.join(Company, Job.company_id == Company.id).where(
            job_text_search_clause(dialect, normalized_query)
        )
    if work_mode is not None:
        statement = statement.where(Job.work_mode == work_mode)
    if seniority is not None:
        statement = statement.where(Job.seniority == seniority)
    if role_family is not None:
        statement = statement.where(Job.role_family == role_family)

    rows = (await session.execute(statement)).all()
    rates = get_fx_rates_to_usd() if normalize_currency else None

    meta: dict[str, tuple[str, SkillCategory]] = {}
    mins_by_slug: dict[str, list[int]] = defaultdict(list)
    maxs_by_slug: dict[str, list[int]] = defaultdict(list)
    mids_by_slug: dict[str, list[int]] = defaultdict(list)

    for row in rows:
        low = row.salary_min if row.salary_min is not None else row.salary_max
        high = row.salary_max if row.salary_max is not None else row.salary_min
        if low is None or high is None:
            continue
        if normalize_currency:
            conv_low = convert_currency(
                low, row.salary_currency, normalized_currency, rates_to_usd=rates
            )
            conv_high = convert_currency(
                high, row.salary_currency, normalized_currency, rates_to_usd=rates
            )
            if conv_low is None or conv_high is None:
                continue
            low, high = conv_low, conv_high
        meta[row.slug] = (row.name, row.category)
        mins_by_slug[row.slug].append(low)
        maxs_by_slug[row.slug].append(high)
        mids_by_slug[row.slug].append(round((low + high) / 2))

    items: list[SkillCompensationItem] = []
    for slug, mids in mids_by_slug.items():
        sorted_mids = sorted(mids)
        name, category = meta[slug]
        items.append(
            SkillCompensationItem(
                slug=slug,
                name=name,
                category=category,
                job_count=len(mids),
                currency=normalized_currency,
                interval=SalaryInterval.YEARLY,
                median_min=round(statistics.median(mins_by_slug[slug])),
                median_max=round(statistics.median(maxs_by_slug[slug])),
                median_midpoint=round(statistics.median(sorted_mids)),
                p25_midpoint=_quantile(sorted_mids, 0.25),
                p75_midpoint=_quantile(sorted_mids, 0.75),
            )
        )

    items.sort(key=lambda item: (-item.job_count, -item.median_midpoint, item.name))
    return items[:limit]


def _quantile(sorted_values: list[int], q: float) -> int:
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * q
    lower = math.floor(pos)
    upper = math.ceil(pos)
    if lower == upper:
        return sorted_values[lower]
    fraction = pos - lower
    return round(sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction)
