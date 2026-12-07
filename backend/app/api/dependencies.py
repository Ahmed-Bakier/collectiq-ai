"""Shared FastAPI dependencies for API routes."""

from datetime import date
from typing import Annotated

from fastapi import Depends

from app.api.workspace import get_current_workspace, get_workspace_paypal_client
from app.core.config import get_settings
from app.core.timezones import today_in
from app.db.models import WorkspaceRecord
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.services.invoices import InvoiceService


def get_invoice_service(
    client: Annotated[PayPalClient, Depends(get_workspace_paypal_client)],
) -> InvoiceService:
    return InvoiceService(PayPalInvoicesAPI(client))


def get_workspace_timezone(workspace: Annotated[WorkspaceRecord, Depends(get_current_workspace)]) -> str:
    """The timezone that defines "today" for the current workspace."""
    return workspace.timezone or get_settings().business_timezone


def get_today(timezone: Annotated[str, Depends(get_workspace_timezone)]) -> date:
    """Today's date in the current workspace's timezone (overridden in tests)."""
    return today_in(timezone)
