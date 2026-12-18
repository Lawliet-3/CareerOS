from __future__ import annotations

import statistics
from collections import defaultdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.db.models import Job, JobSkill, JobStatus, Skill
from careeros.db.search import job_text_search_clause, session_dialect_name
from careeros.models.api import (
    ReadinessRequest,
    RoadmapRequest,
    RoadmapResponse,
    RoadmapSkillItem,
)
from careeros.models.job import SalaryInterval
from careeros.services.currency import convert_currency, get_fx_rates_to_usd
from careeros.services.readiness import analyze_role_readiness
from careeros.services.skill_ontology import SkillOntologyIndex, load_skill_ontology


async def analyze_learning_roadmap(
    session: AsyncSession,
    request: RoadmapRequest,
    *,
    ontology: SkillOntologyIndex | None = None,
) -> RoadmapResponse:
    resolved_ontology = ontology or load_skill_ontology()
    target_currency = request.currency.strip().upper() or "USD"
    readiness = await analyze_role_readiness(
        session,
        ReadinessRequest(
            skills=request.skills,
            query=request.query,
            work_mode=request.work_mode,
            seniority=request.seniority,
            role_family=request.role_family,
            top_skills_limit=50,
            sample_jobs_limit=1,
        ),
        ontology=resolved_ontology,
    )

    if readiness.matching_job_count == 0 or not readiness.missing_skills:
        return RoadmapResponse(
            query=readiness.query,
            matching_job_count=readiness.matching_job_count,
            extracted_job_count=readiness.extracted_job_count,
            readiness_score=readiness.readiness_score,
            required_skill_coverage=readiness.required_skill_coverage,
            currency=target_currency,
            baseline_median_salary=None,
            matched_user_skills=readiness.matched_user_skills,
            unrecognized_skills=readiness.unrecognized_skills,
            items=[],
        )

    dialect = session_dialect_name(session)
    normalized_query = readiness.query
    job_stmt = select(
        Job.id,
        Job.salary_min,
        Job.salary_max,
        Job.salary_currency,
        Job.salary_interval,
    ).where(Job.status == JobStatus.ACTIVE)

    if normalized_query:
        job_stmt = job_stmt.join(Job.company).where(
            job_text_search_clause(dialect, normalized_query)
        )
    if request.work_mode is not None:
        job_stmt = job_stmt.where(Job.work_mode == request.work_mode)
    if request.seniority is not None:
        job_stmt = job_stmt.where(Job.seniority == request.seniority)
    if request.role_family is not None:
        job_stmt = job_stmt.where(Job.role_family == request.role_family)

    job_rows = (await session.execute(job_stmt)).all()
    rates = get_fx_rates_to_usd() if request.normalize_currency else None

    job_ids: list[UUID] = []
    midpoints_by_job: dict[UUID, int] = {}
    for row in job_rows:
        job_ids.append(row.id)
        if row.salary_interval != SalaryInterval.YEARLY:
            continue
        if row.salary_min is None and row.salary_max is None:
            continue
        low = row.salary_min if row.salary_min is not None else row.salary_max
        high = row.salary_max if row.salary_max is not None else row.salary_min
        if low is None or high is None:
            continue
        raw_mid = round((low + high) / 2)
        if request.normalize_currency:
            converted = convert_currency(
                raw_mid, row.salary_currency, target_currency, rates_to_usd=rates
            )
            if converted is not None:
                midpoints_by_job[row.id] = converted
        elif (row.salary_currency or "").upper() == target_currency:
            midpoints_by_job[row.id] = raw_mid

    baseline_median: int | None = (
        round(statistics.median(midpoints_by_job.values())) if midpoints_by_job else None
    )

    skills_by_job: dict[UUID, set[str]] = defaultdict(set)
    if job_ids:
        link_rows = (
            await session.execute(
                select(JobSkill.job_id, Skill.slug)
                .join(Skill, Skill.id == JobSkill.skill_id)
                .where(JobSkill.job_id.in_(job_ids))
            )
        ).all()
        for link_row in link_rows:
            skills_by_job[link_row.job_id].add(link_row.slug)

    user_slugs = {item.slug for item in readiness.matched_user_skills}
    user_name_by_slug = {item.slug: item.name for item in readiness.matched_user_skills}

    roadmap_items: list[RoadmapSkillItem] = []
    for missing in readiness.missing_skills:
        jobs_with_skill = [jid for jid in job_ids if missing.slug in skills_by_job.get(jid, set())]
        demand_frequency = round(missing.frequency, 4)
        required_ratio = (
            round(missing.required_count / missing.job_count, 4) if missing.job_count else 0.0
        )

        paired_counts: dict[str, int] = defaultdict(int)
        paired_jobs = 0
        for jid in jobs_with_skill:
            overlap = skills_by_job[jid] & user_slugs
            if overlap:
                paired_jobs += 1
                for u_slug in overlap:
                    paired_counts[u_slug] += 1

        cooccurrence_affinity = (
            round(paired_jobs / len(jobs_with_skill), 4) if jobs_with_skill else 0.0
        )
        top_paired = [
            user_name_by_slug[slug]
            for slug, _count in sorted(
                paired_counts.items(), key=lambda pair: (-pair[1], user_name_by_slug[pair[0]])
            )[:3]
        ]

        skill_mids = [midpoints_by_job[jid] for jid in jobs_with_skill if jid in midpoints_by_job]
        skill_median = round(statistics.median(skill_mids)) if skill_mids else None
        salary_lift = (
            skill_median - baseline_median
            if skill_median is not None and baseline_median is not None
            else None
        )
        if (
            salary_lift is not None
            and salary_lift > 0
            and baseline_median is not None
            and baseline_median > 0
        ):
            salary_lift_norm = max(0.0, min(1.0, (salary_lift / baseline_median) / 0.25))
        else:
            salary_lift_norm = 0.0

        priority_score = round(
            45.0 * missing.frequency
            + 20.0 * required_ratio
            + 20.0 * cooccurrence_affinity
            + 15.0 * salary_lift_norm,
            1,
        )

        rationale_parts = [
            f"Appears in {round(missing.frequency * 100)}% of matching roles "
            f"({missing.required_count} required)"
        ]
        if top_paired:
            rationale_parts.append(f"often paired with {', '.join(top_paired)}")
        if salary_lift is not None and salary_lift > 0:
            rationale_parts.append(f"+{salary_lift:,} {target_currency} median lift")

        roadmap_items.append(
            RoadmapSkillItem(
                slug=missing.slug,
                name=missing.name,
                category=missing.category,
                priority_score=priority_score,
                job_count=missing.job_count,
                required_count=missing.required_count,
                demand_frequency=demand_frequency,
                required_ratio=required_ratio,
                cooccurrence_affinity=cooccurrence_affinity,
                skill_median_salary=skill_median,
                estimated_salary_lift=salary_lift,
                currency=target_currency,
                paired_user_skills=top_paired,
                rationale="; ".join(rationale_parts) + ".",
                sample_evidence=missing.sample_evidence,
            )
        )

    roadmap_items.sort(key=lambda item: (-item.priority_score, -item.required_count, item.name))
    return RoadmapResponse(
        query=readiness.query,
        matching_job_count=readiness.matching_job_count,
        extracted_job_count=readiness.extracted_job_count,
        readiness_score=readiness.readiness_score,
        required_skill_coverage=readiness.required_skill_coverage,
        currency=target_currency,
        baseline_median_salary=baseline_median,
        matched_user_skills=readiness.matched_user_skills,
        unrecognized_skills=readiness.unrecognized_skills,
        items=roadmap_items[: request.limit],
    )
