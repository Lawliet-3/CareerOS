import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import func, select

from careeros.db.models import Job, JobSkill, JobSource
from careeros.ingestion.ashby import AshbyCollector
from careeros.ingestion.base import JobCollector
from careeros.ingestion.greenhouse import GreenhouseCollector
from careeros.ingestion.lever import LeverCollector
from careeros.ingestion.registry import build_collector
from careeros.ingestion.sync import SourceSpec, SourceSyncService, load_source_specs
from careeros.models.job import CollectedJob
from careeros.services.ontology_seed import seed_skill_ontology
from tests.helpers import make_database, make_job


class _StubCollector(JobCollector):
    def __init__(
        self,
        source_type: str,
        source_key: str,
        jobs: list[CollectedJob] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.source_type = source_type
        self.source_key = source_key
        self._jobs = jobs or []
        self._error = error

    async def collect(self) -> AsyncIterator[CollectedJob]:
        if self._error is not None:
            raise self._error
        for job in self._jobs:
            yield job


def test_build_collector_supports_all_ats_and_infers_options() -> None:
    gh = build_collector("greenhouse", "anthropic", company_name="Anthropic")
    lever_eu = build_collector("lever", "euroco", base_url="https://jobs.eu.lever.co/euroco")
    ashby = build_collector("ashby", "linear", base_url="https://jobs.ashbyhq.com/Linear")

    assert isinstance(gh, GreenhouseCollector)
    assert isinstance(lever_eu, LeverCollector)
    assert lever_eu.region == "eu"
    assert isinstance(ashby, AshbyCollector)
    assert ashby.board_name == "Linear"

    with pytest.raises(ValueError, match="unsupported source_type"):
        build_collector("workday", "acme")


def test_load_source_specs_supports_array_and_wrapped_object(tmp_path: Path) -> None:
    manifest = tmp_path / "sources.json"
    manifest.write_text(
        json.dumps(
            {
                "sources": [
                    {"source_type": "greenhouse", "source_key": "anthropic"},
                    {"source_type": "lever", "source_key": "euroco", "region": "eu"},
                ]
            }
        ),
        encoding="utf-8",
    )

    specs = load_source_specs(manifest)

    assert len(specs) == 2
    assert specs[1].region == "eu"


@pytest.mark.asyncio
async def test_sync_sources_isolates_failures_sleeps_and_extracts_skills() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    def fake_factory(
        source_type: str, source_key: str, **_kwargs: object
    ) -> JobCollector:
        if source_key == "broken":
            return _StubCollector(source_type, source_key, error=RuntimeError("rate limited"))
        job = make_job(
            "job-1",
            description="Strong Python and FastAPI experience required.",
        ).model_copy(update={"source_type": source_type, "source_key": source_key})
        return _StubCollector(source_type, source_key, jobs=[job])

    service = SourceSyncService(
        session_factory, collector_factory=fake_factory, sleep=fake_sleep
    )
    summary = await service.sync_sources(
        [
            SourceSpec(source_type="lever", source_key="broken"),
            SourceSpec(source_type="ashby", source_key="working"),
        ],
        delay_seconds=0.25,
    )

    async with session_factory() as session:
        job_count = await session.scalar(select(func.count()).select_from(Job))
        skill_link_count = await session.scalar(select(func.count()).select_from(JobSkill))

    assert summary.sources_attempted == 2
    assert summary.sources_succeeded == 1
    assert summary.sources_failed == 1
    assert summary.items[0].status == "failed"
    assert summary.items[0].error == "rate limited"
    assert summary.items[1].status == "succeeded"
    assert summary.skill_extraction is not None
    assert summary.skill_extraction.jobs_processed == 1
    assert sleep_calls == [0.25]
    assert job_count == 1
    assert skill_link_count == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_sync_sources_from_db_respects_is_enabled() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    seen_keys: list[str] = []

    async with session_factory() as session, session.begin():
        session.add_all(
            [
                JobSource(
                    source_type="greenhouse",
                    source_key="enabled-board",
                    display_name="Enabled Co",
                    base_url="https://job-boards.greenhouse.io/enabled-board",
                    is_enabled=True,
                ),
                JobSource(
                    source_type="lever",
                    source_key="disabled-board",
                    display_name="Disabled Co",
                    base_url="https://jobs.lever.co/disabled-board",
                    is_enabled=False,
                ),
            ]
        )

    def fake_factory(
        source_type: str, source_key: str, **_kwargs: object
    ) -> JobCollector:
        seen_keys.append(source_key)
        job = make_job("1", description="Python required.").model_copy(
            update={"source_type": source_type, "source_key": source_key}
        )
        return _StubCollector(source_type, source_key, jobs=[job])

    service = SourceSyncService(session_factory, collector_factory=fake_factory)
    summary = await service.sync_sources(delay_seconds=0.0, extract_skills=False)

    assert seen_keys == ["enabled-board"]
    assert summary.sources_attempted == 1
    assert summary.sources_succeeded == 1
    assert summary.skill_extraction is None
    await engine.dispose()
