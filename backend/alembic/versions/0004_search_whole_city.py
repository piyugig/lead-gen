"""Whole-city search flag: search_jobs.whole_city.

Revision ID: 0004
Revises: 0003
Create Date: 2026-07-22

Milestone 2 (F3) adds a single boolean to `search_jobs`: whether the job was a
"whole city" search that fanned out across a district's localities. It is part of
the persisted query, so the runner recovers the intent when it reads the job back.
Existing rows predate the feature and are single-area, hence the ``false`` default.
The column is added and dropped inside a batch so SQLite -- which cannot alter a
table in place -- rebuilds it cleanly.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.add_column(
            sa.Column(
                "whole_city",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.drop_column("whole_city")
