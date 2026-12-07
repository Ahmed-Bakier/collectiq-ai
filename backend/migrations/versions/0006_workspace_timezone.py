"""Workspace timezone: each workspace has its own "today".

Existing workspaces keep the timezone they were using: the server's BUSINESS_TIMEZONE.

Revision ID: 0006_workspace_timezone
Revises: 0005_webhook_registration
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.config import get_settings

revision: str = "0006_workspace_timezone"
down_revision: str | None = "0005_webhook_registration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("workspaces") as batch:
        batch.add_column(sa.Column("timezone", sa.String(length=64), nullable=True))
    op.execute(
        sa.text("UPDATE workspaces SET timezone = :timezone").bindparams(timezone=get_settings().business_timezone)
    )
    with op.batch_alter_table("workspaces") as batch:
        batch.alter_column("timezone", existing_type=sa.String(length=64), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("workspaces") as batch:
        batch.drop_column("timezone")
