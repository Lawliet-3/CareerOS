from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.db.models import Company, Job, JobSkill, JobStatus, Skill
from careeros.db.search import job_text_search_clause, session_dialect_name
from careeros.models.api import (
    RoleTargetFilter,
    SkillEvidenceExample,
    TransitionRequest,
    TransitionResponse,
    TransitionSkillItem,
)
from careeros.models.skill import RequirementLevel, SkillCategory

_REQUIREMENT_PRIORITY = {
    RequirementLevel.REQUIRED: 3,
    RequirementLevel.PREFERRED: 2,
    RequirementLevel.MENTIONED: 1,
}


@dataclass(frozen=True)
class _CohortSkillStat:
    slug: str
    name: str
    category: SkillCategory
    job_count: int
    required_count: int


async def analyze_role_transition(
    session: AsyncSession,
    request: TransitionRequest,
) -> TransitionResponse:
    dialect = session_dialect_name(session)
    source_total, source_stats = await _aggregate_cohort(session, request.source, dialect)
    target_total, target_stats = await _aggregate_cohort(session, request.target, dialect)

    all_slugs = set(source_stats) | set(target_stats)
    dot = norm_s = norm_t = 0.0
    for slug in all_slugs:
        s_freq = (
            source_stats[slug].job_count / source_total
            if source_total and slug in source_stats
            else 0.0
        )
        t_freq = (
            target_stats[slug].job_count / target_total
            if target_total and slug in target_stats
            else 0.0
        )
        dot += s_freq * t_freq
        norm_s += s_freq * s_freq
        norm_t += t_freq * t_freq
    overlap_score = (
        dot / (math.sqrt(norm_s) * math.sqrt(norm_t)) if norm_s > 0 and norm_t > 0 else 0.0
    )

    transferable_raw: list[TransitionSkillItem] = []
    net_new_raw: list[TransitionSkillItem] = []
    deemphasized_raw: list[TransitionSkillItem] = []

    for slug in all_slugs:
        s = source_stats.get(slug)
        t = target_stats.get(slug)
        meta = t or s
        assert meta is not None
        s_count = s.job_count if s else 0
        t_count = t.job_count if t else 0
        t_req = t.required_count if t else 0
        s_freq = s_count / source_total if source_total else 0.0
        t_freq = t_count / target_total if target_total else 0.0
        item = TransitionSkillItem(
            slug=slug,
            name=meta.name,
            category=meta.category,
            source_job_count=s_count,
            source_frequency=s_freq,
            target_job_count=t_count,
            target_required_count=t_req,
            target_frequency=t_freq,
            frequency_delta=t_freq - s_freq,
            sample_evidence=[],
        )
        if s_count > 0 and t_count > 0:
            transferable_raw.append(item)
        elif t_count > 0:
            net_new_raw.append(item)
        elif s_count > 0:
            deemphasized_raw.append(item)

    transferable_raw.sort(
        key=lambda item: (-item.target_frequency, -item.target_required_count, item.name)
    )
    net_new_raw.sort(
        key=lambda item: (-item.target_frequency, -item.target_required_count, item.name)
    )
    deemphasized_raw.sort(key=lambda item: (-item.source_frequency, item.name))

    top_transferable = transferable_raw[: request.limit]
    top_net_new = net_new_raw[: request.limit]
    top_deemphasized = deemphasized_raw[: request.limit]

    needed_slugs = {item.slug for item in top_transferable} | {item.slug for item in top_net_new}
    evidence_by_slug = await _fetch_target_evidence(
        session, request.target, needed_slugs, dialect
    )

    return TransitionResponse(
        source_job_count=source_total,
        target_job_count=target_total,
        overlap_score=overlap_score,
        transferable_skills=[
            item.model_copy(update={"sample_evidence": evidence_by_slug.get(item.slug, [])})
            for item in top_transferable
        ],
        net_new_skills=[
            item.model_copy(update={"sample_evidence": evidence_by_slug.get(item.slug, [])})
            for item in top_net_new
        ],
        deemphasized_skills=top_deemphasized,
    )


async def _aggregate_cohort(
    session: AsyncSession,
    cohort: RoleTargetFilter,
    dialect: str,
) -> tuple[int, dict[str, _CohortSkillStat]]:
    count_stmt = select(func.count(Job.id)).where(Job.status == JobStatus.ACTIVE)
    stats_stmt = (
        select(
            Skill.slug,
            Skill.name,
            Skill.category,
            func.count(JobSkill.job_id).label("job_count"),
            func.sum(
                case((JobSkill.requirement == RequirementLevel.REQUIRED, 1), else_=0)
            ).label("required_count"),
        )
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .join(Job, Job.id == JobSkill.job_id)
        .where(Job.status == JobStatus.ACTIVE)
    )

    if cohort.query and cohort.query.strip():
        clause = job_text_search_clause(dialect, cohort.query)
        count_stmt = count_stmt.join(Job.company).where(clause)
        stats_stmt = stats_stmt.join(Company, Job.company_id == Company.id).where(clause)
    if cohort.work_mode is not None:
        count_stmt = count_stmt.where(Job.work_mode == cohort.work_mode)
        stats_stmt = stats_stmt.where(Job.work_mode == cohort.work_mode)
    if cohort.seniority is not None:
        count_stmt = count_stmt.where(Job.seniority == cohort.seniority)
        stats_stmt = stats_stmt.where(Job.seniority == cohort.seniority)
    if cohort.role_family is not None:
        count_stmt = count_stmt.where(Job.role_family == cohort.role_family)
        stats_stmt = stats_stmt.where(Job.role_family == cohort.role_family)

    total_jobs = int(await session.scalar(count_stmt) or 0)
    if total_jobs == 0:
        return 0, {}

    rows = (
        await session.execute(stats_stmt.group_by(Skill.id, Skill.slug, Skill.name, Skill.category))
    ).all()
    stats = {
        row.slug: _CohortSkillStat(
            slug=row.slug,
            name=row.name,
            category=row.category,
            job_count=int(row.job_count or 0),
            required_count=int(row.required_count or 0),
        )
        for row in rows
    }
    return total_jobs, stats


async def _fetch_target_evidence(
    session: AsyncSession,
    target: RoleTargetFilter,
    slugs: set[str],
    dialect: str,
) -> dict[str, list[SkillEvidenceExample]]:
    if not slugs:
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
        .where(Job.status == JobStatus.ACTIVE, Skill.slug.in_(slugs))
        .order_by(Job.published_at.desc().nullslast(), Job.first_seen_at.desc())
    )
    if target.query and target.query.strip():
        statement = statement.where(job_text_search_clause(dialect, target.query))
    if target.work_mode is not None:
        statement = statement.where(Job.work_mode == target.work_mode)
    if target.seniority is not None:
        statement = statement.where(Job.seniority == target.seniority)
    if target.role_family is not None:
        statement = statement.where(Job.role_family == target.role_family)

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
