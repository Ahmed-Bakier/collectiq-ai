"""Payment check: last PayPal status seen per invoice, and when each workspace was last checked.

Revision ID: 0007_payment_check
Revises: 0006_workspace_timezone
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_payment_check"
down_revision: str | None = "0006_workspace_timezone"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "invoice_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name=op.f("fk_invoice_states_workspace_id_workspaces")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_states")),
        sa.UniqueConstraint("workspace_id", "invoice_id", name=op.f("uq_invoice_states_workspace_id")),
    )
    op.create_index(op.f("ix_invoice_states_workspace_id"), "invoice_states", ["workspace_id"], unique=False)

    with op.batch_alter_table("workspaces") as batch:
        batch.add_column(sa.Column("payment_checked_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("payment_check_error", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("workspaces") as batch:
        batch.drop_column("payment_check_error")
        batch.drop_column("payment_checked_at")
    op.drop_index(op.f("ix_invoice_states_workspace_id"), table_name="invoice_states")
    op.drop_table("invoice_states")
