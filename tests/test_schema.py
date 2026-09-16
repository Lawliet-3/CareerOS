from sqlalchemy import create_engine

from careeros.db import models  # noqa: F401
from careeros.db.base import Base


def test_schema_can_be_created_on_sqlite() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    expected_tables = {
        "companies",
        "ingestion_runs",
        "job_skills",
        "job_sources",
        "jobs",
        "raw_job_payloads",
        "skill_aliases",
        "skills",
    }
    assert expected_tables == set(Base.metadata.tables)
