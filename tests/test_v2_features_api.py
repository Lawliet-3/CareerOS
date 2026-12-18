from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.config import get_settings
from careeros.db.session import get_session
from careeros.ingestion.service import IngestionService
from careeros.main import create_app
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from tests.helpers import SequenceCollector, make_database, make_job


@pytest.mark.asyncio
async def test_v2_endpoints_resume_readiness_transitions_compensation_and_fts() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)

    backend_job = make_job(
        "be-1",
        description=(
            "Required qualifications:\nPython\nFastAPI\nPostgreSQL\n"
            "Compensation: $180k - $220k per year."
        ),
    ).model_copy(
        update={
            "title": "Senior Backend Engineer",
            "company_name": "Anthropic",
            "location_text": "San Francisco, CA (Hybrid)",
        }
    )
    ai_job = make_job(
        "ai-1",
        description=(
            "Required qualifications:\nPython\nPyTorch\nRAG\n"
            "Preferred qualifications:\nDocker\n"
            "Salary: $220,000 - $260,000 annually."
        ),
    ).model_copy(
        update={
            "title": "Staff AI Engineer",
            "company_name": "Anthropic",
            "location_text": "Remote (US)",
        }
    )
    closed_job = make_job(
        "closed-1",
        description="Required: Kubernetes ($300k - $350k per year).",
    ).model_copy(update={"title": "Legacy Platform Engineer", "company_name": "Anthropic"})

    await ingestion.ingest(SequenceCollector([backend_job, ai_job, closed_job]))
    await ingestion.ingest(SequenceCollector([backend_job, ai_job]))
    await JobSkillService(session_factory).extract_stale_jobs()

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resume_resp = await client.post(
            "/v1/readiness/from-text",
            json={
                "resume_text": "Built scalable APIs using Python and FastAPI.",
                "extra_skills": ["Docker"],
                "query": "Engineer",
            },
            headers={"X-Request-ID": "req-resume-123"},
        )
        transitions_resp = await client.post(
            "/v1/transitions",
            json={
                "source": {"role_family": "backend"},
                "target": {"role_family": "ai_ml"},
                "limit": 20,
            },
        )
        comp_resp = await client.get("/v1/skills/compensation", params={"currency": "USD"})
        jobs_resp = await client.get("/v1/jobs", params={"query": "PyTorch"})

    assert resume_resp.status_code == 200
    assert resume_resp.headers["X-Request-ID"] == "req-resume-123"
    resume_payload = resume_resp.json()
    extracted_slugs = {item["slug"] for item in resume_payload["extracted_from_text"]}
    assert {"python", "fastapi"} <= extracted_slugs
    matched_slugs = {item["slug"] for item in resume_payload["matched_user_skills"]}
    assert {"python", "fastapi", "docker"} <= matched_slugs
    assert resume_payload["readiness_score"] > 0.0

    assert transitions_resp.status_code == 200
    trans_payload = transitions_resp.json()
    assert trans_payload["source_job_count"] == 1
    assert trans_payload["target_job_count"] == 1
    assert 0.0 < trans_payload["overlap_score"] < 1.0
    assert {item["slug"] for item in trans_payload["transferable_skills"]} == {"python"}
    net_new = {item["slug"]: item for item in trans_payload["net_new_skills"]}
    assert {"pytorch", "rag", "docker"} <= set(net_new)
    assert len(net_new["pytorch"]["sample_evidence"]) >= 1
    assert {item["slug"] for item in trans_payload["deemphasized_skills"]} == {
        "fastapi",
        "postgresql",
    }

    assert comp_resp.status_code == 200
    comp_by_slug = {item["slug"]: item for item in comp_resp.json()}
    assert comp_by_slug["python"]["job_count"] == 2
    assert comp_by_slug["python"]["median_min"] == 200_000
    assert comp_by_slug["python"]["median_max"] == 240_000
    assert comp_by_slug["python"]["median_midpoint"] == 220_000
    assert comp_by_slug["pytorch"]["median_midpoint"] == 240_000

    assert jobs_resp.status_code == 200
    jobs_payload = jobs_resp.json()
    assert len(jobs_payload) == 1
    assert jobs_payload[0]["title"] == "Staff AI Engineer"
    assert jobs_payload[0]["salary_min"] == 220_000
    assert jobs_payload[0]["salary_max"] == 260_000
    assert jobs_payload[0]["salary_currency"] == "USD"
    assert jobs_payload[0]["salary_interval"] == "yearly"
    await engine.dispose()


@pytest.mark.asyncio
async def test_cors_and_generated_request_id_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAREEROS_CORS_ALLOW_ORIGINS", "https://ui.example.com")
    get_settings.cache_clear()
    try:
        app = create_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            health_resp = await client.get("/health")
            preflight_resp = await client.options(
                "/health",
                headers={
                    "Origin": "https://ui.example.com",
                    "Access-Control-Request-Method": "GET",
                },
            )
    finally:
        get_settings.cache_clear()

    assert health_resp.status_code == 200
    assert len(health_resp.headers["X-Request-ID"]) >= 16
    assert preflight_resp.status_code == 200
    assert preflight_resp.headers["Access-Control-Allow-Origin"] == "https://ui.example.com"
