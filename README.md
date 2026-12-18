# CareerOS

**Evidence-based career intelligence, starting with trustworthy job-market data.**

CareerOS ingests public ATS job boards (Greenhouse, Lever, Ashby, SmartRecruiters, Workable), persists conditional HTTP caches, deduplicates cross-posted listings, normalizes job facets and multi-currency compensation, extracts canonical skills anchored in a versioned ontology with verbatim posting evidence, and serves an interactive five-tab web workspace and REST API.

---

## Core Capabilities

- **Multi-ATS Ingestion, Persistent Caching & Scheduling (`src/careeros/ingestion/`)**
  - Collectors for **Greenhouse**, **Lever** (`us`/`eu`), **Ashby**, **SmartRecruiters**, and **Workable** public boards with exponential backoff retries, `Retry-After` handling (`429`/`5xx`), and persisted `ETag` / `Last-Modified` (`304 Not Modified`) headers on `job_sources`.
  - Curated 18-board global/APAC-friendly starter manifest (`careeros sync-sources --starter`) plus custom JSON manifests (`--config`).
  - Background scheduler loop (`careeros run-scheduler`) and optional Docker Compose `worker` profile, plus `X-API-Key`-protected admin endpoints (`POST /v1/sources`, `PATCH /v1/sources/{id}`, `POST /v1/sources/sync`).
- **Job Normalization, Cross-Source Dedup & Multi-Currency FX (`src/careeros/services/`)**
  - Classifies `work_mode`, `seniority`, `role_family`, and SHA-256 `canonical_fingerprint` for cross-board deduplication (`GET /v1/jobs?deduplicate=true`).
  - Extracts structured and regex compensation bands with funding-context filtering (`compensation.py`) and optional FX normalization across `USD`, `EUR`, `GBP`, `THB`, `SGD`, `CAD`, `AUD`, `CHF`, `JPY`, `INR` (`currency.py`).
- **Versioned Skill Ontology & Guarded Hybrid Extraction (`src/careeros/evaluation/`)**
  - Canonical skill ontology (`2026-12-v3`, seeded idempotently via `careeros seed-skills`) and balanced job evaluation sampling (`careeros sample-eval-jobs`).
  - Opt-in `OpenAICompatibleSkillExtractor` and budget/error-guarded `HybridSkillExtractor` (`careeros extract-skills --extractor hybrid --max-llm-calls 50` and `careeros evaluate-skills --extractor {rules,llm,hybrid} --compare-baseline`).
- **Resume Upload, Learning Roadmap & Career Analytics (`src/careeros/api/`)**
  - Parse `.pdf`, `.docx`, `.txt`, and `.md` resumes (`POST /v1/readiness/from-file`) or pasted text (`POST /v1/readiness/from-text`).
  - **Prioritized Learning Roadmap (`POST /v1/readiness/roadmap`)**: ranks missing skills by demand frequency, requirement ratio, co-occurrence with your current skills, and estimated salary lift.
  - PostgreSQL GIN full-text search (`to_tsvector` / `websearch_to_tsquery`) with SQLite fallback, skill co-occurrence, trends, cohort transitions (`POST /v1/transitions`), and FX-aware compensation bands (`GET /v1/skills/compensation`).
- **Five-Tab Workspace with Shareable URLs & Exports (`src/careeros/web/`)**
  - **Market Skills**: Demand breakdown bars, CSV export, paired skill co-occurrence, 90-day weekly trends, and multi-currency compensation table.
  - **Role Readiness**: Upload PDF/DOCX/TXT/MD resumes, paste bio text, pick ontology chips, inspect prioritized learning roadmaps, and export JSON reports.
  - **Role Transitions**: Compare source vs. target role cohorts with CSV export.
  - **Jobs Explorer**: Faceted + FTS search, cross-board deduplication toggle, salary badges, and slide-over evidence drawer.
  - **Sources & Ops**: Tracked boards with ETag cache status, run history, and API-key-protected Admin Source Controls.
- **Production Hardening & Deployment**
  - Sliding-window rate limiting (`CAREEROS_RATE_LIMIT_REQUESTS`), strict security headers + CSP, structured JSON logs, `X-Request-ID`, Prometheus `/metrics`, GHCR container release workflow (`.github/workflows/release.yml`), scheduled sync workflow, and Render Blueprint (`deploy/render.yaml`).

---

## Quickstart (Docker Compose)

1. Copy `.env.example` to `.env` and adjust settings (set `CAREEROS_ADMIN_API_KEY` if using UI/API admin controls):
   ```bash
   cp .env.example .env
   ```
2. Start PostgreSQL + API (automatically runs `alembic upgrade head` and `careeros seed-skills`):
   ```bash
   docker compose up --build -d
   ```
   To also run the background periodic sync worker:
   ```bash
   docker compose --profile worker up --build -d
   ```
3. Seed & sync the 18 curated starter boards immediately:
   ```bash
   docker compose exec api careeros sync-sources --starter --delay-seconds 0.5
   ```
