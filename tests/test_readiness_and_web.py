from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.db.session import get_session
from careeros.ingestion.service import IngestionService
from careeros.main import create_app
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from tests.helpers import SequenceCollector, make_database, make_job


async def test_readiness_catalog_sources_filters_and_web_dashboard() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)

    job1 = make_job(
        "1",
        description=(
            "Required qualifications:\nPython\nFastAPI\n"
            "Preferred qualifications:\nDocker"
        ),
    ).model_copy(update={"title": "AI Platform Engineer", "company_name": "Anthropic"})
    job2 = make_job(
        "2",
        description="Strong Python and PostgreSQL experience is required.",
    ).model_copy(update={"title": "ML Systems Engineer", "company_name": "Anthropic"})
    job3_closed = make_job(
        "3",
        description="Kubernetes is required.",
    ).model_copy(update={"title": "Legacy Infrastructure Engineer", "company_name": "Anthropic"})

    await ingestion.ingest(SequenceCollector([job1, job2, job3_closed]))
    await ingestion.ingest(SequenceCollector([job1, job2]))
    await JobSkillService(session_factory).extract_stale_jobs()

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        catalog_resp = await client.get("/v1/skills")
        sources_resp = await client.get("/v1/sources")
        filtered_jobs_resp = await client.get("/v1/jobs", params={"skill": "postgres"})
        all_jobs_resp = await client.get("/v1/jobs", params={"status": "all"})
        stats_resp = await client.get(
            "/v1/skills/stats", params={"query": "Platform", "category": "framework"}
        )
        readiness_resp = await client.post(
            "/v1/readiness",
            json={"skills": ["py", "Docker", "madeup-tool"], "query": "Engineer"},
        )
        empty_readiness_resp = await client.post(
            "/v1/readiness",
            json={"skills": ["Python"], "query": "NonexistentRole"},
        )
        index_resp = await client.get("/")
        styles_resp = await client.get("/assets/styles.css")
        script_resp = await client.get("/assets/app.js")

    assert catalog_resp.status_code == 200
    catalog = catalog_resp.json()
    assert len(catalog) >= 35
    assert any(item["slug"] == "postgresql" for item in catalog)

    assert sources_resp.status_code == 200
    sources = sources_resp.json()
    assert len(sources) == 1
    assert sources[0]["active_job_count"] == 2
    assert sources[0]["last_run_status"] == "succeeded"

    assert filtered_jobs_resp.status_code == 200
    filtered_jobs = filtered_jobs_resp.json()
    assert len(filtered_jobs) == 1
    assert filtered_jobs[0]["title"] == "ML Systems Engineer"

    assert all_jobs_resp.status_code == 200
    assert len(all_jobs_resp.json()) == 3

    assert stats_resp.status_code == 200
    stats = stats_resp.json()
    assert len(stats) == 1
    assert stats[0]["slug"] == "fastapi"
    assert stats[0]["required_count"] == 1
    assert stats[0]["preferred_count"] == 0
    assert stats[0]["active_job_count"] == 1
    assert stats[0]["frequency"] == 1.0

    assert readiness_resp.status_code == 200
    readiness = readiness_resp.json()
    assert readiness["matching_job_count"] == 2
    assert readiness["extracted_job_count"] == 2
    assert readiness["readiness_score"] == pytest.approx(5.0 / 9.0)
    assert readiness["required_skill_coverage"] == pytest.approx(0.5)
    assert [item["slug"] for item in readiness["matched_user_skills"]] == ["python", "docker"]
    assert readiness["unrecognized_skills"] == ["madeup-tool"]
    assert [item["slug"] for item in readiness["missing_skills"]] == ["fastapi", "postgresql"]
    assert [item["slug"] for item in readiness["covered_skills"]] == ["python", "docker"]
    assert readiness["missing_skills"][0]["sample_evidence"][0]["job_title"] == (
        "AI Platform Engineer"
    )
    assert readiness["sample_jobs"][0]["title"] == "AI Platform Engineer"

    assert empty_readiness_resp.status_code == 200
    empty_readiness = empty_readiness_resp.json()
    assert empty_readiness["matching_job_count"] == 0
    assert empty_readiness["readiness_score"] == 0.0
    assert empty_readiness["missing_skills"] == []

    assert index_resp.status_code == 200
    assert "text/html" in index_resp.headers["content-type"]
    assert "CareerOS" in index_resp.text
    assert "/assets/app.js" in index_resp.text

    assert styles_resp.status_code == 200
    assert "text/css" in styles_resp.headers["content-type"]
    assert "--accent" in styles_resp.text

    assert script_resp.status_code == 200
    assert "javascript" in script_resp.headers["content-type"]
    assert "/v1/readiness" in script_resp.text

    await engine.dispose()
