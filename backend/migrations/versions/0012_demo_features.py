"""Which parts of the app each demo visitor used.

Revision ID: 0012_demo_features
Revises: 0011_demo_requests
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_demo_features"
down_revision: str | None = "0011_demo_requests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("demo_requests") as batch:
        batch.add_column(sa.Column("features_used", sa.String(length=300), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("demo_requests") as batch:
        batch.drop_column("features_used")
