"""PayPal Subscriptions: subscribe, return from PayPal, change plan, cancel, billing webhooks (issue #55)."""

import asyncio
import json
import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import Principal, get_principal
from app.api.routes.billing import get_subscriptions_api
from app.api.workspace import get_current_workspace
from app.core.config import get_settings
from app.db.models import AuditEventRecord, WebhookEventRecord, WorkspaceRecord
from app.db.tenancy import ALL_WORKSPACES, workspace_info
from app.db.types import utc_now
from app.integrations.paypal.dependencies import get_paypal_client
from app.integrations.paypal.subscriptions import PayPalSubscriptionsAPI
from app.main import app
from app.services.billing import AccessStatus, access_status
from tests.fakes import make_paypal_client

WS = "ws-sub"
OTHER = "ws-other-sub"
PLANS = {
    "paypal_plan_pro_monthly": "P-PROMONTHLY01",
    "paypal_plan_pro_yearly": "P-PROYEARLY001",
    "paypal_plan_agency_monthly": "P-AGENCYMONTH1",
    "paypal_plan_agency_yearly": "P-AGENCYYEAR01",
}
SUB = "I-SUBSCRIPT0001"
NEXT_BILLING = datetime(2027, 1, 12, 10, 0, tzinfo=timezone.utc)
VERIFY_PATH = "/v1/notifications/verify-webhook-signature"
HEADERS = {
    "paypal-auth-algo": "SHA256withRSA",
    "paypal-cert-url": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1",
    "paypal-transmission-id": "TRANSMISSION-1",
    "paypal-transmission-sig": "signature",
    "paypal-transmission-time": "2026-12-12T10:00:00Z",
}


class FakeSubscriptions:
    """A stateful stand-in for PayPal's Subscriptions API."""

    def __init__(self) -> None:
        self.subscriptions: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.created = 0

    def add(self, subscription_id: str = SUB, *, status: str = "ACTIVE", plan_id: str = "P-PROMONTHLY01",
            custom_id: str = WS, failed: int = 0, next_billing: datetime | None = NEXT_BILLING) -> dict[str, Any]:
        billing_info: dict[str, Any] = {"failed_payments_count": failed}
        if next_billing is not None:
            billing_info["next_billing_time"] = next_billing.isoformat().replace("+00:00", "Z")
        self.subscriptions[subscription_id] = {
            "id": subscription_id, "status": status, "plan_id": plan_id, "custom_id": custom_id,
            "billing_info": billing_info,
        }
        return self.subscriptions[subscription_id]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, path, body))
        if path == VERIFY_PATH:
            return httpx.Response(200, json={"verification_status": "SUCCESS"})
        if request.method == "POST" and path == "/v1/billing/subscriptions":
            self.created += 1
            subscription_id = f"I-NEWSUBSCR{self.created:04d}"
            self.add(subscription_id, status="APPROVAL_PENDING", plan_id=body["plan_id"], custom_id=body["custom_id"],
                     next_billing=None)
            return httpx.Response(201, json={
                **self.subscriptions[subscription_id],
                "links": [{"href": f"https://www.sandbox.paypal.com/webapps/billing/subscriptions?ba_token=BA-{self.created}",
                           "rel": "approve"}],
            })
        match = re.fullmatch(r"/v1/billing/subscriptions/(I-[A-Z0-9]+)(/revise|/cancel)?", path)
        if match is None or match.group(1) not in self.subscriptions:
            return httpx.Response(404, json={"name": "RESOURCE_NOT_FOUND"})
        subscription = self.subscriptions[match.group(1)]
        if match.group(2) == "/revise":
            return httpx.Response(200, json={
                "plan_id": body["plan_id"],
                "links": [{"href": "https://www.sandbox.paypal.com/webapps/billing/subscriptions/update?ba_token=BA-REV",
                           "rel": "approve"}],
            })
        if match.group(2) == "/cancel":
            subscription["status"] = "CANCELLED"
            subscription["billing_info"].pop("next_billing_time", None)  # PayPal drops it after a cancellation.
            return httpx.Response(204)
        return httpx.Response(200, json=subscription)

    def writes(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [request for request in self.requests if request[0] == "POST" and request[1] != VERIFY_PATH]


@pytest.fixture
def paypal(monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]) -> Iterator[FakeSubscriptions]:
    for name, value in PLANS.items():
        monkeypatch.setattr(get_settings(), name, value)
    monkeypatch.setattr(get_settings(), "paypal_webhook_id", "WH-TEST")
    monkeypatch.setattr(get_settings(), "public_base_url", "https://app.owlvoice.test")
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: db_sessionmaker)

    async def create() -> None:
        async with db_sessionmaker() as session:
            session.add(WorkspaceRecord(id=WS, name="Sub Co", uses_platform_paypal=False, created_at=utc_now()))
            session.add(WorkspaceRecord(id=OTHER, name="Other Co", uses_platform_paypal=False, created_at=utc_now()))
            await session.commit()

    asyncio.run(create())
    fake = FakeSubscriptions()
    app.dependency_overrides[get_subscriptions_api] = lambda: PayPalSubscriptionsAPI(make_paypal_client(fake.handle))
    app.dependency_overrides[get_paypal_client] = lambda: make_paypal_client(fake.handle)
    yield fake


