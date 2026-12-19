"""The instant demo: which workspace demo visitors use, and what each visitor did there.

Demo visitors have no Clerk account. A signed demo token (app/core/demo_tokens.py) lets
them into one shared Sandbox workspace as a member: they can try invoices, the AI
Assistant, approvals and payment links, but cannot change billing, PayPal connections
or workspace settings. Their activity is counted on their demo request, so we learn
who actually used the demo and which parts of it.
"""

from datetime import datetime, timedelta

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DemoRequestRecord
from app.db.tenancy import DEFAULT_WORKSPACE_ID

# The Sandbox workspace on the platform PayPal app (Internal plan): the hackathon demo.
DEMO_WORKSPACE_ID = DEFAULT_WORKSPACE_ID

# A request after this much quiet time starts a new visit.
VISIT_GAP = timedelta(minutes=30)

# Changes demo visitors may not make (any method other than GET), by path prefix.
BLOCKED_PREFIXES = ("/api/billing", "/api/integrations", "/api/workspace", "/api/autopilot/settings")
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Part of the app, by the first path segment after /api/.
FEATURES = {
    "invoices": "invoices",
    "agent": "assistant",
    "actions": "approvals",
    "autopilot": "autopilot",
    "insights": "insights",
    "audit": "activity_log",
    "safety": "safety",
    "payments": "payment_check",
    "billing": "billing",
    "integrations": "settings",
    "workspace": "settings",
}


def is_blocked_for_demo(method: str, path: str) -> bool:
    """True for changes only a real workspace's admin may make."""
    if method.upper() in READ_METHODS:
        return False
    return any(path == prefix or path.startswith(prefix + "/") for prefix in BLOCKED_PREFIXES)


def feature_for_path(path: str) -> str | None:
    """The part of the app an API path belongs to, or None when it is not one we count."""
    segments = path.removeprefix("/api/").split("/")
    if path.startswith("/api/invoices/") and segments[-1] == "payment-link":
        return "payment_links"
    return FEATURES.get(segments[0])


async def record_demo_activity(session: AsyncSession, request_id: int, path: str, now: datetime) -> bool:
    """Count one API request of a demo visitor. False when the demo request no longer exists."""
    result = await session.execute(
        select(DemoRequestRecord.features_used).where(
            DemoRequestRecord.id == request_id
        )
    )
    row = result.one_or_none()
    if row is None:
        return False
    features_used = row.features_used

    # Decided in the database, so the app's first requests arriving together count one visit.
    starts_visit = or_(DemoRequestRecord.last_visit_at.is_(None), DemoRequestRecord.last_visit_at <= now - VISIT_GAP)
    values: dict[str, object] = {
        "api_request_count": DemoRequestRecord.api_request_count + 1,
        "visit_count": DemoRequestRecord.visit_count + case((starts_visit, 1), else_=0),
        "first_visit_at": func.coalesce(DemoRequestRecord.first_visit_at, now),
        "last_visit_at": now,
    }
    feature = feature_for_path(path)
    features = set(filter(None, features_used.split(",")))
    if feature and feature not in features:
        values["features_used"] = ",".join(sorted(features | {feature}))[:300]

    await session.execute(update(DemoRequestRecord).where(DemoRequestRecord.id == request_id).values(**values))
    await session.commit()
    return True
