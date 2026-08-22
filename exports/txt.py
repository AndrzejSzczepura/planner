from __future__ import annotations

import calendar as _cal
from collections import defaultdict

from models import Schedule
from exports._common import ordinal as _ordinal, window_order as _window_order


def build_message(schedule: Schedule) -> str:
    """Plain-text schedule message suitable for email body or group chat."""
    month_name = _cal.month_name[schedule.month]
    lines: list[str] = [
        f"{month_name} {schedule.year} - {schedule.household_name}",
        "=" * 44,
    ]

    by_period_window: dict[tuple[int, str], list[tuple[str, str]]] = defaultdict(list)
    for assignment in schedule.assignments:
        slot = assignment.slot
        names = " + ".join(p.name for p in assignment.people) if assignment.people else "UNASSIGNED"
        by_period_window[(slot.period.number, slot.window_name)].append((slot.task.id, names))

    order = _window_order(schedule)

    for period in sorted(schedule.periods, key=lambda pd: pd.number):
        lines.append(f"\nWeek {period.number}")
        lines.append("-" * 20)

        for window_name in order:
            window = schedule.windows[window_name]
            dates = sorted(period.window_dates(window))
            tasks = sorted(by_period_window.get((period.number, window_name), []))
            if not tasks:
                continue
            date_label = " / ".join(
                f"{_cal.day_name[d.weekday()][:3]} {_ordinal(d.day)}" for d in dates
            )
            lines.append(f"{window_name} ({date_label}):")
            for task_id, names in tasks:
                lines.append(f"  {names} - {task_id}")

    return "\n".join(lines)