def act_as(workspace_id: str = WS, role: str = "admin") -> TestClient:
    record = WorkspaceRecord(id=workspace_id, name=workspace_id, uses_platform_paypal=False, created_at=utc_now(),
                             plan="trial", trial_ends_at=utc_now() + timedelta(days=7))
    app.dependency_overrides[get_current_workspace] = lambda: record
    app.dependency_overrides[get_principal] = lambda: Principal(user_id="user_1", org_id=f"org_{workspace_id}",
                                                                org_role=role)
    return TestClient(app)


def load(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str = WS) -> WorkspaceRecord:
    async def read() -> WorkspaceRecord:
        async with db_sessionmaker() as session:
            record = await session.get(WorkspaceRecord, workspace_id)
            assert record is not None
            return record

    return asyncio.run(read())


def update(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str = WS, **fields: Any) -> None:
    async def write() -> None:
        async with db_sessionmaker() as session:
            record = await session.get(WorkspaceRecord, workspace_id)
            assert record is not None
            for key, value in fields.items():
                setattr(record, key, value)
            await session.commit()

    asyncio.run(write())


def audit(db_sessionmaker: async_sessionmaker[AsyncSession], workspace_id: str = WS) -> list[AuditEventRecord]:
    async def read() -> list[AuditEventRecord]:
        async with db_sessionmaker(info=workspace_info(workspace_id)) as session:
            return list((await session.execute(select(AuditEventRecord).order_by(AuditEventRecord.id))).scalars())

    return asyncio.run(read())


def paying(db_sessionmaker: async_sessionmaker[AsyncSession], **fields: Any) -> None:
    values: dict[str, Any] = {"plan": "pro", "billing_interval": "monthly", "subscription_status": "active",
                              "paypal_subscription_id": SUB, "current_period_end": NEXT_BILLING}
    values.update(fields)
    update(db_sessionmaker, **values)


def webhook(event_type: str, resource: dict[str, Any], event_id: str = "WH-EVENT-1") -> httpx.Response:
    event = {"id": event_id, "event_type": event_type, "resource": resource}
    return TestClient(app).post("/api/webhooks/paypal", content=json.dumps(event), headers=HEADERS)


# ---------- Subscribe ----------


def test_subscribe_returns_paypal_approval_link(paypal: FakeSubscriptions) -> None:
    response = act_as().post("/api/billing/subscribe", json={"plan": "agency", "interval": "yearly"})

    assert response.status_code == 200
    assert response.json()["approval_url"].startswith("https://www.sandbox.paypal.com/")
    [(_, path, body)] = paypal.writes()
    assert path == "/v1/billing/subscriptions"
    assert body["plan_id"] == "P-AGENCYYEAR01"
    assert body["custom_id"] == WS
    assert body["application_context"]["return_url"] == "https://app.owlvoice.test/billing?status=returned"
    assert body["application_context"]["cancel_url"] == "https://app.owlvoice.test/billing?status=cancelled"


def test_only_admins_manage_billing_but_members_can_see_it(paypal: FakeSubscriptions) -> None:
    client = act_as(role="member")

    for path, body in (("/api/billing/subscribe", {"plan": "pro", "interval": "monthly"}),
                       ("/api/billing/sync", {}), ("/api/billing/cancel", {})):
        assert client.post(path, json=body).status_code == 403
    assert client.get("/api/billing").status_code == 200
    assert paypal.writes() == []


