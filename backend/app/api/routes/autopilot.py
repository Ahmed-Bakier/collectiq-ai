"""Collection Autopilot endpoints."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dependencies import get_optional_llm
from app.agent.llm import LLM
from app.api.dependencies import (
    get_ai_allowance,
    get_invoice_service,
    get_open_invoice_limit,
    get_today,
    get_workspace_timezone,
    require_subscription,
)
from app.core.config import get_settings
from app.api.workspace import get_session, get_workspace_paypal_client
from app.integrations.paypal.client import PayPalClient
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.schemas.autopilot import AutopilotRunResponse, AutopilotSettingsResponse, AutopilotSettingsUpdate
from app.services.billing import AIAllowance
from app.services.autopilot import AutopilotService, get_settings_record, settings_response, update_settings
from app.services.invoices import InvoiceService

router = APIRouter(prefix="/autopilot", tags=["autopilot"])

Session = Annotated[AsyncSession, Depends(get_session)]


@router.get("/settings", response_model=AutopilotSettingsResponse)
async def get_autopilot_settings(session: Session) -> AutopilotSettingsResponse:
    record = await get_settings_record(session)
    return settings_response(record, get_settings().autopilot_interval_minutes)


@router.put("/settings", response_model=AutopilotSettingsResponse)
async def update_autopilot_settings(body: AutopilotSettingsUpdate, session: Session) -> AutopilotSettingsResponse:
    return await update_settings(session, body, get_settings().autopilot_interval_minutes)


@router.post("/run", response_model=AutopilotRunResponse, dependencies=[Depends(require_subscription)])
async def run_autopilot(
    session: Session,
    open_invoice_limit: Annotated[int | None, Depends(get_open_invoice_limit)],
    allowance: Annotated[AIAllowance, Depends(get_ai_allowance)],
    service: Annotated[InvoiceService, Depends(get_invoice_service)],
    client: Annotated[PayPalClient, Depends(get_workspace_paypal_client)],
    llm: Annotated[LLM | None, Depends(get_optional_llm)],
    today: Annotated[date, Depends(get_today)],
    timezone: Annotated[str, Depends(get_workspace_timezone)],
) -> AutopilotRunResponse:
    """Run the collection playbook now. Returns proposals, auto-executed actions and skips.

    AI-drafted messages count as AI actions; once they run out, templates are used.
    """
    autopilot = AutopilotService(
        session,
        service,
        PayPalInvoicesAPI(client),
        llm,
        today,
        timezone,
        open_invoice_limit=open_invoice_limit,
        ai_actions_left=allowance.remaining,
    )
    return await autopilot.run(trigger="manual")
