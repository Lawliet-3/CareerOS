import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from careeros.db.base import Base
from careeros.db.models import Skill, SkillAlias
from careeros.models.skill import SkillOntology
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.skill_ontology import load_skill_ontology


@pytest.mark.asyncio
async def test_seed_ontology_is_repeatable() -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    ontology = load_skill_ontology().ontology

    first = await seed_skill_ontology(session_factory)
    second = await seed_skill_ontology(session_factory)

    async with session_factory() as session:
        skill_count = await session.scalar(select(func.count()).select_from(Skill))
        alias_count = await session.scalar(select(func.count()).select_from(SkillAlias))
        postgres = await session.scalar(select(Skill).where(Skill.slug == "postgresql"))
        postgres_aliases = set(
            await session.scalars(
                select(SkillAlias.normalized_alias).where(
                    SkillAlias.skill_id == postgres.id  # type: ignore[union-attr]
                )
            )
        )

    assert first.skills_created == len(ontology.skills)
    assert second.skills_created == 0
    assert second.skills_updated == len(ontology.skills)
    assert skill_count == len(ontology.skills)
    assert alias_count == second.aliases_written
    assert "postgres" in postgres_aliases
    await engine.dispose()


@pytest.mark.asyncio
async def test_seed_ontology_handles_alias_moving_between_skills() -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    v1 = SkillOntology.model_validate(
        {
            "version": "v1",
            "skills": [
                {
                    "slug": "skill-a",
                    "name": "Skill A",
                    "category": "practice",
                    "aliases": ["shared"],
                },
                {"slug": "skill-b", "name": "Skill B", "category": "practice", "aliases": []},
            ],
        }
    )
    v2 = SkillOntology.model_validate(
        {
            "version": "v2",
            "skills": [
                {"slug": "skill-a", "name": "Skill A", "category": "practice", "aliases": []},
                {
                    "slug": "skill-b",
                    "name": "Skill B",
                    "category": "practice",
                    "aliases": ["shared"],
                },
            ],
        }
    )

    await seed_skill_ontology(session_factory, ontology=v1)
    await seed_skill_ontology(session_factory, ontology=v2)

    async with session_factory() as session:
        skill_b = await session.scalar(select(Skill).where(Skill.slug == "skill-b"))
        moved_alias = await session.scalar(
            select(SkillAlias).where(SkillAlias.normalized_alias == "shared")
        )

    assert skill_b is not None
    assert moved_alias is not None
    assert moved_alias.skill_id == skill_b.id
    await engine.dispose()
