"""
The single file format a household's whole setup lives in.

A RosterConfig round-trips to/from YAML so a dashboard user can save their
setup, hand the file to a friend, or keep old months around. It's plain
dicts/lists under the hood (no custom YAML tags) so it's easy to hand-edit
too.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
from pathlib import Path

import yaml

from models import Person, Task, Window
from solver.constraints import BY_ID

WEEKDAY_CODES = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
WEEKDAY_LABELS = {"MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday",
                   "FRI": "Friday", "SAT": "Saturday", "SUN": "Sunday"}


# ---------------------------------------------------------------------------
# Config dataclasses (plain, YAML-friendly)
# ---------------------------------------------------------------------------

@dataclass
class TagConfig:
    """A tag is just a label a person can carry and a task can require --
    e.g. 'has_car' on a person, requires_tags: [has_car] on a task that
    needs a driver. The description is shown wherever the tag is picked, so
    write it for someone who's never seen this setup before."""
    name: str
    description: str = ""


@dataclass
class WindowConfig:
    name: str
    days: list[str]  # subset of WEEKDAY_CODES
    strict_availability: bool = False  # True = person must be present EVERY day, not just some


@dataclass
class TaskConfig:
    id: str
    windows: list[str]
    every_n_weeks: int = 1
    phase: int = 0
    requires_tags: list[str] = field(default_factory=list)
    people_needed: int = 1
    effort_weight: int = 1
    high_priority: bool = False


@dataclass
class AbsenceRange:
    start: str  # ISO date
    end: str    # ISO date


@dataclass
class PersonConfig:
    name: str
    tags: list[str] = field(default_factory=list)
    exempt: bool = False
    excluded_tasks: list[str] = field(default_factory=list)
    liked_tasks: list[str] = field(default_factory=list)
    disliked_tasks: list[str] = field(default_factory=list)
    absences: list[AbsenceRange] = field(default_factory=list)


@dataclass
class RosterConfig:
    household_name: str = "My Household"
    year: int = 2026
    month: int = 1
    seed: int | None = 1312
    unassigned_weight: int = 1_000_000
    high_priority_multiplier: int = 10
    time_limit_seconds: int = 120
    tags: list[TagConfig] = field(default_factory=list)
    windows: list[WindowConfig] = field(default_factory=list)
    tasks: list[TaskConfig] = field(default_factory=list)
    people: list[PersonConfig] = field(default_factory=list)
    constraints: dict[str, dict] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# YAML I/O
# ---------------------------------------------------------------------------

def save(config: RosterConfig, path: str | Path) -> None:
    Path(path).write_text(yaml.safe_dump(_to_plain(config), sort_keys=False, allow_unicode=True), encoding="utf-8")


def load(path: str | Path) -> RosterConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return from_dict(raw)


def dumps(config: RosterConfig) -> str:
    return yaml.safe_dump(_to_plain(config), sort_keys=False, allow_unicode=True)


def loads(text: str) -> RosterConfig:
    raw = yaml.safe_load(text) or {}
    return from_dict(raw)


def _to_plain(config: RosterConfig) -> dict:
    d = asdict(config)
    return d


def from_dict(raw: dict) -> RosterConfig:
    tags = [TagConfig(**t) for t in raw.get("tags", [])]
    windows = [WindowConfig(**w) for w in raw.get("windows", [])]
    tasks = [TaskConfig(**t) for t in raw.get("tasks", [])]
    people = []
    for p in raw.get("people", []):
        p = dict(p)
        p["absences"] = [AbsenceRange(**a) for a in p.get("absences", [])]
        people.append(PersonConfig(**p))
    return RosterConfig(
        household_name=raw.get("household_name", "My Household"),
        year=raw.get("year", 2026),
        month=raw.get("month", 1),
        seed=raw.get("seed"),
        unassigned_weight=raw.get("unassigned_weight", 1_000_000),
        high_priority_multiplier=raw.get("high_priority_multiplier", 10),
        time_limit_seconds=raw.get("time_limit_seconds", 120),
        tags=tags,
        windows=windows,
        tasks=tasks,
        people=people,
        constraints=raw.get("constraints", {}),
    )


