"""Workspace webhooks: each PayPal connection gets its own webhook URL and webhook ID.

Revision ID: 0004_workspace_webhooks
Revises: 0003_paypal_connections
Create Date: 2026-12-07
"""

import secrets
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_workspace_webhooks"
down_revision: str | None = "0003_paypal_connections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Add as nullable, give every existing connection its own random key, then require it.
    with op.batch_alter_table("paypal_connections") as batch:
        batch.add_column(sa.Column("webhook_key", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("webhook_id", sa.String(length=64), nullable=True))

    bind = op.get_bind()
    connection_ids = bind.execute(sa.text("SELECT id FROM paypal_connections")).scalars().all()
    for connection_id in connection_ids:
        bind.execute(
            sa.text("UPDATE paypal_connections SET webhook_key = :key WHERE id = :id"),
            {"key": secrets.token_urlsafe(32), "id": connection_id},
        )

    with op.batch_alter_table("paypal_connections") as batch:
        batch.alter_column("webhook_key", existing_type=sa.String(length=64), nullable=False)
        batch.create_unique_constraint(op.f("uq_paypal_connections_webhook_key"), ["webhook_key"])

    with op.batch_alter_table("webhook_events") as batch:
        batch.add_column(sa.Column("workspace_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("webhook_events") as batch:
        batch.drop_column("workspace_id")

    with op.batch_alter_table("paypal_connections") as batch:
        batch.drop_constraint(op.f("uq_paypal_connections_webhook_key"), type_="unique")
        batch.drop_column("webhook_id")
        batch.drop_column("webhook_key")
