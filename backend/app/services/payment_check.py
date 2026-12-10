"""Payment check: find paid and cancelled invoices that sent Owlvoice no webhook.

PayPal sends invoice webhooks only to the REST app that created the invoice, so invoices a
business creates on PayPal.com (or with another app) never notify Owlvoice. The check reads
the workspace's invoices from PayPal and compares each status with the last one seen:

- an invoice seen for the first time is only remembered (no flood of old payments);
- an invoice that moved to paid or cancelled is announced once, like a webhook would;
- pending reminders for invoices with nothing left to collect are always withdrawn.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WorkspaceRecord
from app.db.tenancy import WORKSPACE
from app.db.types import utc_now
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.services.invoice_events import (
    CANCELLED,
    CLOSED_STATUSES,
    FULLY_PAID,
    PAYMENT_STATUSES,
    InvoiceEvents,
)
from app.services.invoices import InvoiceService


@dataclass(frozen=True)
class PaymentCheckResult:
    checked: int  # invoices read from PayPal
    payments: int  # newly paid invoices announced
    cancellations: int  # newly cancelled invoices announced
    withdrawn: int  # pending reminders withdrawn for invoices already closed


class PaymentCheckService:
    """Runs the check for the session's workspace (one session = one workspace)."""

    def __init__(self, session: AsyncSession, invoices_api: PayPalInvoicesAPI) -> None:
        self._session = session
        self._api = invoices_api

    async def run(self) -> PaymentCheckResult:
        invoices = await InvoiceService(self._api).list_all_raw_invoices()
        events = InvoiceEvents(self._session)
        known = await events.last_statuses()
        payments = cancellations = withdrawn = 0

        for invoice in invoices:
            status = invoice.status.upper()
            previous = known.get(invoice.id)
            if previous is not None and previous != status and status in PAYMENT_STATUSES and previous not in FULLY_PAID:
                # The list leaves out payment details: read the invoice for the amount.
                await events.payment_received(await self._api.get_invoice(invoice.id), "payment_check")
                payments += 1
            elif previous is not None and previous != status and status == CANCELLED:
                await events.cancelled(invoice, "payment_check")
                cancellations += 1
            elif status in CLOSED_STATUSES:
                # Safety net: nothing stays pending for an invoice with nothing left to collect.
                reason = "the invoice was cancelled" if status == CANCELLED else "the invoice was paid"
                withdrawn += await events.withdraw_pending(invoice.id, reason, "payment_check")
            await events.remember(invoice.id, status)

        workspace = await self._session.get(WorkspaceRecord, self._session.info[WORKSPACE])
        if workspace is not None:
            workspace.payment_checked_at = utc_now()
            workspace.payment_check_error = None
        await self._session.commit()
        return PaymentCheckResult(len(invoices), payments, cancellations, withdrawn)
