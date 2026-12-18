from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from careeros.db import models as _db_models  # noqa: F401
from careeros.db.base import Base
from careeros.ingestion.base import JobCollector
from careeros.ingestion.service import IngestionService
from careeros.models.job import CollectedJob
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology


class _SeedCollector(JobCollector):
    source_type = "greenhouse"
    source_key = "e2e-demo"
    display_name = "Anthropic Demo"
    base_url = "https://job-boards.greenhouse.io/e2e-demo"

    def __init__(self, jobs: list[CollectedJob]) -> None:
        self._jobs = jobs

    async def collect(self) -> AsyncIterator[CollectedJob]:
        for job in self._jobs:
            yield job


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _seed_sqlite_database(db_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        await seed_skill_ontology(session_factory)
        now = datetime.now(UTC)
        jobs = [
            CollectedJob(
                source_type="greenhouse",
                source_key="e2e-demo",
                external_id="e2e-backend-1",
                company_name="Anthropic Demo",
                title="Senior Backend Engineer",
                location_text="San Francisco, CA (Hybrid)",
                description_text=(
                    "Required qualifications:\nPython\nFastAPI\nPostgreSQL\n"
                    "Salary range: $180k - $220k per year."
                ),
                application_url="https://example.com/jobs/backend-1",
                published_at=now,
                raw_payload={"id": "e2e-backend-1"},
            ),
            CollectedJob(
                source_type="greenhouse",
                source_key="e2e-demo",
                external_id="e2e-ai-1",
                company_name="Anthropic Demo",
                title="Staff AI Engineer",
                location_text="Remote (US)",
                description_text=(
                    "Required qualifications:\nPython\nPyTorch\nRAG\n"
                    "Preferred qualifications:\nDocker\n"
                    "Compensation: $220,000 - $260,000 annually."
                ),
                application_url="https://example.com/jobs/ai-1",
                published_at=now,
                raw_payload={"id": "e2e-ai-1"},
            ),
        ]
        await IngestionService(session_factory).ingest(_SeedCollector(jobs))
        await JobSkillService(session_factory).extract_stale_jobs()
    finally:
        await engine.dispose()


def test_dashboard_five_tabs_end_to_end(tmp_path: Path) -> None:
    db_path = tmp_path / "careeros_e2e.sqlite3"
    asyncio.run(_seed_sqlite_database(db_path))

    port = _free_port()
    env = os.environ.copy()
    env["CAREEROS_DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    env["CAREEROS_LOG_LEVEL"] = "WARNING"

    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "careeros.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 20.0
        ready = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                raise RuntimeError(
                    f"uvicorn exited early ({process.returncode}): {stdout}\n{stderr}"
                )
            try:
                resp = httpx.get(f"{base_url}/health", timeout=1.0)
                if resp.status_code == 200:
                    ready = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        assert ready, "API server failed to respond on /health within timeout"

        console_errors: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(base_url, wait_until="networkidle")

            # Tab 1: Market Skills + FX Compensation Toggle
            page.locator("#market-skills-list").get_by_text("Python").first.wait_for(
                state="visible"
            )
            page.locator("#compensation-list").get_by_text("Python").first.wait_for(state="visible")
            page.locator("#compensation-list").get_by_text("$200k").first.wait_for(state="visible")
            page.locator("#comp-normalize-checkbox").check()
            page.locator("#comp-currency-select").select_option("EUR")
            page.locator("#compensation-heading").get_by_text("EUR").wait_for(state="visible")
            page.locator("#compensation-list").get_by_text("EUR").first.wait_for(state="visible")
            page.locator("#comp-currency-select").select_option("USD")
            page.locator("#comp-normalize-checkbox").uncheck()

            # Tab 2: Role Readiness via Resume Paste + File Upload + Learning Roadmap
            page.locator("#tab-btn-readiness").click()
            resume_file = tmp_path / "candidate_cv.txt"
            resume_file.write_text(
                "Software Engineer experienced in Python and FastAPI microservices.",
                encoding="utf-8",
            )
            page.locator("#resume-file-input").set_input_files(str(resume_file))
            page.locator("#upload-resume-btn").click()
            page.locator("#readiness-results").get_by_text("Readiness Score").wait_for(
                state="visible"
            )
            page.locator("#build-roadmap-btn").click()
            page.locator("#roadmap-results").get_by_text(
                "Prioritized Learning Roadmap"
            ).wait_for(state="visible")
            page.locator("#roadmap-results").get_by_text("Priority").first.wait_for(
                state="visible"
            )

            # Tab 3: Role Transitions
            page.locator("#tab-btn-transitions").click()
            page.locator("#trans-source-role").select_option("backend")
            page.locator("#trans-target-role").select_option("ai_ml")
            page.locator("#compare-transitions-btn").click()
            page.locator("#transitions-results").get_by_text("PyTorch").first.wait_for(
                state="visible"
            )

            # Tab 4: Jobs Explorer + Deduplication + Evidence Drawer
            page.locator("#tab-btn-jobs").click()
            page.locator("#jobs-list").get_by_text("Senior Backend Engineer").first.wait_for(
                state="visible"
            )
            page.locator("#jobs-dedup-checkbox").check()
            page.locator("#jobs-list").get_by_text("Senior Backend Engineer").first.wait_for(
                state="visible"
            )
            page.wait_for_function("() => window.location.search.includes('jdedup=1')")
            page.locator('#jobs-list button:has-text("Inspect Evidence")').first.click()
            page.locator("#job-drawer").wait_for(state="visible")
            title_text = page.locator("#drawer-job-title").inner_text()
            assert title_text.strip()
            page.locator("#drawer-close-btn").click()
            page.locator("#job-drawer").wait_for(state="hidden")

            # Tab 5: Sources & Ops (ETag cache & runs)
            page.locator("#tab-btn-ops").click()
            page.locator("#ops-sources-body").get_by_text("Anthropic Demo").first.wait_for(
                state="visible"
            )
            page.locator("#ops-runs-body").get_by_text("succeeded").first.wait_for(
                state="visible"
            )

            browser.close()

        assert console_errors == [], f"Unexpected browser console errors: {console_errors}"
        assert page_errors == [], f"Unexpected browser page errors: {page_errors}"
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
