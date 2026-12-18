from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from careeros.db.models import JobSource
from careeros.ingestion.sync import SourceSyncService, SyncSummary, load_starter_source_specs

_SCHEDULER_LOGGER = logging.getLogger("careeros.scheduler")


async def run_sync_loop(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    interval_seconds: float,
    starter_if_empty: bool = True,
    delay_seconds: float = 0.5,
    extract_limit: int = 500,
    max_cycles: int | None = None,
    sync_service: SourceSyncService | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[SyncSummary]:
    if interval_seconds < 0:
        raise ValueError("interval_seconds must be non-negative")
    if max_cycles is not None and max_cycles < 1:
        raise ValueError("max_cycles must be at least 1")

    service = sync_service or SourceSyncService(session_factory)
    summaries: list[SyncSummary] = []
    cycles = 0

    while True:
        cycles += 1
        try:
            async with session_factory() as session:
                enabled_count = int(
                    await session.scalar(
                        select(func.count(JobSource.id)).where(JobSource.is_enabled.is_(True))
                    )
                    or 0
                )
            specs = (
                load_starter_source_specs()
                if (enabled_count == 0 and starter_if_empty)
                else None
            )
            summary = await service.sync_sources(
                specs,
                delay_seconds=delay_seconds,
                extract_skills=True,
                extract_limit=extract_limit,
            )
            summaries.append(summary)
            _SCHEDULER_LOGGER.info(
                "scheduler_cycle_completed",
                extra={
                    "cycle": cycles,
                    "attempted": summary.sources_attempted,
                    "succeeded": summary.sources_succeeded,
                    "failed": summary.sources_failed,
                },
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _SCHEDULER_LOGGER.warning("scheduler_cycle_failed: %s", exc, exc_info=True)

        if max_cycles is not None and cycles >= max_cycles:
            return summaries
        await sleep(interval_seconds)
