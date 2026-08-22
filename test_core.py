"""
Unit + smoke tests for the generalized roster engine. No network, no auth.
Run from inside roster/ with: python test_core.py
"""
import sys
import time
from datetime import date

from models import Period, Person, Task, Window
from solver.calendar import build_periods, expand_slots
from solver.eligibility import compute_eligibility
from solver.core import solve, InfeasibleError
from solver.constraints import quorum_scale, quorum_credit, BY_ID
import config as cfgmod

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        print(f"  PASS  {name}")
        PASS += 1
    else:
        print(f"  FAIL  {name}" + (f" -- {detail}" if detail else ""))
        FAIL += 1


def section(title):
    print(f"\n{'='*52}\n  {title}\n{'='*52}")


def make_person(name="Alice", exempt=False, absent_days=None, excluded=(),
                 tags=(), liked=(), disliked=(), year=2025, month=12):
    from calendar import monthrange
    last = monthrange(year, month)[1]
    absent = frozenset(date(year, month, d) for d in (absent_days or []) if 1 <= d <= last)
    return Person(
        name=name, tags=frozenset(tags), exempt=exempt, absent_dates=absent,
        excluded_tasks=frozenset(t.lower() for t in excluded),
        liked_tasks=frozenset(t.lower() for t in liked),
        disliked_tasks=frozenset(t.lower() for t in disliked),
    )


WINDOWS = {
    "A": Window(name="A", weekdays=frozenset({6, 0})),   # Sun+Mon (Sun wraps as weekday 6)
    "B": Window(name="B", weekdays=frozenset({2, 3})),   # Wed+Thu
    "Everyday": Window(name="Everyday", weekdays=frozenset(range(7)), strict_availability=True),
}


def make_task(task_id="Dishes", windows=("A",), tags=(), every_n_weeks=1, phase=0, people_needed=1):
    return Task(id=task_id, windows=tuple(windows), requires_tags=frozenset(tags),
                every_n_weeks=every_n_weeks, phase=phase, people_needed=people_needed)


# ---------------------------------------------------------------------------
# 1. build_periods
# ---------------------------------------------------------------------------
section("build_periods")

periods_dec = build_periods(2025, 12)
check("Dec 2025 has 5 periods", len(periods_dec) == 5, f"got {len(periods_dec)}")
check("Period 1 monday = Dec 1", periods_dec[0].monday == date(2025, 12, 1))
check("Period 1 all_dates has 7 days", len(periods_dec[0].all_dates) == 7)
check("Period 1 all_dates starts Mon Dec 1", date(2025, 12, 1) in periods_dec[0].all_dates)
check("Period 1 all_dates ends Sun Dec 7", date(2025, 12, 7) in periods_dec[0].all_dates)
check("Period 5 monday = Dec 29", periods_dec[4].monday == date(2025, 12, 29))

periods_mar = build_periods(2026, 3)
check("Mar 2026 has 6 periods", len(periods_mar) == 6, f"got {len(periods_mar)}")


# ---------------------------------------------------------------------------
# 2. expand_slots -- windows + frequency
# ---------------------------------------------------------------------------
section("expand_slots")

periods4 = build_periods(2025, 10)  # 5-period month

task_a = make_task("A-only", windows=("A",))
task_b = make_task("B-only", windows=("B",))
task_both = make_task("Both", windows=("A", "B"))
task_daily = make_task("Daily", windows=("Everyday",))
task_biweekly = make_task("Biweekly", windows=("A",), every_n_weeks=2, phase=0)

slots = expand_slots([task_a, task_b, task_both, task_daily, task_biweekly], periods4, WINDOWS)

a_slots = [s for s in slots if s.task.id == "A-only"]
b_slots = [s for s in slots if s.task.id == "B-only"]
both_slots = [s for s in slots if s.task.id == "Both"]
daily_slots = [s for s in slots if s.task.id == "Daily"]
bi_slots = [s for s in slots if s.task.id == "Biweekly"]

check("A-only: 1 slot per period (5 total)", len(a_slots) == 5)
check("A-only: all window A", all(s.window_name == "A" for s in a_slots))
check("B-only: 5 slots", len(b_slots) == 5)
check("BOTH: 10 slots (A+B per period)", len(both_slots) == 10)
check("Daily: 5 slots (one per period)", len(daily_slots) == 5)
check("Biweekly (phase 0): 3 slots in a 5-period month (periods 1,3,5)", len(bi_slots) == 3)
check("All slot IDs unique", len({s.id for s in slots}) == len(slots))

