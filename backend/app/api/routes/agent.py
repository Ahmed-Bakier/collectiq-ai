"""AI agent endpoints."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.agent import CollectionAgent
from app.agent.dependencies import get_llm
from app.agent.llm import LLM
from app.api.dependencies import (
    get_invoice_service,
    get_open_invoice_limit,
    get_today,
    get_workspace_timezone,
    require_ai_allowance,
)
from app.api.workspace import get_session
from app.schemas.agent import AgentRunRequest, AgentRunResponse
from app.services.actions import save_agent_run
from app.services.billing import AIAllowance, UsageService
from app.services.invoices import InvoiceService
from app.services.reminders import last_reminders

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/runs", response_model=AgentRunResponse)
async def create_agent_run(
    request: AgentRunRequest,
    _: Annotated[AIAllowance, Depends(require_ai_allowance)],
    open_invoice_limit: Annotated[int | None, Depends(get_open_invoice_limit)],
    llm: Annotated[LLM, Depends(get_llm)],
    service: Annotated[InvoiceService, Depends(get_invoice_service)],
    today: Annotated[date, Depends(get_today)],
    timezone: Annotated[str, Depends(get_workspace_timezone)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AgentRunResponse:
    """Run the collection agent (one AI action). Proposed actions are stored, never executed here."""
    agent = CollectionAgent(
        llm,
        service,
        today=today,
        timezone=timezone,
        last_reminders=await last_reminders(session),
        open_invoice_limit=open_invoice_limit,
    )
    result = await agent.run(request.message)
    await UsageService(session).add_ai_actions(1)  # Committed with the run.
    await save_agent_run(session, request.message, result)
    return result
