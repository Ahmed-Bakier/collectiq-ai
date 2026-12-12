"""Billing: plan, trial and subscription per workspace, and monthly usage counters.

The default workspace (Owlvoice's own) moves to the internal plan: no limits, no billing.
Every other existing workspace starts a fresh 7-day trial from the moment of the upgrade.

Revision ID: 0009_billing
Revises: 0008_invoice_announced_status
Create Date: 2026-12-12
"""

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op

revision: str = "0009_billing"
down_revision: str | None = "0008_invoice_announced_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_WORKSPACE_ID = "default"
TRIAL_DAYS = 7


def upgrade() -> None:
    with op.batch_alter_table("workspaces") as batch:
        batch.add_column(sa.Column("plan", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("subscription_status", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("paypal_subscription_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("billing_interval", sa.String(length=8), nullable=True))
        batch.add_column(sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True))
        batch.create_unique_constraint(op.f("uq_workspaces_paypal_subscription_id"), ["paypal_subscription_id"])

    trial_ends_at = datetime.now(timezone.utc) + timedelta(days=TRIAL_DAYS)
    op.execute(
        sa.text("UPDATE workspaces SET plan = 'trial', trial_ends_at = :ends WHERE id <> :default").bindparams(
            ends=trial_ends_at, default=DEFAULT_WORKSPACE_ID
        )
    )
    op.execute(
        sa.text("UPDATE workspaces SET plan = 'internal' WHERE id = :default").bindparams(default=DEFAULT_WORKSPACE_ID)
    )
    with op.batch_alter_table("workspaces") as batch:
        batch.alter_column("plan", existing_type=sa.String(length=16), nullable=False)

    op.create_table(
        "usage_counters",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("month", sa.String(length=7), nullable=False),
        sa.Column("ai_actions", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name=op.f("fk_usage_counters_workspace_id_workspaces")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_counters")),
        sa.UniqueConstraint("workspace_id", "month", name=op.f("uq_usage_counters_workspace_id")),
    )
    op.create_index(op.f("ix_usage_counters_workspace_id"), "usage_counters", ["workspace_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_usage_counters_workspace_id"), table_name="usage_counters")
    op.drop_table("usage_counters")
    with op.batch_alter_table("workspaces") as batch:
        batch.drop_constraint(op.f("uq_workspaces_paypal_subscription_id"), type_="unique")
        batch.drop_column("current_period_end")
        batch.drop_column("billing_interval")
        batch.drop_column("paypal_subscription_id")
        batch.drop_column("subscription_status")
        batch.drop_column("trial_ends_at")
        batch.drop_column("plan")