task_biweekly_p1 = make_task("Biweekly2", windows=("A",), every_n_weeks=2, phase=1)
bi2_slots = expand_slots([task_biweekly_p1], periods4, WINDOWS)
check("Biweekly (phase 1): 2 slots in a 5-period month (periods 2,4)", len(bi2_slots) == 2)


# ---------------------------------------------------------------------------
# 3. Person availability
# ---------------------------------------------------------------------------
section("Person.available_in_window")

period1 = periods_dec[0]
a_dates = period1.window_dates(WINDOWS["A"])  # {Nov 30, Dec 1}

p_abs_both_a = make_person("BothAbsent", absent_days=[1])  # only Dec1 tracked (Nov30 is prev month)
check("Absent Dec1 only -> still available (Nov30 free, untracked)",
      p_abs_both_a.available_in_window(a_dates))
check("No absences -> available", make_person().available_in_window(a_dates))


# ---------------------------------------------------------------------------
# 4. Tag matching / eligibility
# ---------------------------------------------------------------------------
section("compute_eligibility")

alice = make_person("Alice", year=2025, month=10)
bob = make_person("Bob", absent_days=[1], year=2025, month=10)
carol = make_person("Carol", exempt=True, year=2025, month=10)
dave = make_person("Dave", excluded=["Daily"], year=2025, month=10)
eve = make_person("Eve", tags=["left"], year=2025, month=10)

people = [alice, bob, carol, dave, eve]
t_daily = make_task("Daily", windows=("Everyday",))
t_right = make_task("Right-task", windows=("A",), tags=["right"])
t_sweep = make_task("Sweep", windows=("A",))

slots2 = expand_slots([t_daily, t_right, t_sweep], periods4, WINDOWS)
elig = compute_eligibility(slots2, people, WINDOWS)

daily_p1 = next(s.id for s in slots2 if s.task.id == "Daily" and s.period.number == 1)
right_p1 = next(s.id for s in slots2 if s.task.id == "Right-task" and s.period.number == 1)
sweep_p1 = next(s.id for s in slots2 if s.task.id == "Sweep" and s.period.number == 1)

elig_daily = {p.name for p in elig[daily_p1]}
elig_right = {p.name for p in elig[right_p1]}
elig_sweep = {p.name for p in elig[sweep_p1]}

check("Exempt Carol excluded from Daily", "Carol" not in elig_daily)
check("Dave excluded_from=[Daily] -> ineligible", "Dave" not in elig_daily)
check("Bob absent Wed -> not eligible for Daily", "Bob" not in elig_daily)
check("Alice (free, not excluded) -> eligible Daily", "Alice" in elig_daily)
check("Eve (tag=left, no tags required) -> eligible Daily", "Eve" in elig_daily)

check("Right-task requires 'right' tag: Eve (has 'left') -> NOT eligible", "Eve" not in elig_right)
check("Right-task: Alice (no tags) -> NOT eligible (doesn't have 'right')", "Alice" not in elig_right)
check("Right-task: Carol (exempt) -> NOT eligible", "Carol" not in elig_right)

check("Sweep (no tag requirement): Eve eligible", "Eve" in elig_sweep)
check("Sweep: Alice eligible", "Alice" in elig_sweep)
check("Sweep: Carol (exempt) out", "Carol" not in elig_sweep)

# multi-tag AND requirement
frank = make_person("Frank", tags=["left", "car"], year=2025, month=10)
t_multi = make_task("Multi-tag", windows=("A",), tags=["left", "car"])
slots3 = expand_slots([t_multi], periods4, WINDOWS)
elig3 = compute_eligibility(slots3, [eve, frank], WINDOWS)
multi_p1 = next(s.id for s in slots3 if s.period.number == 1)
elig_multi = {p.name for p in elig3[multi_p1]}
check("Multi-tag task: Eve (only 'left') -> NOT eligible", "Eve" not in elig_multi)
check("Multi-tag task: Frank (both tags) -> eligible", "Frank" in elig_multi)


# ---------------------------------------------------------------------------
# 5. Config validation
# ---------------------------------------------------------------------------
section("config.validate")

good = cfgmod.demo_config()
check("Demo config validates cleanly", cfgmod.validate(good) == [], cfgmod.validate(good))

bad = cfgmod.demo_config()
bad.tasks[0].windows = ["Nonexistent Window"]
errs = cfgmod.validate(bad)
check("Task referencing unknown window is caught", any("no longer exists" in e for e in errs))

