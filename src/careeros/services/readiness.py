from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from careeros.db.models import Company, Job, JobSkill, JobStatus
from careeros.models.api import (
    CanonicalSkillRef,
    JobReadinessItem,
    JobSkillResponse,
    ReadinessRequest,
    ReadinessResponse,
    SkillEvidenceExample,
    SkillGapItem,
)
from careeros.models.skill import RequirementLevel, SkillCategory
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


@dataclass
class _SkillAccumulator:
    slug: str
    name: str
    category: SkillCategory
    job_count: int = 0
    required_count: int = 0
    preferred_count: int = 0
    mentioned_count: int = 0
    examples: list[tuple[int, int, SkillEvidenceExample]] = field(default_factory=list)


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

    normalized_query = request.query.strip() if request.query and request.query.strip() else None
    statement = (
        select(Job)
        .where(Job.status == JobStatus.ACTIVE)
        .options(
            selectinload(Job.company),
            selectinload(Job.skill_links).selectinload(JobSkill.skill),
        )
        .order_by(Job.published_at.desc().nullslast(), Job.first_seen_at.desc())
    )
    if normalized_query:
        pattern = f"%{normalized_query}%"
        statement = statement.join(Job.company).where(
            Job.title.ilike(pattern) | Company.name.ilike(pattern)
        )
    if request.work_mode is not None:
        statement = statement.where(Job.work_mode == request.work_mode)
    if request.seniority is not None:
        statement = statement.where(Job.seniority == request.seniority)
    if request.role_family is not None:
        statement = statement.where(Job.role_family == request.role_family)

    jobs = list(await session.scalars(statement))
    matching_job_count = len(jobs)
    extracted_job_count = sum(1 for job in jobs if job.skill_links)

    accumulators: dict[str, _SkillAccumulator] = {}
    total_weight = 0.0
    covered_weight = 0.0
    total_required_mentions = 0
    covered_required_mentions = 0
    job_candidates: list[tuple[bool, float, int, int, JobReadinessItem]] = []

    for job_index, job in enumerate(jobs):
        sorted_links = sorted(
            job.skill_links,
            key=lambda link: (-_REQUIREMENT_PRIORITY[link.requirement], link.skill.name),
        )
        matched_skill_items: list[JobSkillResponse] = []
        missing_skill_items: list[JobSkillResponse] = []

        for link in sorted_links:
            skill = link.skill
            acc = accumulators.get(skill.slug)
            if acc is None:
                acc = _SkillAccumulator(slug=skill.slug, name=skill.name, category=skill.category)
                accumulators[skill.slug] = acc
            acc.job_count += 1
            if link.requirement == RequirementLevel.REQUIRED:
                acc.required_count += 1
            elif link.requirement == RequirementLevel.PREFERRED:
                acc.preferred_count += 1
            else:
                acc.mentioned_count += 1

            acc.examples.append(
                (
                    _REQUIREMENT_PRIORITY[link.requirement],
                    job_index,
                    SkillEvidenceExample(
                        job_id=job.id,
                        job_title=job.title,
                        company_name=job.company.name,
                        application_url=job.application_url,
                        requirement=link.requirement,
                        evidence_text=link.evidence_text,
                    ),
                )
            )

            weight = _REQUIREMENT_WEIGHTS[link.requirement]
            total_weight += weight
            if link.requirement == RequirementLevel.REQUIRED:
                total_required_mentions += 1

            skill_payload = JobSkillResponse(
                slug=skill.slug,
                name=skill.name,
                requirement=link.requirement,
                evidence_text=link.evidence_text,
                confidence=link.confidence,
            )
            if skill.slug in user_slugs:
                covered_weight += weight
                if link.requirement == RequirementLevel.REQUIRED:
                    covered_required_mentions += 1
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
                    published_at=job.published_at,
                    match_ratio=match_ratio,
                    matched_skills=matched_skill_items,
                    missing_skills=missing_skill_items,
                ),
            )
        )

    covered_items: list[SkillGapItem] = []
    missing_items: list[SkillGapItem] = []
    for acc in accumulators.values():
        top_examples = [
            entry[2]
            for entry in sorted(acc.examples, key=lambda item: (-item[0], item[1]))[:3]
        ]
        gap_item = SkillGapItem(
            slug=acc.slug,
            name=acc.name,
            category=acc.category,
            job_count=acc.job_count,
            required_count=acc.required_count,
            preferred_count=acc.preferred_count,
            mentioned_count=acc.mentioned_count,
            frequency=(acc.job_count / matching_job_count if matching_job_count else 0.0),
            sample_evidence=top_examples,
        )
        if acc.slug in user_slugs:
            covered_items.append(gap_item)
        else:
            missing_items.append(gap_item)

    covered_items.sort(key=lambda item: (-item.required_count, -item.job_count, item.name))
    missing_items.sort(key=lambda item: (-item.required_count, -item.job_count, item.name))
    job_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)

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
        covered_skills=covered_items[: request.top_skills_limit],
        missing_skills=missing_items[: request.top_skills_limit],
        sample_jobs=[candidate[4] for candidate in job_candidates[: request.sample_jobs_limit]],
    )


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
