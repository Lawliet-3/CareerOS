from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from careeros.api.routes import get_collector_factory
from careeros.config import get_settings
from careeros.db.models import Job, JobSource, JobStatus
from careeros.db.session import get_session, get_sync_session_factory
from careeros.ingestion.base import JobCollector
from careeros.ingestion.greenhouse import GREENHOUSE_API_ROOT
from careeros.ingestion.scheduler import run_sync_loop
from careeros.ingestion.sync import SourceSpec, SourceSyncService
from careeros.main import create_app
from careeros.models.job import CollectedJob
from careeros.services.ontology_seed import seed_skill_ontology
from tests.helpers import make_database, make_job


@pytest.mark.asyncio
@respx.mock
async def test_source_sync_persists_and_reuses_http_cache_headers() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)

    route = respx.get(f"{GREENHOUSE_API_ROOT}/acme/jobs", params={"content": "true"}).mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"ETag": '"etag-v1"', "Last-Modified": "Wed, 01 Oct 2026 00:00:00 GMT"},
                json={
                    "jobs": [
                        {
                            "id": 1,
                            "title": "Backend Engineer",
                            "location": {"name": "Remote"},
                            "content": "Required: Python and PostgreSQL.",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                            "updated_at": "2026-10-01T00:00:00Z",
                        },
                        {
                            "id": 2,
                            "title": "Platform Engineer",
                            "location": {"name": "San Francisco, CA"},
                            "content": "Required: Docker and Kubernetes.",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
                            "updated_at": "2026-10-01T01:00:00Z",
                        },
                    ]
                },
            ),
            httpx.Response(
                304,
                headers={"ETag": '"etag-v2"', "Last-Modified": "Thu, 02 Oct 2026 00:00:00 GMT"},
            ),
        ]
    )

    sync_service = SourceSyncService(session_factory)
    first_summary = await sync_service.sync_sources(
        [SourceSpec(source_type="greenhouse", source_key="acme", company_name="Acme Co")],
        delay_seconds=0.0,
    )
    assert first_summary.sources_succeeded == 1

    async with session_factory() as session:
        source = await session.scalar(select(JobSource))
        assert source is not None
        assert source.last_etag == '"etag-v1"'
        assert source.last_modified_header == "Wed, 01 Oct 2026 00:00:00 GMT"

    # Second run via DB-backed sources (specs=None) must send persisted ETag/Last-Modified
    second_summary = await sync_service.sync_sources(None, delay_seconds=0.0)
    assert second_summary.sources_succeeded == 1
    assert second_summary.items[0].result is not None
    assert second_summary.items[0].result.jobs_seen == 0
    assert second_summary.items[0].result.jobs_closed == 0

    assert route.call_count == 2
    second_headers = route.calls[1].request.headers
    assert second_headers["If-None-Match"] == '"etag-v1"'
    assert second_headers["If-Modified-Since"] == "Wed, 01 Oct 2026 00:00:00 GMT"

    async with session_factory() as session:
        refreshed_source = await session.scalar(select(JobSource))
        jobs = list((await session.scalars(select(Job).order_by(Job.external_id))).all())
        assert refreshed_source is not None
        assert refreshed_source.last_etag == '"etag-v2"'
        assert [job.status for job in jobs] == [JobStatus.ACTIVE, JobStatus.ACTIVE]

    await engine.dispose()


@pytest.mark.asyncio
async def test_scheduler_loop_falls_back_to_starter_and_survives_errors() -> None:
    session_factory, engine = await make_database()
    calls: list[object] = []
    sleeps: list[float] = []

    class _StubSync:
        async def sync_sources(
            self, specs: object, **_kwargs: object
        ) -> object:
            calls.append(specs)
            if len(calls) == 1:
                raise RuntimeError("transient network error")
            return await SourceSyncService(session_factory).sync_sources([], extract_skills=False)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    summaries = await run_sync_loop(
        session_factory,
        interval_seconds=300.0,
        starter_if_empty=True,
        max_cycles=2,
        sync_service=_StubSync(),  # type: ignore[arg-type]
        sleep=fake_sleep,
    )

    assert len(calls) == 2
    assert calls[0] is not None
    assert sleeps == [300.0]
    assert len(summaries) == 1
    assert summaries[0].sources_attempted == 0
    await engine.dispose()