bad2 = cfgmod.demo_config()
bad2.people = [p for p in bad2.people]
for p in bad2.people:
    p.exempt = True
errs2 = cfgmod.validate(bad2)
check("All-exempt household is caught", any("exempt" in e for e in errs2))

bad3 = cfgmod.demo_config()
bad3.tasks.append(cfgmod.TaskConfig(id="Dup", windows=["Weekend"]))
bad3.tasks.append(cfgmod.TaskConfig(id="Dup", windows=["Weekend"]))
errs3 = cfgmod.validate(bad3)
check("Duplicate task IDs are caught", any("unique" in e for e in errs3))


# ---------------------------------------------------------------------------
# 6. End-to-end solve on the demo config
# ---------------------------------------------------------------------------
section("solve() smoke test (demo config)")

demo = cfgmod.demo_config()
demo.time_limit_seconds = 20
tasks, ppl, windows = cfgmod.to_domain(demo)
schedule = solve(
    household_name=demo.household_name, tasks=tasks, people=ppl, windows=windows,
    year=demo.year, month=demo.month, constraint_config=demo.constraints,
    unassigned_weight=demo.unassigned_weight,
    high_priority_multiplier=demo.high_priority_multiplier,
    seed=demo.seed, time_limit=demo.time_limit_seconds,
)
check("Schedule produced assignments", len(schedule.assignments) > 0)

# No one exceeds the configured per-period cap
from collections import defaultdict
max_n = demo.constraints.get("max_per_period", {}).get("max_n", 1)
per_person_period_count = defaultdict(int)
for a in schedule.assignments:
    for person in a.people:
        per_person_period_count[(person.name, a.slot.period.number)] += 1
over_cap = [k for k, v in per_person_period_count.items() if v > max_n]
check(f"No one exceeds the max_per_period cap ({max_n}/week)", not over_cap, over_cap)

# Grocery run only ever goes to people with the has_car tag
has_car_people = {p.name for p in ppl if "has_car" in p.tags}
bad_car = [a for a in schedule.assignments if a.slot.task.id == "Grocery run"
           for person in a.people if person.name not in has_car_people]
check("Grocery run only assigned to has_car-tagged people", not bad_car)

# "Deep clean" needs 2 people every time it's staffed
big_clean = [a for a in schedule.assignments if a.slot.task.id == "Deep clean"]
check("Deep clean slots are either fully staffed (2) or empty",
      all(len(a.people) in (0, 2) for a in big_clean))


# ---------------------------------------------------------------------------
# 7. Pairing constraint
# ---------------------------------------------------------------------------
section("pairing constraint")

pair_cfg = cfgmod.demo_config()
pair_cfg.time_limit_seconds = 20
pair_cfg.constraints["pairing"] = {
    "enabled": True,
    "pairs": [{"a": "Alex", "b": "Bailey", "mode": "apart"}],
}
tasks_p, ppl_p, windows_p = cfgmod.to_domain(pair_cfg)
sched_p = solve(
    household_name=pair_cfg.household_name, tasks=tasks_p, people=ppl_p, windows=windows_p,
    year=pair_cfg.year, month=pair_cfg.month, constraint_config=pair_cfg.constraints,
    seed=pair_cfg.seed, time_limit=pair_cfg.time_limit_seconds,
)
period_people = defaultdict(set)
for a in sched_p.assignments:
    for person in a.people:
        period_people[a.slot.period.number].add(person.name)
both_together = any({"Alex", "Bailey"}.issubset(names) for names in period_people.values())
check("Alex and Bailey never share a period ('apart' mode)", not both_together)


# ---------------------------------------------------------------------------
# 8. history_loader
# ---------------------------------------------------------------------------
section("history_loader.load_last_month")

from pathlib import Path
from data.history_loader import load_last_month

h_missing = load_last_month(Path("nonexistent_dir"), 2026, 6)
check("Missing dir: returns empty set", h_missing == set())


# ---------------------------------------------------------------------------
# 9. quorum_scale / quorum_credit -- pure arithmetic of effort-splitting
# ---------------------------------------------------------------------------
section("quorum_scale / quorum_credit")

check("split off -> scale is always 1", quorum_scale({1, 2, 3}, split=False) == 1)
check("split on, all solo (1) -> scale 1", quorum_scale({1}, split=True) == 1)
check("split on, {1,2} -> scale 2", quorum_scale({1, 2}, split=True) == 2)
check("split on, {2,3} -> scale 6 (lcm)", quorum_scale({2, 3}, split=True) == 6)