4. Open `http://localhost:8000` (OpenAPI docs at `/docs`, Prometheus metrics at `/metrics`).

---

## Local Development & CLI

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"

alembic upgrade head
careeros seed-skills
careeros sync-sources --starter --delay-seconds 0.5
uvicorn careeros.main:app --reload
```

Additional V3 CLI commands:

```bash
# Preview or ingest SmartRecruiters & Workable boards
careeros collect-smartrecruiters --company-id Wise --limit 5
careeros ingest-workable --account-slug canonical

# Run background scheduled sync loop (0 disables sleep between test cycles with --max-cycles 1)
careeros run-scheduler --interval-minutes 360

# Extract stale jobs with guarded hybrid rules+LLM fallback
careeros extract-skills --limit 200 --extractor hybrid --max-llm-calls 50

# Backfill normalized facets, salaries, and deduplication fingerprints
careeros normalize-jobs --all --limit 1000
```

---

## Key API Endpoints

| Method & Path | Purpose |
| --- | --- |
| `GET /`, `GET /health`, `GET /ready`, `GET /metrics` | Dashboard UI, liveness, DB readiness, and Prometheus metrics |
| `GET /v1/skills`, `GET /v1/skills/stats`, `GET /v1/skills/trends` | Ontology catalog, demand breakdown, and weekly/monthly trends |
| `GET /v1/skills/{slug}/cooccurrence` | Co-occurring skills & conditional probabilities |
| `GET /v1/skills/compensation` | Salary quartiles (`?currency=EUR&normalize_currency=true`) |
| `POST /v1/readiness`, `POST /v1/readiness/from-text`, `POST /v1/readiness/from-file` | Gap readiness from chips, pasted text, or `.pdf`/`.docx`/`.txt`/`.md` uploads |
| `POST /v1/readiness/roadmap` | Prioritized learning roadmap scored by demand, affinity, & salary lift |
| `POST /v1/transitions` | Source-to-target role cohort overlap & net-new required skills |
| `GET /v1/jobs`, `GET /v1/jobs/{id}` | Faceted + FTS job search (`?deduplicate=true`) and posting detail |
| `GET /v1/sources`, `GET /v1/ingestion-runs` | Monitored boards (with cache state) & ingestion run history |
| `POST /v1/sources`, `PATCH /v1/sources/{id}`, `POST /v1/sources/sync` | `X-API-Key`-protected source management & manual sync |

---

## Testing, Workflows & Deployment

- Run lint, strict typing, and unit/API tests:
  ```bash
  ruff check . && mypy src && pytest
  ```
- Run Playwright Chromium end-to-end UI tests:
  ```bash
  python -m pip install -e ".[dev,e2e]"
  python -m playwright install --with-deps chromium
  pytest e2e_tests -q
  ```
- **CI/CD Workflows (`.github/workflows/`)**:
  - `ci.yml`: `quality` (`ruff`, `mypy src`, `pytest`), `migrations` (Postgres 17 `upgrade -> downgrade -> upgrade` + double `seed-skills`), `docker`, and `e2e-ui`.
  - `release.yml`: Publishes multi-tag Docker images to GitHub Container Registry (`ghcr.io`) on `v*` tags or manual dispatch.
  - `scheduled-sync.yml`: Optional 6-hour scheduled sync against an external managed Postgres (`CAREEROS_DATABASE_URL` secret).
- **Turnkey Cloud Blueprint**: Deploy on Render using [`deploy/render.yaml`](deploy/render.yaml) (set `CAREEROS_DATABASE_URL` to your `postgresql+asyncpg://...` connection string).

---

## Configuration (Environment Variables)

All runtime settings are prefixed with `CAREEROS_` and defined in [`src/careeros/config.py`](src/careeros/config.py) (see [`.env.example`](.env.example)):

