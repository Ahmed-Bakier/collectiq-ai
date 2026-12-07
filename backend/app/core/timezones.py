"""Timezones: each workspace's "today" depends on where the business is."""

from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones


@lru_cache(maxsize=1)
def known_timezones() -> frozenset[str]:
    """Every IANA timezone name this server knows (e.g. America/New_York)."""
    return frozenset(available_timezones())


def is_valid_timezone(name: str) -> bool:
    return name in known_timezones()


def today_in(timezone: str) -> date:
    """Today's date for a business in this timezone."""
    return datetime.now(ZoneInfo(timezone)).date()
