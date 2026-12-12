"""Payment check: when the workspace was last compared with PayPal, and running it now."""

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_invoice_service, require_subscription
from app.api.workspace import get_current_workspace, get_session
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, TooManyRequestsError
from app.db.models import WorkspaceRecord
from app.db.types import utc_now
from app.services.invoices import InvoiceService
from app.services.payment_check import PaymentCheckService

router = APIRouter(prefix="/payments", tags=["payments"])

# "Check now" runs at most once a minute per workspace.
MIN_SECONDS_BETWEEN_CHECKS = 60


class PaymentCheckStatus(BaseModel):
    # How often the check runs in the background (0 = only on demand).
    interval_minutes: int
    checked_at: datetime | None
    # Why the last check failed (safe to display); empty when it worked.
    error: str | None


class PaymentCheckRun(PaymentCheckStatus):
    # Counts from this run (empty when it failed).
    checked: int | None = None
    payments: int | None = None
    cancellations: int | None = None
    withdrawn: int | None = None


def _status(workspace: WorkspaceRecord) -> PaymentCheckStatus:
    return PaymentCheckStatus(
        interval_minutes=get_settings().payment_check_interval_minutes,
        checked_at=workspace.payment_checked_at,
        error=workspace.payment_check_error,
    )


@router.get("/check", response_model=PaymentCheckStatus)
async def get_payment_check(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaymentCheckStatus:
    record = await session.get(WorkspaceRecord, workspace.id)
    return _status(record or workspace)


@router.post("/check", response_model=PaymentCheckRun, dependencies=[Depends(require_subscription)])
async def run_payment_check(
    workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)],
    session: Annotated[AsyncSession, Depends(get_session)],
    service: Annotated[InvoiceService, Depends(get_invoice_service)],
) -> PaymentCheckRun:
    """Compare the workspace's invoices with PayPal now (any member, once a minute)."""
    record = await session.get(WorkspaceRecord, workspace.id)
    if record is None:
        raise NotFoundError("Workspace not found.")
    last = record.payment_checked_at
    if last is not None and utc_now() - last < timedelta(seconds=MIN_SECONDS_BETWEEN_CHECKS):
        raise TooManyRequestsError("Checked less than a minute ago. Try again shortly.")

    result = await PaymentCheckService(session, service.api).run_safely()
    status = _status(record)
    if result is None:
        return PaymentCheckRun(**status.model_dump())
    return PaymentCheckRun(
        **status.model_dump(),
        checked=result.checked,
        payments=result.payments,
        cancellations=result.cancellations,
        withdrawn=result.withdrawn,
    )
