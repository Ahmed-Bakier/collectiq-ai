"""Instant demo from the public website: a short form, then a link straight into the demo.

No sign-in. The answers tell us who is interested in Owlvoice (business type, invoice
volume, PayPal Invoicing). The link carries a signed demo token in the URL fragment
(#demo=...), so the token never reaches server or proxy logs.
"""

import logging
import unicodedata
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.rate_limit import allow, client_key
from app.api.routes.waitlist import EMAIL_PATTERN
from app.core.config import Settings, get_settings
from app.core.demo_tokens import demo_secret_usable, issue_demo_token
from app.core.exceptions import DemoUnavailableError, TooManyRequestsError
from app.db.models import DemoRequestRecord, WaitlistSignupRecord
from app.db.session import get_directory_session
from app.db.types import utc_now

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/demo-requests", tags=["demo"])

BusinessType = Literal["freelancer", "agency", "small_business", "other"]
MonthlyInvoices = Literal["1-10", "11-50", "51+"]
PayPalInvoicing = Literal["yes", "no", "other_tool"]


class DemoRequest(BaseModel):
    name: str = Field(max_length=100)
    email: str = Field(max_length=254)
    business_type: BusinessType
    monthly_invoices: MonthlyInvoices
    paypal_invoicing: PayPalInvoicing
    # Where on the website: hero, nav, pricing, cta, footer, or "link" (#request-demo, e.g. from the app).
    source: Literal["hero", "nav", "pricing", "cta", "footer", "link"] = "cta"
    # Also join the launch waitlist.
    notify_at_launch: bool = False
    # Hidden field on the website: people never fill it, simple bots do.
    website: str = Field(default="", max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        name = " ".join(value.split())
        if not name:
            raise ValueError("Enter your name.")
        if any(unicodedata.category(char).startswith("C") for char in name):
            raise ValueError("Enter your name without special characters.")
        return name

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        email = value.strip().lower()
        if not EMAIL_PATTERN.fullmatch(email):
            raise ValueError("Enter a valid email address.")
        return email


class DemoAccessResponse(BaseModel):
    status: Literal["ready"] = "ready"
    # Open this to enter the demo (the token is in the fragment, after #demo=).
    access_url: str
    expires_at: datetime | None


def app_url(settings: Settings) -> str:
    """Where the app is served: the public https address, or the frontend in development."""
    return (settings.public_base_url.strip() or settings.frontend_origin.strip()).rstrip("/")


@router.post("", status_code=status.HTTP_201_CREATED, response_model=DemoAccessResponse)
async def request_demo(
    body: DemoRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_directory_session)],
) -> DemoAccessResponse:
    """Ask for the instant demo (public): saves the answers and returns a demo link."""
    settings = get_settings()
    secret = settings.demo_token_secret.get_secret_value()
    if not demo_secret_usable(secret):
        raise DemoUnavailableError("The demo is not available right now. Please try again later.")
    limit = settings.demo_rate_limit_per_hour
    if limit > 0 and not allow(f"demo:{client_key(request)}", limit):
        raise TooManyRequestsError("Too many attempts. Please try again in a while.")
    if body.website:
        # Looks like success, but no token: a bot gets only the sign-in page.
        logger.info("Demo request: ignored a request with the hidden field filled.")
        return DemoAccessResponse(access_url=f"{app_url(settings)}/", expires_at=None)

    record = await _save(session, body)
    if body.notify_at_launch:
        await _join_waitlist(session, body.email, body.source)
    logger.info(
        "Demo request #%s from the %s form (%s, %s invoices a month, PayPal Invoicing: %s).",
        record.id,
        body.source,
        body.business_type,
        body.monthly_invoices,
        body.paypal_invoicing,
    )

    token, expires_at = issue_demo_token(
        secret, record.id, utc_now(), timedelta(hours=max(1, settings.demo_link_hours))
    )
    return DemoAccessResponse(access_url=f"{app_url(settings)}/#demo={token}", expires_at=expires_at)


async def _save(session: AsyncSession, body: DemoRequest) -> DemoRequestRecord:
    """One row per email: a new request, or the latest answers for an earlier one."""
    for _attempt in range(2):
        result = await session.execute(select(DemoRequestRecord).where(DemoRequestRecord.email == body.email))
        record = result.scalar_one_or_none()
        now = utc_now()
        if record is None:
            record = DemoRequestRecord(
                email=body.email, created_at=now, request_count=1, visit_count=0, api_request_count=0
            )
            session.add(record)
        else:
            record.request_count += 1
        record.name = body.name
        record.business_type = body.business_type
        record.monthly_invoices = body.monthly_invoices
        record.paypal_invoicing = body.paypal_invoicing
        record.source = body.source
        record.last_requested_at = now
        try:
            await session.commit()
            return record
        except IntegrityError:
            await session.rollback()  # The same email arrived twice at once: update the other row.
    raise RuntimeError("Could not save the demo request.")


async def _join_waitlist(session: AsyncSession, email: str, source: str) -> None:
    existing = await session.execute(select(WaitlistSignupRecord.id).where(WaitlistSignupRecord.email == email))
    if existing.scalar_one_or_none() is not None:
        return
    session.add(WaitlistSignupRecord(email=email, source=source))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