# ---------------------------------------------------------------------------
# Window presets
# ---------------------------------------------------------------------------

def standard_windows() -> list[WindowConfig]:
    """The starter set most households will just use directly: one window
    per day of the week, plus the four common groupings. Covers the common
    case (\"trash goes out every Tuesday\") without anyone having to define
    a single window by hand."""
    single_days = [WindowConfig(name=WEEKDAY_LABELS[code], days=[code]) for code in WEEKDAY_CODES]
    combos = [
        WindowConfig(name="Weekday", days=["MON", "TUE", "WED", "THU", "FRI"]),
        WindowConfig(name="Weekend", days=["SAT", "SUN"]),
        WindowConfig(name="Early week", days=["MON", "TUE", "WED"]),
        WindowConfig(name="Late week", days=["THU", "FRI"]),
    ]
    return single_days + combos


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _list(items) -> str:
    """Human-friendly comma join instead of Python's repr(['a', 'b'])."""
    return ", ".join(str(x) for x in items)


def validate(config: RosterConfig) -> list[str]:
    """Return a list of plain-English problems; empty list = valid."""
    errors: list[str] = []

    if not config.household_name.strip():
        errors.append("Give the household a name.")
    if not (1 <= config.month <= 12):
        errors.append(f"Month should be between 1 and 12 -- it's currently set to {config.month}.")

    tag_names = [t.name for t in config.tags]
    if len(tag_names) != len(set(tag_names)):
        errors.append("Two tags have the same name -- tag names need to be unique.")
    for tg in config.tags:
        if not tg.name.strip():
            errors.append("A tag has no name.")

    window_names = [w.name for w in config.windows]
    if len(window_names) != len(set(window_names)):
        errors.append("Two windows have the same name -- window names need to be unique.")
    for w in config.windows:
        if not w.name.strip():
            errors.append("A window has no name.")
        bad_days = [d for d in w.days if d not in WEEKDAY_CODES]
        if bad_days:
            errors.append(f"Window \"{w.name}\" has an invalid day in it: {_list(bad_days)}.")
        if not w.days:
            errors.append(f"Window \"{w.name}\" has no days selected.")
        if len(w.days) != len(set(w.days)):
            errors.append(f"Window \"{w.name}\" lists the same day twice.")

    if not config.tasks:
        errors.append("Add at least one task.")
    task_ids = [t.id for t in config.tasks]
    if len(task_ids) != len(set(task_ids)):
        errors.append("Two tasks have the same name -- task names need to be unique.")
    for t in config.tasks:
        if not t.id.strip():
            errors.append("A task has no name.")
        if not t.windows:
            errors.append(f"Task \"{t.id}\" isn't assigned to any window -- pick when it happens.")
        unknown = [w for w in t.windows if w not in window_names]
        if unknown:
            errors.append(f"Task \"{t.id}\" uses a window that no longer exists: {_list(unknown)}.")
        if t.every_n_weeks < 1:
            errors.append(f"Task \"{t.id}\": \"every N weeks\" must be 1 or more.")
        if not (0 <= t.phase < max(t.every_n_weeks, 1)):
            errors.append(f"Task \"{t.id}\": the starting week (phase) must be between 0 and {max(t.every_n_weeks - 1, 0)}.")
        if t.people_needed < 1:
            errors.append(f"Task \"{t.id}\" needs at least 1 person.")
        if t.effort_weight <= 0:
            errors.append(f"Task \"{t.id}\"'s effort must be greater than 0.")

    if not config.people:
        errors.append("Add at least one person.")
    names = [p.name for p in config.people]
    if len(names) != len(set(names)):
        errors.append("Two people have the same name -- names need to be unique.")
    for p in config.people:
        if not p.name.strip():
            errors.append("A person has no name.")
        for a in p.absences:
            try:
                s, e = date.fromisoformat(a.start), date.fromisoformat(a.end)
                if s > e:
                    errors.append(f"{p.name}'s absence from {a.start} to {a.end} ends before it starts.")
            except ValueError:
                errors.append(f"{p.name} has an absence with a date that isn't a valid date ({a.start} to {a.end}).")

    non_exempt = [p for p in config.people if not p.exempt]
    if not non_exempt:
        errors.append("Everyone is marked exempt -- no one is available to do anything.")

    person_names = set(names)
    for cid, cfg in config.constraints.items():
        if cid not in BY_ID:
            errors.append(f"\"{cid}\" isn't a real constraint -- it may be left over from an older version of this file.")
            continue
        spec = BY_ID[cid]
        for param in spec.params:
            if param.key not in cfg:
                continue
            value = cfg[param.key]
            if param.kind == "pairs":
                if not isinstance(value, list):
                    errors.append(f"\"{spec.label}\": the pairs list is malformed.")
                    continue
                for i, pair in enumerate(value):
                    a, b = pair.get("a"), pair.get("b")
                    mode = pair.get("mode", "apart")
                    if not a or not b:
                        errors.append(f"\"{spec.label}\", row {i + 1}: pick both people.")
                        continue
                    if a == b:
                        errors.append(f"\"{spec.label}\", row {i + 1}: {a} is paired with themselves.")
                    if a not in person_names:
                        errors.append(f"\"{spec.label}\", row {i + 1}: {a} isn't in the People list.")
                    if b not in person_names:
                        errors.append(f"\"{spec.label}\", row {i + 1}: {b} isn't in the People list.")
                    if mode not in ("together", "apart"):
                        errors.append(f"\"{spec.label}\", row {i + 1}: mode should be \"together\" or \"apart\".")
                    w = pair.get("weight", 0) or 0
                    try:
                        if float(w) < 0:
                            errors.append(f"\"{spec.label}\", row {i + 1}: weight can't be negative.")
                    except (TypeError, ValueError):
                        errors.append(f"\"{spec.label}\", row {i + 1}: weight should be a number.")
            elif param.kind in ("int", "float", "weight"):
                try:
                    numeric = float(value)
                except (TypeError, ValueError):
                    errors.append(f"\"{spec.label}\" → {param.label}: should be a number.")
                    continue
                if param.min is not None and numeric < param.min:
                    errors.append(f"\"{spec.label}\" → {param.label}: shouldn't be less than {param.min:g}.")
                if param.max is not None and numeric > param.max:
                    errors.append(f"\"{spec.label}\" → {param.label}: shouldn't be more than {param.max:g}.")

    return errors


