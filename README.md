# CareerOS

CareerOS is an evidence-based career intelligence platform. It collects permitted public job
listings across multiple ATS boards, preserves raw source payloads, normalizes job and skill data
into PostgreSQL, evaluates rule-based extraction quality, and exposes market intelligence and
role-readiness analysis via API and a web dashboard.

The current foundation intentionally does **not** include agents, candidate ranking, or LLM
extraction. Those systems should be built only after human-labeled real-world evaluations establish
a benchmark baseline.

## Capabilities

- FastAPI application with health (`/health`, `/ready`), multi-facet market analytics,
  role-readiness API, ingestion run history, and an embedded web dashboard (`/`)
- Async SQLAlchemy schema designed for PostgreSQL (`companies`, `job_sources`, `jobs`,
  `raw_job_payloads`, `skills`, `skill_aliases`, `job_skills`, `ingestion_runs`)
- Alembic migrations with CI verification against PostgreSQL 17
- Versioned skill ontology (`2026-12-v3`, 80 technical skills) with deterministic alias
  normalization, `case_sensitive_terms`, and collision-safe seeding
- Source-agnostic [`JobCollector`](src/careeros/ingestion/base.py) contract with public collectors
  for **Greenhouse**, **Lever** (US & EU), and **Ashby**
- Transactional ingestion with decoupled network collection, batch preloading, content hashes,
  idempotent upserts, raw-payload history, closed-listing detection, and durable run metrics
- Multi-source `sync-sources` runner with rate limiting, per-source error isolation, and automatic
  stale skill extraction
- Pluggable `SkillExtractor` protocol with `rules-v4` rule-based extractor (negation handling,
  case-sensitive short tokens, markdown/bullet heading inheritance, and supporting evidence quotes)
- Deterministic job classification into normalized `work_mode`, `seniority`, and `role_family`
  facets on ingestion and via `careeros normalize-jobs`
- Market intelligence endpoints for co-occurring skills, weekly/monthly demand trends, and
  evidence-backed role-readiness / skill-gap analysis (`POST /v1/readiness`)
- 50-example golden-dataset evaluation harness with latency and baseline-vs-candidate comparison

## Project layout

```text
src/careeros/
├── api/             FastAPI REST endpoints and static web router
├── data/            versioned skill ontology (skills.json)
├── db/              engine, session, and ORM schema
├── evaluation/      golden dataset and evaluation harness
├── ingestion/       collector contracts, ATS implementations, registry, and sync service
├── models/          API, job, and skill data contracts
├── services/        ontology loading/seeding, extraction, normalization, readiness, analytics
├── web/             vanilla HTML/CSS/JS CareerOS dashboard
├── cli.py           developer commands
├── config.py        environment settings
└── main.py          application factory
alembic/             database migrations
evals/               evaluation documentation and baselines
tests/               unit and integration-style tests
```

## Quick start

Requirements: Python 3.12+ and Docker (for local PostgreSQL).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install -e ".[dev]"
copy .env.example .env  # macOS/Linux: cp .env.example .env
docker compose up -d db
alembic upgrade head
uvicorn careeros.main:app --reload
```

Open `http://127.0.0.1:8000/` for the CareerOS dashboard or `http://127.0.0.1:8000/docs` for the
interactive OpenAPI docs. The liveness endpoint is `/health`; `/ready` also checks that the
database accepts a query.

## Seed the skill ontology

After applying migrations, load the packaged, versioned ontology into PostgreSQL:

```bash
careeros seed-skills
```

The command is repeatable. Existing canonical skills are updated to the packaged version and
aliases are cleanly synchronized even when aliases move between skills.

## Collect and ingest public job boards

CareerOS supports public, unauthenticated job boards from Greenhouse, Lever, and Ashby:

```bash
# Preview normalized listings without writing to the database
careeros collect-greenhouse --board-token anthropic --company-name Anthropic --limit 5
careeros collect-lever --site-slug unlimit --limit 5
careeros collect-ashby --board-name Ashby --company-name Ashby --limit 5

# Ingest complete snapshots into PostgreSQL
careeros ingest-greenhouse --board-token anthropic --company-name Anthropic
careeros ingest-lever --site-slug unlimit --region us
careeros ingest-ashby --board-name Ashby --company-name Ashby
```

Sync all enabled boards already recorded in `job_sources` (or supply a JSON manifest) with
inter-source rate limiting and automatic skill extraction:

```bash
careeros sync-sources --delay-seconds 0.5
careeros sync-sources --config sources.json --delay-seconds 1.0
```

Extract skills incrementally from active jobs whose content or extractor version changed, or
backfill normalized `work_mode`, `seniority`, and `role_family` fields:

```bash
careeros extract-skills --limit 100
careeros normalize-jobs --limit 1000
```

An ingestion run is atomic. Network collection finishes before opening the database transaction,
so mid-stream source failures record a failed run without partial job writes. CareerOS creates or
updates jobs using source identity and a stable content hash, stores a raw payload only when it
changes, reopens listings that return, and marks active listings absent from a complete snapshot as
closed. Be respectful of source terms and request rates.

## Query jobs, market analytics, and role readiness

With the API running, available endpoints include:

```text
GET  /                                          CareerOS web dashboard
GET  /v1/jobs                                   Filter by status, query, company, location, skill, requirement, work_mode, seniority, role_family (X-Total-Count header)
GET  /v1/jobs/{job_id}                          Full normalized posting and extracted skill evidence
GET  /v1/skills                                 Packaged skill ontology catalog
GET  /v1/skills/stats                           Active skill frequencies & required/preferred/mentioned counts
GET  /v1/skills/trends                          Weekly/monthly demand series (bucket, days, skill, query, role_family)
GET  /v1/skills/{skill_slug}/cooccurrence       Skills frequently paired with a canonical skill or alias
GET  /v1/sources                                Tracked sources and active job counts
GET  /v1/ingestion-runs                         Operational run history (X-Total-Count header)
POST /v1/readiness                              Evidence-backed role-readiness & skill-gap analysis
```

Example role-readiness request:

```bash
curl -X POST http://127.0.0.1:8000/v1/readiness \
  -H "Content-Type: application/json" \
  -d '{"skills": ["python", "postgres", "docker"], "query": "AI Engineer", "work_mode": "remote"}'
```

Skill frequencies use active jobs as the denominator and include `required_count`,
`preferred_count`, and `mentioned_count` breakdowns. Every job-skill link includes the requirement
classification, source evidence, extraction method, and extractor version.

## Evaluate skill extraction

Run the packaged 50-example golden dataset before changing ontology aliases or extraction rules:

```bash
careeros evaluate-skills
```

The JSON report contains precision, recall, F1, requirement-label accuracy, exact-match
accuracy, error counts, elapsed milliseconds, and per-example diagnostics. See
[evals/README.md](evals/README.md) for the dataset contract and `compare_reports` benchmarking.

## Database

The default connection is defined in `.env.example`. Apply schema changes through Alembic:

```bash
alembic upgrade head
alembic downgrade -1
```

The schema preserves three distinct layers:

1. `raw_job_payloads` stores source responses for auditability and future reprocessing.
2. `jobs` stores source-normalized, non-LLM fields (`work_mode`, `seniority`, `role_family`).
3. `job_skills` stores extraction evidence and confidence without overwriting the job.

## Quality checks

```bash
pytest
ruff check .
mypy src
```

## Configuration

All settings use the `CAREEROS_` prefix and can be supplied through the environment or `.env`.
See [.env.example](.env.example) for the available settings.
