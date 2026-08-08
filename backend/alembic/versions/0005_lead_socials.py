"""Social/contact profiles: leads.socials.

Revision ID: 0005
Revises: 0004
Create Date: 2026-07-24

Milestone 4 adds a JSON column to `leads` holding the social/contact profiles
(Instagram, WhatsApp, LinkedIn, Facebook, Twitter/X, YouTube) harvested from a
business's website during enrichment, keyed by platform. Existing rows predate the
feature, hence the ``'{}'`` default. Added inside a batch so SQLite rebuilds the
table cleanly.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch:
        batch.add_column(
            sa.Column("socials", sa.JSON(), nullable=False, server_default=sa.text("'{}'"))
        )


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch:
        batch.drop_column("socials")