# A 2-person task worth 4 effort, split: each gets 2, and 2 people x 2 = 4 (whole task's worth).
scale_2 = quorum_scale({1, 2}, split=True)
credit_each = quorum_credit(4, 2, scale_2, split=True)
check("4-effort/2-person task, split: each person's credit doubles to the task total",
      credit_each * 2 == 4 * scale_2)

# Not split: each of the K people gets the FULL effort (scaled by 1 since split=False).
credit_full = quorum_credit(4, 2, quorum_scale({1, 2}, split=False), split=False)
check("4-effort/2-person task, not split: each person credited the full 4", credit_full == 4)

# Solo task (people_needed=1): split vs not-split shouldn't matter once accounting
# for scale -- per-person share always recovers the full effort_weight.
for split in (True, False):
    sc = quorum_scale({1}, split=split)
    c = quorum_credit(5, 1, sc, split=split)
    check(f"Solo task, split={split}: 1 person gets the whole 5 (scaled)", c == 5 * sc)


# ---------------------------------------------------------------------------
# 10. no_consecutive_repeat with a non-weekly task (every_n_weeks >= 2)
# ---------------------------------------------------------------------------
section("no_consecutive_repeat on a biweekly task")

repeat_cfg = cfgmod.RosterConfig(
    household_name="RepeatTest", year=2025, month=10, seed=7, time_limit_seconds=20,
    windows=[cfgmod.WindowConfig(name="W", days=["MON"])],
    tasks=[cfgmod.TaskConfig(id="Biweekly", windows=["W"], every_n_weeks=2, phase=0)],
    people=[cfgmod.PersonConfig(name="Alice"), cfgmod.PersonConfig(name="Bob")],
    constraints={cid: {"enabled": False} for cid in BY_ID},
)
repeat_cfg.constraints["no_consecutive_repeat"] = {"enabled": True, "weight": 1_000_000}
tasks_r, people_r, windows_r = cfgmod.to_domain(repeat_cfg)
sched_r = solve(
    household_name=repeat_cfg.household_name, tasks=tasks_r, people=people_r, windows=windows_r,
    year=repeat_cfg.year, month=repeat_cfg.month, constraint_config=repeat_cfg.constraints,
    seed=repeat_cfg.seed, time_limit=repeat_cfg.time_limit_seconds,
)
by_period = {a.slot.period.number: a.people[0].name for a in sched_r.assignments if a.people}
active_periods = sorted(by_period)
check("Biweekly task actually skips periods (active in >1, <5 periods)", 1 < len(active_periods) < 5, active_periods)
consecutive_repeats = sum(
    1 for i in range(len(active_periods) - 1)
    if by_period[active_periods[i]] == by_period[active_periods[i + 1]]
)
check("No back-to-back occurrence repeats the same person", consecutive_repeats == 0, by_period)


# ---------------------------------------------------------------------------
# 11. max_per_period: hard vs soft
# ---------------------------------------------------------------------------
section("max_per_period hard vs soft")

def _cap_test_config(hard: bool) -> cfgmod.RosterConfig:
    return cfgmod.RosterConfig(
        household_name="CapTest", year=2025, month=10, seed=3, time_limit_seconds=20,
        windows=[cfgmod.WindowConfig(name="W", days=["MON"])],
        tasks=[
            cfgmod.TaskConfig(id="T1", windows=["W"]),
            cfgmod.TaskConfig(id="T2", windows=["W"]),
        ],
        people=[cfgmod.PersonConfig(name="Solo"), cfgmod.PersonConfig(name="Other", exempt=True)],
        constraints={
            **{cid: {"enabled": False} for cid in BY_ID},
            "max_per_period": {"enabled": True, "max_n": 1, "over_weight": 10, "over_weight__hard": hard},
        },
    )

hard_cfg = _cap_test_config(hard=True)
t_h, p_h, w_h = cfgmod.to_domain(hard_cfg)
sched_hard = solve(household_name=hard_cfg.household_name, tasks=t_h, people=p_h, windows=w_h,
                    year=hard_cfg.year, month=hard_cfg.month, constraint_config=hard_cfg.constraints,
                    seed=hard_cfg.seed, time_limit=hard_cfg.time_limit_seconds)
