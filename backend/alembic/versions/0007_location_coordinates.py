"""Location coordinates: locations.latitude / locations.longitude.

Revision ID: 0007
Revises: 0006
Create Date: 2026-07-25

Milestone 5 makes a search expand nearest-first when one location cannot satisfy
the requested lead count. Ranking areas by distance needs a coordinate per
locality, so the catalogue gains ``latitude``/``longitude`` (populated by the
reseed from the GeoNames postal dumps) plus a composite index to back the
bounding-box prefilter in ``nearest_areas``. Both columns are nullable: rows that
predate the reseed carry no coordinate and simply never rank in a nearest query
until the catalogue is reseeded. Added inside a batch for SQLite.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("locations") as batch:
        batch.add_column(sa.Column("latitude", sa.Float(), nullable=True))
        batch.add_column(sa.Column("longitude", sa.Float(), nullable=True))
    op.create_index("ix_locations_lat_lon", "locations", ["latitude", "longitude"])


def downgrade() -> None:
    op.drop_index("ix_locations_lat_lon", table_name="locations")
    with op.batch_alter_table("locations") as batch:
        batch.drop_column("longitude")
        batch.drop_column("latitude")
