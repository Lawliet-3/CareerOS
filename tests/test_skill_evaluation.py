from careeros.evaluation.skill_extraction import (
    compare_reports,
    evaluate_skill_extractor,
    load_golden_examples,
)
from careeros.models.skill import RequirementLevel
from careeros.services.skill_extraction import ExtractedSkill, RuleBasedSkillExtractor


class _StubExtractor:
    method = "stub"
    version = "stub-v1"

    def extract(self, text: str) -> list[ExtractedSkill]:
        if "Python" in text:
            return [
                ExtractedSkill(
                    skill_slug="python",
                    skill_name="Python",
                    requirement=RequirementLevel.REQUIRED,
                    evidence_text=text,
                    matched_term="Python",
                    confidence=0.9,
                )
            ]
        return []


def test_packaged_skill_extraction_baseline() -> None:
    examples = load_golden_examples()
    report = evaluate_skill_extractor(RuleBasedSkillExtractor(), examples)

    assert len(examples) >= 50
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.f1 == 1.0
    assert report.requirement_accuracy == 1.0
    assert report.exact_match_accuracy == 1.0
    assert report.false_positive_count == 0
    assert report.false_negative_count == 0
    assert report.requirement_mismatch_count == 0
    assert report.elapsed_ms >= 0.0
    assert report.issues == ()


def test_compare_reports_computes_deltas_for_candidate_extractor() -> None:
    examples = load_golden_examples()
    baseline = evaluate_skill_extractor(RuleBasedSkillExtractor(), examples)
    candidate = evaluate_skill_extractor(_StubExtractor(), examples)

    comparison = compare_reports(baseline, candidate)

    assert comparison.baseline_version == baseline.extractor_version
    assert comparison.candidate_version == "stub-v1"
    assert comparison.f1_delta < 0.0
    assert comparison.recall_delta < 0.0
