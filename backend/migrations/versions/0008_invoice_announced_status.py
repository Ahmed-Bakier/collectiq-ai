"""Invoice states: remember which status was announced, apart from the status last seen.

The payment check's first run only records statuses. A webhook for an invoice it recorded
as paid must still announce the payment, so "seen" and "announced" are kept apart.

Revision ID: 0008_invoice_announced_status
Revises: 0007_payment_check
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_invoice_announced_status"
down_revision: str | None = "0007_payment_check"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("invoice_states") as batch:
        batch.add_column(sa.Column("announced_status", sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("invoice_states") as batch:
        batch.drop_column("announced_status")
