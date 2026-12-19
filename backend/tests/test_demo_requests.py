"""Demo requests from the public website and demo access tokens (issue #73)."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import rate_limit
from app.core.config import get_settings
from app.core.demo_tokens import issue_demo_token, verify_demo_token
from app.db.models import DemoRequestRecord, WaitlistSignupRecord
from app.main import app, create_app
from tests.test_auth import sign_in_on  # noqa: F401 - fixture

SECRET = "test-demo-secret-0123456789-abcdefghijklmnop"
APP_URL = "https://app.example.com"
LANDING = "https://getowlvoice.com"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

FORM: dict[str, Any] = {
    "name": "  Maya   Chen ",
    "email": " Maya@Studio.co ",
    "business_type": "agency",
    "monthly_invoices": "11-50",
    "paypal_invoicing": "yes",
    "source": "hero",
}


@pytest.fixture(autouse=True)
def demo_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    settings = get_settings()
    monkeypatch.setattr(settings, "demo_token_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "public_base_url", APP_URL)
    rate_limit.reset()
    yield
    rate_limit.reset()


def stored(db_sessionmaker: async_sessionmaker[AsyncSession]) -> list[DemoRequestRecord]:
    async def load() -> list[DemoRequestRecord]:
        async with db_sessionmaker() as session:
            result = await session.execute(select(DemoRequestRecord).order_by(DemoRequestRecord.id))
            return list(result.scalars())

    return asyncio.run(load())


def waitlist(db_sessionmaker: async_sessionmaker[AsyncSession]) -> list[tuple[str, str]]:
    async def load() -> list[tuple[str, str]]:
        async with db_sessionmaker() as session:
            result = await session.execute(select(WaitlistSignupRecord).order_by(WaitlistSignupRecord.id))
            return [(row.email, row.source) for row in result.scalars()]

    return asyncio.run(load())


def token_from(access_url: str) -> str:
    base, _, token = access_url.partition("#demo=")
    assert base == f"{APP_URL}/"
    return token


# ---------- The endpoint ----------


def test_request_saves_the_answers_and_returns_a_demo_link(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    response = TestClient(app).post("/api/demo-requests", json=FORM)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "ready"
    [record] = stored(db_sessionmaker)
    assert (record.name, record.email, record.business_type, record.monthly_invoices, record.paypal_invoicing) == (
        "Maya Chen",
        "maya@studio.co",
        "agency",
        "11-50",
        "yes",
    )
    assert (record.source, record.request_count, record.visit_count, record.api_request_count) == ("hero", 1, 0, 0)
    assert record.first_visit_at is None

    claims = verify_demo_token(SECRET, token_from(body["access_url"]), datetime.now(timezone.utc))
    assert claims is not None and claims.request_id == record.id
    # The link works for DEMO_LINK_HOURS (2 by default).
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert expires_at == claims.expires_at
    assert timedelta(hours=1, minutes=59) < expires_at - datetime.now(timezone.utc) <= timedelta(hours=2)
    assert waitlist(db_sessionmaker) == []  # Not asked to be notified.


def test_same_email_again_updates_the_answers(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)
    first = client.post("/api/demo-requests", json=FORM)
    again = client.post(
        "/api/demo-requests",
        json={**FORM, "email": "maya@studio.co", "monthly_invoices": "51+", "source": "footer"},
    )

    assert first.status_code == again.status_code == 201
    [record] = stored(db_sessionmaker)
    assert (record.monthly_invoices, record.source, record.request_count) == ("51+", "footer", 2)
    assert record.last_requested_at >= record.created_at
    # Both links lead to the same request.
    now = datetime.now(timezone.utc)
    ids = {verify_demo_token(SECRET, token_from(r.json()["access_url"]), now).request_id for r in (first, again)}  # type: ignore[union-attr]
    assert ids == {record.id}


def test_notify_at_launch_joins_the_waitlist_once(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)
    client.post("/api/waitlist", json={"email": "maya@studio.co", "source": "footer"})
    client.post("/api/demo-requests", json={**FORM, "email": "new@site.com", "notify_at_launch": True})
    client.post("/api/demo-requests", json={**FORM, "notify_at_launch": True})

    assert waitlist(db_sessionmaker) == [("maya@studio.co", "footer"), ("new@site.com", "hero")]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "   "},
        {"name": "x" * 101},
        {"name": "Maya\u200bChen"},
        {"email": "not-an-email"},
        {"business_type": "enterprise"},
        {"monthly_invoices": "1000"},
        {"paypal_invoicing": "maybe"},
        {"source": "admin"},
    ],
)
def test_invalid_answers_are_rejected(change: dict[str, Any], db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    response = TestClient(app).post("/api/demo-requests", json={**FORM, **change})

    assert response.status_code == 422
    assert stored(db_sessionmaker) == []


@pytest.mark.parametrize("field", ["name", "email", "business_type", "monthly_invoices", "paypal_invoicing"])
def test_every_answer_is_required(field: str) -> None:
    form = {key: value for key, value in FORM.items() if key != field}

    assert TestClient(app).post("/api/demo-requests", json=form).status_code == 422


def test_hidden_field_stores_nothing_and_gives_no_token(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    response = TestClient(app).post("/api/demo-requests", json={**FORM, "website": "https://spam.com"})

    assert response.status_code == 201
    assert response.json() == {"status": "ready", "access_url": f"{APP_URL}/", "expires_at": None}
    assert stored(db_sessionmaker) == []


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_demo_is_off_without_a_strong_secret(
    secret: str, monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    monkeypatch.setattr(get_settings(), "demo_token_secret", SecretStr(secret))

    response = TestClient(app).post("/api/demo-requests", json=FORM)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "demo_unavailable"
    assert stored(db_sessionmaker) == []


def test_rate_limit_per_visitor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "demo_rate_limit_per_hour", 2)
    client = TestClient(app)
    visitor = {"x-forwarded-for": "203.0.113.7"}

    codes = [
        client.post("/api/demo-requests", json={**FORM, "email": f"p{n}@site.com"}, headers=visitor).status_code
        for n in range(3)
    ]
    other = client.post("/api/demo-requests", json=FORM, headers={"x-forwarded-for": "198.51.100.2"})

    assert codes == [201, 201, 429]
    assert other.status_code == 201


def test_app_address_falls_back_to_the_frontend_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "public_base_url", "")
    monkeypatch.setattr(get_settings(), "frontend_origin", "http://localhost:5173/")

    response = TestClient(app).post("/api/demo-requests", json=FORM)

    assert response.json()["access_url"].startswith("http://localhost:5173/#demo=ovdemo.")


def test_demo_requests_need_no_sign_in(sign_in_on: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(get_settings(), "demo_token_secret", SecretStr(SECRET))  # sign_in_on rebuilt the settings.

    assert sign_in_on.post("/api/demo-requests", json=FORM).status_code == 201


def test_website_may_call_demo_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "landing_origin", LANDING)
    site = create_app()
    site.dependency_overrides = app.dependency_overrides
    client = TestClient(site)

    check = client.options(
        "/api/demo-requests",
        headers={"Origin": LANDING, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"},
    )
    response = client.post("/api/demo-requests", json=FORM, headers={"Origin": LANDING})

    assert (check.status_code, check.headers["access-control-allow-origin"]) == (204, LANDING)
    assert response.status_code == 201
    assert response.headers["access-control-allow-origin"] == LANDING
    assert "access-control-allow-credentials" not in response.headers


# ---------- Tokens ----------


def test_token_round_trip_and_expiry() -> None:
    token, expires_at = issue_demo_token(SECRET, 42, NOW, timedelta(hours=2))

    assert token.startswith("ovdemo.")
    assert expires_at == NOW + timedelta(hours=2)
    claims = verify_demo_token(SECRET, token, NOW + timedelta(minutes=119))
    assert claims is not None and (claims.request_id, claims.expires_at) == (42, expires_at)
    assert verify_demo_token(SECRET, token, NOW + timedelta(hours=2)) is None  # Expired.


def test_token_from_another_secret_is_rejected() -> None:
    token, _ = issue_demo_token("another-secret-0123456789-abcdefghijklmn", 42, NOW, timedelta(hours=2))

    assert verify_demo_token(SECRET, token, NOW) is None


def test_tampered_token_is_rejected() -> None:
    token, _ = issue_demo_token(SECRET, 42, NOW, timedelta(hours=2))
    prefix, payload, signature = token.split(".")
    forged_payload, _ = issue_demo_token(SECRET, 43, NOW, timedelta(hours=2))

    assert verify_demo_token(SECRET, f"{prefix}.{forged_payload.split('.')[1]}.{signature}", NOW) is None
    assert verify_demo_token(SECRET, f"{prefix}.{payload}.{signature[:-2]}xx", NOW) is None


@pytest.mark.parametrize(
    "token",
    ["", "ovdemo.", "ovdemo..", "ovdemo.e30.", "eyJhbGciOiJSUzI1NiJ9.e30.sig", "ovdemo.\u00e9\u00e9.x", "ovdemo." + "a" * 600],
)
def test_malformed_tokens_are_rejected(token: str) -> None:
    assert verify_demo_token(SECRET, token, NOW) is None


def test_weak_secret_never_verifies() -> None:
    token, _ = issue_demo_token(SECRET, 42, NOW, timedelta(hours=2))

    assert verify_demo_token("", token, NOW) is None
    with pytest.raises(ValueError):
        issue_demo_token("short", 42, NOW, timedelta(hours=2))


@pytest.mark.parametrize(
    "claims",
    ['{"rid":"42","exp":9999999999}', '{"rid":0,"exp":9999999999}', '{"rid":42}', '{"rid":true,"exp":9999999999}', "[]"],
)
def test_signed_but_invalid_claims_are_rejected(claims: str) -> None:
    from app.core.demo_tokens import TOKEN_PREFIX, _b64encode, _sign

    unsigned = TOKEN_PREFIX + _b64encode(claims.encode())

    assert verify_demo_token(SECRET, f"{unsigned}.{_sign(SECRET, unsigned)}", NOW) is None


@pytest.mark.parametrize("source", ["hero", "nav", "pricing", "cta", "footer", "link"])
def test_every_website_source_is_accepted(source: str, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    response = TestClient(app).post("/api/demo-requests", json={**FORM, "source": source})

    assert response.status_code == 201
    assert stored(db_sessionmaker)[0].source == source
