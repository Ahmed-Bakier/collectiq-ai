"""What happens when an invoice is paid or cancelled in PayPal, whoever finds out first.

PayPal webhooks (app/services/webhooks.py) and the payment check (app/services/payment_check.py)
both report invoice changes here. The last PayPal status seen for each invoice is kept, so a
payment or a cancellation is announced once, and pending reminders for it are withdrawn.
"""

from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ActionRecord, InvoiceStateRecord
from app.db.types import utc_now
from app.integrations.paypal.schemas import PayPalInvoice
from app.schemas.actions import ApprovalStatus
from app.schemas.audit import AuditActor, AuditEventType
from app.services.audit import record_event
from app.services.client_insights import client_key
from app.services.invoices import to_invoice_summary

FULLY_PAID = frozenset({"PAID", "MARKED_AS_PAID", "PAID_EXTERNAL"})
PAYMENT_STATUSES = FULLY_PAID | {"PARTIALLY_PAID"}
CANCELLED = "CANCELLED"
# Nothing is left to collect: pending reminders for these invoices are withdrawn.
CLOSED_STATUSES = FULLY_PAID | {CANCELLED}

# Where Owlvoice learned about the change.
Source = Literal["webhook", "payment_check"]
SOURCE_LABELS: dict[str, str] = {"webhook": "PayPal webhook", "payment_check": "payment check"}


class InvoiceEvents:
    """Announces payments and cancellations for the current workspace (one session = one workspace)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def last_statuses(self) -> dict[str, str]:
        """The last PayPal status seen for every invoice of the workspace."""
        rows = await self._session.execute(select(InvoiceStateRecord.invoice_id, InvoiceStateRecord.status))
        return {invoice_id: status for invoice_id, status in rows.all()}

    async def already_announced(self, invoice_id: str, status: str) -> bool:
        """True when this status was already announced for the invoice (by a webhook or the check).

        A status the payment check only recorded on its first run was never announced.
        """
        record = await self._state(invoice_id)
        return record is not None and record.announced_status == status

    async def remember(self, invoice_id: str, status: str) -> None:
        """Store the status seen now (the next change is compared with it)."""
        record = await self._state(invoice_id)
        if record is None:
            self._session.add(InvoiceStateRecord(invoice_id=invoice_id, status=status, seen_at=utc_now()))
        elif record.status != status:
            record.status = status
            record.seen_at = utc_now()

    async def payment_received(self, invoice: PayPalInvoice, source: Source, paypal_event: str | None = None) -> None:
        """Record the payment; when the invoice is fully paid, withdraw its pending reminders."""
        status = invoice.status.upper()
        client, number = _describe(invoice)
        paid = invoice.payments.paid_amount if invoice.payments else None
        amount = f"{paid.value} {paid.currency_code}" if paid else "a payment"
        details = {"status": status, "source": source}
        if paypal_event:
            details["paypal_event"] = paypal_event
        record_event(
            self._session,
            event_type=AuditEventType.PAYMENT_RECEIVED,
            actor=AuditActor.SYSTEM,
            invoice_id=invoice.id,
            message=f"Payment received from {client} for invoice {number}: {amount} (PayPal status {status}).",
            details=details,
        )
        await self._mark_announced(invoice.id, status)
        if status in FULLY_PAID:
            await self.withdraw_pending(invoice.id, "the invoice was paid", source)

    async def cancelled(self, invoice: PayPalInvoice, source: Source, paypal_event: str | None = None) -> None:
        client, number = _describe(invoice)
        details = {"status": invoice.status.upper(), "source": source}
        if paypal_event:
            details["paypal_event"] = paypal_event
        record_event(
            self._session,
            event_type=AuditEventType.WEBHOOK_RECEIVED if source == "webhook" else AuditEventType.INVOICE_CANCELLED,
            actor=AuditActor.SYSTEM,
            invoice_id=invoice.id,
            message=f"Invoice {number} for {client} was cancelled in PayPal.",
            details=details,
        )
        await self._mark_announced(invoice.id, invoice.status.upper())
        await self.withdraw_pending(invoice.id, "the invoice was cancelled", source)

    async def withdraw_pending(self, invoice_id: str, reason: str, source: Source) -> int:
        """Withdraw reminders still waiting for approval on this invoice. Returns how many."""
        result = await self._session.execute(
            select(ActionRecord).where(
                ActionRecord.invoice_id == invoice_id,
                ActionRecord.approval_status == ApprovalStatus.PENDING.value,
            )
        )
        withdrawn = 0
        for action in result.scalars():
            action.approval_status = ApprovalStatus.SUPERSEDED.value
            record_event(
                self._session,
                event_type=AuditEventType.ACTION_SUPERSEDED,
                actor=AuditActor.SYSTEM,
                run_id=action.run_id,
                action_id=action.id,
                invoice_id=invoice_id,
                message=f"Withdrawn: {reason} ({SOURCE_LABELS[source]}). No approval is needed anymore.",
                details={"reason": reason, "source": source},
            )
            withdrawn += 1
        return withdrawn

    async def _mark_announced(self, invoice_id: str, status: str) -> None:
        record = await self._state(invoice_id)
        if record is None:
            record = InvoiceStateRecord(invoice_id=invoice_id, status=status, seen_at=utc_now())
            self._session.add(record)
        record.status = status
        record.announced_status = status

    async def _state(self, invoice_id: str) -> InvoiceStateRecord | None:
        result = await self._session.execute(
            select(InvoiceStateRecord).where(InvoiceStateRecord.invoice_id == invoice_id)
        )
        return result.scalar_one_or_none()


def _describe(invoice: PayPalInvoice) -> tuple[str, str]:
    """The client's name and the invoice number, for messages."""
    summary = to_invoice_summary(invoice)
    return client_key(summary), summary.invoice_number or invoice.id
