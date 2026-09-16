# CareerOS

CareerOS is an evidence-based career intelligence platform. V0 establishes the data
foundation: collect permitted public job listings, preserve their source payloads, and
normalize job and skill data into a queryable schema.

The current foundation intentionally does **not** include agents, candidate ranking,
recommendation logic, or LLM extraction. Those systems should be built only after the source
data and taxonomy are reliable.

## Foundation capabilities

- FastAPI application with health and readiness endpoints
- Async SQLAlchemy schema designed for PostgreSQL
- Alembic migration for companies, sources, jobs, raw payloads, skills, aliases, job-skill
  evidence, and ingestion runs
- Versioned initial skill ontology with deterministic alias normalization
- Source-agnostic collector contract and a working Greenhouse public job-board collector
- Transactional ingestion with content hashes, idempotent upserts, raw-payload history,
  closed-listing detection, and durable run metrics
- Repeatable ontology seeding into canonical skill and alias tables
- Versioned rule-based skill extraction with requirement labels and supporting evidence
- Read APIs for collected jobs, job detail, and active-market skill frequencies
- Golden-dataset evaluation with detection and requirement-classification metrics
- Command-line collector preview, tests, linting, and type-checking configuration

## Project layout

```text
src/careeros/
├── api/             FastAPI routes
├── data/            versioned skill ontology
├── db/              engine, session, and ORM schema
├── ingestion/       collector contracts and source implementations
├── models/          API and ingestion data contracts
├── services/        ontology loading and normalization
├── cli.py           developer commands
├── config.py        environment settings
└── main.py          application factory
alembic/             database migrations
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

Open `http://127.0.0.1:8000/docs`. The liveness endpoint is `/health`; `/ready` also
checks that the database accepts a query.

## Seed the skill ontology

After applying migrations, load the packaged, versioned ontology into PostgreSQL:

```bash
careeros seed-skills
```

The command is repeatable. Existing canonical skills are updated to the packaged version and
their aliases are synchronized.

## Collect jobs from a public Greenhouse board

Greenhouse exposes public job-board data without credentials. Supply the board token from
a board URL such as `https://boards.greenhouse.io/<board-token>`. The preview command fetches
public listings and prints normalized JSON without writing:

```bash
careeros collect-greenhouse --board-token anthropic --company-name Anthropic --limit 5
```

To ingest a complete board snapshot into PostgreSQL:

```bash
careeros ingest-greenhouse --board-token anthropic --company-name Anthropic
```

Extract skills from active jobs whose content or extractor version changed:

```bash
careeros extract-skills --limit 100
```

An ingestion run is atomic. CareerOS creates or updates jobs using source identity and a
stable content hash, stores a raw payload only when it changes, reopens listings that return,
and marks active listings absent from a successful complete snapshot as closed. Failed source
requests are recorded without partially applying the snapshot. Be respectful of source terms
and request rates.

## Query jobs and market skills

With the API running, the first read endpoints are:

```text
GET /v1/jobs?status=active&query=AI&limit=50&offset=0
GET /v1/jobs/{job_id}
GET /v1/skills/stats?limit=50
```

Skill frequencies use active jobs as the denominator. Every job-skill link includes the
requirement classification, source evidence, extraction method, and extractor version.

## Evaluate skill extraction

Run the packaged golden dataset before changing ontology aliases or extraction rules:

```bash
careeros evaluate-skills
```

The JSON report contains precision, recall, F1, requirement-label accuracy, exact-match
accuracy, and per-example errors. See [evals/README.md](evals/README.md) for the dataset contract
and the standard for comparing a future LLM extractor.

## Database

The default connection is defined in `.env.example`. Apply schema changes through Alembic:

```bash
alembic upgrade head
alembic downgrade -1
```

The schema preserves three distinct layers:

1. `raw_job_payloads` stores source responses for auditability and future reprocessing.
2. `jobs` stores source-normalized, non-LLM fields.
3. `job_skills` stores later extraction evidence and confidence without overwriting the job.

## Quality checks

```bash
pytest
ruff check .
mypy src
```

## Configuration

All settings use the `CAREEROS_` prefix and can be supplied through the environment or `.env`.
See [.env.example](.env.example) for the available settings.