period1_hard = [a for a in sched_hard.assignments if a.slot.period.number == 1]
solo_count_hard = sum(1 for a in period1_hard if a.people and a.people[0].name == "Solo")
check("Hard cap: Solo can't do both T1 and T2 in period 1 (only 1 gets filled)", solo_count_hard <= 1, solo_count_hard)

soft_cfg = _cap_test_config(hard=False)
t_s, p_s, w_s = cfgmod.to_domain(soft_cfg)
sched_soft = solve(household_name=soft_cfg.household_name, tasks=t_s, people=p_s, windows=w_s,
                    year=soft_cfg.year, month=soft_cfg.month, constraint_config=soft_cfg.constraints,
                    seed=soft_cfg.seed, time_limit=soft_cfg.time_limit_seconds)
period1_soft = [a for a in sched_soft.assignments if a.slot.period.number == 1]
solo_count_soft = sum(1 for a in period1_soft if a.people and a.people[0].name == "Solo")
check("Soft cap (cheap over_weight vs huge unassigned penalty): Solo does BOTH T1 and T2",
      solo_count_soft == 2, solo_count_soft)


# ---------------------------------------------------------------------------
# 12. pairing: hard vs soft ("apart")
# ---------------------------------------------------------------------------
section("pairing hard vs soft")

def _pair_test_config(weight: int) -> cfgmod.RosterConfig:
    return cfgmod.RosterConfig(
        household_name="PairTest", year=2025, month=10, seed=1, time_limit_seconds=20,
        windows=[cfgmod.WindowConfig(name="W", days=["MON"])],
        tasks=[cfgmod.TaskConfig(id="Duo", windows=["W"], people_needed=2, requires_tags=["q"])],
        people=[
            cfgmod.PersonConfig(name="A", tags=["q"]),
            cfgmod.PersonConfig(name="B", tags=["q"]),
        ],
        constraints={
            **{cid: {"enabled": False} for cid in BY_ID},
            "pairing": {"enabled": True, "pairs": [{"a": "A", "b": "B", "mode": "apart", "weight": weight}]},
        },
    )

hard_pair = _pair_test_config(weight=0)
t_hp, p_hp, w_hp = cfgmod.to_domain(hard_pair)
sched_hp = solve(household_name=hard_pair.household_name, tasks=t_hp, people=p_hp, windows=w_hp,
                  year=hard_pair.year, month=hard_pair.month, constraint_config=hard_pair.constraints,
                  seed=hard_pair.seed, time_limit=hard_pair.time_limit_seconds)
staffed_hard = sum(1 for a in sched_hp.assignments if len(a.people) == 2)
check("Hard 'apart': Duo (needs A+B together) is never staffed", staffed_hard == 0, staffed_hard)

soft_pair = _pair_test_config(weight=1)
t_sp, p_sp, w_sp = cfgmod.to_domain(soft_pair)
sched_sp = solve(household_name=soft_pair.household_name, tasks=t_sp, people=p_sp, windows=w_sp,
                  year=soft_pair.year, month=soft_pair.month, constraint_config=soft_pair.constraints,
                  seed=soft_pair.seed, time_limit=soft_pair.time_limit_seconds)
staffed_soft = sum(1 for a in sched_sp.assignments if len(a.people) == 2)
check("Soft 'apart' (weight=1, dwarfed by unassigned penalty): Duo gets staffed anyway",
      staffed_soft > 0, staffed_soft)


# ---------------------------------------------------------------------------
# 13. avoid_close_assignments: within the SAME period, not just across weeks
# ---------------------------------------------------------------------------
section("avoid_close_assignments within a period")

close_cfg = cfgmod.RosterConfig(
    household_name="CloseTest", year=2025, month=10, seed=5, time_limit_seconds=20,
    windows=[
        cfgmod.WindowConfig(name="Mon", days=["MON"]),
        cfgmod.WindowConfig(name="Tue", days=["TUE"]),
    ],
    tasks=[
        cfgmod.TaskConfig(id="A", windows=["Mon"]),
        cfgmod.TaskConfig(id="B", windows=["Tue"]),
    ],
    people=[cfgmod.PersonConfig(name="X"), cfgmod.PersonConfig(name="Y")],
    constraints={
        **{cid: {"enabled": False} for cid in BY_ID},
        "avoid_close_assignments": {"enabled": True, "weight": 1_000_000, "gap_days": 3},
    },
)
tasks_c, people_c, windows_c = cfgmod.to_domain(close_cfg)
sched_c = solve(household_name=close_cfg.household_name, tasks=tasks_c, people=people_c, windows=windows_c,
                 year=close_cfg.year, month=close_cfg.month, constraint_config=close_cfg.constraints,
                 seed=close_cfg.seed, time_limit=close_cfg.time_limit_seconds)
