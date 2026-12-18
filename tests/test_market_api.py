from collections.abc import AsyncIterator

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.db.session import get_session
from careeros.ingestion.service import IngestionService
from careeros.main import create_app
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from tests.helpers import SequenceCollector, make_database, make_job


async def test_job_and_skill_stat_endpoints() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    await IngestionService(session_factory).ingest(
        SequenceCollector(
            [
                make_job("1", description="Strong Python and FastAPI experience required"),
                make_job("2", description="Python required; Docker is preferred"),
            ]
        )
    )
    await JobSkillService(session_factory).extract_stale_jobs()

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        jobs_response = await client.get("/v1/jobs")
        assert jobs_response.status_code == 200
        jobs = jobs_response.json()
        assert len(jobs) == 2

        detail_response = await client.get(f"/v1/jobs/{jobs[0]['id']}")
        stats_response = await client.get("/v1/skills/stats")
        missing_response = await client.get("/v1/jobs/00000000-0000-0000-0000-000000000000")

    assert {skill["slug"] for skill in jobs[0]["skills"]}.issubset({"python", "fastapi", "docker"})

    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["id"] == jobs[0]["id"]
    assert bool(detail["description_text"])

    assert stats_response.status_code == 200
    stats = {item["slug"]: item for item in stats_response.json()}
    assert stats["python"]["job_count"] == 2
    assert stats["python"]["frequency"] == 1.0
    assert missing_response.status_code == 404
    await engine.dispose()
