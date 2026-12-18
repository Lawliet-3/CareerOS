import httpx
import pytest
import respx

from careeros.ingestion.lever import LEVER_EU_API_ROOT, LEVER_US_API_ROOT, LeverCollector
from careeros.models.skill import RequirementLevel
from careeros.services.skill_extraction import RuleBasedSkillExtractor


@pytest.mark.asyncio
@respx.mock
async def test_collects_and_normalizes_lever_postings_with_sections() -> None:
    route = respx.get(f"{LEVER_US_API_ROOT}/example", params={"mode": "json"}).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "lever-123",
                    "text": "Senior AI Engineer",
                    "categories": {
                        "location": "",
                        "allLocations": ["Bangkok", "Remote"],
                    },
                    "descriptionPlain": "Join our platform engineering team.",
                    "lists": [
                        {
                            "text": "Requirements",
                            "content": "<ul><li>Python</li><li>FastAPI</li></ul>",
                        },
                        {
                            "text": "Nice to have",
                            "content": "<ul><li>Kubernetes</li></ul>",
                        },
                    ],
                    "additionalPlain": "Equal opportunity employer.",
                    "hostedUrl": "https://jobs.lever.co/example/lever-123",
                    "createdAt": 1789554600000,
                }
            ],
        )
    )
    collector = LeverCollector("Example", company_name="Example Co")

    jobs = [job async for job in collector.collect()]

    assert route.called
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source_type == "lever"
    assert job.source_key == "example"
    assert job.external_id == "lever-123"
    assert job.company_name == "Example Co"
    assert job.location_text == "Bangkok, Remote"
    assert job.published_at is not None
    assert job.published_at.utcoffset() is not None
    assert "Requirements\nPython\nFastAPI" in job.description_text

    extracted = {
        item.skill_slug: item
        for item in RuleBasedSkillExtractor().extract(job.description_text)
    }
    assert extracted["python"].requirement == RequirementLevel.REQUIRED
    assert extracted["fastapi"].requirement == RequirementLevel.REQUIRED
    assert extracted["kubernetes"].requirement == RequirementLevel.PREFERRED


@pytest.mark.asyncio
@respx.mock
async def test_lever_eu_region_uses_eu_endpoint() -> None:
    route = respx.get(f"{LEVER_EU_API_ROOT}/euroco", params={"mode": "json"}).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "eu-1",
                    "text": "Backend Engineer",
                    "categories": {"location": "Berlin"},
                    "description": "<p>Build APIs with Go and SQL.</p>",
                    "applyUrl": "https://jobs.eu.lever.co/euroco/eu-1/apply",
                }
            ],
        )
    )
    collector = LeverCollector("euroco", region="eu")

    jobs = [job async for job in collector.collect()]

    assert route.called
    assert collector.base_url == "https://jobs.eu.lever.co/euroco"
    assert len(jobs) == 1
    assert jobs[0].location_text == "Berlin"
    assert jobs[0].description_text == "Build APIs with Go and SQL."


def test_rejects_unsafe_lever_slug_or_region() -> None:
    with pytest.raises(ValueError, match="site_slug"):
        LeverCollector("../other")
    with pytest.raises(ValueError, match="region"):
        LeverCollector("example", region="ap")  # type: ignore[arg-type]