same_person_same_week = 0
by_period_task = {(a.slot.period.number, a.slot.task.id): a.people[0].name for a in sched_c.assignments if a.people}
for period_num in {a.slot.period.number for a in sched_c.assignments}:
    a_person = by_period_task.get((period_num, "A"))
    b_person = by_period_task.get((period_num, "B"))
    if a_person and b_person and a_person == b_person:
        same_person_same_week += 1
check("Mon-task and Tue-task (1 day apart, same week) never go to the same person",
      same_person_same_week == 0, same_person_same_week)


# ---------------------------------------------------------------------------
# 14. config.validate -- deeper checks
# ---------------------------------------------------------------------------
section("config.validate -- constraint params")

v1 = cfgmod.demo_config()
v1.constraints["pairing"] = {"enabled": True, "pairs": [{"a": "Nobody", "b": "Alex", "mode": "apart"}]}
errs = cfgmod.validate(v1)
check("Pairing referencing unknown person is caught", any("isn't in the People list" in e for e in errs))

v2 = cfgmod.demo_config()
v2.constraints["pairing"] = {"enabled": True, "pairs": [{"a": "Alex", "b": "Alex", "mode": "apart"}]}
errs2 = cfgmod.validate(v2)
check("Pairing a person with themselves is caught", any("paired with themselves" in e for e in errs2))

v3 = cfgmod.demo_config()
v3.constraints["pairing"] = {"enabled": True, "pairs": [{"a": "Alex", "b": "Bailey", "mode": "sideways"}]}
errs3 = cfgmod.validate(v3)
check("Pairing with an invalid mode is caught", any("mode should be" in e for e in errs3))

v4 = cfgmod.demo_config()
v4.constraints["max_per_period"] = {"enabled": True, "max_n": 999}
errs4 = cfgmod.validate(v4)
check("Out-of-range constraint param is caught", any("shouldn't be more than" in e for e in errs4))

v5 = cfgmod.demo_config()
v5.constraints["balance_load"] = {"enabled": True, "weight": "not-a-number"}
errs5 = cfgmod.validate(v5)
check("Non-numeric constraint param is caught", any("should be a number" in e for e in errs5))


# ---------------------------------------------------------------------------
# 15. config.warnings -- silent-typo and unstaffable-task detection
# ---------------------------------------------------------------------------
section("config.warnings")

w1 = cfgmod.demo_config()
w1.people[0].liked_tasks = ["Kithcen"]  # typo of "Kitchen"
warns1 = cfgmod.warnings(w1)
check("Typo'd liked_tasks entry produces a warning", any("liked tasks" in w and "Kithcen" in w for w in warns1), warns1)

w2 = cfgmod.demo_config()
w2.tasks.append(cfgmod.TaskConfig(id="Impossible", windows=["Weekend"], requires_tags=["nonexistent_tag"]))
warns2 = cfgmod.warnings(w2)
check("Task requiring a tag nobody has produces a warning", any("Impossible" in w for w in warns2), warns2)

w3 = cfgmod.demo_config()
w3.tasks.append(cfgmod.TaskConfig(id="TooManyNeeded", windows=["Weekend"], people_needed=10))
warns3 = cfgmod.warnings(w3)
check("Task needing more people than could ever qualify produces a warning",
      any("TooManyNeeded" in w for w in warns3), warns3)


# ---------------------------------------------------------------------------
# 16. cross_month_memory end-to-end (write this month's CSV, read it back)
# ---------------------------------------------------------------------------
section("cross_month_memory round-trip")

import tempfile
from exports.csv import write_csv

with tempfile.TemporaryDirectory() as tmpdir:
    tmp_path = Path(tmpdir)
    csv_path = tmp_path / f"schedule_{demo.year:04d}-{demo.month:02d}.csv"
    write_csv(schedule, str(csv_path))

    next_month = demo.month + 1 if demo.month < 12 else 1
    next_year = demo.year if demo.month < 12 else demo.year + 1
    recovered = load_last_month(tmp_path, next_year, next_month)

    expected = {
        (person.name, a.slot.task.id.lower())
        for a in schedule.assignments for person in a.people
    }
    check("Every (person, task) pair from the written schedule round-trips through the CSV",
          expected.issubset(recovered), expected - recovered)
    check("Multi-person (quorum) slots split into separate pairs, not lost",
          any(len(a.people) > 1 for a in schedule.assignments) and
          all((p.name, a.slot.task.id.lower()) in recovered for a in schedule.assignments for p in a.people),
          "no quorum assignments found or one was dropped")


