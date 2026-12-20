"""Daily reset of the shared demo workspace (instant demo from the website).

Many visitors share one Sandbox workspace. Once a day (the first demo visit after
midnight in the workspace's timezone) Owlvoice:
- clears what was created there since the first reset: AI runs, proposals and approvals,
  and Activity Log entries. What existed before the first reset (Owlvoice's own history)
  stays, so the baseline is set by turning the demo on, not by a date in the code;
- makes sure one draft invoice is waiting in PayPal Sandbox, so "send invoice" can be tried.

Reminders already sent in PayPal Sandbox stay sent (PayPal has no undo); clearing the local
proposals also clears the 3-day reminder cooldown, so visitors can try reminders again.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.db.models import ActionRecord, AgentRunRecord, AuditEventRecord, DemoResetRecord
from app.db.tenancy import workspace_info
from app.db.types import utc_now
from app.integrations.paypal.exceptions import PayPalError
from app.integrations.paypal.invoices import MAX_PAGE_SIZE, PayPalInvoicesAPI
from app.services.demo import DEMO_WORKSPACE_ID

logger = logging.getLogger(__name__)

# How many invoice pages to look through for an existing draft before creating one.
MAX_DRAFT_SEARCH_PAGES = 5
DRAFT_CLIENT = {
    "business_name": "Harbor & Pine Studio",
    "given_name": "Mia",
    "surname": "Chen",
    "email": "accounts.harborpine@example.com",  # Reserved example.com domain: nobody receives it.
}
DRAFT_ITEM = ("Product photography session", "650.00")
DRAFT_DUE_IN_DAYS = 10


@dataclass(frozen=True)
class DemoResetResult:
    runs: int
    actions: int
    audit_events: int
    draft: str  # "kept" (one exists), "created", "skipped" (no PayPal setup) or "failed".

    def summary(self) -> str:
        return (
            f"Cleared {self.runs} AI runs, {self.actions} proposals, {self.audit_events} Activity Log entries; "
            f"draft invoice {self.draft}."
        )


def demo_day(now: datetime, timezone: str) -> str:
    """The demo workspace's local date, e.g. "2026-12-17" (UTC if the timezone is unknown)."""
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError):
        zone = ZoneInfo("UTC")
    return now.astimezone(zone).date().isoformat()


