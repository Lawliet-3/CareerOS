from careeros.evaluation.skill_extraction import (
    evaluate_skill_extractor,
    load_golden_examples,
)
from careeros.services.skill_extraction import RuleBasedSkillExtractor


def test_packaged_skill_extraction_baseline() -> None:
    examples = load_golden_examples()
    report = evaluate_skill_extractor(RuleBasedSkillExtractor(), examples)

    assert len(examples) >= 10
    assert report.precision >= 0.95
    assert report.recall >= 0.95
    assert report.f1 >= 0.95
    assert report.requirement_accuracy >= 0.75
    assert report.exact_match_accuracy >= 0.90
    assert any(issue.example_id == "section_context_challenge" for issue in report.issues)
