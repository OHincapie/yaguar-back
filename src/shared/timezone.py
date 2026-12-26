"""Calendar days in the *user's* timezone.

Every timestamp is stored in UTC (timestamptz) and that part is right. What
"today" or "this month" means depends on where the person is looking from: on
Vercel the server clock is UTC, so in Colombia a sale made at 8 pm used to be
counted as tomorrow's. The frontend sends the browser's IANA zone and every
day/month boundary is computed with it here.
"""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "America/Bogota"


def resolve_timezone(name: str | None) -> ZoneInfo:
    """The requested zone, or the default one when it's missing or unknown —
    a strange browser value must never break a screen."""
    if name:
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError):
            pass
    return ZoneInfo(DEFAULT_TIMEZONE)


def local_today(tz: ZoneInfo) -> date:
    return datetime.now(tz).date()


def day_start(day: date, tz: ZoneInfo) -> datetime:
    """The instant (UTC) at which `day` begins in `tz`."""
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc)


def day_range(first: date, last: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Half-open [start, end) instants covering `first`..`last`, both included."""
    return day_start(first, tz), day_start(last + timedelta(days=1), tz)
