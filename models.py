from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


# Weekday indices, Monday=0 .. Sunday=6 (Python's date.weekday() convention).
WEEKDAY_NAMES = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


@dataclass(frozen=True)
class Window:
    """A named group of weekdays within a week, e.g. 'Weekend' = {SAT, SUN}.

    strict_availability=True means a task in this window needs the person
    present on EVERY day of the window (e.g. a daily task spanning the
    whole week) rather than just not-absent-the-whole-window (e.g. a task
    that can be done on either of two days).
    """
    name: str
    weekdays: frozenset[int]  # 0=Mon .. 6=Sun
    strict_availability: bool = False

    def dates_in_week(self, monday: date) -> frozenset[date]:
        from datetime import timedelta
        return frozenset(monday + timedelta(days=d) for d in self.weekdays)


@dataclass(frozen=True)
class Period:
    """One week of the schedule: Monday through Sunday."""
    number: int          # 1-indexed, in month order
    monday: date
    all_dates: frozenset[date] = field(compare=False)  # Mon..Sun, 7 dates

    def window_dates(self, window: Window) -> frozenset[date]:
        return window.dates_in_week(self.monday)


@dataclass(frozen=True)
class Task:
    id: str
    windows: tuple[str, ...]        # names of Windows this task occupies each active week
    every_n_weeks: int = 1          # 1 = every week, 2 = every other week, etc.
    phase: int = 0                  # which week (0-indexed, mod every_n_weeks) it's active on
    requires_tags: frozenset[str] = frozenset()  # person must have ALL of these tags
    people_needed: int = 1          # how many people must be assigned per active window
    effort_weight: float = 1.0      # relative weight toward load-balance
    high_priority: bool = False     # extra-heavy unassigned penalty

    def active_in_period(self, period_index_0based: int) -> bool:
        return (period_index_0based - self.phase) % self.every_n_weeks == 0


@dataclass(frozen=True)
class Person:
    name: str
    tags: frozenset[str] = frozenset()
    exempt: bool = False
    absent_dates: frozenset[date] = frozenset()
    excluded_tasks: frozenset[str] = frozenset()   # lowercased task IDs
    liked_tasks: frozenset[str] = frozenset()      # lowercased task IDs
    disliked_tasks: frozenset[str] = frozenset()   # lowercased task IDs

    def available_in_window(self, window_dates: frozenset[date]) -> bool:
        """Available if not absent on ALL days in the window (partial absence is fine)."""
        if not window_dates:
            return True
        return not window_dates.issubset(self.absent_dates)

    def present_for_all(self, window_dates: frozenset[date]) -> bool:
        """Available only if absent on NONE of the days in the window."""
        return self.absent_dates.isdisjoint(window_dates)


@dataclass(frozen=True)
class Slot:
    task: Task
    period: Period
    window_name: str

    @property
    def id(self) -> str:
        return f"{self.task.id}:W{self.period.number}:{self.window_name}"


@dataclass
class Assignment:
    slot: Slot
    people: list[Person]  # empty list = unassigned


@dataclass
class Schedule:
    household_name: str
    year: int
    month: int
    periods: list[Period]
    windows: dict[str, Window]
    assignments: list[Assignment]
    objective_value: int
    solve_time_seconds: float
