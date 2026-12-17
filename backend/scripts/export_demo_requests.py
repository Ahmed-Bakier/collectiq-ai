"""Print the demo requests and how each visitor used the demo as CSV, oldest first.

Read-only. Uses DATABASE_URL from backend/.env (or the environment).

Usage (from backend/):
    python scripts/export_demo_requests.py > demo_requests.csv
"""

import asyncio
import csv
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.models import DemoRequestRecord  # noqa: E402
from app.db.session import get_sessionmaker  # noqa: E402

COLUMNS = [
    "name",
    "email",
    "business_type",
    "monthly_invoices",
    "paypal_invoicing",
    "source",
    "requested_at",
    "last_requested_at",
    "request_count",
    "first_visit_at",
    "last_visit_at",
    "visit_count",
    "api_request_count",
    "features_used",
]


def _cell(text: str) -> str:
    """Visitor-typed text, made safe to open in Excel or Google Sheets (no formulas)."""
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else ""


async def rows() -> list[list[object]]:
    async with get_sessionmaker()() as session:
        result = await session.execute(select(DemoRequestRecord).order_by(DemoRequestRecord.created_at))
        return [
            [
                _cell(record.name),
                _cell(record.email),
                record.business_type,
                record.monthly_invoices,
                record.paypal_invoicing,
                record.source,
                _iso(record.created_at),
                _iso(record.last_requested_at),
                record.request_count,
                _iso(record.first_visit_at),
                _iso(record.last_visit_at),
                record.visit_count,
                record.api_request_count,
                record.features_used,
            ]
            for record in result.scalars()
        ]


def main() -> int:
    writer = csv.writer(sys.stdout)
    writer.writerow(COLUMNS)
    requests = asyncio.run(rows())
    writer.writerows(requests)
    print(f"{len(requests)} demo requests", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
