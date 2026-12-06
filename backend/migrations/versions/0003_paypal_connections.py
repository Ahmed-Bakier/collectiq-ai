"""PayPal connections: each workspace can connect its own PayPal REST app.

Revision ID: 0003_paypal_connections
Revises: 0002_workspaces
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_paypal_connections"
down_revision: str | None = "0002_workspaces"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paypal_connections",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("client_id", sa.String(length=255), nullable=False),
        sa.Column("client_secret_encrypted", sa.Text(), nullable=False),
        sa.Column("app_id", sa.String(length=64), nullable=True),
        sa.Column("connected_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name=op.f("fk_paypal_connections_workspace_id_workspaces")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paypal_connections")),
        sa.UniqueConstraint("workspace_id", name=op.f("uq_paypal_connections_workspace_id")),
    )
    op.create_index(
        op.f("ix_paypal_connections_workspace_id"), "paypal_connections", ["workspace_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_paypal_connections_workspace_id"), table_name="paypal_connections")
    op.drop_table("paypal_connections")
