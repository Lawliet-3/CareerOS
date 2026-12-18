import json

import httpx
import pytest
import respx

from careeros.evaluation.sampling import sample_eval_jobs
from careeros.evaluation.skill_extraction import (
    ExpectedSkill,
    GoldenExample,
    compare_reports,
    evaluate_skill_extractor,
)
from careeros.ingestion.service import IngestionService
from careeros.models.skill import RequirementLevel
from careeros.services.llm_skill_extraction import (
    HybridSkillExtractor,
    OpenAICompatibleSkillExtractor,
)
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.skill_extraction import RuleBasedSkillExtractor
from tests.helpers import SequenceCollector, make_database, make_job


@respx.mock
def test_openai_compatible_extractor_filters_hallucinations_and_clamps_confidence() -> None:
    route = respx.post("https://llm.example/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "skills": [
                                        {
                                            "skill_slug": "python",
                                            "requirement": "required",
                                            "evidence_text": "Strong Python required.",
                                            "confidence": 1.4,
                                        },
                                        {
                                            "skill_slug": "postgres",
                                            "requirement": "preferred",
                                            "evidence_text": "Postgres is helpful.",
                                            "confidence": 0.75,
                                        },
                                        {
                                            "skill_slug": "hallucinated_magic_tool",
                                            "requirement": "required",
                                            "evidence_text": "Magic",
                                            "confidence": 0.99,
                                        },
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )
    )

    with httpx.Client() as client:
        extractor = OpenAICompatibleSkillExtractor(
            base_url="https://llm.example/v1",
            api_key="test-key",
            model="gpt-4o-mini",
            client=client,
        )
        mentions = extractor.extract("We use Python and Postgres.")

    assert route.called
    by_slug = {item.skill_slug: item for item in mentions}
    assert set(by_slug) == {"python", "postgresql"}
    assert by_slug["python"].requirement == RequirementLevel.REQUIRED
    assert by_slug["python"].confidence == 1.0
    assert by_slug["postgresql"].requirement == RequirementLevel.PREFERRED


@respx.mock
def test_hybrid_extractor_escalates_only_when_needed_and_improves_comparison() -> None:
    route = respx.post("https://llm.example/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "skills": [
                                        {
                                            "skill_slug": "llm",
                                            "requirement": "required",
                                            "evidence_text": "Production agentic workflows.",
                                            "confidence": 0.92,
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )
    )

    with httpx.Client() as client:
        llm_extractor = OpenAICompatibleSkillExtractor(
            base_url="https://llm.example/v1",
            api_key="test-key",
            model="gpt-4o-mini",
            client=client,
        )
        hybrid = HybridSkillExtractor(
            rule_extractor=RuleBasedSkillExtractor(),
            llm_extractor=llm_extractor,
            min_rule_mentions=1,
        )

        rich_mentions = hybrid.extract("Required qualifications: Python and FastAPI.")
        assert {item.skill_slug for item in rich_mentions} == {"python", "fastapi"}
        assert hybrid.calls_total == 1
        assert hybrid.llm_escalations == 0

        sparse_example = GoldenExample(
            id="sparse-1",
            text="Build production agentic workflows for enterprise copilots.",
            expected=(
                ExpectedSkill(
                    skill_slug="large-language-models",
                    requirement=RequirementLevel.REQUIRED,
                ),
            ),
        )
        baseline_report = evaluate_skill_extractor(RuleBasedSkillExtractor(), (sparse_example,))
        hybrid_report = evaluate_skill_extractor(hybrid, (sparse_example,))

    assert route.call_count == 1
    assert hybrid.calls_total == 2
    assert hybrid.llm_escalations == 1
    assert baseline_report.f1 == 0.0
    assert hybrid_report.f1 == 1.0
    comparison = compare_reports(baseline_report, hybrid_report)
    assert comparison.f1_delta == 1.0


@pytest.mark.asyncio
async def test_sample_eval_jobs_balances_across_company_and_role_family() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    service = IngestionService(session_factory)

    stripe_backend_1 = make_job(
        "s-b-1", description="Required: Python and PostgreSQL."
    ).model_copy(update={"title": "Backend Engineer I", "company_name": "Stripe"})
    stripe_backend_2 = make_job(
        "s-b-2", description="Required: Go and Docker."
    ).model_copy(update={"title": "Backend Engineer II", "company_name": "Stripe"})
    stripe_frontend = make_job(
        "s-f-1", description="Required: TypeScript and React."
    ).model_copy(update={"title": "Frontend Engineer", "company_name": "Stripe"})
    anthropic_ai = make_job(
        "a-m-1", description="Required: Python, PyTorch, and LLM evaluation."
    ).model_copy(update={"title": "AI Engineer", "company_name": "Anthropic"})

    await service.ingest(
        SequenceCollector([stripe_backend_1, stripe_backend_2, stripe_frontend, anthropic_ai])
    )

    balanced = await sample_eval_jobs(session_factory, limit=3, include_predictions=True)
    assert len(balanced) == 3
    # Round-robin picks one job per (company_id, role_family) bucket first
    distinct_pairs = {
        (item["metadata"]["company_name"], item["metadata"]["role_family"])  # type: ignore[index]
        for item in balanced
    }
    assert len(distinct_pairs) == 3
    assert any(item["expected"] for item in balanced)

    unannotated = await sample_eval_jobs(session_factory, limit=2, include_predictions=False)
    assert len(unannotated) == 2
    assert all(item["expected"] == [] for item in unannotated)
    await engine.dispose()