def warnings(config: RosterConfig) -> list[str]:
    """Non-blocking heads-up for likely mistakes that won't crash the solver
    but will silently do nothing -- typo'd task names, tags nobody has, etc."""
    warns: list[str] = []
    task_ids_lower = {t.id.lower() for t in config.tasks}
    tag_names = {t.name for t in config.tags}

    for p in config.people:
        for field_label, values in (
            ("liked tasks", p.liked_tasks), ("disliked tasks", p.disliked_tasks), ("excluded tasks", p.excluded_tasks),
        ):
            unknown = [v for v in values if v.strip().lower() not in task_ids_lower]
            if unknown:
                warns.append(f"{p.name}'s {field_label} mention a task that doesn't exist: {_list(unknown)}. Typo?")
        stray_tags = [tg for tg in p.tags if tg not in tag_names]
        if stray_tags:
            warns.append(f"{p.name} has tag(s) not in the Tags list: {_list(stray_tags)}. Add them there, or fix a typo.")

    for t in config.tasks:
        stray_tags = [tg for tg in t.requires_tags if tg not in tag_names]
        if stray_tags:
            warns.append(f"Task \"{t.id}\" requires tag(s) not in the Tags list: {_list(stray_tags)}. Add them there, or fix a typo.")

    non_exempt = [p for p in config.people if not p.exempt]
    all_tags_in_use = {tag for p in non_exempt for tag in p.tags}
    for t in config.tasks:
        missing = [tag for tag in t.requires_tags if tag not in all_tags_in_use]
        if missing:
            warns.append(
                f"No one has the tag(s) task \"{t.id}\" requires ({_list(missing)}) -- "
                "it will always be left unassigned."
            )
            continue
        qualified = [
            p for p in non_exempt
            if set(t.requires_tags).issubset(p.tags) and t.id.lower() not in {x.lower() for x in p.excluded_tasks}
        ]
        if len(qualified) < t.people_needed:
            warns.append(
                f"Task \"{t.id}\" needs {t.people_needed} people each time, but only "
                f"{len(qualified)} person(s) qualify -- it can never be fully staffed."
            )

    return warns


