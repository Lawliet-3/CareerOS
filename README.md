# CareerOS

**Evidence-based career intelligence, starting with trustworthy job-market data.**

CareerOS ingests public ATS job boards (Greenhouse, Lever, Ashby), normalizes job metadata and compensation ranges, extracts canonical skills anchored in a versioned ontology with verbatim posting evidence, and serves an interactive five-tab web workspace and REST API.

---

## Core Capabilities

- **Multi-ATS Ingestion & Sync (`src/careeros/ingestion/`)**
  - Collectors for **Greenhouse**, **Lever** (`us`/`eu`), and **Ashby** public boards with exponential backoff retries, `Retry-After` respect (`429`/`5xx`), and conditional HTTP caching (`ETag` / `Last-Modified` `304 Not Modified`, preserving active jobs on unmodified snapshots).
  - Immutable raw JSON payload snapshots (`raw_job_payloads`), idempotent upserts, automatic closing of missing jobs on full snapshots, and auditable `ingestion_runs`.
  - Curated 12-board starter manifest (`careeros sync-sources --starter`) plus custom JSON manifests (`--config`).
- **Job Normalization & Compensation Extraction (`src/careeros/services/`)**
  - Classifies `work_mode`, `seniority`, and `role_family` (`ai_ml`, `data`, `backend`, `frontend`, `fullstack`, `devops_infra`, `security`, `mobile`, `software`, `other`).
  - Extracts structured salary bands from Lever `salaryRange` / Ashby `compensation` and regex-parsed text compensation while filtering out funding/valuation figures.
- **Versioned Skill Ontology & Hybrid Evaluation (`src/careeros/evaluation/`)**
  - Canonical skill ontology (`2026-12-v3`, seeded idempotently via `careeros seed-skills`) with aliases, negative boundaries, and section-aware requirement classification (`required`, `preferred`, `mentioned`).
  - Balanced eval exporter (`careeros sample-eval-jobs`) stratified by `(company_id, role_family)`.
  - Optional opt-in `OpenAICompatibleSkillExtractor` and `HybridSkillExtractor` alongside the deterministic `RuleBasedSkillExtractor`, benchmarked with `careeros evaluate-skills --extractor {rules,llm,hybrid} --compare-baseline`.
- **PostgreSQL Full-Text Search & Career Analytics (`src/careeros/api/`)**
  - Websearch-style PostgreSQL GIN full-text search (`to_tsvector` / `websearch_to_tsquery`) with dialect-safe `ILIKE` fallback for SQLite unit tests.
  - Skill market frequencies (`GET /v1/skills/stats`), co-occurrence (`GET /v1/skills/{slug}/cooccurrence`), time trends (`GET /v1/skills/trends`), and per-skill annual USD compensation quartiles (`GET /v1/skills/compensation`).
  - Role readiness from explicit skills (`POST /v1/readiness`) or pasted resume text (`POST /v1/readiness/from-text`), plus cohort-to-cohort transition gap analysis (`POST /v1/transitions`).
- **Five-Tab Interactive Dashboard (`src/careeros/web/`)**
  - **Market Skills**: Demand breakdown bars, skill co-occurrence drill-down, 90-day weekly trends, and annual USD salary table.
  - **Role Readiness**: Paste resume/bio text or combine ontology chips to compute demand-weighted readiness and missing required skills with verbatim posting quotes.
  - **Role Transitions**: Compare source vs. target cohorts (`Overlap Score`, transferable strengths, net-new required skills).
  - **Jobs Explorer**: Faceted + full-text search with disclosed salary badges and slide-over evidence inspection drawer.
  - **Sources & Ops**: Tracked boards, active counts, and ingestion run history.
- **Production Hardening**
  - Optional structured JSON logs (`CAREEROS_LOG_JSON=true`), request correlation (`X-Request-ID`), configurable CORS (`CAREEROS_CORS_ALLOW_ORIGINS`), and multi-stage non-root containerization (`Dockerfile`, `docker-compose.yml`).

---

## Quickstart (Docker Compose)

1. Copy `.env.example` to `.env` and adjust settings if needed:
   ```bash
   cp .env.example .env
   ```
2. Start PostgreSQL + the FastAPI/dashboard service (automatically runs `alembic upgrade head` and `careeros seed-skills`):
   ```bash
   docker compose up --build -d
   ```
