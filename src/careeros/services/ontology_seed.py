from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from careeros.db.models import Skill, SkillAlias
from careeros.services.skill_ontology import load_skill_ontology, normalize_skill_term


@dataclass(frozen=True)
class OntologySeedResult:
    version: str
    skills_created: int
    skills_updated: int
    aliases_written: int


async def seed_skill_ontology(
    session_factory: async_sessionmaker[AsyncSession],
) -> OntologySeedResult:
    ontology = load_skill_ontology().ontology
    created = updated = aliases_written = 0

    async with session_factory() as session, session.begin():
        for definition in ontology.skills:
            skill = await session.scalar(select(Skill).where(Skill.slug == definition.slug))
            if skill is None:
                skill = Skill(
                    slug=definition.slug,
                    name=definition.name,
                    category=definition.category,
                    description=definition.description,
                    ontology_version=ontology.version,
                )
                session.add(skill)
                await session.flush()
                created += 1
            else:
                skill.name = definition.name
                skill.category = definition.category
                skill.description = definition.description
                skill.ontology_version = ontology.version
                updated += 1

            await session.execute(delete(SkillAlias).where(SkillAlias.skill_id == skill.id))
            terms = dict.fromkeys((definition.name, definition.slug, *definition.aliases))
            normalized_terms: set[str] = set()
            for term in terms:
                normalized = normalize_skill_term(term)
                if normalized in normalized_terms:
                    continue
                normalized_terms.add(normalized)
                session.add(
                    SkillAlias(
                        skill_id=skill.id,
                        alias=term,
                        normalized_alias=normalized,
                    )
                )
                aliases_written += 1

    return OntologySeedResult(
        version=ontology.version,
        skills_created=created,
        skills_updated=updated,
        aliases_written=aliases_written,
    )
