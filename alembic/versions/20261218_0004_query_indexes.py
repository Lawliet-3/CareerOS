"""Add query indexes on jobs.source_id and job_skills.skill_id.

Revision ID: 20261218_0004
Revises: 20260917_0003
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261218_0004"
down_revision: str | None = "20260917_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_jobs_source_id", "jobs", ["source_id"])
    op.create_index("ix_job_skills_skill_id", "job_skills", ["skill_id"])


def downgrade() -> None:
    op.drop_index("ix_job_skills_skill_id", table_name="job_skills")
    op.drop_index("ix_jobs_source_id", table_name="jobs")
