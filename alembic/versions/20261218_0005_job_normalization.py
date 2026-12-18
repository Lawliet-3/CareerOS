"""Add normalized work_mode, seniority, and role_family columns to jobs.

Revision ID: 20261218_0005
Revises: 20261218_0004
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261218_0005"
down_revision: str | None = "20261218_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

work_mode = sa.Enum("remote", "hybrid", "onsite", "unknown", name="work_mode", native_enum=False)
seniority_level = sa.Enum(
    "intern",
    "junior",
    "mid",
    "senior",
    "staff_plus",
    "lead_manager",
    "unknown",
    name="seniority_level",
    native_enum=False,
)
role_family = sa.Enum(
    "ai_ml",
    "data",
    "backend",
    "frontend",
    "fullstack",
    "devops_infra",
    "security",
    "mobile",
    "software",
    "other",
    name="role_family",
    native_enum=False,
)


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("work_mode", work_mode, server_default="unknown", nullable=False),
    )
    op.add_column(
        "jobs",
        sa.Column("seniority", seniority_level, server_default="unknown", nullable=False),
    )
    op.add_column(
        "jobs",
        sa.Column("role_family", role_family, server_default="other", nullable=False),
    )
    op.create_index("ix_jobs_work_mode", "jobs", ["work_mode"])
    op.create_index("ix_jobs_seniority", "jobs", ["seniority"])
    op.create_index("ix_jobs_role_family", "jobs", ["role_family"])


def downgrade() -> None:
    op.drop_index("ix_jobs_role_family", table_name="jobs")
    op.drop_index("ix_jobs_seniority", table_name="jobs")
    op.drop_index("ix_jobs_work_mode", table_name="jobs")
    op.drop_column("jobs", "role_family")
    op.drop_column("jobs", "seniority")
    op.drop_column("jobs", "work_mode")