# ---------------------------------------------------------------------------
# 17. Every weight-bearing constraint can be pushed to a genuine hard rule
# ---------------------------------------------------------------------------
section("hard-mode enforcement (not just heavier penalties)")

def _one_task_two_occurrence_config(constraint_overrides: dict) -> cfgmod.RosterConfig:
    return cfgmod.RosterConfig(
        household_name="HardModeTest", year=2025, month=10, seed=9, time_limit_seconds=20,
        windows=[cfgmod.WindowConfig(name="W", days=["MON"])],
        tasks=[cfgmod.TaskConfig(id="Chore", windows=["W"])],
        people=[cfgmod.PersonConfig(name="Only")],  # the ONLY eligible person, every period
        constraints={**{cid: {"enabled": False} for cid in BY_ID}, **constraint_overrides},
    )

# no_consecutive_repeat, hard: with only 1 eligible person ever, a repeat is
# the ONLY way to staff two consecutive occurrences -- hard mode must leave
# the second one unassigned rather than repeat.
rep_cfg = _one_task_two_occurrence_config({
    "no_consecutive_repeat": {"enabled": True, "weight": 1, "weight__hard": True},
})
t_r, p_r, w_r = cfgmod.to_domain(rep_cfg)
sched_r2 = solve(household_name=rep_cfg.household_name, tasks=t_r, people=p_r, windows=w_r,
                  year=rep_cfg.year, month=rep_cfg.month, constraint_config=rep_cfg.constraints,
                  seed=rep_cfg.seed, time_limit=rep_cfg.time_limit_seconds)
assigned_periods = sorted(a.slot.period.number for a in sched_r2.assignments if a.people)
consecutive = any(b - a == 1 for a, b in zip(assigned_periods, assigned_periods[1:]))
check("no_consecutive_repeat hard: never staffs two periods in a row (leaves gaps instead)",
      not consecutive, assigned_periods)

# respect_preferences dislike, hard: the only person dislikes the only task
# -> it must go permanently unassigned, never merely "discouraged".
dislike_cfg = _one_task_two_occurrence_config({
    "respect_preferences": {"enabled": True, "dislike_weight": 1, "dislike_weight__hard": True, "neutral_weight": 0},
})
dislike_cfg.people[0].disliked_tasks = ["Chore"]
t_d, p_d, w_d = cfgmod.to_domain(dislike_cfg)
sched_d = solve(household_name=dislike_cfg.household_name, tasks=t_d, people=p_d, windows=w_d,
                 year=dislike_cfg.year, month=dislike_cfg.month, constraint_config=dislike_cfg.constraints,
                 seed=dislike_cfg.seed, time_limit=dislike_cfg.time_limit_seconds)
check("respect_preferences dislike hard: disliked task is NEVER assigned to anyone",
      all(not a.people for a in sched_d.assignments), sched_d.assignments)


# ---------------------------------------------------------------------------
# 18. Infeasibility diagnosis: conflicting hard rules are named, not just "no solution"
# ---------------------------------------------------------------------------
section("InfeasibleError diagnosis")

conflict_cfg = cfgmod.RosterConfig(
    household_name="ConflictTest", year=2025, month=10, seed=1, time_limit_seconds=15,
    windows=[cfgmod.WindowConfig(name="W", days=["MON"])],
    tasks=[cfgmod.TaskConfig(id="OnlyTask", windows=["W"], every_n_weeks=99)],  # exactly 1 occurrence
    people=[cfgmod.PersonConfig(name="Solo", disliked_tasks=["OnlyTask"])],
    constraints={
        "balance_load": {"enabled": True, "weight": 100_000, "weight__hard": True, "tolerance_tasks": 0},
        "respect_preferences": {"enabled": True, "dislike_weight": 100, "dislike_weight__hard": True, "neutral_weight": 10},
    },
)
t_cf, p_cf, w_cf = cfgmod.to_domain(conflict_cfg)
raised = None
try:
    solve(household_name=conflict_cfg.household_name, tasks=t_cf, people=p_cf, windows=w_cf,
          year=conflict_cfg.year, month=conflict_cfg.month, constraint_config=conflict_cfg.constraints,
          seed=conflict_cfg.seed, time_limit=conflict_cfg.time_limit_seconds)
