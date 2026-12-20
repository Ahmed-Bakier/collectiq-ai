"""FastAPI application entry point."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.errors import register_exception_handlers
from app.api.frontend import mount_frontend
from app.api.landing_cors import LandingCORSMiddleware
from app.api.rate_limit import ai_rate_limit_middleware
from app.api.routes import (
    actions,
    agent,
    audit,
    autopilot,
    billing,
    demo,
    health,
    insights,
    integrations,
    invoices,
    payment_check,
    payment_links,
    safety,
    waitlist,
    webhooks,
    workspace_settings,
)
from app.api.workspace import get_workspace_id
from app.core.config import get_settings
from app.db.session import init_db
from app.mcp_server import BearerTokenAuth, build_mcp_server
from app.services.autopilot import autopilot_scheduler
from app.services.payment_check import payment_check_scheduler


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()
    mcp = build_mcp_server()
    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await init_db()
        app_settings = get_settings()
        schedulers: list[asyncio.Task[None]] = []
        if app_settings.autopilot_interval_minutes > 0:
            schedulers.append(asyncio.create_task(autopilot_scheduler(app_settings.autopilot_interval_minutes)))
        if app_settings.payment_check_interval_minutes > 0:
            schedulers.append(
                asyncio.create_task(payment_check_scheduler(app_settings.payment_check_interval_minutes))
            )
        async with mcp.session_manager.run():
            yield
        for scheduler in schedulers:
            scheduler.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler

    app = FastAPI(title=settings.app_name, version="1.1.0", lifespan=lifespan)

    # Allow only the configured frontend origin (same origin in production).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.middleware("http")(ai_rate_limit_middleware)
    # The public website may call the waitlist and demo request endpoints only (added last = runs first).
    app.add_middleware(LandingCORSMiddleware, origins=settings.landing_origin)

    register_exception_handlers(app)

    # Public: health checks, PayPal webhooks (verified by PayPal's signature instead),
    # the waitlist and demo requests from the website.
    for router in (health.router, webhooks.router, waitlist.router, demo.router):
        app.include_router(router, prefix="/api")

    # Everything else needs a signed-in user in a workspace.
    for router in (
        integrations.router,
        invoices.router,
        payment_links.router,
        agent.router,
        actions.router,
        audit.router,
        autopilot.router,
        insights.router,
        safety.router,
        workspace_settings.router,
        payment_check.router,
        billing.router,
    ):
        app.include_router(router, prefix="/api", dependencies=[Depends(get_workspace_id)])

    # MCP server for other AI agents (read + propose only), behind a bearer token.
    app.mount("/mcp", BearerTokenAuth(mcp_app))

    # Production: serve the built frontend from the same origin (after all API routes).
    if settings.frontend_dist_dir:
        dist = Path(settings.frontend_dist_dir)
        if (dist / "index.html").is_file():
            mount_frontend(app, dist)
    return app


app = create_app()
