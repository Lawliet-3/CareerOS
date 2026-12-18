import pytest

from careeros.models.skill import SkillOntology
from careeros.services.skill_ontology import (
    SkillOntologyIndex,
    load_skill_ontology,
    normalize_skill_term,
)


@pytest.mark.parametrize(
    ("term", "expected_slug"),
    [
        ("Postgres", "postgresql"),
        ("K8s", "kubernetes"),
        ("RAG", "rag"),
        ("Next JS", "nextjs"),
        ("CI/CD", "cicd"),
        ("Golang", "golang"),
        ("C++", "cpp"),
        ("C#", "csharp"),
        ("PySpark", "apache-spark"),
        ("GraphQL", "graphql"),
    ],
)
def test_resolves_aliases(term: str, expected_slug: str) -> None:
    skill = load_skill_ontology().resolve(term)
    assert skill is not None
    assert skill.slug == expected_slug


def test_expanded_ontology_version_and_size() -> None:
    ontology = load_skill_ontology().ontology
    assert ontology.version == "2026-12-v3"
    assert len(ontology.skills) >= 70


def test_unknown_term_returns_none() -> None:
    assert load_skill_ontology().resolve("made-up-framework") is None


def test_normalization_is_case_and_separator_insensitive() -> None:
    assert normalize_skill_term("  Retrieval_Augmented/Generation ") == (
        normalize_skill_term("retrieval augmented generation")
    )


def test_rejects_cross_skill_alias_collision() -> None:
    ontology = SkillOntology.model_validate(
        {
            "version": "test",
            "skills": [
                {"slug": "first", "name": "First", "category": "practice", "aliases": ["shared"]},
                {"slug": "second", "name": "Second", "category": "practice", "aliases": ["Shared"]},
            ],
        }
    )
    with pytest.raises(ValueError, match="maps to both"):
        SkillOntologyIndex(ontology)
