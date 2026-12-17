"""Public waitlist for the website at getowlvoice.com (issue #66)."""

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import rate_limit
from app.core.config import get_settings
from app.db.models import WaitlistSignupRecord
from app.main import app, create_app
from tests.test_auth import sign_in_on  # noqa: F401 - fixture

LANDING = "https://getowlvoice.com"
JOINED = {"status": "joined", "message": "You're on the list. We'll email you when Owlvoice opens."}


@pytest.fixture(autouse=True)
def fresh_rate_limit() -> Iterator[None]:
    rate_limit.reset()
    yield
    rate_limit.reset()


def signups(db_sessionmaker: async_sessionmaker[AsyncSession]) -> list[tuple[str, str]]:
    async def load() -> list[tuple[str, str]]:
        async with db_sessionmaker() as session:
            result = await session.execute(select(WaitlistSignupRecord).order_by(WaitlistSignupRecord.id))
            return [(row.email, row.source) for row in result.scalars()]

    return asyncio.run(load())


def test_new_email_joins_once(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    client = TestClient(app)

    first = client.post("/api/waitlist", json={"email": " Maya@Studio.co ", "source": "hero"})
    again = client.post("/api/waitlist", json={"email": "maya@studio.co", "source": "footer"})

    assert first.status_code == again.status_code == 201
    assert first.json() == again.json() == JOINED  # Nobody can tell who was already on the list.
    assert signups(db_sessionmaker) == [("maya@studio.co", "hero")]


@pytest.mark.parametrize("email", ["no-at-sign", "a@b", "two words@site.com", "x@site.c", "a@@site.com", ""])
def test_invalid_email_is_rejected(email: str, db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    response = TestClient(app).post("/api/waitlist", json={"email": email})

    assert response.status_code == 422
    assert signups(db_sessionmaker) == []


def test_unknown_source_is_rejected() -> None:
    response = TestClient(app).post("/api/waitlist", json={"email": "a@site.com", "source": "admin"})

    assert response.status_code == 422


def test_hidden_field_looks_like_success_but_stores_nothing(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    response = TestClient(app).post("/api/waitlist", json={"email": "bot@spam.com", "website": "https://spam.com"})

    assert (response.status_code, response.json()) == (201, JOINED)
    assert signups(db_sessionmaker) == []


def test_rate_limit_per_visitor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "waitlist_rate_limit_per_hour", 3)
    client = TestClient(app)
    visitor = {"x-forwarded-for": "203.0.113.7"}

    codes = [
        client.post("/api/waitlist", json={"email": f"p{n}@site.com"}, headers=visitor).status_code for n in range(4)
    ]
    other = client.post("/api/waitlist", json={"email": "q@site.com"}, headers={"x-forwarded-for": "198.51.100.2"})

    assert codes == [201, 201, 201, 429]
    assert other.status_code == 201


def test_waitlist_needs_no_sign_in(sign_in_on: TestClient) -> None:  # noqa: F811
    assert sign_in_on.post("/api/waitlist", json={"email": "open@site.com"}).status_code == 201
    assert sign_in_on.get("/api/billing").status_code == 401


# ---------- CORS for the website ----------


@pytest.fixture
def landing_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(get_settings(), "landing_origin", LANDING)
    site = create_app()  # The middleware reads the origin when the app is built.
    site.dependency_overrides = app.dependency_overrides  # Same test database.
    return TestClient(site)


def preflight(client: TestClient, path: str, origin: str) -> object:
    return client.options(
        path,
        headers={"Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"},
    )


def test_website_may_call_the_waitlist(landing_client: TestClient) -> None:
    check = preflight(landing_client, "/api/waitlist", LANDING)
    response = landing_client.post("/api/waitlist", json={"email": "cors@site.com"}, headers={"Origin": LANDING})

    assert check.status_code == 204
    assert check.headers["access-control-allow-origin"] == LANDING
    assert check.headers["access-control-allow-methods"] == "POST"
    assert response.status_code == 201
    assert response.headers["access-control-allow-origin"] == LANDING
    assert "access-control-allow-credentials" not in response.headers


def test_website_may_not_call_anything_else(landing_client: TestClient) -> None:
    check = preflight(landing_client, "/api/billing/subscribe", LANDING)
    response = landing_client.get("/api/billing", headers={"Origin": LANDING})

    assert check.status_code == 400
    assert "access-control-allow-origin" not in check.headers
    assert "access-control-allow-origin" not in response.headers


def test_several_website_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "landing_origin", "https://owlvoice-landing.onrender.com, https://getowlvoice.com/")
    site = create_app()
    site.dependency_overrides = app.dependency_overrides
    client = TestClient(site)

    for origin in ("https://owlvoice-landing.onrender.com", "https://getowlvoice.com"):
        check = preflight(client, "/api/waitlist", origin)
        assert (check.status_code, check.headers["access-control-allow-origin"]) == (204, origin)


def test_other_origins_get_no_access(landing_client: TestClient) -> None:
    check = preflight(landing_client, "/api/waitlist", "https://evil.example")
    response = landing_client.post(
        "/api/waitlist", json={"email": "x@site.com"}, headers={"Origin": "https://evil.example"}
    )

    assert "access-control-allow-origin" not in check.headers
    assert "access-control-allow-origin" not in response.headers