except InfeasibleError as exc:
    raised = exc
check("Conflicting hard rules (perfect balance vs. a forced-empty slot) raise InfeasibleError",
      raised is not None)
if raised is not None:
    check("InfeasibleError names 'Fair load balance' as one conflicting rule",
          any("balance" in hg.label.lower() for hg in raised.conflicting),
          [hg.label for hg in raised.conflicting])
    check("InfeasibleError names the dislike rule as the other conflicting rule",
          any("dislike" in hg.label.lower() for hg in raised.conflicting),
          [hg.label for hg in raised.conflicting])
    check("Each conflicting HardGate carries enough to soften it programmatically",
          all(hg.constraint_id and (hg.param_key or hg.pair_index is not None) for hg in raised.conflicting),
          raised.conflicting)
    balance_gate = next(hg for hg in raised.conflicting if hg.constraint_id == "balance_load")
    check("Balance conflict points at constraint_id='balance_load', param_key='weight'",
          balance_gate.param_key == "weight", balance_gate)

# A config with no hard rules at all should never raise InfeasibleError --
# the escape valve (leave it unassigned) is always available.
check("demo config (no hard rules) never triggers InfeasibleError",
      not any(p.get("weight__hard") or p.get("over_weight__hard") or p.get("dislike_weight__hard")
              for p in demo.constraints.values()))


# ---------------------------------------------------------------------------
# 19. Performance: a realistically-sized household must not exhaust the
# time budget -- CP-SAT can find the best schedule in a few seconds but
# take minutes to PROVE it optimal (the proof bound moves far slower than
# the objective for a wide weight spread). solve() has to notice the
# search has stalled and stop chasing that proof, or a normal-sized
# household (not just the tiny 5-person demo) turns "Generate" into a
# multi-minute wait for zero improvement in the actual schedule.
# ---------------------------------------------------------------------------
section("performance: realistic-scale household doesn't stall")

perf_cfg = cfgmod.demo_config()
perf_cfg.people = [
    cfgmod.PersonConfig(name=f"Person{i}", tags=(["has_car"] if i % 3 == 0 else []) + (["tech_savvy"] if i % 4 == 0 else []))
    for i in range(16)
]
perf_cfg.tasks = [
    cfgmod.TaskConfig(id="Kitchen cleanup", windows=["Tuesday", "Friday"]),
    cfgmod.TaskConfig(id="Trash", windows=["Monday"]),
    cfgmod.TaskConfig(id="Vacuuming", windows=["Wednesday"]),
    cfgmod.TaskConfig(id="Living room tidy", windows=["Weekend"]),
    cfgmod.TaskConfig(id="Grocery run", windows=["Weekend"], requires_tags=["has_car"]),
    cfgmod.TaskConfig(id="Deep clean", windows=["Weekend"], every_n_weeks=4, people_needed=2, effort_weight=3),
    cfgmod.TaskConfig(id="Router check", windows=["Weekend"], every_n_weeks=4, phase=2, requires_tags=["tech_savvy"]),
]
perf_cfg.constraints["pairing"] = {"enabled": True, "pairs": [{"a": "Person0", "b": "Person1", "mode": "apart", "weight": 1000}]}
perf_cfg.time_limit_seconds = 120  # the real ceiling -- the point is we must finish WAY before this

t_perf, p_perf, w_perf = cfgmod.to_domain(perf_cfg)
t0 = time.time()
sched_perf = solve(
    household_name=perf_cfg.household_name, tasks=t_perf, people=p_perf, windows=w_perf,
    year=perf_cfg.year, month=perf_cfg.month, constraint_config=perf_cfg.constraints,
    seed=perf_cfg.seed, time_limit=perf_cfg.time_limit_seconds,
)
perf_elapsed = time.time() - t0
check(f"16-person household solves in well under the 120s time limit (took {perf_elapsed:.1f}s)",
      perf_elapsed < 40, perf_elapsed)
check("...and still finds a fully-staffed schedule",
      sum(1 for a in sched_perf.assignments if not a.people) == 0, sched_perf.objective_value)


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
print(f"\n{'='*52}")
total = PASS + FAIL
print(f"  {PASS}/{total} passed  ({FAIL} failed)")
print("=" * 52)
sys.exit(0 if FAIL == 0 else 1)
