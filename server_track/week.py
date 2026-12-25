"""The week shown above the list of changes."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

ONE_DAY = timedelta(days=1)
WEEKDAYS = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")
SHORT_WEEKDAYS = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")


@dataclass
class Day:
    date: date
    # None when nothing was tracked: before the first scan, or still to come.
    changes: int | None

    @property
    def weekday(self) -> str:
        return SHORT_WEEKDAYS[self.date.weekday()]


@dataclass
class Week:
    days: list[Day]
    previous: date | None
    following: date | None


def pick_day(text: str, first: date, today: date) -> date:
    """The requested day, kept within the tracked period; today when there is none."""
    try:
        return max(first, min(date.fromisoformat(text), today))
    except ValueError:
        return today


def week_around(day: date, first: date, today: date, count: Callable[[date], int]) -> Week:
    monday = day - day.weekday() * ONE_DAY
    dates = [monday + i * ONE_DAY for i in range(7)]
    return Week(
        days=[Day(d, count(d) if first <= d <= today else None) for d in dates],
        previous=max(day - 7 * ONE_DAY, first) if first < monday else None,
        following=min(day + 7 * ONE_DAY, today) if today > dates[-1] else None,
    )


def day_label(day: date, today: date) -> str:
    name = {0: "Hôm nay", 1: "Hôm qua"}.get((today - day).days, WEEKDAYS[day.weekday()])
    return f"{name}, {day:%d/%m/%Y}"
