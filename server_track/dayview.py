"""Values shared by the pages that show one day at a time."""
from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import urlencode

from server_track.render import Clock
from server_track.week import day_label, pick_day, week_around


def link_to(base: str) -> Callable[..., str]:
    """Builds URLs of a page with some filters replaced; empty ones are left out."""
    def link(filters: dict[str, str], **changes: str | int) -> str:
        return f"{base}?" + urlencode({k: v for k, v in (filters | changes).items() if v})
    return link


def day_values(
    clock: Clock, started: float | str | None, wanted: str, count: Callable[[date], int]
) -> dict[str, Any]:
    today = clock.today()
    first = min(clock.at(started).date(), today) if started else today
    day = pick_day(wanted, first, today)
    return {
        "day": day, "first": first, "today": today,
        # Today is left out of links, so that a bookmark does not get stuck on one day.
        "day_link": "" if day == today else str(day),
        "week": week_around(day, first, today, count),
        "label": lambda d: day_label(d, today),
    }
