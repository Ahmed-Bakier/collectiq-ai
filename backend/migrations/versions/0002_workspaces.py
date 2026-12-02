"""Workspaces: every row belongs to one workspace; existing data moves to the default workspace.

Revision ID: 0002_workspaces
Revises: 0001_baseline
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision: str = "0002_workspaces"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_WORKSPACE_ID = "default"
SCOPED_TABLES = ("agent_runs", "actions", "audit_events", "autopilot_settings")


def upgrade() -> None:
    workspaces = op.create_table(
        "workspaces",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("clerk_org_id", sa.String(length=64), nullable=True),
        sa.Column("uses_platform_paypal", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
        sa.UniqueConstraint("clerk_org_id", name=op.f("uq_workspaces_clerk_org_id")),
    )
    # The default workspace owns everything created before workspaces existed,
    # and keeps using the PayPal app configured in the environment.
    op.bulk_insert(
        workspaces,
        [
            {
                "id": DEFAULT_WORKSPACE_ID,
                "name": "Default workspace",
                "clerk_org_id": None,
                "uses_platform_paypal": True,
                "created_at": datetime.now(timezone.utc),
            }
        ],
    )

    for table in SCOPED_TABLES:
        # Add as nullable, fill existing rows, then require it.
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("workspace_id", sa.String(length=36), nullable=True))
        op.execute(sa.text(f"UPDATE {table} SET workspace_id = :workspace").bindparams(workspace=DEFAULT_WORKSPACE_ID))
        with op.batch_alter_table(table) as batch:
            batch.alter_column("workspace_id", existing_type=sa.String(length=36), nullable=False)
            batch.create_index(op.f(f"ix_{table}_workspace_id"), ["workspace_id"])
            batch.create_foreign_key(
                op.f(f"fk_{table}_workspace_id_workspaces"), "workspaces", ["workspace_id"], ["id"]
            )

    with op.batch_alter_table("autopilot_settings") as batch:
        batch.create_unique_constraint(op.f("uq_autopilot_settings_workspace_id"), ["workspace_id"])


def downgrade() -> None:
    with op.batch_alter_table("autopilot_settings") as batch:
        batch.drop_constraint(op.f("uq_autopilot_settings_workspace_id"), type_="unique")

    for table in reversed(SCOPED_TABLES):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(op.f(f"fk_{table}_workspace_id_workspaces"), type_="foreignkey")
            batch.drop_index(op.f(f"ix_{table}_workspace_id"))
            batch.drop_column("workspace_id")

    op.drop_table("workspaces")
