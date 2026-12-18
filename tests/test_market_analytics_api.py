from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.db.session import get_session
from careeros.ingestion.service import IngestionService
from careeros.main import create_app
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from tests.helpers import SequenceCollector, make_database, make_job


async def test_market_analytics_cooccurrence_trends_runs_and_facets() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)
    now = datetime.now(UTC)

    ai_remote = make_job(
        "ai-1",
        description="Required qualifications:\nPython\nFastAPI\nDocker",
    ).model_copy(
        update={
            "title": "Senior AI Engineer",
            "company_name": "Anthropic",
            "location_text": "Remote - US",
            "published_at": now - timedelta(days=2),
        }
    )
    ai_hybrid = make_job(
        "ai-2",
        description="Strong Python and PostgreSQL experience is required. Nice to have: Docker.",
    ).model_copy(
        update={
            "title": "Staff AI Engineer (Hybrid)",
            "company_name": "Anthropic",
            "location_text": "San Francisco, CA",
            "published_at": now - timedelta(days=21),
        }
    )
    backend_onsite = make_job(
        "be-1",
        description="Required qualifications:\nGo\nPostgreSQL",
    ).model_copy(
        update={
            "title": "Backend Engineer",
            "company_name": "Acme Labs",
            "location_text": "Bangkok",
            "published_at": now - timedelta(days=40),
        }
    )
    old_job = make_job(
        "old-1",
        description="Strong Python and Kubernetes experience is required.",
    ).model_copy(
        update={
            "title": "Senior Backend Engineer",
            "company_name": "Acme Labs",
            "location_text": "Bangkok",
            "published_at": now - timedelta(days=130),
        }
    )

    await ingestion.ingest(SequenceCollector([ai_remote, ai_hybrid, backend_onsite, old_job]))
    await JobSkillService(session_factory).extract_stale_jobs()

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        facet_jobs_resp = await client.get(
            "/v1/jobs",
            params={
                "company": "Anthropic",
                "location": "Remote",
                "skill": "python",
                "requirement": "required",
                "work_mode": "remote",
                "seniority": "senior",
                "role_family": "ai_ml",
                "limit": 10,
            },
        )
        stats_resp = await client.get(
            "/v1/skills/stats",
            params={"role_family": "ai_ml", "company": "Anthropic"},
        )
        coocc_resp = await client.get(
            "/v1/skills/py/cooccurrence",
            params={"role_family": "ai_ml"},
        )
        missing_coocc_resp = await client.get("/v1/skills/nonexistent-skill/cooccurrence")
        weekly_trends_resp = await client.get(
            "/v1/skills/trends", params={"bucket": "week", "days": 90}
        )
        monthly_trends_resp = await client.get(
            "/v1/skills/trends", params={"bucket": "month", "days": 180, "skill": "python"}
        )
        runs_resp = await client.get(
            "/v1/ingestion-runs", params={"source_type": "test", "status": "succeeded"}
        )
        readiness_resp = await client.post(
            "/v1/readiness",
            json={
                "skills": ["Python"],
                "role_family": "ai_ml",
                "work_mode": "remote",
                "seniority": "senior",
            },
        )

    assert facet_jobs_resp.status_code == 200
    assert facet_jobs_resp.headers["X-Total-Count"] == "1"
    facet_jobs = facet_jobs_resp.json()
    assert len(facet_jobs) == 1
    assert facet_jobs[0]["title"] == "Senior AI Engineer"
    assert facet_jobs[0]["work_mode"] == "remote"
    assert facet_jobs[0]["seniority"] == "senior"
    assert facet_jobs[0]["role_family"] == "ai_ml"

    assert stats_resp.status_code == 200
    stats = {item["slug"]: item for item in stats_resp.json()}
    assert stats["python"]["job_count"] == 2
    assert stats["python"]["active_job_count"] == 2
    assert stats["docker"]["job_count"] == 2

    assert coocc_resp.status_code == 200
    coocc = coocc_resp.json()
    assert coocc["base_skill"]["slug"] == "python"
    assert coocc["base_job_count"] == 2
    related = {item["slug"]: item for item in coocc["related_skills"]}
    assert related["docker"]["cooccurrence_count"] == 2
    assert related["docker"]["conditional_probability"] == pytest.approx(1.0)
    assert related["docker"]["required_together_count"] == 1
    assert related["fastapi"]["required_together_count"] == 1

    assert missing_coocc_resp.status_code == 404

    assert weekly_trends_resp.status_code == 200
    weekly = weekly_trends_resp.json()
    assert weekly["bucket"] == "week"
    assert len(weekly["buckets"]) >= 2
    assert sum(b["total_jobs"] for b in weekly["buckets"]) == 3

    assert monthly_trends_resp.status_code == 200
    monthly = monthly_trends_resp.json()
    assert monthly["bucket"] == "month"
    assert sum(b["total_jobs"] for b in monthly["buckets"]) == 4
    assert len(monthly["series"]) == 1
    assert monthly["series"][0]["slug"] == "python"
    assert monthly["series"][0]["total_mentions"] == 3

    assert runs_resp.status_code == 200
    assert runs_resp.headers["X-Total-Count"] == "1"
    runs = runs_resp.json()
    assert len(runs) == 1
    assert runs[0]["jobs_created"] == 4
    assert runs[0]["status"] == "succeeded"

    assert readiness_resp.status_code == 200
    readiness = readiness_resp.json()
    assert readiness["matching_job_count"] == 1
    assert {item["slug"] for item in readiness["missing_skills"]} == {"fastapi", "docker"}

    await engine.dispose()