3. Sync the packaged 12-board starter manifest and extract skills:
   ```bash
   docker compose exec api careeros sync-sources --starter --delay-seconds 0.5
   ```
4. Open the dashboard at `http://localhost:8000` (API OpenAPI docs at `http://localhost:8000/docs`).

---

## Local Development Setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

Start PostgreSQL (`docker compose up -d db`), configure `.env`, and run migrations + seed data:

```bash
alembic upgrade head
careeros seed-skills
careeros sync-sources --starter --delay-seconds 0.5
uvicorn careeros.main:app --reload
```

---

## CLI Commands

```bash
# Seed canonical skill ontology
careeros seed-skills

# Preview or ingest individual ATS boards
careeros collect-greenhouse anthropic --limit 5
careeros ingest-greenhouse anthropic
careeros ingest-lever <site_slug> --region us
careeros ingest-ashby <board_name>

# Batch sync tracked DB sources, a JSON manifest, or the curated starter boards
careeros sync-sources --starter --delay-seconds 0.5
careeros sync-sources --config sources.json

# Re-extract skills or backfill normalized job facets & salary bands
careeros extract-skills --limit 500
careeros normalize-jobs --all --limit 1000

# Export balanced real-job evaluation samples & benchmark extractors
careeros sample-eval-jobs --limit 50 --output eval_sample.json
careeros evaluate-skills
CAREEROS_LLM_API_BASE_URL=https://api.openai.com/v1 \
CAREEROS_LLM_API_KEY=... \
  careeros evaluate-skills --extractor hybrid --compare-baseline
```

---

## Key API Endpoints

| Method & Path | Purpose |
| --- | --- |
| `GET /` | Five-tab CareerOS web workspace |
| `GET /health` | Liveness check (`{"status": "ok"}`) |
| `GET /v1/skills` | Canonical ontology catalog & aliases |
| `GET /v1/skills/stats` | Demand breakdown (`required`, `preferred`, `mentioned`) by facet & FTS query |
| `GET /v1/skills/{slug}/cooccurrence` | Co-occurring skills & conditional probabilities |
| `GET /v1/skills/trends` | Weekly/monthly demand share series |
| `GET /v1/skills/compensation` | Median, range, and P25/P75 annual compensation per skill |
| `POST /v1/readiness` | Role readiness & gap evidence from skill list |
| `POST /v1/readiness/from-text` | Extract skills from pasted resume text & evaluate readiness |
| `POST /v1/transitions` | Source-to-target role skill overlap, net-new, and transferable skills |
| `GET /v1/jobs`, `GET /v1/jobs/{id}` | Job search (FTS + facets + skill + location) & full posting detail |
| `GET /v1/sources`, `GET /v1/ingestion-runs` | Monitored ATS boards & auditable ingestion run history |

---

## Environment Variables

See `.env.example` for all supported `CAREEROS_*` settings:

- `CAREEROS_DATABASE_URL`: Async SQLAlchemy PostgreSQL URL (`postgresql+asyncpg://...`).
- `CAREEROS_ENVIRONMENT`, `CAREEROS_LOG_LEVEL`, `CAREEROS_LOG_JSON`: Runtime environment and structured JSON request logging.
- `CAREEROS_HTTP_TIMEOUT_SECONDS`: Collector request timeout (`> 0`, `<= 120`).
- `CAREEROS_CORS_ALLOW_ORIGINS`: Comma-separated list or JSON array of allowed browser origins.
- `CAREEROS_LLM_API_BASE_URL`, `CAREEROS_LLM_API_KEY`, `CAREEROS_LLM_MODEL`, `CAREEROS_LLM_TIMEOUT_SECONDS`: Opt-in OpenAI-compatible extractor settings.

---

## Testing & CI

Run lint, static type checking, and unit/API tests:

```bash
ruff check .
mypy src
pytest
```

Run browser end-to-end tests (requires optional `e2e` Playwright extras):

```bash
python -m pip install -e ".[dev,e2e]"
python -m playwright install --with-deps chromium
pytest e2e_tests -q
```

GitHub Actions (`.github/workflows/ci.yml`) validates:
1. `quality`: `ruff check .`, `mypy src`, and `pytest`
2. `migrations`: PostgreSQL 17 `alembic upgrade head -> downgrade base -> upgrade head` and idempotent `careeros seed-skills`
3. `docker`: `docker build` + container import smoke check
4. `e2e-ui`: Full Chromium end-to-end traversal across all 5 dashboard tabs and job detail drawer
