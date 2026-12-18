from dataclasses import dataclass

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from careeros.db.models import Skill, SkillAlias
from careeros.models.skill import SkillOntology
from careeros.services.skill_ontology import load_skill_ontology, normalize_skill_term


@dataclass(frozen=True)
class OntologySeedResult:
    version: str
    skills_created: int
    skills_updated: int
    aliases_written: int


async def seed_skill_ontology(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    ontology: SkillOntology | None = None,
) -> OntologySeedResult:
    resolved = ontology or load_skill_ontology().ontology
    created = updated = aliases_written = 0

    async with session_factory() as session, session.begin():
        existing_skills = {
            skill.slug: skill for skill in await session.scalars(select(Skill))
        }
        skill_by_slug: dict[str, Skill] = {}
        new_skills: list[Skill] = []

        for definition in resolved.skills:
            skill = existing_skills.get(definition.slug)
            if skill is None:
                skill = Skill(
                    slug=definition.slug,
                    name=definition.name,
                    category=definition.category,
                    description=definition.description,
                    ontology_version=resolved.version,
                )
                session.add(skill)
                new_skills.append(skill)
                created += 1
            else:
                skill.name = definition.name
                skill.category = definition.category
                skill.description = definition.description
                skill.ontology_version = resolved.version
                updated += 1
            skill_by_slug[definition.slug] = skill

        if new_skills:
            await session.flush()

        all_skill_ids = [skill.id for skill in skill_by_slug.values()]
        all_normalized_aliases = {
            normalized
            for definition in resolved.skills
            for term in (definition.name, definition.slug, *definition.aliases)
            if (normalized := normalize_skill_term(term))
        }
        if all_skill_ids and all_normalized_aliases:
            await session.execute(
                delete(SkillAlias).where(
                    or_(
                        SkillAlias.skill_id.in_(all_skill_ids),
                        SkillAlias.normalized_alias.in_(all_normalized_aliases),
                    )
                )
            )
        elif all_skill_ids:
            await session.execute(delete(SkillAlias).where(SkillAlias.skill_id.in_(all_skill_ids)))
        elif all_normalized_aliases:
            await session.execute(
                delete(SkillAlias).where(SkillAlias.normalized_alias.in_(all_normalized_aliases))
            )

        seen_normalized: set[str] = set()
        for definition in resolved.skills:
            skill = skill_by_slug[definition.slug]
            terms = dict.fromkeys((definition.name, definition.slug, *definition.aliases))
            for term in terms:
                normalized = normalize_skill_term(term)
                if not normalized or normalized in seen_normalized:
                    continue
                seen_normalized.add(normalized)
                session.add(
                    SkillAlias(
                        skill_id=skill.id,
                        alias=term,
                        normalized_alias=normalized,
                    )
                )
                aliases_written += 1

    return OntologySeedResult(
        version=resolved.version,
        skills_created=created,
        skills_updated=updated,
        aliases_written=aliases_written,
    )
