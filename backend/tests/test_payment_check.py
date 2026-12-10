"""Payment check: paid and cancelled invoices are found without a webhook, announced once, per workspace."""

import asyncio
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ActionRecord, AgentRunRecord, AuditEventRecord, WorkspaceRecord
from app.db.tenancy import DEFAULT_WORKSPACE_ID, workspace_info
from app.db.types import utc_now
from app.integrations.paypal.invoices import PayPalInvoicesAPI
from app.integrations.paypal.webhooks import VERIFY_PATH
from app.services.payment_check import PaymentCheckResult, PaymentCheckService
from app.services.webhooks import PayPalWebhookService
from tests.fakes import make_paypal_client
from tests.paypal_state_fake import FakeInvoiceBook, invoice_json
from tests.test_webhooks import HEADERS

OPEN, OTHER, OLD = "INV2-OPEN-0001", "INV2-OPEN-0002", "INV2-PAID-0003"
BETA = "ws-beta"


@pytest.fixture
def book() -> FakeInvoiceBook:
    return FakeInvoiceBook([
        invoice_json(OPEN, "SENT", "2026-11-20", "250.00", "Small Co"),
        invoice_json(OTHER, "SENT", "2026-11-25", "80.00", "Tiny LLC"),
        invoice_json(OLD, "PAID", "2026-10-01", "500.00", "Old Client"),
    ])


@pytest.fixture(autouse=True)
def beta_workspace(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id=BETA, name="Beta", uses_platform_paypal=False, created_at=utc_now()))
            await session.commit()

    asyncio.run(create())


def pay(book: FakeInvoiceBook, invoice_id: str) -> None:
    """The client pays in full on PayPal.com (no webhook for Owlvoice)."""
    invoice = book.invoices[invoice_id]
    invoice["status"] = "PAID"
    invoice["payments"] = {"paid_amount": dict(invoice["amount"]), "transactions": []}
    invoice["due_amount"] = {"currency_code": "USD", "value": "0.00"}


def check(db: async_sessionmaker[AsyncSession], book: FakeInvoiceBook, workspace: str = DEFAULT_WORKSPACE_ID
          ) -> PaymentCheckResult:
    async def run() -> PaymentCheckResult:
        async with db(info=workspace_info(workspace)) as session:
            return await PaymentCheckService(session, PayPalInvoicesAPI(book.client())).run()

    return asyncio.run(run())


def add_pending_action(db: async_sessionmaker[AsyncSession], invoice_id: str, workspace: str = DEFAULT_WORKSPACE_ID
                       ) -> None:
    async def add() -> None:
        async with db(info=workspace_info(workspace)) as session:
            run = AgentRunRecord(id=f"run-{workspace}-{invoice_id}", user_message="", summary="", status="completed",
                                 model="test", tool_calls=[], created_at=utc_now())
            session.add(run)
            session.add(ActionRecord(
                id=f"action-{workspace}-{invoice_id}", run_id=run.id, action_type="send_reminder",
                invoice_id=invoice_id, reason="Overdue", parameters={}, parameters_hash="0" * 64,
                created_at=utc_now(), expires_at=utc_now() + timedelta(days=7),
            ))
            await session.commit()

    asyncio.run(add())


def audit(db: async_sessionmaker[AsyncSession], workspace: str = DEFAULT_WORKSPACE_ID) -> list[AuditEventRecord]:
    async def load() -> list[AuditEventRecord]:
        async with db(info=workspace_info(workspace)) as session:
            return list((await session.execute(select(AuditEventRecord).order_by(AuditEventRecord.id))).scalars())

    return asyncio.run(load())


def action_status(db: async_sessionmaker[AsyncSession], invoice_id: str, workspace: str = DEFAULT_WORKSPACE_ID) -> str:
    async def load() -> str:
        async with db(info=workspace_info(workspace)) as session:
            action = (await session.execute(select(ActionRecord).where(ActionRecord.invoice_id == invoice_id))).scalar_one()
            return action.approval_status

    return asyncio.run(load())


