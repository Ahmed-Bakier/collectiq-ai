"""Invoice endpoints. PayPal is the source of truth for all invoice data."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import (
    get_invoice_service,
    get_open_invoice_limit,
    get_today,
    get_workspace_timezone,
    refresh_payments_if_stale,
)
from app.schemas.analysis import InvoiceAnalysisResponse
from app.schemas.invoices import InvoiceListResponse
from app.services.invoice_analysis import analyze_invoices
from app.services.invoices import InvoiceService

router = APIRouter(prefix="/invoices", tags=["invoices"])


@router.get("", response_model=InvoiceListResponse)
async def list_invoices(
    service: Annotated[InvoiceService, Depends(get_invoice_service)],
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> InvoiceListResponse:
    """List invoices from PayPal, normalized for the Owlvoice UI."""
    return await service.list_invoices(page=page, page_size=page_size)


@router.get(
    "/analysis", response_model=InvoiceAnalysisResponse, dependencies=[Depends(refresh_payments_if_stale)]
)
async def analyze_all_invoices(
    service: Annotated[InvoiceService, Depends(get_invoice_service)],
    today: Annotated[date, Depends(get_today)],
    timezone: Annotated[str, Depends(get_workspace_timezone)],
    open_invoice_limit: Annotated[int | None, Depends(get_open_invoice_limit)],
) -> InvoiceAnalysisResponse:
    """Deterministic collection analysis of the PayPal invoices, within the plan's open-invoice limit."""
    invoices = await service.list_all_invoices()
    return analyze_invoices(invoices, today=today, timezone=timezone, open_invoice_limit=open_invoice_limit)
