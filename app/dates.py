"""Months and days in India time, and rupee text."""

import datetime as dt

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MONTHS = "January February March April May June July August September October November December".split()


def today() -> dt.date:
    return dt.datetime.now(IST).date()


def month_start(day: dt.date) -> dt.date:
    return day.replace(day=1)


def add_months(day: dt.date, n: int) -> dt.date:
    months = day.year * 12 + day.month - 1 + n
    return dt.date(months // 12, months % 12 + 1, 1)


def period_of(day: dt.date) -> str:
    return f"{day:%Y-%m}"


def label(period: str) -> str:
    year, month = period.split("-")
    return f"{MONTHS[int(month) - 1]} {year}"


def due_date(month: dt.date, joined_on: dt.date) -> dt.date:
    return max(month.replace(day=5), joined_on)


def stamp(at: dt.datetime | None) -> str | None:
    return at.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z") if at else None


def inr(amount: int) -> str:
    """Indian grouping: 1,50,000."""
    sign, digits = ("-" if amount < 0 else ""), str(abs(amount))
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return sign + ",".join(parts + [tail])
