import httpx
import pytest
import respx
from sqlalchemy import select

from careeros.db.models import Job, JobStatus
from careeros.ingestion.greenhouse import GREENHOUSE_API_ROOT, GreenhouseCollector
from careeros.ingestion.http import fetch_json_with_retry
from careeros.ingestion.service import IngestionService
from careeros.ingestion.sync import load_starter_source_specs
from careeros.models.job import SalaryInterval
from careeros.services.compensation import extract_compensation
from tests.helpers import make_database


@pytest.mark.asyncio
@respx.mock
async def test_fetch_json_with_retry_handles_429_503_304_and_404() -> None:
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    rate_route = respx.get("https://example.test/rate-limited").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(503),
            httpx.Response(200, json={"ok": True}, headers={"ETag": '"v1"'}),
        ]
    )
    not_modified_route = respx.get("https://example.test/cached").mock(
        return_value=httpx.Response(304, headers={"ETag": '"v2"'})
    )
    missing_route = respx.get("https://example.test/missing").mock(
        return_value=httpx.Response(404)
    )

    async with httpx.AsyncClient() as client:
        ok_result = await fetch_json_with_retry(
            client,
            "https://example.test/rate-limited",
            max_retries=3,
            backoff_base_seconds=0.5,
            sleep=fake_sleep,
        )
        cached_result = await fetch_json_with_retry(
            client,
            "https://example.test/cached",
            etag='"v1"',
            sleep=fake_sleep,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await fetch_json_with_retry(
                client,
                "https://example.test/missing",
                max_retries=3,
                sleep=fake_sleep,
            )

    assert rate_route.call_count == 3
    assert delays == [2.0, 1.0]
    assert ok_result.not_modified is False
    assert ok_result.payload == {"ok": True}
    assert ok_result.etag == '"v1"'

    assert not_modified_route.called
    assert not_modified_route.calls[0].request.headers["If-None-Match"] == '"v1"'
    assert cached_result.not_modified is True
    assert cached_result.payload is None
    assert cached_result.etag == '"v2"'

    assert missing_route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_greenhouse_304_skips_closing_existing_active_jobs() -> None:
    session_factory, engine = await make_database()
    service = IngestionService(session_factory)

    respx.get(f"{GREENHOUSE_API_ROOT}/example/jobs", params={"content": "true"}).mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"ETag": '"snap-1"'},
                json={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Backend Engineer",
                            "location": {"name": "Remote"},
                            "content": "Python and FastAPI ($180k - $220k annually).",
                            "absolute_url": "https://boards.greenhouse.io/example/jobs/101",
                            "updated_at": "2026-10-01T10:00:00Z",
                        },
                        {
                            "id": 102,
                            "title": "AI Engineer",
                            "location": {"name": "San Francisco, CA"},
                            "content": "PyTorch and RAG systems.",
                            "absolute_url": "https://boards.greenhouse.io/example/jobs/102",
                            "updated_at": "2026-10-01T11:00:00Z",
                        },
                    ]
                },
            ),
            httpx.Response(304, headers={"ETag": '"snap-1"'}),
        ]
    )

    first_collector = GreenhouseCollector("example", company_name="Example Co")
    first_result = await service.ingest(first_collector)
    assert first_result.jobs_created == 2
    assert first_collector.was_not_modified is False
    assert first_collector.response_etag == '"snap-1"'

    second_collector = GreenhouseCollector(
        "example",
        company_name="Example Co",
        etag=first_collector.response_etag,
    )
    second_result = await service.ingest(second_collector)

    assert second_collector.was_not_modified is True
    assert second_result.jobs_seen == 0
    assert second_result.jobs_closed == 0

    async with session_factory() as session:
        jobs = list((await session.scalars(select(Job).order_by(Job.external_id))).all())
    assert [job.status for job in jobs] == [JobStatus.ACTIVE, JobStatus.ACTIVE]
    assert jobs[0].salary_min == 180_000
    assert jobs[0].salary_max == 220_000
    assert jobs[0].salary_currency == "USD"
    assert jobs[0].salary_interval == SalaryInterval.YEARLY
    await engine.dispose()


def test_starter_source_manifest_contains_curated_boards() -> None:
    specs = load_starter_source_specs()
    assert len(specs) == 18
    keys = {(spec.source_type, spec.source_key) for spec in specs}
    assert len(keys) == 18
    assert {"greenhouse", "lever", "ashby", "smartrecruiters", "workable"} == {
        spec.source_type for spec in specs
    }


def test_extract_compensation_handles_structured_text_and_ignores_funding() -> None:
    lever = extract_compensation(
        "Great role",
        raw_payload={
            "salaryRange": {
                "min": 220000,
                "max": 180000,
                "currency": "USD",
                "interval": "per-year-salary",
            }
        },
    )
    assert (lever.salary_min, lever.salary_max, lever.salary_currency, lever.salary_interval) == (
        180_000,
        220_000,
        "USD",
        SalaryInterval.YEARLY,
    )

    ashby = extract_compensation(
        "Great role",
        raw_payload={
            "compensation": {
                "summaryComponents": [
                    {
                        "compensationType": "Salary",
                        "minValue": 160000,
                        "maxValue": 200000,
                        "currencyCode": "USD",
                        "interval": "1 YEAR",
                    }
                ]
            }
        },
    )
    assert (ashby.salary_min, ashby.salary_max, ashby.salary_currency, ashby.salary_interval) == (
        160_000,
        200_000,
        "USD",
        SalaryInterval.YEARLY,
    )

    text_usd = extract_compensation("Compensation range: $180k - $220k per year plus equity.")
    assert (
        text_usd.salary_min,
        text_usd.salary_max,
        text_usd.salary_currency,
        text_usd.salary_interval,
    ) == (180_000, 220_000, "USD", SalaryInterval.YEARLY)

    text_eur = extract_compensation("Base salary €90,000 - €110,000 annually in Berlin.")
    assert (
        text_eur.salary_min,
        text_eur.salary_max,
        text_eur.salary_currency,
        text_eur.salary_interval,
    ) == (90_000, 110_000, "EUR", SalaryInterval.YEARLY)

    text_hourly = extract_compensation("Contract rate is $65 - $85 / hr.")
    assert (
        text_hourly.salary_min,
        text_hourly.salary_max,
        text_hourly.salary_currency,
        text_hourly.salary_interval,
    ) == (65, 85, "USD", SalaryInterval.HOURLY)

    funding = extract_compensation(
        "We raised $50M - $80M Series B funding at a $500M - $600M valuation."
    )
    assert funding.salary_min is None
    assert funding.salary_max is None
    assert funding.salary_interval == SalaryInterval.UNKNOWN
