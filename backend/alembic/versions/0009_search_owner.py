"""Multi-tenancy: search_jobs.owner_id.

Revision ID: 0009
Revises: 0008
Create Date: 2026-07-25

Milestone 6 makes the backend multi-tenant: every job belongs to the user who
submitted it, and results/list/export are scoped by that owner. Existing rows
predate authentication and belong to the anonymous ``"local"`` owner, hence the
default. Indexed because the recent-jobs list filters on it. Added inside a batch.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.add_column(
            sa.Column("owner_id", sa.String(), nullable=False, server_default="local")
        )
    op.create_index("ix_search_jobs_owner_id", "search_jobs", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_search_jobs_owner_id", table_name="search_jobs")
    with op.batch_alter_table("search_jobs") as batch:
        batch.drop_column("owner_id")
