from __future__ import annotations

from collections import defaultdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from careeros.db.models import Job, JobStatus
from careeros.models.job import RoleFamily
from careeros.services.skill_extraction import RuleBasedSkillExtractor, SkillExtractor


async def sample_eval_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    limit: int = 50,
    include_predictions: bool = True,
    extractor: SkillExtractor | None = None,
) -> list[dict[str, object]]:
    if limit < 1:
        raise ValueError("limit must be at least 1")

    async with session_factory() as session:
        jobs = list(
            await session.scalars(
                select(Job)
                .where(Job.status == JobStatus.ACTIVE)
                .options(selectinload(Job.company), selectinload(Job.source))
                .order_by(
                    Job.company_id,
                    Job.role_family,
                    Job.published_at.desc().nullslast(),
                    Job.first_seen_at.desc(),
                    Job.id,
                )
            )
        )

    buckets: dict[tuple[UUID, RoleFamily], list[Job]] = defaultdict(list)
    for job in jobs:
        buckets[(job.company_id, job.role_family)].append(job)

    ordered_keys = sorted(buckets.keys(), key=lambda pair: (str(pair[0]), pair[1].value))
    selected: list[Job] = []
    index = 0
    while len(selected) < limit:
        added_this_round = False
        for key in ordered_keys:
            bucket = buckets[key]
            if index < len(bucket):
                selected.append(bucket[index])
                added_this_round = True
                if len(selected) >= limit:
                    break
        if not added_this_round:
            break
        index += 1

    resolved_extractor: SkillExtractor | None = None
    if include_predictions:
        resolved_extractor = extractor or RuleBasedSkillExtractor()

    examples: list[dict[str, object]] = []
    for job in selected:
        expected: list[dict[str, str]] = []
        if resolved_extractor is not None:
            expected = [
                {"skill_slug": mention.skill_slug, "requirement": mention.requirement.value}
                for mention in resolved_extractor.extract(job.description_text)
            ]
        examples.append(
            {
                "id": f"job-{job.id}",
                "text": job.description_text,
                "expected": expected,
                "metadata": {
                    "job_id": str(job.id),
                    "title": job.title,
                    "company_name": job.company.name,
                    "role_family": job.role_family.value,
                    "source_type": job.source.source_type,
                },
            }
        )
    return examples
