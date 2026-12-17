"""Print the launch waitlist as CSV (email, source, joined_at), oldest first.

Read-only. Uses DATABASE_URL from backend/.env (or the environment).

Usage (from backend/):
    python scripts/export_waitlist.py > waitlist.csv
"""

import asyncio
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.models import WaitlistSignupRecord  # noqa: E402
from app.db.session import get_sessionmaker  # noqa: E402


async def rows() -> list[tuple[str, str, str]]:
    async with get_sessionmaker()() as session:
        result = await session.execute(select(WaitlistSignupRecord).order_by(WaitlistSignupRecord.created_at))
        return [(signup.email, signup.source, signup.created_at.isoformat()) for signup in result.scalars()]


def main() -> int:
    writer = csv.writer(sys.stdout)
    writer.writerow(["email", "source", "joined_at"])
    signups = asyncio.run(rows())
    writer.writerows(signups)
    print(f"{len(signups)} signups", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
