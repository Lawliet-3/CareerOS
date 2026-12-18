from dataclasses import asdict, dataclass

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from careeros.db.models import Job, JobSkill, JobStatus, Skill
from careeros.services.skill_extraction import RuleBasedSkillExtractor, SkillExtractor
from careeros.services.skill_ontology import SkillOntologyIndex, load_skill_ontology


@dataclass(frozen=True)
class SkillExtractionResult:
    extractor_version: str
    jobs_processed: int
    mentions_written: int
    llm_escalations: int = 0
    llm_errors: int = 0

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class JobSkillService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        extractor: SkillExtractor | None = None,
        ontology: SkillOntologyIndex | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.extractor: SkillExtractor = extractor or RuleBasedSkillExtractor()
        if ontology is not None:
            self.ontology = ontology
        elif isinstance(self.extractor, RuleBasedSkillExtractor):
            self.ontology = self.extractor.ontology
        else:
            self.ontology = load_skill_ontology()

    async def extract_stale_jobs(self, *, limit: int = 100) -> SkillExtractionResult:
        if limit < 1:
            raise ValueError("limit must be at least 1")

        escalations_before = int(getattr(self.extractor, "llm_escalations", 0) or 0)
        errors_before = int(getattr(self.extractor, "llm_errors", 0) or 0)
        processed = mentions_written = 0
        async with self._session_factory() as session, session.begin():
            skills = {skill.slug: skill for skill in await session.scalars(select(Skill))}
            expected_slugs = {
                definition.slug for definition in self.ontology.ontology.skills
            }
            missing = expected_slugs.difference(skills)
            if missing:
                raise RuntimeError("skill ontology is not seeded; run `careeros seed-skills` first")

            jobs = list(
                await session.scalars(
                    select(Job)
                    .where(
                        Job.status == JobStatus.ACTIVE,
                        or_(
                            Job.skills_extracted_from_hash.is_(None),
                            Job.skills_extracted_from_hash != Job.content_hash,
                            Job.skills_extractor_version.is_(None),
                            Job.skills_extractor_version != self.extractor.version,
                        ),
                    )
                    .order_by(Job.last_seen_at.desc())
                    .limit(limit)
                )
            )

            for job in jobs:
                await session.execute(delete(JobSkill).where(JobSkill.job_id == job.id))
                mentions = self.extractor.extract(job.description_text)
                for mention in mentions:
                    skill_row = skills.get(mention.skill_slug)
                    if skill_row is None:
                        continue
                    session.add(
                        JobSkill(
                            job_id=job.id,
                            skill_id=skill_row.id,
                            requirement=mention.requirement,
                            evidence_text=mention.evidence_text,
                            confidence=mention.confidence,
                            extraction_method=self.extractor.method,
                            extractor_version=self.extractor.version,
                        )
                    )
                job.skills_extracted_from_hash = job.content_hash
                job.skills_extractor_version = self.extractor.version
                processed += 1
                mentions_written += len(mentions)

        escalations_after = int(getattr(self.extractor, "llm_escalations", 0) or 0)
        errors_after = int(getattr(self.extractor, "llm_errors", 0) or 0)
        return SkillExtractionResult(
            extractor_version=self.extractor.version,
            jobs_processed=processed,
            mentions_written=mentions_written,
            llm_escalations=max(0, escalations_after - escalations_before),
            llm_errors=max(0, errors_after - errors_before),
        )
