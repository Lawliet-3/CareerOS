from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from careeros.config import get_settings
from careeros.db.session import get_session
from careeros.ingestion.registry import build_collector
from careeros.ingestion.service import IngestionService
from careeros.ingestion.smartrecruiters import SMARTRECRUITERS_API_ROOT, SmartRecruitersCollector
from careeros.ingestion.workable import WORKABLE_API_ROOT, WorkableCollector
from careeros.main import create_app
from careeros.models.job import CollectedJob, SalaryInterval
from careeros.models.skill import RequirementLevel
from careeros.services.currency import convert_currency
from careeros.services.deduplication import compute_canonical_fingerprint
from careeros.services.job_normalization import JobNormalizationService
from careeros.services.job_skill_service import JobSkillService
from careeros.services.llm_skill_extraction import HybridSkillExtractor
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.skill_extraction import ExtractedSkill, RuleBasedSkillExtractor
from tests.helpers import SequenceCollector, make_database, make_job


@pytest.mark.asyncio
@respx.mock
async def test_smartrecruiters_and_workable_collectors_normalize_and_cache() -> None:
    sr_route = respx.get(
        f"{SMARTRECRUITERS_API_ROOT}/Wise/postings",
        params={"limit": "100", "offset": "0"},
    ).mock(
        return_value=httpx.Response(
            200,
            headers={"ETag": '"sr-v1"'},
            json={
                "totalFound": 1,
                "content": [
                    {
                        "id": "sr-101",
                        "name": "Senior Platform Engineer",
                        "company": {"name": "Wise"},
                        "location": {"city": "Singapore", "country": "SG", "remote": True},
                        "postingUrl": "https://jobs.smartrecruiters.com/Wise/sr-101",
                        "releasedDate": "2026-10-05T09:00:00Z",
                        "jobAd": {
                            "sections": {
                                "jobDescription": {
                                    "title": "Requirements",
                                    "text": "<p>Python, Docker, and Kubernetes required.</p>",
                                }
                            }
                        },
                    }
                ],
            },
        )
    )
    wk_route = respx.get(f"{WORKABLE_API_ROOT}/canonical", params={"details": "true"}).mock(
        return_value=httpx.Response(
            200,
            headers={"ETag": '"wk-v1"'},
            json={
                "name": "Canonical",
                "jobs": [
                    {
                        "shortcode": "WK-900",
                        "title": "Staff Backend Engineer",
                        "city": "London",
                        "country": "United Kingdom",
                        "telecommuting": True,
                        "url": "https://apply.workable.com/canonical/j/WK-900/",
                        "published_on": "2026-10-06",
                        "description": "<p>Build distributed Linux & Python services.</p>",
                        "requirements": "<p>PostgreSQL and Go required.</p>",
                    }
                ],
            },
        )
    )

    sr = build_collector("smartrecruiters", "Wise", company_name="Wise")
    wk = build_collector("workable", "canonical")
    assert isinstance(sr, SmartRecruitersCollector)
    assert isinstance(wk, WorkableCollector)

    sr_jobs = [job async for job in sr.collect()]
    wk_jobs = [job async for job in wk.collect()]

    assert sr_route.called and wk_route.called
    assert len(sr_jobs) == 1
    assert sr_jobs[0].external_id == "sr-101"
    assert sr_jobs[0].location_text == "Singapore, SG (Remote)"
    assert "Kubernetes required" in sr_jobs[0].description_text
    assert sr.response_etag == '"sr-v1"'

    assert len(wk_jobs) == 1
    assert wk_jobs[0].company_name == "Canonical"
    assert wk_jobs[0].location_text == "London, United Kingdom (Remote)"
    assert "PostgreSQL and Go required" in wk_jobs[0].description_text
    assert wk.response_etag == '"wk-v1"'


