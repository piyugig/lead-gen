"""Auto-expanding search: search_jobs.expand.

Revision ID: 0008
Revises: 0007
Create Date: 2026-07-25

Milestone 5 makes every search grow outward across the nearest localities until it
reaches its requested lead count, unless the user asks for only the exact location.
That intent is part of the persisted query -- the runner recovers it when it reads
the job back -- so it needs its own column, defaulting to ``true`` (auto-expand).
Existing rows predate the feature; ``true`` reproduces the new default for them
(they are terminal history, so it is cosmetic). The Milestone-2 ``whole_city``
column is superseded and left in place, unread -- dropping a column on SQLite means
rebuilding the table, not worth it for one dead boolean. Added inside a batch.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.add_column(
            sa.Column("expand", sa.Boolean(), nullable=False, server_default=sa.true())
        )


def downgrade() -> None:
    with op.batch_alter_table("search_jobs") as batch:
        batch.drop_column("expand")
