"""Track skill extraction inputs and versions.

Revision ID: 20260917_0003
Revises: 20260917_0002
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20260917_0003"
down_revision: str | None = "20260917_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("skills_extracted_from_hash", sa.String(64)))
    op.add_column("jobs", sa.Column("skills_extractor_version", sa.String(100)))
    op.add_column(
        "job_skills",
        sa.Column(
            "extraction_method",
            sa.String(50),
            server_default="unknown",
            nullable=False,
        ),
    )
    op.add_column(
        "job_skills",
        sa.Column(
            "extractor_version",
            sa.String(100),
            server_default="legacy",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("job_skills", "extractor_version")
    op.drop_column("job_skills", "extraction_method")
    op.drop_column("jobs", "skills_extractor_version")
    op.drop_column("jobs", "skills_extracted_from_hash")
