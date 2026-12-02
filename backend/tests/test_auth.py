"""Sign-in with Clerk: session tokens, workspaces from organizations, and fail-closed rules.

Tokens are signed here with a test RSA key and verified with CLERK_JWT_KEY, so no
request reaches Clerk.
"""

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.models import AuditEventRecord, WorkspaceRecord
from app.db.tenancy import DEFAULT_WORKSPACE_ID, workspace_info
from app.db.types import utc_now
from app.main import app

ORIGIN = "http://localhost:5173"
DEFAULT_ORG = "org_default_business"


def _private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


SIGNING_KEY = _private_key()
OTHER_KEY = _private_key()


def _public_pem(key: rsa.RSAPrivateKey) -> str:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


def token(
    *,
    user: str = "user_1",
    org: str | None = "org_a",
    slug: str = "acme-studio",
    azp: str = ORIGIN,
    key: rsa.RSAPrivateKey = SIGNING_KEY,
    expires_in: int = 60,
) -> str:
    """A Clerk v2 session token."""
    now = int(time.time())
    claims: dict[str, Any] = {"sub": user, "azp": azp, "iat": now, "nbf": now - 5, "exp": now + expires_in,
                              "sid": "sess_1", "v": 2}
    if org is not None:
        claims["o"] = {"id": org, "slg": slug, "rol": "admin"}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "ins_test"})


def bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture
def sign_in_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_not_used_with_jwt_key")
    monkeypatch.setenv("CLERK_JWT_KEY", _public_pem(SIGNING_KEY))
    monkeypatch.setenv("FRONTEND_ORIGIN", ORIGIN)
    monkeypatch.setenv("CLERK_DEFAULT_WORKSPACE_ORG_ID", DEFAULT_ORG)
    get_settings.cache_clear()
    yield TestClient(app)
    get_settings.cache_clear()


def workspaces(db_sessionmaker: async_sessionmaker[AsyncSession]) -> list[WorkspaceRecord]:
    async def load() -> list[WorkspaceRecord]:
        async with db_sessionmaker() as session:
            return list((await session.execute(select(WorkspaceRecord).order_by(WorkspaceRecord.created_at))).scalars())

    return asyncio.run(load())


def test_api_requires_a_session_token(sign_in_on: TestClient) -> None:
    response = sign_in_on.get("/api/actions")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "bad_token",
    [
        pytest.param(token(key=OTHER_KEY), id="signed-by-another-key"),
        pytest.param(token(azp="https://evil.example"), id="another-website"),
        pytest.param(token(expires_in=-120), id="expired"),
        pytest.param("not-a-token", id="garbage"),
        pytest.param("ak_live_123", id="api-key-not-a-user"),
    ],
)
def test_invalid_tokens_are_rejected(sign_in_on: TestClient, bad_token: str) -> None:
    assert sign_in_on.get("/api/actions", headers=bearer(bad_token)).status_code == 401


def test_session_cookie_alone_is_not_accepted(sign_in_on: TestClient) -> None:
    # A cookie is sent by the browser automatically, even from another website (CSRF).
    sign_in_on.cookies.set("__session", token())
    assert sign_in_on.get("/api/actions").status_code == 401


def test_user_without_an_organization_must_pick_a_workspace(sign_in_on: TestClient) -> None:
    response = sign_in_on.get("/api/actions", headers=bearer(token(org=None)))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "workspace_required"


def test_first_request_creates_the_organizations_workspace_once(
    sign_in_on: TestClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    for _ in range(2):
        assert sign_in_on.get("/api/actions", headers=bearer(token())).status_code == 200

    created = [w for w in workspaces(db_sessionmaker) if w.clerk_org_id == "org_a"]
    assert len(created) == 1
    assert created[0].name == "acme-studio"
    assert created[0].uses_platform_paypal is False


def test_new_workspace_cannot_use_the_platform_paypal_app(sign_in_on: TestClient) -> None:
    response = sign_in_on.get("/api/invoices", headers=bearer(token()))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "paypal_not_connected"


def test_default_organization_takes_over_the_default_workspace(
    sign_in_on: TestClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async def add_existing_event() -> None:
        async with db_sessionmaker(info=workspace_info(DEFAULT_WORKSPACE_ID)) as session:
            session.add(AuditEventRecord(created_at=utc_now(), event_type="test", actor="system",
                                         message="before sign-in", details={}))
            await session.commit()

    asyncio.run(add_existing_event())

    events = sign_in_on.get("/api/audit", headers=bearer(token(org=DEFAULT_ORG))).json()["items"]
    assert [e["message"] for e in events] == ["before sign-in"]
    default = next(w for w in workspaces(db_sessionmaker) if w.id == DEFAULT_WORKSPACE_ID)
    assert default.clerk_org_id == DEFAULT_ORG
    assert default.uses_platform_paypal is True

    # Another organization starts empty.
    assert sign_in_on.get("/api/audit", headers=bearer(token(org="org_b"))).json()["items"] == []


def test_organizations_do_not_share_settings(sign_in_on: TestClient) -> None:
    org_a, org_b = bearer(token(org="org_a")), bearer(token(org="org_b", user="user_2"))
    sign_in_on.put("/api/autopilot/settings", headers=org_a, json={"auto_approve_max_amount": "120.00"})

    assert sign_in_on.get("/api/autopilot/settings", headers=org_b).json()["auto_approve_max_amount"] != "120.00"
    assert sign_in_on.get("/api/autopilot/settings", headers=org_a).json()["auto_approve_max_amount"] == "120.00"


def test_health_and_webhooks_need_no_sign_in(sign_in_on: TestClient) -> None:
    assert sign_in_on.get("/api/health").status_code == 200
    # Reaches the webhook handler (which then checks PayPal's signature), not the sign-in check.
    assert sign_in_on.post("/api/webhooks/paypal", content=b"{}").status_code != 401


def test_production_without_clerk_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CLERK_SECRET_KEY", "")
    get_settings.cache_clear()
    response = TestClient(app).get("/api/actions")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_not_configured"


def test_extra_authorized_parties_are_comma_separated(
    sign_in_on: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLERK_AUTHORIZED_PARTIES", "https://app.example.com, http://localhost:5173")
    get_settings.cache_clear()
    assert sign_in_on.get("/api/actions", headers=bearer(token(azp="https://app.example.com"))).status_code == 200
    assert sign_in_on.get("/api/actions", headers=bearer(token(azp="https://evil.example"))).status_code == 401


def test_default_organization_wins_even_after_signing_in_first(
    sign_in_on: TestClient, monkeypatch: pytest.MonkeyPatch, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    # Signed in before CLERK_DEFAULT_WORKSPACE_ORG_ID was set: the organization got a new workspace.
    monkeypatch.setenv("CLERK_DEFAULT_WORKSPACE_ORG_ID", "")
    get_settings.cache_clear()
    assert sign_in_on.get("/api/actions", headers=bearer(token(org=DEFAULT_ORG))).status_code == 200

    monkeypatch.setenv("CLERK_DEFAULT_WORKSPACE_ORG_ID", DEFAULT_ORG)
    get_settings.cache_clear()
    status = sign_in_on.get("/api/integrations/paypal/status", headers=bearer(token(org=DEFAULT_ORG))).json()

    assert status["workspace_connected"] is True
    linked = [w.id for w in workspaces(db_sessionmaker) if w.clerk_org_id == DEFAULT_ORG]
    assert linked == [DEFAULT_WORKSPACE_ID]
