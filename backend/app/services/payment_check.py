"""Payment check: find paid and cancelled invoices that sent Owlvoice no webhook.

PayPal sends invoice webhooks only to the REST app that created the invoice, so invoices a
business creates on PayPal.com (or with another app) never notify Owlvoice. The check reads
the workspace's invoices from PayPal and compares each status with the last one seen:

- an invoice seen for the first time is only remembered (no flood of old payments);
- an invoice that moved to paid or cancelled is announced once, like a webhook would;
- pending reminders for invoices with nothing left to collect are always withdrawn.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WorkspaceRecord
from app.db.tenancy import WORKSPACE
from app.db.types import utc_now
from app.integrations.paypal.exceptions import (
    PayPalAPIError,
    PayPalAuthError,
    PayPalConfigurationError,
    PayPalConnectionError,
    PayPalError,
)
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.schemas.audit import AuditActor, AuditEventType
from app.services.audit import record_event
from app.services.invoice_events import (
    CANCELLED,
    CLOSED_STATUSES,
    FULLY_PAID,
    PAYMENT_STATUSES,
    InvoiceEvents,
)
from app.services.invoices import InvoiceService

logger = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 300
# The first scheduled run waits a little after startup, so the app is ready first.
STARTUP_DELAY_SECONDS = 60

# Runs the check for one workspace with its PayPal invoices API (overridden in tests).
PaymentCheckRunner = Callable[[str, PayPalInvoicesAPI], Awaitable["PaymentCheckResult | None"]]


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

        workspace = await self._workspace()
        if workspace is not None:
            workspace.payment_checked_at = utc_now()
            workspace.payment_check_error = None
        await self._session.commit()
        return PaymentCheckResult(len(invoices), payments, cancellations, withdrawn)

    async def run_safely(self) -> PaymentCheckResult | None:
        """Run the check; a PayPal failure is stored on the workspace instead of raised."""
        try:
            return await self.run()
        except PayPalError as exc:
            await self._session.rollback()
            await self._record_failure(failure_reason(exc))
            return None

    async def _record_failure(self, reason: str) -> None:
        workspace = await self._workspace()
        if workspace is None:
            return
        # Audit only the first failure in a row, not every 15 minutes.
        if workspace.payment_check_error is None:
            record_event(
                self._session,
                event_type=AuditEventType.PAYMENT_CHECK_FAILED,
                actor=AuditActor.SYSTEM,
                message=f"The payment check could not read invoices from PayPal. {reason}",
                details={"reason": reason},
            )
        workspace.payment_checked_at = utc_now()
        workspace.payment_check_error = reason
        await self._session.commit()
        logger.warning("Payment check failed for workspace %s: %s", workspace.id, reason)

    async def _workspace(self) -> WorkspaceRecord | None:
        return await self._session.get(WorkspaceRecord, self._session.info[WORKSPACE])


def failure_reason(exc: PayPalError) -> str:
    """A short, safe explanation of why PayPal could not be read."""
    if isinstance(exc, (PayPalAuthError, PayPalConfigurationError)):
        reason = "PayPal rejected this workspace's app credentials."
    elif isinstance(exc, PayPalConnectionError):
        reason = "Could not reach PayPal."
    elif isinstance(exc, PayPalAPIError):
        reason = f"PayPal answered: {exc}" if str(exc) else f"PayPal returned HTTP {exc.status_code}."
    else:
        reason = "PayPal returned an unexpected error."
    return reason[:MAX_ERROR_LENGTH]


def is_stale(checked_at: datetime | None, interval_minutes: int, now: datetime | None = None) -> bool:
    """True when the workspace has never been checked, or not within the interval."""
    if checked_at is None:
        return True
    return (now or utc_now()) - checked_at >= timedelta(minutes=interval_minutes)


async def check_workspace(workspace_id: str, api: PayPalInvoicesAPI) -> PaymentCheckResult | None:
    """Run the check for one workspace in its own session (background jobs)."""
    from app.db.session import workspace_session

    async with workspace_session(workspace_id) as session:
        return await PaymentCheckService(session, api).run_safely()


# Workspaces whose background check is running in this process: one at a time each.
_running: set[str] = set()


def claim_background_check(workspace_id: str) -> bool:
    """Reserve the workspace for a background check; False if one is already running."""
    if workspace_id in _running:
        return False
    _running.add(workspace_id)
    return True


async def run_background_check(runner: PaymentCheckRunner, workspace_id: str, api: PayPalInvoicesAPI) -> None:
    """Run a check claimed with claim_background_check(); never raises."""
    try:
        await runner(workspace_id, api)
    except Exception:  # noqa: BLE001 - a background check must not break anything else
        logger.exception("Background payment check failed (%s).", workspace_id)
    finally:
        _running.discard(workspace_id)


async def run_scheduled_payment_check() -> None:
    """Check every workspace that can reach PayPal and has access; one failure never stops the others."""
    from app.services.billing import workspace_ids_with_access
    from app.services.paypal_connections import workspace_paypal_clients

    clients = await workspace_paypal_clients()
    with_access = await workspace_ids_with_access()
    for workspace_id, client in clients.items():
        if workspace_id not in with_access or not claim_background_check(workspace_id):
            continue
        await run_background_check(check_workspace, workspace_id, PayPalInvoicesAPI(client))


async def payment_check_scheduler(interval_minutes: int) -> None:
    """Runs the payment check shortly after startup, then every N minutes while the app runs."""
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            await run_scheduled_payment_check()
        except Exception:  # noqa: BLE001 - the scheduler must keep running
            logger.exception("Scheduled payment check failed.")
        await asyncio.sleep(interval_minutes * 60)
