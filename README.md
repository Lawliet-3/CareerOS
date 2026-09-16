# CareerOS

CareerOS is an evidence-based career intelligence platform. V0 establishes the data
foundation: collect permitted public job listings, preserve their source payloads, and
normalize job and skill data into a queryable schema.

This release intentionally does **not** include agents, candidate ranking, recommendation
logic, or LLM extraction. Those systems should be built only after the source data and
taxonomy are reliable.

## V0 capabilities

- FastAPI application with health and readiness endpoints
- Async SQLAlchemy schema designed for PostgreSQL
- Alembic migration for companies, sources, jobs, raw payloads, skills, aliases, job-skill
  evidence, and ingestion runs
- Versioned initial skill ontology with deterministic alias normalization
- Source-agnostic collector contract and a working Greenhouse public job-board collector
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

## Preview jobs from a public Greenhouse board

Greenhouse exposes public job-board data without credentials. Supply the board token from
a board URL such as `https://boards.greenhouse.io/<board-token>`:

```bash
careeros collect-greenhouse --board-token openai --limit 5
```

The command fetches public listings and prints normalized JSON. It deliberately does not
write to the database yet: persistence and deduplication policy belong in the next ingestion
iteration, after source behavior is observed. Be respectful of source terms and request rates.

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
See [.env.example](.env.example) for the available V0 settings.