async def claim_reset(engine: AsyncEngine, day: str, now: datetime) -> int | None:
    """Reserve the reset for `day`. The reset's ID, or None when it was already claimed.

    Uses its own session, so a lost race (rollback) never touches the caller's objects.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session:
        claimed = await session.execute(select(DemoResetRecord.id).where(DemoResetRecord.day == day))
        if claimed.scalar_one_or_none() is not None:
            return None
        record = DemoResetRecord(day=day, started_at=now, status="running", summary="")
        session.add(record)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()  # Another visit claimed it at the same moment.
            return None
        return record.id


async def run_demo_reset(
    engine: AsyncEngine,
    reset_id: int,
    invoices: PayPalInvoicesAPI | None,
    invoicer_email: str | None,
) -> DemoResetResult | None:
    """Do a claimed reset and record how it went. Never raises (it runs in the background)."""
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as directory:
            baseline = (await directory.execute(select(func.min(DemoResetRecord.started_at)))).scalar_one()
        async with sessions(info=workspace_info(DEMO_WORKSPACE_ID)) as session:
            runs, actions, events = await clear_demo_activity(session, baseline)
        draft = await ensure_demo_draft(invoices, invoicer_email)
        result = DemoResetResult(runs=runs, actions=actions, audit_events=events, draft=draft)
        status, summary = "done", result.summary()
    except Exception:  # noqa: BLE001 - a failed reset must not affect visitors; it is logged and recorded.
        logger.exception("Demo reset #%s failed.", reset_id)
        result, status, summary = None, "failed", "The reset failed; see the server log."
    async with sessions() as directory:
        await directory.execute(
            update(DemoResetRecord)
            .where(DemoResetRecord.id == reset_id)
            .values(status=status, summary=summary[:300], finished_at=utc_now())
        )
        await directory.commit()
    logger.info("Demo reset #%s %s. %s", reset_id, status, summary)
    return result


async def clear_demo_activity(session: AsyncSession, baseline: datetime) -> tuple[int, int, int]:
    """Delete AI runs, proposals and Activity Log entries created after the baseline (demo workspace only)."""
    newer_runs = select(AgentRunRecord.id).where(
        AgentRunRecord.workspace_id == DEMO_WORKSPACE_ID, AgentRunRecord.created_at > baseline
    )
    actions = await session.execute(
        delete(ActionRecord).where(
            ActionRecord.workspace_id == DEMO_WORKSPACE_ID,
            (ActionRecord.created_at > baseline) | ActionRecord.run_id.in_(newer_runs),
        )
    )
    runs = await session.execute(
        delete(AgentRunRecord).where(
            AgentRunRecord.workspace_id == DEMO_WORKSPACE_ID,
            AgentRunRecord.created_at > baseline,
            ~AgentRunRecord.id.in_(select(ActionRecord.run_id).where(ActionRecord.workspace_id == DEMO_WORKSPACE_ID)),
        )
    )
    events = await session.execute(
        delete(AuditEventRecord).where(
            AuditEventRecord.workspace_id == DEMO_WORKSPACE_ID, AuditEventRecord.created_at > baseline
        )
    )
    await session.commit()
    return runs.rowcount or 0, actions.rowcount or 0, events.rowcount or 0


async def ensure_demo_draft(invoices: PayPalInvoicesAPI | None, invoicer_email: str | None) -> str:
    """Make sure one draft invoice waits in PayPal Sandbox. Returns what happened."""
    if invoices is None or not (invoicer_email or "").strip():
        return "skipped"
    try:
        for page in range(1, MAX_DRAFT_SEARCH_PAGES + 1):
            listed = await invoices.list_invoices(page=page, page_size=MAX_PAGE_SIZE)
            if any(invoice.status == "DRAFT" for invoice in listed.items):
                return "kept"
            if len(listed.items) < MAX_PAGE_SIZE:
                break
        today = utc_now().astimezone(ZoneInfo("America/Los_Angeles")).date()
        await invoices.create_draft_invoice(
            demo_draft_payload(today, (invoicer_email or "").strip()), request_id=str(uuid.uuid4())
        )
    except PayPalError as exc:
        logger.warning("Demo reset: could not check or create the draft invoice (%s).", type(exc).__name__)
        return "failed"
    return "created"


def demo_draft_payload(invoice_date: date, invoicer_email: str) -> dict[str, object]:
    """PayPal Invoicing v2 body for the demo's draft invoice (US Pacific date, like the seed script)."""
    name, amount = DRAFT_ITEM
    return {
        "detail": {
            # Unique, at most 25 characters (PayPal's limit).
            "invoice_number": f"OV-DEMO-{utc_now():%y%m%d%H%M%S}",
            "invoice_date": invoice_date.isoformat(),
            "currency_code": "USD",
            "note": "Thank you for your business.",
            "memo": "Owlvoice demo data (PayPal Sandbox).",
            "payment_term": {
                "term_type": "DUE_ON_DATE_SPECIFIED",
                "due_date": (invoice_date + timedelta(days=DRAFT_DUE_IN_DAYS)).isoformat(),
            },
        },
        "invoicer": {"business_name": "Owlvoice Demo Studio", "email_address": invoicer_email},
        "primary_recipients": [
            {
                "billing_info": {
                    "name": {"given_name": DRAFT_CLIENT["given_name"], "surname": DRAFT_CLIENT["surname"]},
                    "business_name": DRAFT_CLIENT["business_name"],
                    "email_address": DRAFT_CLIENT["email"],
                }
            }
        ],
        "items": [{"name": name, "quantity": "1", "unit_amount": {"currency_code": "USD", "value": amount}}],
    }