class _FakeApiCollector(JobCollector):
    source_type = "greenhouse"

    def __init__(self, source_key: str, *, company_name: str | None = None) -> None:
        self.source_key = source_key.casefold()
        self._company = company_name or source_key
        self.response_etag = '"api-etag-1"'
        self.response_last_modified = "Fri, 03 Oct 2026 00:00:00 GMT"

    @property
    def display_name(self) -> str:
        return self._company

    @property
    def base_url(self) -> str:
        return f"https://boards.greenhouse.io/{self.source_key}"

    async def collect(self) -> AsyncIterator[CollectedJob]:
        yield make_job(
            "api-1",
            description="Required: Python, FastAPI, Docker.",
        ).model_copy(
            update={
                "source_type": self.source_type,
                "source_key": self.source_key,
                "company_name": self._company,
                "title": "Senior Backend Engineer",
            }
        )


@pytest.mark.asyncio
async def test_admin_source_endpoints_auth_crud_cache_clear_and_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory, engine = await make_database()

    async def override_session() -> AsyncIterator[object]:
        async with session_factory() as session:
            yield session

    async def override_sync_factory() -> object:
        return session_factory

    def fake_collector_factory(
        source_type: str,
        source_key: str,
        *,
        company_name: str | None = None,
        **_kwargs: object,
    ) -> JobCollector:
        if source_type == "greenhouse" and ".." in source_key:
            raise ValueError("invalid board token")
        return _FakeApiCollector(source_key, company_name=company_name)

    monkeypatch.delenv("CAREEROS_ADMIN_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        app_unconfigured = create_app()
        app_unconfigured.dependency_overrides[get_session] = override_session
        async with AsyncClient(
            transport=ASGITransport(app=app_unconfigured), base_url="http://test"
        ) as client:
            unconf_resp = await client.post(
                "/v1/sources",
                json={"source_type": "greenhouse", "source_key": "acme"},
            )
        assert unconf_resp.status_code == 503

        monkeypatch.setenv("CAREEROS_ADMIN_API_KEY", "v3-secret-key")
        get_settings.cache_clear()
        app = create_app()
        app.dependency_overrides[get_session] = override_session
        app.dependency_overrides[get_sync_session_factory] = override_sync_factory
        app.dependency_overrides[get_collector_factory] = lambda: fake_collector_factory

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            no_auth = await client.post(
                "/v1/sources",
                json={"source_type": "greenhouse", "source_key": "acme"},
            )
            assert no_auth.status_code == 401

            bad_auth = await client.post(
                "/v1/sources",
                headers={"X-API-Key": "wrong-key"},
                json={"source_type": "greenhouse", "source_key": "acme"},
            )
            assert bad_auth.status_code == 401

            headers = {"X-API-Key": "v3-secret-key"}
            created = await client.post(
                "/v1/sources",
                headers=headers,
                json={
                    "source_type": "greenhouse",
                    "source_key": "acme",
                    "company_name": "Acme Corp",
                },
            )
            assert created.status_code == 201
            source_id = created.json()["id"]
            assert created.json()["display_name"] == "Acme Corp"
            assert created.json()["is_enabled"] is True

            synced = await client.post(
                "/v1/sources/sync",
                headers=headers,
                json={"source_id": source_id, "delay_seconds": 0.0, "extract_skills": True},
            )
            assert synced.status_code == 200
            sync_data = synced.json()
            assert sync_data["sources_succeeded"] == 1
            assert sync_data["items"][0]["jobs_created"] == 1
            assert sync_data["skill_extraction"]["jobs_processed"] == 1

            listed = await client.get("/v1/sources")
            assert listed.status_code == 200
            assert listed.json()[0]["last_etag"] == '"api-etag-1"'
            assert listed.json()[0]["active_job_count"] == 1

            patched = await client.patch(
                f"/v1/sources/{source_id}",
                headers=headers,
                json={"is_enabled": False, "clear_http_cache": True},
            )
            assert patched.status_code == 200
            assert patched.json()["is_enabled"] is False
            assert patched.json()["last_etag"] is None
    finally:
        get_settings.cache_clear()
        await engine.dispose()