# ---------------------------------------------------------------------------
# Conversion to solver domain objects
# ---------------------------------------------------------------------------

def to_domain(config: RosterConfig) -> tuple[list[Task], list[Person], dict[str, Window]]:
    windows: dict[str, Window] = {
        w.name: Window(
            name=w.name,
            weekdays=frozenset(WEEKDAY_CODES.index(d) for d in w.days),
            strict_availability=w.strict_availability,
        )
        for w in config.windows
    }

    tasks = [
        Task(
            id=t.id,
            windows=tuple(t.windows),
            every_n_weeks=t.every_n_weeks,
            phase=t.phase,
            requires_tags=frozenset(t.requires_tags),
            people_needed=t.people_needed,
            effort_weight=t.effort_weight,
            high_priority=t.high_priority,
        )
        for t in config.tasks
    ]

    people = [
        Person(
            name=p.name,
            tags=frozenset(p.tags),
            exempt=p.exempt,
            absent_dates=frozenset(_expand_absences(p.absences)),
            excluded_tasks=frozenset(x.lower() for x in p.excluded_tasks),
            liked_tasks=frozenset(x.lower() for x in p.liked_tasks),
            disliked_tasks=frozenset(x.lower() for x in p.disliked_tasks),
        )
        for p in config.people
    ]

    return tasks, people, windows


def _expand_absences(absences: list[AbsenceRange]):
    from datetime import timedelta
    out = []
    for a in absences:
        try:
            start, end = date.fromisoformat(a.start), date.fromisoformat(a.end)
        except ValueError:
            continue
        if start > end:
            start, end = end, start
        cur = start
        while cur <= end:
            out.append(cur)
            cur += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# A ready-to-run demo household
# ---------------------------------------------------------------------------

def demo_config() -> RosterConfig:
    return RosterConfig(
        household_name="Demo Household",
        year=date.today().year,
        month=date.today().month,
        seed=1312,
        tags=[
            TagConfig("has_car", "Owns or regularly has access to a car -- needed for tasks that involve driving."),
            TagConfig("tech_savvy", "Comfortable troubleshooting devices/wifi -- needed for tech-related tasks."),
        ],
        windows=standard_windows(),
        tasks=[
            TaskConfig(id="Kitchen cleanup", windows=["Tuesday", "Friday"]),
            TaskConfig(id="Trash", windows=["Monday"]),
            TaskConfig(id="Vacuuming", windows=["Wednesday"]),
            TaskConfig(id="Living room tidy", windows=["Weekend"]),
            TaskConfig(id="Grocery run", windows=["Weekend"], requires_tags=["has_car"]),
            TaskConfig(id="Garden / yard work", windows=["Weekend"], every_n_weeks=2, effort_weight=2),
            TaskConfig(id="Deep clean", windows=["Weekend"], every_n_weeks=4, people_needed=2, effort_weight=3),
            TaskConfig(id="Router / tech check", windows=["Weekend"], every_n_weeks=4, phase=2, requires_tags=["tech_savvy"]),
        ],
        people=[
            PersonConfig(name="Alex", tags=["has_car"], liked_tasks=["garden / yard work"]),
            PersonConfig(name="Bailey", tags=["tech_savvy"], disliked_tasks=["trash"]),
            PersonConfig(name="Casey", tags=["has_car", "tech_savvy"]),
            PersonConfig(name="Drew", tags=["has_car"], excluded_tasks=["deep clean"]),
            PersonConfig(name="Ellis", tags=["tech_savvy"]),
        ],
        constraints={
            cid: (
                {"enabled": spec.default_enabled, "max_n": 2}
                if cid == "max_per_period" else
                {"enabled": spec.default_enabled}
            )
            for cid, spec in BY_ID.items()
        },
    )
