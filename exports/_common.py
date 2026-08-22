from __future__ import annotations

from models import Schedule


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def window_order(schedule: Schedule) -> list[str]:
    """Windows sorted by the earliest weekday they cover, so exports read
    left-to-right in calendar order regardless of definition order."""
    return sorted(schedule.windows.keys(), key=lambda n: min(schedule.windows[n].weekdays))