def test_canonical_fingerprint_and_currency_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    fp1 = compute_canonical_fingerprint("Stripe, Inc.", "Senior Backend Engineer", "Remote - US")
    fp2 = compute_canonical_fingerprint("Stripe Inc", "Senior Backend Engineer!", "US (Remote)")
    fp3 = compute_canonical_fingerprint("Stripe", "Staff Backend Engineer", "Remote")
    assert fp1 == fp2
    assert fp1 != fp3

    assert convert_currency(100_000, "USD", "USD") == 100_000
    assert convert_currency(100_000, "EUR", "USD") == 108_000
    assert convert_currency(100_000, "XYZ", "USD") is None

    monkeypatch.setenv("CAREEROS_FX_RATES_JSON", '{"THB": 0.03}')
    get_settings.cache_clear()
    try:
        assert convert_currency(1_000_000, "THB", "USD") == 30_000
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_cross_source_deduplication_and_multicurrency_compensation() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)

    dup_greenhouse = make_job(
        "gh-1",
        description="Required: Python and FastAPI. Salary: $200,000 - $220,000 per year.",
    ).model_copy(
        update={
            "source_type": "greenhouse",
            "source_key": "stripe",
            "company_name": "Stripe",
            "title": "Senior Backend Engineer",
            "location_text": "Remote - US",
        }
    )
    dup_lever = CollectedJob(
        source_type="lever",
        source_key="stripe-alt",
        external_id="lv-1",
        company_name="Stripe",
        title="Senior Backend Engineer",
        location_text="US (Remote)",
        description_text="Required: Python and PostgreSQL. Salary: €100,000 - €120,000 per year.",
        application_url="https://jobs.lever.co/stripe/lv-1",  # type: ignore[arg-type]
        raw_payload={"id": "lv-1"},
    )
    distinct_job = make_job(
        "gh-2",
        description="Required: Go and Docker. Salary: $180,000 - $200,000 per year.",
    ).model_copy(
        update={
            "source_type": "greenhouse",
            "source_key": "stripe",
            "company_name": "Stripe",
            "title": "Platform Engineer",
            "location_text": "San Francisco, CA",
        }
    )

    await ingestion.ingest(
        SequenceCollector(
            [dup_greenhouse, distinct_job],
            source_type="greenhouse",
            source_key="stripe",
        )
    )
    await ingestion.ingest(
        SequenceCollector([dup_lever], source_type="lever", source_key="stripe-alt")
    )
    await JobSkillService(session_factory).extract_stale_jobs()

    # Also verify normalize_jobs backfills canonical_fingerprint when None
    norm_res = await JobNormalizationService(session_factory).normalize_jobs(only_unknown=False)
    assert norm_res.jobs_scanned == 3

    async def override_session() -> AsyncIterator[object]:
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        all_resp = await client.get("/v1/jobs")
        dedup_resp = await client.get("/v1/jobs", params={"deduplicate": "true"})
        usd_only = await client.get("/v1/skills/compensation", params={"currency": "USD"})
        usd_norm = await client.get(
            "/v1/skills/compensation",
            params={"currency": "USD", "normalize_currency": "true"},
        )

    assert all_resp.status_code == 200
    assert all_resp.headers["X-Total-Count"] == "3"
    assert len(all_resp.json()) == 3

    assert dedup_resp.status_code == 200
    assert dedup_resp.headers["X-Total-Count"] == "2"
    assert len(dedup_resp.json()) == 2

    usd_only_map = {item["slug"]: item for item in usd_only.json()}
    usd_norm_map = {item["slug"]: item for item in usd_norm.json()}
    assert usd_only_map["python"]["job_count"] == 1
    assert usd_norm_map["python"]["job_count"] == 2
    assert "postgresql" not in usd_only_map
    assert usd_norm_map["postgresql"]["median_min"] == 108_000
    assert usd_norm_map["postgresql"]["median_max"] == 129_600
    assert usd_norm_map["postgresql"]["interval"] == SalaryInterval.YEARLY.value
    await engine.dispose()


@pytest.mark.asyncio
async def test_guarded_hybrid_extractor_respects_budget_and_recovers_from_errors() -> None:
    class _FlakyLlmExtractor:
        method = "llm_flaky"
        version = "flaky-v1"

        def __init__(self) -> None:
            self.calls = 0

        def extract(self, _text: str) -> list[ExtractedSkill]:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("upstream LLM timeout")
            return [
                ExtractedSkill(
                    skill_slug="large-language-models",
                    skill_name="Large Language Models (LLMs)",
                    requirement=RequirementLevel.REQUIRED,
                    evidence_text="Agentic workflows.",
                    matched_term="agentic",
                    confidence=0.9,
                )
            ]

    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)
    sparse_jobs = [
        make_job(f"sp-{idx}", description="Build enterprise AI copilot workflows.").model_copy(
            update={"title": f"AI Role {idx}"}
        )
        for idx in range(3)
    ]
    await ingestion.ingest(SequenceCollector(sparse_jobs))

    llm = _FlakyLlmExtractor()
    hybrid = HybridSkillExtractor(
        rule_extractor=RuleBasedSkillExtractor(),
        llm_extractor=llm,
        min_rule_mentions=1,
        max_llm_escalations=2,
        fallback_on_error=True,
    )
    result = await JobSkillService(session_factory, extractor=hybrid).extract_stale_jobs(limit=10)

    assert result.jobs_processed == 3
    assert result.llm_escalations == 2
    assert result.llm_errors == 1
    assert hybrid.budget_skipped == 1
    assert result.mentions_written == 1
    await engine.dispose()
