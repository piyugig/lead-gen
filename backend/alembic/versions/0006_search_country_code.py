"""Per-search country: search_jobs.country_code.

Revision ID: 0006
Revises: 0005
Create Date: 2026-07-24

Milestone 4 lets each search choose the calling-code region used to normalise
phone numbers ("91" India, "1" USA), so a New York search's American numbers parse.
It is part of the persisted query -- the runner recovers it when it reads the job
back -- so it needs its own column. Existing rows predate the feature and were all
India searches, hence the ``'91'`` default. Added inside a batch for SQLite.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.add_column(
            sa.Column(
                "country_code",
                sa.String(length=4),
                nullable=False,
                server_default="91",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.drop_column("country_code")
