"""Add canonical_fingerprint column and index to jobs table for cross-source dedup.

Revision ID: 20261218_0008
Revises: 20261218_0007
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261218_0008"
down_revision: str | None = "20261218_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("canonical_fingerprint", sa.String(64), nullable=True))
    op.create_index("ix_jobs_canonical_fingerprint", "jobs", ["canonical_fingerprint"])


def downgrade() -> None:
    op.drop_index("ix_jobs_canonical_fingerprint", table_name="jobs")
    op.drop_column("jobs", "canonical_fingerprint")
