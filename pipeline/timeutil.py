"""Eastern time (with daylight saving), the pipeline's only time zone for
deciding what "yesterday" means. The clock is injectable for tests."""

from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def now_eastern(clock: Clock = utc_now) -> datetime:
    return clock().astimezone(EASTERN)


def today_eastern(clock: Clock = utc_now) -> date:
    return now_eastern(clock).date()


def yesterday_eastern(clock: Clock = utc_now) -> date:
    return today_eastern(clock) - timedelta(days=1)


def date_range(start: date, end: date):
    """Every date from start through end, inclusive (empty if end < start)."""
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)
