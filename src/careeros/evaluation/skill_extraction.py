from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from careeros.models.skill import RequirementLevel
from careeros.services.skill_extraction import SkillExtractor


class ExpectedSkill(BaseModel):
    model_config = ConfigDict(frozen=True)

    skill_slug: str
    requirement: RequirementLevel


class GoldenExample(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    text: str
    expected: tuple[ExpectedSkill, ...]


@dataclass(frozen=True)
class EvaluationIssue:
    example_id: str
    false_positives: tuple[str, ...]
    false_negatives: tuple[str, ...]
    requirement_mismatches: tuple[str, ...]


@dataclass(frozen=True)
class SkillExtractionReport:
    extractor_version: str
    examples: int
    expected_mentions: int
    predicted_mentions: int
    true_positives: int
    false_positive_count: int
    false_negative_count: int
    requirement_mismatch_count: int
    precision: float
    recall: float
    f1: float
    requirement_accuracy: float
    exact_match_accuracy: float
    elapsed_ms: float
    issues: tuple[EvaluationIssue, ...]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class ExtractorComparison:
    baseline_version: str
    candidate_version: str
    precision_delta: float
    recall_delta: float
    f1_delta: float
    requirement_accuracy_delta: float
    exact_match_delta: float
    elapsed_ms_delta: float

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def load_golden_examples(path: Path | None = None) -> tuple[GoldenExample, ...]:
    if path is None:
        dataset_path = files("careeros.evaluation.data").joinpath("skill_extraction.json")
        payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))
    return tuple(GoldenExample.model_validate(item) for item in payload)


def evaluate_skill_extractor(
    extractor: SkillExtractor,
    examples: tuple[GoldenExample, ...],
) -> SkillExtractionReport:
    expected_total = predicted_total = true_positives = 0
    false_positive_count = false_negative_count = requirement_mismatch_count = 0
    correct_requirements = exact_matches = 0
    issues: list[EvaluationIssue] = []

    started = time.perf_counter()
    for example in examples:
        expected = {item.skill_slug: item.requirement for item in example.expected}
        predicted = {item.skill_slug: item.requirement for item in extractor.extract(example.text)}
        expected_slugs = set(expected)
        predicted_slugs = set(predicted)
        matched = expected_slugs & predicted_slugs
        false_positives = tuple(sorted(predicted_slugs - expected_slugs))
        false_negatives = tuple(sorted(expected_slugs - predicted_slugs))
        mismatches = tuple(
            sorted(
                f"{slug}: expected={expected[slug].value}, predicted={predicted[slug].value}"
                for slug in matched
                if expected[slug] != predicted[slug]
            )
        )

        expected_total += len(expected_slugs)
        predicted_total += len(predicted_slugs)
        true_positives += len(matched)
        false_positive_count += len(false_positives)
        false_negative_count += len(false_negatives)
        requirement_mismatch_count += len(mismatches)
        correct_requirements += sum(expected[slug] == predicted[slug] for slug in matched)
        if expected == predicted:
            exact_matches += 1
        if false_positives or false_negatives or mismatches:
            issues.append(
                EvaluationIssue(
                    example_id=example.id,
                    false_positives=false_positives,
                    false_negatives=false_negatives,
                    requirement_mismatches=mismatches,
                )
            )
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)

    precision = _safe_divide(true_positives, predicted_total)
    recall = _safe_divide(true_positives, expected_total)
    return SkillExtractionReport(
        extractor_version=extractor.version,
        examples=len(examples),
        expected_mentions=expected_total,
        predicted_mentions=predicted_total,
        true_positives=true_positives,
        false_positive_count=false_positive_count,
        false_negative_count=false_negative_count,
        requirement_mismatch_count=requirement_mismatch_count,
        precision=precision,
        recall=recall,
        f1=_safe_divide(2 * precision * recall, precision + recall),
        requirement_accuracy=_safe_divide(correct_requirements, true_positives),
        exact_match_accuracy=_safe_divide(exact_matches, len(examples)),
        elapsed_ms=elapsed_ms,
        issues=tuple(issues),
    )


def compare_reports(
    baseline: SkillExtractionReport, candidate: SkillExtractionReport
) -> ExtractorComparison:
    return ExtractorComparison(
        baseline_version=baseline.extractor_version,
        candidate_version=candidate.extractor_version,
        precision_delta=candidate.precision - baseline.precision,
        recall_delta=candidate.recall - baseline.recall,
        f1_delta=candidate.f1 - baseline.f1,
        requirement_accuracy_delta=(
            candidate.requirement_accuracy - baseline.requirement_accuracy
        ),
        exact_match_delta=candidate.exact_match_accuracy - baseline.exact_match_accuracy,
        elapsed_ms_delta=round(candidate.elapsed_ms - baseline.elapsed_ms, 3),
    )


def _safe_divide(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0
