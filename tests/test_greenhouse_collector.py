import httpx
import pytest
import respx

from careeros.ingestion.greenhouse import GREENHOUSE_API_ROOT, GreenhouseCollector


@pytest.mark.asyncio
@respx.mock
async def test_collects_and_normalizes_greenhouse_jobs() -> None:
    route = respx.get(f"{GREENHOUSE_API_ROOT}/example/jobs", params={"content": "true"}).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 123,
                        "title": "AI Engineer",
                        "location": {"name": "Bangkok, Thailand"},
                        "content": (
                            "&lt;p&gt;Build &lt;strong&gt;reliable&lt;/strong&gt; "
                            "AI systems.&lt;/p&gt;"
                        ),
                        "absolute_url": "https://boards.greenhouse.io/example/jobs/123",
                        "updated_at": "2026-09-16T10:30:00Z",
                    }
                ]
            },
        )
    )
    collector = GreenhouseCollector("example", company_name="Example Co")

    jobs = [job async for job in collector.collect()]

    assert route.called
    assert len(jobs) == 1
    assert jobs[0].external_id == "123"
    assert jobs[0].company_name == "Example Co"
    assert jobs[0].description_text == "Build reliable AI systems."
    assert jobs[0].published_at is not None
    assert jobs[0].published_at.utcoffset() is not None


def test_rejects_unsafe_board_token() -> None:
    with pytest.raises(ValueError, match="board_token"):
        GreenhouseCollector("../other")