def test_first_run_remembers_invoices_without_announcing_old_payments(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    result = check(db_sessionmaker, book)

    assert result == PaymentCheckResult(checked=3, payments=0, cancellations=0, withdrawn=0)
    assert audit(db_sessionmaker) == []


def test_invoice_paid_on_paypal_com_is_announced_once_and_withdraws_reminders(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    check(db_sessionmaker, book)
    add_pending_action(db_sessionmaker, OPEN)
    pay(book, OPEN)

    first = check(db_sessionmaker, book)
    again = check(db_sessionmaker, book)

    assert (first.payments, again.payments) == (1, 0)
    assert action_status(db_sessionmaker, OPEN) == "superseded"
    events = [(event.event_type, event.message) for event in audit(db_sessionmaker)]
    assert events == [
        ("payment_received",
         "Payment received from Small Co for invoice CIQ-0001: 250.00 USD (PayPal status PAID)."),
        ("action_superseded",
         "Withdrawn: the invoice was paid (payment check). No approval is needed anymore."),
    ]
    assert audit(db_sessionmaker)[0].details["source"] == "payment_check"


def test_payment_found_by_the_webhook_is_not_announced_again(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    check(db_sessionmaker, book)
    pay(book, OPEN)
    webhook(db_sessionmaker, book, OPEN)

    assert check(db_sessionmaker, book).payments == 0
    assert [event.event_type for event in audit(db_sessionmaker)] == ["payment_received"]
    assert audit(db_sessionmaker)[0].details["source"] == "webhook"


def test_payment_found_by_the_check_is_not_announced_again_by_the_webhook(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    check(db_sessionmaker, book)
    pay(book, OPEN)
    check(db_sessionmaker, book)

    webhook(db_sessionmaker, book, OPEN)

    assert [event.event_type for event in audit(db_sessionmaker)] == ["payment_received"]


def test_webhook_still_announces_a_payment_the_first_run_only_recorded(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    # Seen live on 2026-12-10: the invoice was paid seconds before the workspace's first check,
    # which recorded it as paid (a baseline); the webhook that followed must still announce it.
    add_pending_action(db_sessionmaker, OPEN)
    pay(book, OPEN)
    check(db_sessionmaker, book)

    webhook(db_sessionmaker, book, OPEN)
    check(db_sessionmaker, book)

    types = [event.event_type for event in audit(db_sessionmaker)]
    assert types.count("payment_received") == 1
    assert types.count("action_superseded") == 1  # Withdrawn by the first run's safety net.
    assert action_status(db_sessionmaker, OPEN) == "superseded"


def test_cancelled_invoice_withdraws_pending_reminders(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    check(db_sessionmaker, book)
    add_pending_action(db_sessionmaker, OTHER)
    book.invoices[OTHER]["status"] = "CANCELLED"

    result = check(db_sessionmaker, book)

    assert result.cancellations == 1
    assert action_status(db_sessionmaker, OTHER) == "superseded"
    assert [event.event_type for event in audit(db_sessionmaker)] == ["invoice_cancelled", "action_superseded"]


def test_reminders_for_invoices_already_paid_are_withdrawn_on_the_first_run(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    add_pending_action(db_sessionmaker, OLD)

    result = check(db_sessionmaker, book)

    assert (result.payments, result.withdrawn) == (0, 1)
    assert action_status(db_sessionmaker, OLD) == "superseded"


def test_each_workspace_is_checked_on_its_own(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    check(db_sessionmaker, book)
    add_pending_action(db_sessionmaker, OPEN, workspace=BETA)
    pay(book, OPEN)

    check(db_sessionmaker, book)  # The default workspace only.

    assert [event.event_type for event in audit(db_sessionmaker)] == ["payment_received"]
    assert audit(db_sessionmaker, BETA) == []
    assert action_status(db_sessionmaker, OPEN, BETA) == "pending"
    # Beta's first run is a baseline of its own, so its paid invoice is not announced there either,
    # but its pending reminder for a paid invoice is withdrawn by the safety net.
    assert check(db_sessionmaker, book, BETA).withdrawn == 1


def test_a_run_records_when_the_workspace_was_checked(
    db_sessionmaker: async_sessionmaker[AsyncSession], book: FakeInvoiceBook
) -> None:
    check(db_sessionmaker, book)

    async def load() -> WorkspaceRecord | None:
        async with db_sessionmaker() as session:
            return await session.get(WorkspaceRecord, DEFAULT_WORKSPACE_ID)

    workspace = asyncio.run(load())
    assert workspace is not None and workspace.payment_checked_at is not None
    assert workspace.payment_check_error is None


def webhook(db: async_sessionmaker[AsyncSession], book: FakeInvoiceBook, invoice_id: str) -> None:
    """Deliver a signed INVOICING.INVOICE.PAID event for the invoice, as PayPal would."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == VERIFY_PATH:
            return httpx.Response(200, json={"verification_status": "SUCCESS"})
        return book.handle(request)

    event: dict[str, Any] = {"id": f"WH-{invoice_id}", "event_type": "INVOICING.INVOICE.PAID",
                             "resource": {"id": invoice_id}}

    async def run() -> None:
        async with db(info=workspace_info(DEFAULT_WORKSPACE_ID)) as session:
            await PayPalWebhookService(session, make_paypal_client(handle), "WH-ID").handle(
                HEADERS, json.dumps(event).encode()
            )

    asyncio.run(run())
