from careeros.models.skill import RequirementLevel
from careeros.services.skill_extraction import RuleBasedSkillExtractor


def test_extracts_skills_with_evidence_and_requirement_levels() -> None:
    text = """Requirements
Strong Python and FastAPI experience is required.
Nice to have: Docker or Kubernetes.
We use PostgreSQL in production.
"""

    mentions = {item.skill_slug: item for item in RuleBasedSkillExtractor().extract(text)}

    assert mentions["python"].requirement == RequirementLevel.REQUIRED
    assert mentions["fastapi"].requirement == RequirementLevel.REQUIRED
    assert mentions["docker"].requirement == RequirementLevel.PREFERRED
    assert mentions["kubernetes"].requirement == RequirementLevel.PREFERRED
    assert mentions["postgresql"].requirement == RequirementLevel.REQUIRED
    assert mentions["python"].evidence_text == ("Strong Python and FastAPI experience is required.")


def test_prefers_stronger_evidence_for_repeated_skill() -> None:
    text = "Python powers our services.\nYou must have strong Python experience."

    mentions = RuleBasedSkillExtractor().extract(text)

    assert len(mentions) == 1
    assert mentions[0].requirement == RequirementLevel.REQUIRED
    assert mentions[0].evidence_text == "You must have strong Python experience."


def test_does_not_match_alias_inside_another_word_or_plain_next() -> None:
    text = "We will discuss next steps while modernizing our JavaScript application."

    slugs = {item.skill_slug for item in RuleBasedSkillExtractor().extract(text)}

    assert "nextjs" not in slugs
    assert "javascript" in slugs


def test_requirement_cues_are_scoped_to_the_matching_clause() -> None:
    mentions = {
        item.skill_slug: item
        for item in RuleBasedSkillExtractor().extract(
            "Python experience is required; Docker experience is preferred."
        )
    }

    assert mentions["python"].requirement == RequirementLevel.REQUIRED
    assert mentions["docker"].requirement == RequirementLevel.PREFERRED


def test_inherits_and_resets_requirement_section_context() -> None:
    text = """Responsibilities:
Build services with Python.
Required qualifications:
FastAPI
Preferred qualifications:
Docker
Benefits:
Kubernetes learning budget.
"""

    mentions = {item.skill_slug: item for item in RuleBasedSkillExtractor().extract(text)}

    assert mentions["python"].requirement == RequirementLevel.MENTIONED
    assert mentions["fastapi"].requirement == RequirementLevel.REQUIRED
    assert mentions["docker"].requirement == RequirementLevel.PREFERRED
    assert mentions["kubernetes"].requirement == RequirementLevel.MENTIONED


def test_case_sensitive_terms_avoid_english_false_positives() -> None:
    negative_text = (
        "Go-to-market leaders partner with the rest of the team for swift execution "
        "to spark growth at the helm without going off the rails so users express ideas."
    )
    assert RuleBasedSkillExtractor().extract(negative_text) == []

    positive_text = (
        "Build services in Go, Python, and Rust, plus REST APIs, Swift, Apache Spark, and C/C++."
    )
    slugs = {item.skill_slug for item in RuleBasedSkillExtractor().extract(positive_text)}
    assert slugs == {"golang", "python", "rust", "rest-api", "swift", "apache-spark", "cpp"}


def test_negated_requirements_and_markdown_headings() -> None:
    text = """### What you'll bring
Python
No prior Kubernetes experience is required.
**Nice to haves**
Docker
### What we offer
Learning budget for Rust.
"""
    mentions = {item.skill_slug: item for item in RuleBasedSkillExtractor().extract(text)}

    assert mentions["python"].requirement == RequirementLevel.REQUIRED
    assert mentions["kubernetes"].requirement == RequirementLevel.MENTIONED
    assert mentions["docker"].requirement == RequirementLevel.PREFERRED
    assert mentions["rust"].requirement == RequirementLevel.MENTIONED
