"""Persist conditional HTTP ETag and Last-Modified headers per job source.

Revision ID: 20261218_0007
Revises: 20261218_0006
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261218_0007"
down_revision: str | None = "20261218_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("job_sources", sa.Column("last_etag", sa.String(255), nullable=True))
    op.add_column("job_sources", sa.Column("last_modified_header", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("job_sources", "last_modified_header")
    op.drop_column("job_sources", "last_etag")
