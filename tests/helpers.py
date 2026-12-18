from collections.abc import AsyncIterator
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from careeros.db.base import Base
from careeros.ingestion.base import JobCollector
from careeros.models.job import CollectedJob


class SequenceCollector(JobCollector):
    source_type = "test"
    source_key = "example"

    def __init__(
        self,
        jobs: list[CollectedJob],
        error: Exception | None = None,
        *,
        source_type: str = "test",
        source_key: str = "example",
    ) -> None:
        self.jobs = jobs
        self.error = error
        self.source_type = source_type
        self.source_key = source_key

    async def collect(self) -> AsyncIterator[CollectedJob]:
        if self.error is not None:
            raise self.error
        for job in self.jobs:
            yield job


def make_job(external_id: str, *, description: str = "Build reliable systems") -> CollectedJob:
    return CollectedJob(
        source_type="test",
        source_key="example",
        external_id=external_id,
        company_name="Example Co",
        title="AI Engineer",
        location_text="Bangkok",
        description_html=f"<p>{description}</p>",
        description_text=description,
        application_url=f"https://example.com/jobs/{external_id}",
        published_at=datetime(2026, 9, 17, tzinfo=UTC),
        raw_payload={"id": external_id, "description": description},
    )


async def make_database() -> tuple[async_sessionmaker[AsyncSession], AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False), engine
