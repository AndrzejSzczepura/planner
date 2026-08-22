from __future__ import annotations

import calendar as _cal
from datetime import date, timedelta

from models import Period, Slot, Task, Window


def build_periods(year: int, month: int) -> list[Period]:
    """Return one Period (Mon-Sun week) per Monday whose week overlaps the given month.

    Starts from the Monday of the week containing the 1st of the month, so
    months that begin mid-week include the preceding partial week - this
    mirrors how a physical wall calendar lays a month out in weekly rows.
    """
    first = date(year, month, 1)
    last = date(year, month, _cal.monthrange(year, month)[1])
    start_monday = first - timedelta(days=first.weekday())

    mondays = []
    monday = start_monday
    while monday <= last:
        mondays.append(monday)
        monday += timedelta(weeks=1)

    periods = []
    for i, monday in enumerate(mondays, start=1):
        periods.append(Period(
            number=i,
            monday=monday,
            all_dates=frozenset(monday + timedelta(days=d) for d in range(7)),
        ))
    return periods


def expand_slots(tasks: list[Task], periods: list[Period], windows: dict[str, Window]) -> list[Slot]:
    """Create all (task, period, window) slots based on each task's frequency and windows."""
    slots: list[Slot] = []
    for task in tasks:
        for idx, period in enumerate(periods):
            if not task.active_in_period(idx):
                continue
            for window_name in task.windows:
                if window_name not in windows:
                    raise ValueError(
                        f"Task {task.id!r} references unknown window {window_name!r}."
                    )
                slots.append(Slot(task=task, period=period, window_name=window_name))
    return slots