def test_subscribing_needs_the_plan_ids(paypal: FakeSubscriptions, monkeypatch: pytest.MonkeyPatch) -> None:
    client = act_as()
    assert client.get("/api/billing").json()["can_subscribe"] is True
    monkeypatch.setattr(get_settings(), "paypal_plan_agency_yearly", "")

    response = client.post("/api/billing/subscribe", json={"plan": "agency", "interval": "yearly"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "billing_not_configured"
    assert client.get("/api/billing").json()["can_subscribe"] is False


def test_trial_and_internal_plans_cannot_be_bought(paypal: FakeSubscriptions) -> None:
    client = act_as()

    assert client.post("/api/billing/subscribe", json={"plan": "trial", "interval": "monthly"}).status_code == 409
    assert client.post("/api/billing/subscribe", json={"plan": "platinum", "interval": "monthly"}).status_code == 422
    assert paypal.writes() == []


# ---------- Back from PayPal ----------


def test_sync_after_approval_activates_the_plan(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    update(db_sessionmaker, trial_ends_at=utc_now() - timedelta(days=1))  # Read-only before paying.
    paypal.add(plan_id="P-PROYEARLY001")

    body = act_as().post("/api/billing/sync", json={"subscription_id": SUB}).json()

    assert body["plan"] == "pro"
    assert body["status"] == "active"
    assert body["has_access"] is True
    assert body["billing_interval"] == "yearly"
    record = load(db_sessionmaker)
    assert (record.subscription_status, record.paypal_subscription_id) == ("active", SUB)
    assert record.current_period_end == NEXT_BILLING
    [event] = audit(db_sessionmaker)
    assert event.event_type == "subscription_activated"
    assert event.message == "Subscription started: Pro (yearly)."
    assert event.details["source"] == "sync"


def test_sync_refuses_another_workspaces_subscription(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paypal.add(custom_id=OTHER)

    response = act_as().post("/api/billing/sync", json={"subscription_id": SUB})

    assert response.status_code == 403
    assert load(db_sessionmaker).subscription_status is None
    assert audit(db_sessionmaker) == []


def test_sync_before_approval_changes_nothing(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paypal.add(status="APPROVAL_PENDING")

    body = act_as().post("/api/billing/sync", json={"subscription_id": SUB}).json()

    assert body["plan"] == "trial"
    assert load(db_sessionmaker).paypal_subscription_id is None


def test_sync_rejects_malformed_subscription_ids(paypal: FakeSubscriptions) -> None:
    response = act_as().post("/api/billing/sync", json={"subscription_id": "../../v1/oauth2"})

    assert response.status_code == 409
    assert paypal.requests == []


# ---------- Change plan and cancel ----------


def test_paying_workspace_changes_plan_through_paypal(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paying(db_sessionmaker)
    paypal.add()
    client = act_as()

    response = client.post("/api/billing/subscribe", json={"plan": "agency", "interval": "monthly"})

    assert response.json()["approval_url"].endswith("ba_token=BA-REV")
    [(_, path, body)] = paypal.writes()
    assert path == f"/v1/billing/subscriptions/{SUB}/revise"
    assert body["plan_id"] == "P-AGENCYMONTH1"
    same = client.post("/api/billing/subscribe", json={"plan": "pro", "interval": "monthly"})
    assert same.status_code == 409

    paypal.subscriptions[SUB]["plan_id"] = "P-AGENCYMONTH1"  # The admin approved on PayPal.
    assert client.post("/api/billing/sync", json={}).json()["plan"] == "agency"
    assert audit(db_sessionmaker)[-1].message == "Plan changed from Pro (monthly) to Agency (monthly)."


def test_cancel_keeps_access_until_the_period_ends(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paying(db_sessionmaker)
    paypal.add()

    body = act_as().post("/api/billing/cancel").json()

    assert body["status"] == "cancelling"
    assert body["has_access"] is True
    assert body["current_period_end"].startswith("2027-01-12")
    assert paypal.writes()[0][1] == f"/v1/billing/subscriptions/{SUB}/cancel"
    record = load(db_sessionmaker)
    assert access_status(record, NEXT_BILLING + timedelta(seconds=1)) is AccessStatus.READ_ONLY
    assert audit(db_sessionmaker)[-1].message == "Subscription cancelled: Pro (monthly) keeps working until Jan 12, 2027."


def test_cancel_without_a_subscription_is_refused(paypal: FakeSubscriptions) -> None:
    response = act_as().post("/api/billing/cancel")

    assert response.status_code == 409
    assert paypal.writes() == []


# ---------- Webhooks ----------


def test_activation_webhook_finds_the_workspace_by_custom_id(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paypal.add()

    response = webhook("BILLING.SUBSCRIPTION.ACTIVATED", {"id": SUB, "status": "ACTIVE"})
    again = webhook("BILLING.SUBSCRIPTION.ACTIVATED", {"id": SUB, "status": "ACTIVE"})

    assert response.json()["status"] == "processed"
    assert again.json()["status"] == "duplicate"
    assert load(db_sessionmaker).subscription_status == "active"
    assert [event.event_type for event in audit(db_sessionmaker)] == ["subscription_activated"]

    async def processed() -> WebhookEventRecord | None:
        async with db_sessionmaker() as session:
            return await session.get(WebhookEventRecord, "WH-EVENT-1")

    record = asyncio.run(processed())
    assert record is not None
    assert (record.workspace_id, record.resource_id) == (WS, SUB)


def test_webhook_and_sync_announce_a_change_once(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paypal.add()
    webhook("BILLING.SUBSCRIPTION.ACTIVATED", {"id": SUB})

    act_as().post("/api/billing/sync", json={"subscription_id": SUB})

    assert len(audit(db_sessionmaker)) == 1


def test_failed_payment_then_recovery(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paying(db_sessionmaker)
    paypal.add(failed=1)

    webhook("BILLING.SUBSCRIPTION.PAYMENT.FAILED", {"id": SUB}, event_id="WH-FAIL")
    record = load(db_sessionmaker)
    assert record.subscription_status == "past_due"
    assert access_status(record) is AccessStatus.PAST_DUE

    paypal.subscriptions[SUB]["billing_info"] = {"failed_payments_count": 0,
                                                 "next_billing_time": "2027-02-12T10:00:00Z"}
    webhook("PAYMENT.SALE.COMPLETED", {"id": "SALE-1", "billing_agreement_id": SUB,
                                       "amount": {"total": "29.00", "currency": "USD"}}, event_id="WH-SALE")

    record = load(db_sessionmaker)
    assert record.subscription_status == "active"
    assert record.current_period_end == datetime(2027, 2, 12, 10, 0, tzinfo=timezone.utc)
    messages = [event.message for event in audit(db_sessionmaker)]
    assert messages[0].startswith("A payment for Pro (monthly) failed.")
    assert messages[1:] == [
        "Payment received: Pro (monthly) is active again.",
        "Subscription payment of 29.00 USD received for Pro (monthly).",
    ]


def test_suspended_subscription_makes_the_workspace_read_only(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paying(db_sessionmaker)
    paypal.add(status="SUSPENDED")

    webhook("BILLING.SUBSCRIPTION.SUSPENDED", {"id": SUB})

    record = load(db_sessionmaker)
    assert record.subscription_status == "suspended"
    assert access_status(record) is AccessStatus.READ_ONLY
    assert audit(db_sessionmaker)[-1].event_type == "subscription_ended"


@pytest.mark.parametrize(
    ("subscription", "resource"),
    [
        ({"plan_id": "P-SOMEONEELSE1"}, {"id": SUB}),  # Not an Owlvoice plan.
        ({"custom_id": "ws-unknown"}, {"id": SUB}),  # No such workspace.
        ({}, {"id": "not-a-subscription"}),  # Not a subscription ID.
    ],
)
def test_billing_webhook_for_an_unknown_subscription_changes_nothing(
    paypal: FakeSubscriptions,
    db_sessionmaker: async_sessionmaker[AsyncSession],
    subscription: dict[str, Any],
    resource: dict[str, Any],
) -> None:
    paypal.add(**subscription)

    response = webhook("BILLING.SUBSCRIPTION.ACTIVATED", resource)

    assert response.json()["status"] == "ignored"
    assert load(db_sessionmaker).subscription_status is None

    async def everything() -> tuple[list[AuditEventRecord], list[WebhookEventRecord]]:
        async with db_sessionmaker(info={ALL_WORKSPACES: True}) as session:
            return (list((await session.execute(select(AuditEventRecord))).scalars()),
                    list((await session.execute(select(WebhookEventRecord))).scalars()))

    assert asyncio.run(everything()) == ([], [])


def test_an_old_subscription_ending_does_not_override_the_current_one(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paying(db_sessionmaker, paypal_subscription_id="I-NEWERSUB0001")
    paypal.add(status="EXPIRED")  # The workspace's previous subscription.

    webhook("BILLING.SUBSCRIPTION.EXPIRED", {"id": SUB})

    record = load(db_sessionmaker)
    assert (record.subscription_status, record.paypal_subscription_id) == ("active", "I-NEWERSUB0001")


def test_workspace_webhooks_never_handle_billing_events(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from app.services.webhooks import PayPalWebhookService

    paypal.add()

    async def handle() -> str:
        async with db_sessionmaker(info=workspace_info(OTHER)) as session:
            service = PayPalWebhookService(session, make_paypal_client(paypal.handle), "WH-OTHER")
            event = {"id": "WH-WS-1", "event_type": "BILLING.SUBSCRIPTION.ACTIVATED", "resource": {"id": SUB}}
            return (await service.handle(HEADERS, json.dumps(event).encode())).status

    assert asyncio.run(handle()) == "ignored"
    assert load(db_sessionmaker).subscription_status is None


# ---------- No paying twice for the same days ----------


def created_body(paypal: FakeSubscriptions) -> dict[str, Any]:
    [body] = [body for _, path, body in paypal.writes() if path == "/v1/billing/subscriptions"]
    return body


def zulu(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_subscribing_during_the_trial_starts_billing_when_it_ends(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    trial_end = utc_now() + timedelta(days=5)
    update(db_sessionmaker, trial_ends_at=trial_end)
    client = act_as()

    client.post("/api/billing/subscribe", json={"plan": "pro", "interval": "monthly"})

    assert created_body(paypal)["start_time"] == zulu(trial_end)
    assert client.get("/api/billing").json()["new_subscription_starts_at"] is not None


@pytest.mark.parametrize("trial_left", [timedelta(days=-1), timedelta(minutes=30)])
def test_ended_or_ending_trial_is_billed_right_away(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession], trial_left: timedelta
) -> None:
    update(db_sessionmaker, trial_ends_at=utc_now() + trial_left)

    act_as().post("/api/billing/subscribe", json={"plan": "pro", "interval": "monthly"})

    assert "start_time" not in created_body(paypal)


def test_resubscribing_after_cancelling_waits_for_the_paid_period(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    paid_until = utc_now() + timedelta(days=30)
    paying(db_sessionmaker, subscription_status="cancelled", current_period_end=paid_until)
    paypal.add(status="CANCELLED", next_billing=None)
    client = act_as()

    client.post("/api/billing/subscribe", json={"plan": "agency", "interval": "monthly"})

    body = created_body(paypal)  # A new subscription: a cancelled one cannot be revised.
    assert body["start_time"] == zulu(paid_until)
    assert body["plan_id"] == "P-AGENCYMONTH1"

    new_id = "I-NEWSUBSCR0001"
    paypal.subscriptions[new_id].update(status="ACTIVE", billing_info={
        "failed_payments_count": 0, "next_billing_time": zulu(paid_until)})  # Approved on PayPal.
    client.post("/api/billing/sync", json={"subscription_id": new_id})
    record = load(db_sessionmaker)
    assert (record.paypal_subscription_id, record.plan, record.subscription_status) == (new_id, "agency", "active")

    paypal.subscriptions[SUB]["status"] = "EXPIRED"  # The old subscription ends later: it changes nothing.
    webhook("BILLING.SUBSCRIPTION.EXPIRED", {"id": SUB}, event_id="WH-OLD-EXPIRED")
    assert load(db_sessionmaker).subscription_status == "active"


def test_a_paying_workspace_has_no_deferred_start(
    paypal: FakeSubscriptions, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from app.services.subscriptions import new_subscription_start

    paying(db_sessionmaker)

    assert new_subscription_start(load(db_sessionmaker)) is None
