import httpx
import pytest
import respx

from careeros.ingestion.ashby import ASHBY_API_ROOT, AshbyCollector


@pytest.mark.asyncio
@respx.mock
async def test_collects_ashby_jobs_preserves_casing_and_skips_unlisted() -> None:
    route = respx.get(
        f"{ASHBY_API_ROOT}/Linear", params={"includeCompensation": "true"}
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "apiVersion": "1",
                "jobs": [
                    {
                        "id": "ashby-1",
                        "title": "Product Engineer",
                        "location": "",
                        "address": {
                            "postalAddress": {
                                "addressLocality": "San Francisco",
                                "addressRegion": "CA",
                                "addressCountry": "USA",
                            }
                        },
                        "descriptionPlain": "Build TypeScript and React interfaces.",
                        "descriptionHtml": "<p>Build TypeScript and React interfaces.</p>",
                        "jobUrl": "https://jobs.ashbyhq.com/Linear/ashby-1",
                        "publishedAt": "2026-09-17T08:00:00Z",
                        "isListed": True,
                    },
                    {
                        "id": "ashby-html-only",
                        "title": "Data Engineer",
                        "location": "Remote",
                        "descriptionHtml": "<p>Scale <strong>PostgreSQL</strong> and ETL.</p>",
                        "applyUrl": "https://jobs.ashbyhq.com/Linear/ashby-html-only/application",
                        "publishedAt": "2026-09-17T09:00:00",
                    },
                    {
                        "id": "ashby-hidden",
                        "title": "Unlisted Role",
                        "location": "Remote",
                        "descriptionPlain": "Should be skipped.",
                        "jobUrl": "https://jobs.ashbyhq.com/Linear/ashby-hidden",
                        "isListed": False,
                    },
                ],
            },
        )
    )
    collector = AshbyCollector("Linear", company_name="Linear")

    jobs = [job async for job in collector.collect()]

    assert route.called
    assert collector.source_key == "linear"
    assert collector.base_url == "https://jobs.ashbyhq.com/Linear"
    assert len(jobs) == 2

    assert jobs[0].external_id == "ashby-1"
    assert jobs[0].location_text == "San Francisco, CA, USA"
    assert jobs[0].description_text == "Build TypeScript and React interfaces."
    assert jobs[0].published_at is not None
    assert jobs[0].published_at.utcoffset() is not None

    assert jobs[1].external_id == "ashby-html-only"
    assert jobs[1].description_text == "Scale PostgreSQL and ETL."
    assert jobs[1].published_at is not None
    assert jobs[1].published_at.utcoffset() is not None


def test_rejects_unsafe_ashby_board_name() -> None:
    with pytest.raises(ValueError, match="board_name"):
        AshbyCollector("../other")
    with pytest.raises(ValueError, match="board_name"):
        AshbyCollector("bad..board")
