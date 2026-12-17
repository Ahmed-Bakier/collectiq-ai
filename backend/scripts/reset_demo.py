"""Reset the shared demo workspace by hand (the app also does it once a day by itself).

Clears the AI runs, proposals and Activity Log entries created in the demo workspace since
the first reset, and makes sure one draft invoice waits in PayPal Sandbox.

Dry-run by default: shows what would be cleared and changes nothing.
Writes only with --execute and an interactive "yes".

Usage (from backend/):
    python scripts/reset_demo.py            # dry-run
    python scripts/reset_demo.py --execute  # reset (asks to confirm)
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.models import ActionRecord, AgentRunRecord, AuditEventRecord, DemoResetRecord  # noqa: E402
from app.db.session import get_engine, get_sessionmaker  # noqa: E402
from app.db.tenancy import workspace_info  # noqa: E402
from app.db.types import utc_now  # noqa: E402
from app.integrations.paypal.auth import PayPalTokenProvider  # noqa: E402
from app.integrations.paypal.client import PayPalClient  # noqa: E402
from app.integrations.paypal.invoices import PayPalInvoicesAPI  # noqa: E402
from app.services.demo import DEMO_WORKSPACE_ID  # noqa: E402
from app.services.demo_reset import claim_reset, run_demo_reset  # noqa: E402


async def plan() -> tuple[datetime | None, int, int, int]:
    sessions = get_sessionmaker()
    async with sessions() as directory:
        baseline = (await directory.execute(select(func.min(DemoResetRecord.started_at)))).scalar_one()
    if baseline is None:
        return None, 0, 0, 0
    async with sessions(info=workspace_info(DEMO_WORKSPACE_ID)) as session:
        counts = []
        for model in (AgentRunRecord, ActionRecord, AuditEventRecord):
            query = select(func.count()).select_from(model).where(model.created_at > baseline)
            counts.append((await session.execute(query)).scalar_one())
    return baseline, counts[0], counts[1], counts[2]


async def execute() -> int:
    settings = get_settings()
    engine = get_engine()
    now = utc_now()
    reset_id = await claim_reset(engine, f"manual:{now.isoformat(timespec='seconds')}", now)
    if reset_id is None:
        print("Another reset started at the same second. Try again.")
        return 1
    invoices = PayPalInvoicesAPI(PayPalClient(PayPalTokenProvider(settings))) if settings.paypal_credentials_configured else None
    result = await run_demo_reset(engine, reset_id, invoices, settings.paypal_sandbox_invoicer_email)
    if result is None:
        print("[FAILED] The reset failed; see the log above.")
        return 1
    print(f"[done] {result.summary()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset the shared demo workspace.")
    parser.add_argument("--execute", action="store_true", help="Actually reset (asks to confirm).")
    args = parser.parse_args()
    settings = get_settings()
    if settings.paypal_environment != "sandbox" or "sandbox" not in settings.paypal_base_url:
        print("Refusing to run: the demo is for PayPal Sandbox only.")
        return 1

    baseline, runs, actions, events = asyncio.run(plan())
    if baseline is None:
        print("No reset yet: the first reset (by hand or the first demo visit) sets the baseline and clears nothing.")
    else:
        print(f"Baseline (first reset): {baseline.isoformat(timespec='minutes')}")
        print(f"Would clear: {runs} AI runs, {actions} proposals, {events} Activity Log entries (demo workspace only).")
    print(f"Draft invoice: {'checked, created if none' if settings.paypal_sandbox_invoicer_email else 'skipped (no PAYPAL_SANDBOX_INVOICER_EMAIL)'}.")

    if not args.execute:
        print("DRY RUN: nothing was changed. Re-run with --execute to reset.")
        return 0
    if input("Type 'yes' to reset the demo workspace: ").strip().lower() != "yes":
        print("Cancelled. Nothing was changed.")
        return 0
    return asyncio.run(execute())


if __name__ == "__main__":
    raise SystemExit(main())
