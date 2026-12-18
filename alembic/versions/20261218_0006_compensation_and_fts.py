"""Add salary columns and PostgreSQL GIN full-text search index to jobs.

Revision ID: 20261218_0006
Revises: 20261218_0005
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261218_0006"
down_revision: str | None = "20261218_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

salary_interval = sa.Enum(
    "yearly",
    "monthly",
    "hourly",
    "unknown",
    name="salary_interval",
    native_enum=False,
)


def upgrade() -> None:
    op.add_column("jobs", sa.Column("salary_min", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("salary_max", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("salary_currency", sa.String(10), nullable=True))
    op.add_column(
        "jobs",
        sa.Column("salary_interval", salary_interval, server_default="unknown", nullable=False),
    )
    op.create_index(
        "ix_jobs_salary_currency_interval",
        "jobs",
        ["salary_currency", "salary_interval"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX ix_jobs_search_vector ON jobs USING gin "
            "(to_tsvector('english', coalesce(title, '') || ' ' || coalesce(description_text, '')))"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_jobs_search_vector")
    op.drop_index("ix_jobs_salary_currency_interval", table_name="jobs")
    op.drop_column("jobs", "salary_interval")
    op.drop_column("jobs", "salary_currency")
    op.drop_column("jobs", "salary_max")
    op.drop_column("jobs", "salary_min")