| Variable | Default | Purpose |
| --- | --- | --- |
| `CAREEROS_ENVIRONMENT` | `development` | Environment label (`development`, `production`, etc.) |
| `CAREEROS_DATABASE_URL` | `postgresql+asyncpg://careeros:careeros@localhost:5432/careeros` | Async SQLAlchemy database URL |
| `CAREEROS_LOG_LEVEL` | `INFO` | Application logging level |
| `CAREEROS_LOG_JSON` | `false` | Emit structured JSON logs when `true` |
| `CAREEROS_HTTP_TIMEOUT_SECONDS` | `20.0` | Timeout (seconds) for ATS collector HTTP requests (`> 0`, `<= 120`) |
| `CAREEROS_CORS_ALLOW_ORIGINS` | `[]` | Allowed CORS origins (comma-separated string or JSON array) |
| `CAREEROS_LLM_API_BASE_URL` | _unset_ | Optional OpenAI-compatible base URL for opt-in LLM extraction |
| `CAREEROS_LLM_API_KEY` | _unset_ | API key for opt-in LLM skill extraction |
| `CAREEROS_LLM_MODEL` | `gpt-4o-mini` | Model identifier for opt-in LLM/hybrid skill extraction |
| `CAREEROS_LLM_TIMEOUT_SECONDS` | `30.0` | Timeout (seconds) for LLM requests (`> 0`, `<= 180`) |
| `CAREEROS_ADMIN_API_KEY` | _unset_ | Protects `POST /v1/sources`, `PATCH /v1/sources/{id}`, and `POST /v1/sources/sync` via `X-API-Key` |
| `CAREEROS_RATE_LIMIT_REQUESTS` | `0` | Sliding-window max HTTP requests per IP (`0` disables rate limiting) |
| `CAREEROS_RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding-window duration in seconds (`1`–`3600`) |
| `CAREEROS_FX_RATES_JSON` | _unset_ | Optional JSON object overriding FX conversion rates to USD |

---

## Database Migrations

Alembic revisions live in [`alembic/versions/`](alembic/versions/):

- `20260917_0001_initial_schema` — Core `job_sources`, `jobs`, `ingestion_runs`, `skills`, `skill_aliases`, and `job_skills` tables
- `20260917_0002_ingestion_metrics` — Ingestion run status & duration/count metrics columns
- `20260917_0003_skill_extraction_tracking` — Skill extraction versioning & staleness tracking
- `20261218_0004_query_indexes` — Query performance indexes across jobs and skills
- `20261218_0005_job_normalization` — Normalized `work_mode`, `seniority`, and `role_family` columns
- `20261218_0006_compensation_and_fts` — Parsed salary band columns and PostgreSQL GIN full-text search index
- `20261218_0007_source_http_cache` — Persisted `last_etag` and `last_modified_header` on `job_sources`
- `20261218_0008_job_fingerprint` — SHA-256 `canonical_fingerprint` column and index for cross-board deduplication

---

## Changelog (What Changed)

- **V3 — Automation, UX, Coverage & Production Ops (PR #5)**
  - **Automated Pipeline & Caching**: Added Alembic `0007` persisting `ETag` and `Last-Modified` HTTP cache headers on `job_sources`, conditional `304 Not Modified` header reuse across `SourceSyncService` & `IngestionService`, background scheduler `run_sync_loop` / `careeros run-scheduler`, optional Compose `worker` profile, and `X-API-Key`-protected source admin endpoints (`POST /v1/sources`, `PATCH /v1/sources/{id}`, `POST /v1/sources/sync`).
  - **Resume Upload, Learning Roadmap & UX**: Added `.pdf`/`.docx`/`.txt`/`.md` resume parsing (`POST /v1/readiness/from-file`), gap-prioritized learning roadmap scoring (`POST /v1/readiness/roadmap`), CSV/JSON exports, URL query-parameter sync + Copy Share Link, and CSSOM chart bar sizing (`node.style.setProperty`) to satisfy strict CSP without `'unsafe-inline'`.
  - **ATS Coverage, Dedup, FX & Guarded Hybrid**: Added `SmartRecruitersCollector` and `WorkableCollector`, expanded starter manifest to 18 curated boards across 5 ATS providers, added SHA-256 `canonical_fingerprint` cross-board deduplication (`0008`, `GET /v1/jobs?deduplicate=true`), configurable FX normalization (`GET /v1/skills/compensation?normalize_currency=true`), and LLM escalation budget caps + fallback on `HybridSkillExtractor`.
  - **Production Hardening & Deploy**: Added sliding-window rate limiting (`429` + `Retry-After` / `X-RateLimit-*`), security headers + strict CSP, Prometheus `/metrics`, dynamic `$PORT` binding in `Dockerfile`, GHCR container release workflow (`.github/workflows/release.yml`), scheduled sync workflow (`.github/workflows/scheduled-sync.yml`), Render Blueprint (`deploy/render.yaml`), and expanded V3 unit + Playwright Chromium E2E tests.
- **V2 — Pipeline Resilience, Analytics, Hybrid Eval & Production Stack (PR #4)**
  - Added HTTP exponential backoff retries and `Retry-After` handling, compensation extraction and PostgreSQL GIN full-text search (`0006`), resume-text readiness, role cohort transitions, the 5-tab interactive dashboard, balanced evaluation sampling with opt-in LLM/hybrid extractors, structured JSON logging, CORS, Docker Compose stack, and Playwright CI E2E tests.
- **Ontology, Normalization & Market Analytics (PR #3)**
  - Expanded the versioned skill ontology (`2026-12-v3`), upgraded extraction evaluation harness, added job facet normalization (`0005`), skill co-occurrence, weekly/monthly trends, and multi-facet market filters.
- **Multi-ATS Ingestion & Readiness UI (PR #2)**
  - Added Lever (`us`/`eu`) and Ashby collectors, `careeros sync-sources`, query indexes (`0004`), `/v1/readiness` API, and the initial web dashboard.
- **CI & Migration Verification (PR #1)**
  - Fixed pytest test helper imports and added the PostgreSQL Alembic `upgrade -> downgrade -> upgrade` and idempotent `seed-skills` CI job.

