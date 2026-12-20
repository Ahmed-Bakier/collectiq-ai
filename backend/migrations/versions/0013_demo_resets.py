"""Daily resets of the shared demo workspace.

Revision ID: 0013_demo_resets
Revises: 0012_demo_features
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_demo_resets"
down_revision: str | None = "0012_demo_features"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "demo_resets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("day", sa.String(length=40), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demo_resets")),
        sa.UniqueConstraint("day", name=op.f("uq_demo_resets_day")),
    )


def downgrade() -> None:
    op.drop_table("demo_resets")
