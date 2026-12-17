"""Public waitlist for Owlvoice's launch, called by the website at getowlvoice.com.

No sign-in. The answer is the same for a new email, one already on the list, and a bot
that filled the hidden field, so nobody can use it to find out who signed up.
"""

import logging
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.rate_limit import allow, client_key
from app.core.config import get_settings
from app.core.exceptions import TooManyRequestsError
from app.db.models import WaitlistSignupRecord
from app.db.session import get_directory_session

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/waitlist", tags=["waitlist"])

# Practical check, not full RFC 5322: one @, no spaces, a dotted domain with a letter TLD.
EMAIL_PATTERN = re.compile(r"[^@\s]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}")
JOINED_MESSAGE = "You're on the list. We'll email you when Owlvoice opens."


class WaitlistRequest(BaseModel):
    email: str = Field(max_length=254)
    source: Literal["hero", "pricing", "cta", "footer"] = "cta"
    # Hidden field on the website: people never fill it, simple bots do.
    website: str = Field(default="", max_length=200)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        email = value.strip().lower()
        if not EMAIL_PATTERN.fullmatch(email):
            raise ValueError("Enter a valid email address.")
        return email


class WaitlistResponse(BaseModel):
    status: Literal["joined"] = "joined"
    message: str = JOINED_MESSAGE


@router.post("", status_code=status.HTTP_201_CREATED, response_model=WaitlistResponse)
async def join_waitlist(
    body: WaitlistRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_directory_session)],
) -> WaitlistResponse:
    """Join the launch waitlist (public)."""
    limit = get_settings().waitlist_rate_limit_per_hour
    if limit > 0 and not allow(f"waitlist:{client_key(request)}", limit):
        raise TooManyRequestsError("Too many attempts. Please try again in a while.")
    if body.website:
        logger.info("Waitlist: ignored a signup with the hidden field filled.")
        return WaitlistResponse()

    existing = await session.execute(select(WaitlistSignupRecord.id).where(WaitlistSignupRecord.email == body.email))
    if existing.scalar_one_or_none() is None:
        session.add(WaitlistSignupRecord(email=body.email, source=body.source))
        try:
            await session.commit()
            logger.info("Waitlist: new signup from the %s form.", body.source)
        except IntegrityError:
            await session.rollback()  # The same email arrived twice at once.
    return WaitlistResponse()
