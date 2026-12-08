"""Webhook registration: remember why registering a workspace's PayPal webhook failed.

Revision ID: 0005_webhook_registration
Revises: 0004_workspace_webhooks
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_webhook_registration"
down_revision: str | None = "0004_workspace_webhooks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("paypal_connections") as batch:
        batch.add_column(sa.Column("webhook_error", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("paypal_connections") as batch:
        batch.drop_column("webhook_error")
