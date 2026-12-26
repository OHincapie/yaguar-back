"""Turns "from the 1st to the 15th" into concrete instants and chart buckets,
always in the user's timezone."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo

from src.shared.middleware.errors import BusinessError
from src.shared.timezone import day_start

MAX_PERIOD_DAYS = 366 * 3


class Granularity(StrEnum):
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


@dataclass(frozen=True)
class Bucket:
    # Local wall-clock start, ISO, for the axis: "2026-03-01" or "2026-03-01T14:00".
    key: str
    start: datetime  # instant, UTC


@dataclass(frozen=True)
class Period:
    first: date
    last: date
    tz: ZoneInfo

    @property
    def days(self) -> int:
        return (self.last - self.first).days + 1

    @property
    def start(self) -> datetime:
        return day_start(self.first, self.tz)

    @property
    def end(self) -> datetime:
        """Exclusive."""
        return day_start(self.last + timedelta(days=1), self.tz)

    @property
    def granularity(self) -> Granularity:
        """Enough bars to see the shape, few enough to read each one."""
        if self.days == 1:
            return Granularity.HOUR
        if self.days <= 31:
            return Granularity.DAY
        if self.days <= 120:
            return Granularity.WEEK
        return Granularity.MONTH

    def previous(self) -> "Period":
        """What this period is compared with. A month (or the start of one) is
        compared with the same days of the month before, which is what people
        mean by "versus last month"; anything else, with the same number of
        days immediately before."""
        same_month = (self.first.year, self.first.month) == (self.last.year, self.last.month)
        if self.first.day == 1 and same_month and self.days > 1:
            prev_last_day = self.first - timedelta(days=1)
            whole_month = (self.last + timedelta(days=1)).day == 1
            last = prev_last_day if whole_month else prev_last_day.replace(day=min(self.last.day, prev_last_day.day))
            return Period(prev_last_day.replace(day=1), last, self.tz)
        return Period(self.first - timedelta(days=self.days), self.first - timedelta(days=1), self.tz)

    def comparison(self, now: datetime) -> tuple["Period", datetime]:
        """The previous period and the instant to count its sales up to. While
        a period is still running it's compared with the same stretch of the
        previous one: today at noon against yesterday until noon. Against the
        whole of yesterday, every morning would look like a collapse."""
        previous = self.previous()
        if not self.start <= now < self.end:
            return previous, previous.end
        until = max(previous.end - (self.end - now), previous.start)
        return Period(previous.first, until.astimezone(self.tz).date(), self.tz), until

    def buckets(self) -> list[Bucket]:
        """Consecutive buckets covering the whole period, empty ones included,
        so a day without sales shows up as a gap instead of disappearing."""
        if self.granularity == Granularity.HOUR:
            result, cursor = [], self.start
            while cursor < self.end:
                result.append(Bucket(cursor.astimezone(self.tz).strftime("%Y-%m-%dT%H:%M"), cursor))
                cursor += timedelta(hours=1)
            return result

        days: list[date] = []
        day = self.first
        while day <= self.last:
            days.append(day)
            if self.granularity == Granularity.DAY:
                day += timedelta(days=1)
            elif self.granularity == Granularity.WEEK:
                day += timedelta(days=7 - day.weekday())  # next Monday
            else:
                day = (day.replace(day=1) + timedelta(days=32)).replace(day=1)
        return [Bucket(d.isoformat(), day_start(d, self.tz)) for d in days]


def build_period(first: date | None, last: date | None, tz: ZoneInfo) -> Period:
    """Defaults to the current month so far."""
    today = datetime.now(timezone.utc).astimezone(tz).date()
    last = last or today
    first = first or last.replace(day=1)
    if first > last:
        raise BusinessError("La fecha inicial no puede ser posterior a la final")
    if (last - first).days >= MAX_PERIOD_DAYS:
        raise BusinessError("Elige un período de máximo 3 años")
    return Period(first, last, tz)
