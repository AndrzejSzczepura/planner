"""
The constraint pool.

Each entry in REGISTRY is a small, independent unit that either adds a hard
rule to the CP-SAT model or adds terms to the objective (soft penalty). The
dashboard renders its constraint picker straight from PARAMS metadata below
-- add a new constraint here and it shows up in the UI with no other changes.

Every constraint with a "weight" param can be dialed anywhere from a gentle
nudge to a HARD rule (see `{key}__hard` below) -- when hard, the solver is
forbidden from ever breaking it, and if that makes the whole problem
unsolvable, solver/core.py can point back at exactly which hard rule(s) are
in conflict (see `hard_gates`).

The only things NOT in the pool are the three eligibility filters
(tag_matching, exclusions, availability) and the "must be exactly filled or
exactly empty" identity per slot -- those define who's even ELIGIBLE for a
slot in the first place, a different kind of question from "how much do we
want to avoid this", so they stay always-on. The base unassigned-slot
penalty is likewise always present (see solver/core.py), just with its
weight configurable from top-level settings rather than a toggle here.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

from ortools.sat.python import cp_model

from models import Period, Person, Slot, Window


@dataclass
class HardGate:
    """One hard sub-rule, wired up so an infeasibility can be traced back to
    it AND so a caller (the dashboard) can act on that -- turn it back into
    a soft preference, or bump a specific pairing row's weight above 0."""
    label: str              # human-readable, shown to the user
    gate: cp_model.IntVar
    constraint_id: str
    param_key: str | None = None   # for weight-kind params: which one to un-hard
    pair_index: int | None = None  # for pairing: which row (0-based) to soften


# ---------------------------------------------------------------------------
# Build context: shared state + memoized helpers used by multiple constraints
# ---------------------------------------------------------------------------

@dataclass
class BuildContext:
    model: cp_model.CpModel
    X: dict[tuple[str, str], cp_model.IntVar]
    Y_unassigned: dict[str, cp_model.IntVar]
    slots: list[Slot]
    people: list[Person]              # non-exempt only
    periods: list[Period]
    windows: dict[str, Window]
    eligibility: dict[str, list[Person]]
    last_month: set[tuple[str, str]]
    penalties: list = field(default_factory=list)
    # Every hard sub-rule added anywhere in the pool, keyed by label.
    # solver/core.py forces all their gates true via CP-SAT "assumptions" so
    # that if the model turns out infeasible, it can report back exactly
    # which hard rule(s) are implicated -- and hand the dashboard enough to
    # offer a one-click "soften this" fix -- instead of just "no solution".
    hard_gates: dict[str, HardGate] = field(default_factory=dict)

    _did_task_period: dict = field(default_factory=dict)
    _did_any_period: dict = field(default_factory=dict)
    _did_window_period: dict = field(default_factory=dict)

    def add_hard_gate(
        self, label: str, constraint_id: str,
        param_key: str | None = None, pair_index: int | None = None,
    ) -> cp_model.IntVar:
        """New gate BoolVar for a hard sub-rule, registered under `label`.
        Attach it to every constraint call in that rule via
        `.only_enforce_if(gate)` -- do NOT add the constraint unconditionally,
        or it can never be identified as the cause of an infeasibility."""
        gate = self.model.new_bool_var(f"hard_gate|{label}")
        self.hard_gates[label] = HardGate(
            label=label, gate=gate, constraint_id=constraint_id,
            param_key=param_key, pair_index=pair_index,
        )
        return gate

    def slot_vars(self, person_name: str) -> list[cp_model.IntVar]:
        return [
            self.X[(s.id, person_name)]
            for s in self.slots
            if (s.id, person_name) in self.X
        ]

    def did_task_in_period(self, person: Person, task_id: str, period_number: int):
        """BoolVar, 1 iff person is assigned task_id in the given period. Memoized."""
        key = (person.name, task_id, period_number)
        if key in self._did_task_period:
            return self._did_task_period[key]
        relevant = [
            self.X[(s.id, person.name)]
            for s in self.slots
            if s.task.id == task_id and s.period.number == period_number
            and (s.id, person.name) in self.X
        ]
        if not relevant:
            self._did_task_period[key] = None
            return None
        y = self.model.new_bool_var(f"did|{person.name}|{task_id}|P{period_number}")
        self.model.add(sum(relevant) >= 1).only_enforce_if(y)
        self.model.add(sum(relevant) == 0).only_enforce_if(y.Not())
        self._did_task_period[key] = y
        return y

    def did_anything_in_period(self, person: Person, period_number: int):
        """BoolVar, 1 iff person is assigned to any slot at all in the given period."""
        key = (person.name, period_number)
        if key in self._did_any_period:
            return self._did_any_period[key]
        relevant = [
            self.X[(s.id, person.name)]
            for s in self.slots
            if s.period.number == period_number and (s.id, person.name) in self.X
        ]
        if not relevant:
            self._did_any_period[key] = None
            return None
        y = self.model.new_bool_var(f"any|{person.name}|P{period_number}")
        self.model.add(sum(relevant) >= 1).only_enforce_if(y)
        self.model.add(sum(relevant) == 0).only_enforce_if(y.Not())
        self._did_any_period[key] = y
        return y

    def did_window_in_period(self, person: Person, period_number: int, window_name: str):
        """BoolVar, 1 iff person is assigned to any slot in this specific
        (period, window). Memoized so constraints that check the same
        instance against several neighbors (e.g. avoid_close_assignments)
        don't each mint their own redundant variable for it."""
        key = (person.name, period_number, window_name)
        if key in self._did_window_period:
            return self._did_window_period[key]
        relevant = [
            self.X[(s.id, person.name)]
            for s in self.slots
            if s.period.number == period_number and s.window_name == window_name
            and (s.id, person.name) in self.X
        ]
        if not relevant:
            self._did_window_period[key] = None
            return None
        y = self.model.new_bool_var(f"didwin|{person.name}|P{period_number}|{window_name}")
        self.model.add(sum(relevant) >= 1).only_enforce_if(y)
        self.model.add(sum(relevant) == 0).only_enforce_if(y.Not())
        self._did_window_period[key] = y
        return y


# ---------------------------------------------------------------------------
# Parameter / spec metadata (drives the dashboard UI)
# ---------------------------------------------------------------------------

@dataclass
class Param:
    key: str
    label: str
    kind: str            # "bool" | "int" | "float" | "weight" | "pairs"
    default: object
    min: float | None = None
    max: float | None = None
    help: str = ""
    # "weight" kind only: can this severity dial be pushed all the way to a
    # hard rule (stored as config[f"{key}__hard"] = True)? If so the actual
    # numeric weight is ignored while hard is set -- breaking the rule
    # becomes impossible rather than merely costly.
    hard_capable: bool = False
    # Whether this dial starts on "Hard rule" when the constraint is first
    # enabled with no explicit choice yet. Only max_per_period defaults hard
    # (a weekly cap that can silently slip is rarely what anyone wants);
    # everything else starts as a soft preference so a first-time user
    # doesn't immediately hit an unexplained "no solution".
    default_hard: bool = False


@dataclass
class ConstraintSpec:
    id: str
    label: str
    description: str
    default_enabled: bool
    params: list[Param]
    apply: Callable[[BuildContext, dict], None]


def is_hard(p: dict, key: str) -> bool:
    return bool(p.get(f"{key}__hard", False))


# ---------------------------------------------------------------------------
# Constraint implementations
# ---------------------------------------------------------------------------

def _apply_max_per_period(ctx: BuildContext, p: dict) -> None:
    max_n = int(p["max_n"])
    hard = is_hard(p, "over_weight")
    over_weight = int(p.get("over_weight", 0))
    gate = ctx.add_hard_gate("Cap tasks per person per week", "max_per_period", param_key="over_weight") if hard else None
    for person in ctx.people:
        for period in ctx.periods:
            vars_ = [
                ctx.X[(s.id, person.name)]
                for s in ctx.slots
                if s.period.number == period.number and (s.id, person.name) in ctx.X
            ]
            if not vars_:
                continue
            if hard:
                ctx.model.add(sum(vars_) <= max_n).only_enforce_if(gate)
            else:
                over = ctx.model.new_int_var(0, len(vars_), f"cap_over|{person.name}|{period.number}")
                ctx.model.add(over >= sum(vars_) - max_n)
                ctx.penalties.append(over_weight * over)


def quorum_scale(people_needed_values: set[int], split: bool) -> int:
    """LCM of every distinct people_needed in play, so per-person shares of a
    split task divide out exactly (no rounding). 1 when not splitting, or
    when every task is solo (people_needed=1 everywhere) -- i.e. a no-op for
    any config that doesn't use multi-person tasks."""
    if not split:
        return 1
    return math.lcm(*(people_needed_values or {1}))


def quorum_credit(effort: int, people_needed: int, scale: int, split: bool) -> int:
    """Per-person credit toward their workload for one assignment to a slot
    worth `effort`. Exact integer division -- `scale` is guaranteed (by
    quorum_scale) to be a multiple of every people_needed in play."""
    if split:
        return (effort * scale) // people_needed
    return effort * scale


def _apply_balance_load(ctx: BuildContext, p: dict) -> None:
    """Fair-share the workload.

    `effort_weighted` lets a task's effort_weight count for more than a
    plain slot count. `split_quorum_effort` decides what a task's
    effort_weight MEANS for a task that needs multiple people at once
    (people_needed > 1):
      - True  (default): effort_weight is the total worth of the task --
        each of the K people assigned gets an even 1/K share of it. A
        2-person task worth 4 credits each person 2, matching a solo task
        worth 2.
      - False: every person assigned gets the FULL effort_weight, so a
        2-person task worth 4 contributes 8 total to the month's workload.
        Use this if "effort_weight" is meant per person, not per task.
    Per-person shares are kept exact (no rounding) by scaling everything by
    the LCM of every people_needed value in play.

    Hard mode: exact equality is almost never achievable with whole tasks
    and a handful of people, so "hard" instead caps everyone within
    `tolerance_tasks` whole tasks' worth of the fair average (default 1).
    """
    weight = int(p["weight"])
    effort_weighted = bool(p.get("effort_weighted", False))
    split_quorum_effort = bool(p.get("split_quorum_effort", True))
    hard = is_hard(p, "weight")
    tolerance_tasks = max(0, int(p.get("tolerance_tasks", 1)))

    def slot_effort(s: Slot) -> int:
        return int(round(s.task.effort_weight)) if effort_weighted else 1

    scale = quorum_scale({s.task.people_needed for s in ctx.slots}, split_quorum_effort)

    def per_person_credit(s: Slot) -> int:
        return quorum_credit(slot_effort(s), s.task.people_needed, scale, split_quorum_effort)

    # Total workload = sum of every person's eventual credited share: each
    # of the K assigned people contributes per_person_credit(s), whether
    # that's a fair split (adds up to the task's worth) or a full credit
    # each (adds up to K times the task's worth).
    #
    # Deliberately computed over ALL slots, not just ones that end up
    # assigned: this has to be a plain number fixed before the solver picks
    # any assignment (a "total based on what's actually assigned" would be
    # a variable expression, not a constant, since that's exactly what the
    # solver is deciding). Practical effect, confirmed by an audit: if some
    # slots end up unassigned (rare -- that's already the heavily-penalized
    # last resort), the fair-share bar stays pegged to the FULL potential
    # workload rather than dropping to match what actually got distributed.
    # This never creates unfairness BETWEEN people (everyone is still
    # measured against the same fixed target), it just means a hard
    # tolerance_tasks reads as "within N tasks of the full workload" rather
    # than "within N tasks of what actually got done" in that edge case.
    total = sum(per_person_credit(s) * s.task.people_needed for s in ctx.slots)
    n_people = max(1, len(ctx.people))
    gate = ctx.add_hard_gate(f"Fair load balance (within {tolerance_tasks} task of average)", "balance_load", param_key="weight") if hard else None
    # over/under are compared in "load*n_people vs total" units (see below);
    # a slack of `tolerance_tasks` real tasks becomes this many of those units.
    tolerance_scaled = tolerance_tasks * scale * n_people

    for person in ctx.people:
        person_vars = [
            (ctx.X[(s.id, person.name)], per_person_credit(s))
            for s in ctx.slots
            if (s.id, person.name) in ctx.X
        ]
        max_load = sum(w for _, w in person_vars) if person_vars else 0
        load = ctx.model.new_int_var(0, max(max_load, 1), f"load|{person.name}")
        if person_vars:
            ctx.model.add(load == sum(v * w for v, w in person_vars))
        else:
            ctx.model.add(load == 0)

        scaled_load = ctx.model.new_int_var(0, max(max_load, 1) * n_people, f"sload|{person.name}")
        ctx.model.add(scaled_load == load * n_people)

        over = ctx.model.new_int_var(0, max(total, 1) * n_people, f"over|{person.name}")
        under = ctx.model.new_int_var(0, max(total, 1) * n_people, f"under|{person.name}")
        ctx.model.add(over >= scaled_load - total)
        ctx.model.add(under >= total - scaled_load)
        if hard:
            ctx.model.add(over <= tolerance_scaled).only_enforce_if(gate)
            ctx.model.add(under <= tolerance_scaled).only_enforce_if(gate)
        else:
            ctx.penalties.append(weight * (over + under))


def _apply_no_consecutive_repeat(ctx: BuildContext, p: dict) -> None:
    """Avoid the same person doing the same task on its two next-in-a-row
    occurrences. 'Consecutive' means consecutive ACTIVE periods for that
    specific task, not consecutive period numbers overall -- a task with
    every_n_weeks=2 only ever really occurs in e.g. periods 1, 3, 5, so
    comparing period 1 to period 2 (where it doesn't run) would never catch
    anything."""
    weight = int(p["weight"])
    hard = is_hard(p, "weight")
    gate = ctx.add_hard_gate("No back-to-back repeats", "no_consecutive_repeat", param_key="weight") if hard else None
    task_periods: dict[str, set[int]] = {}
    for s in ctx.slots:
        task_periods.setdefault(s.task.id, set()).add(s.period.number)

    for task_id, periods in task_periods.items():
        ordered = sorted(periods)
        for person in ctx.people:
            for i in range(len(ordered) - 1):
                w, w_next = ordered[i], ordered[i + 1]
                y = ctx.did_task_in_period(person, task_id, w)
                y_next = ctx.did_task_in_period(person, task_id, w_next)
                if y is None or y_next is None:
                    continue
                if hard:
                    ctx.model.add_bool_or([y.Not(), y_next.Not()]).only_enforce_if(gate)
                else:
                    rep = ctx.model.new_bool_var(f"rep|{person.name}|{task_id}|{w}")
                    ctx.model.add_bool_and([y, y_next]).only_enforce_if(rep)
                    ctx.model.add_bool_or([y.Not(), y_next.Not()]).only_enforce_if(rep.Not())
                    ctx.penalties.append(weight * rep)


def _apply_no_multi_per_month(ctx: BuildContext, p: dict) -> None:
    weight = int(p["weight"])
    hard = is_hard(p, "weight")
    gate = ctx.add_hard_gate("No repeats within the month", "no_multi_per_month", param_key="weight") if hard else None
    task_ids = list({s.task.id for s in ctx.slots})
    period_numbers = [pd.number for pd in ctx.periods]
    for person in ctx.people:
        for task_id in task_ids:
            ys = [ctx.did_task_in_period(person, task_id, w) for w in period_numbers]
            ys = [y for y in ys if y is not None]
            if len(ys) < 2:
                continue
            cnt = ctx.model.new_int_var(0, len(ys), f"cnt|{person.name}|{task_id}")
            ctx.model.add(cnt == sum(ys))
            if hard:
                ctx.model.add(cnt <= 1).only_enforce_if(gate)
            else:
                over = ctx.model.new_int_var(0, len(ys), f"multi_over|{person.name}|{task_id}")
                ctx.model.add(over >= cnt - 1)
                ctx.penalties.append(weight * over)


def _apply_respect_preferences(ctx: BuildContext, p: dict) -> None:
    dislike_weight = int(p["dislike_weight"])
    neutral_weight = int(p["neutral_weight"])
    dislike_hard = is_hard(p, "dislike_weight")
    neutral_hard = is_hard(p, "neutral_weight")
    dislike_gate = ctx.add_hard_gate("Never assign disliked tasks", "respect_preferences", param_key="dislike_weight") if dislike_hard else None
    neutral_gate = ctx.add_hard_gate("Only ever assign liked tasks", "respect_preferences", param_key="neutral_weight") if neutral_hard else None
    for slot in ctx.slots:
        task_lower = slot.task.id.lower()
        for person in ctx.eligibility[slot.id]:
            if (slot.id, person.name) not in ctx.X:
                continue
            v = ctx.X[(slot.id, person.name)]
            if task_lower in person.disliked_tasks:
                if dislike_hard:
                    ctx.model.add(v == 0).only_enforce_if(dislike_gate)
                else:
                    ctx.penalties.append(dislike_weight * v)
            elif task_lower not in person.liked_tasks:
                if neutral_hard:
                    ctx.model.add(v == 0).only_enforce_if(neutral_gate)
                else:
                    ctx.penalties.append(neutral_weight * v)


def _apply_avoid_close_assignments(ctx: BuildContext, p: dict) -> None:
    """Penalize two assignments whose real-world dates fall within `gap_days`
    of each other, wherever they land on the calendar -- across a week
    boundary (Thursday one week, Sunday the next) but also WITHIN the same
    week if the household defines windows close enough together (e.g. a
    "Monday" window and a "Tuesday" window). Compares every pair of distinct
    (period, window) instances in the month, not just adjacent weeks, since
    with custom windows "adjacent" isn't reliably "close"."""
    weight = int(p["weight"])
    gap_days = int(p["gap_days"])
    hard = is_hard(p, "weight")
    gate = ctx.add_hard_gate("Avoid close-together assignments", "avoid_close_assignments", param_key="weight") if hard else None

    instances = []  # (min_date, max_date, period_number, window_name)
    for period in ctx.periods:
        for wname, window in ctx.windows.items():
            dates = period.window_dates(window)
            if dates:
                instances.append((min(dates), max(dates), period.number, wname))
    instances.sort(key=lambda t: t[0])

    for i in range(len(instances)):
        _, max_date_i, period_i, wname_i = instances[i]
        for j in range(i + 1, len(instances)):
            min_date_j, _, period_j, wname_j = instances[j]
            gap = (min_date_j - max_date_i).days
            if gap > gap_days:
                break  # sorted by start date -- everything after is even farther
            if gap < 0 or (period_i == period_j and wname_i == wname_j):
                continue
            for person in ctx.people:
                b1 = ctx.did_window_in_period(person, period_i, wname_i)
                b2 = ctx.did_window_in_period(person, period_j, wname_j)
                if b1 is None or b2 is None:
                    continue
                if hard:
                    ctx.model.add_bool_or([b1.Not(), b2.Not()]).only_enforce_if(gate)
                else:
                    both = ctx.model.new_bool_var(f"close|{person.name}|{period_i}|{wname_i}|{period_j}|{wname_j}")
                    ctx.model.add_bool_and([b1, b2]).only_enforce_if(both)
                    ctx.model.add_bool_or([b1.Not(), b2.Not()]).only_enforce_if(both.Not())
                    ctx.penalties.append(weight * both)


def _apply_cross_month_memory(ctx: BuildContext, p: dict) -> None:
    weight = int(p["weight"])
    hard = is_hard(p, "weight")
    if not ctx.last_month:
        return
    gate = ctx.add_hard_gate("Never repeat last month's assignment", "cross_month_memory", param_key="weight") if hard else None
    for slot in ctx.slots:
        task_lower = slot.task.id.lower()
        for person in ctx.eligibility[slot.id]:
            if (person.name, task_lower) in ctx.last_month and (slot.id, person.name) in ctx.X:
                v = ctx.X[(slot.id, person.name)]
                if hard:
                    ctx.model.add(v == 0).only_enforce_if(gate)
                else:
                    ctx.penalties.append(weight * v)


def _apply_pairing(ctx: BuildContext, p: dict) -> None:
    """Force (weight 0/blank, the default) or merely prefer (weight > 0) two
    people sharing -- or never sharing -- a week's duty. Each pair is its
    own hard rule when its weight is 0, so infeasibility diagnosis can name
    the specific pair at fault rather than just "pairing" in general."""
    pairs = p.get("pairs", [])
    people_by_name = {pn.name: pn for pn in ctx.people}
    for idx, pair in enumerate(pairs):
        a_name, b_name, mode = pair.get("a"), pair.get("b"), pair.get("mode", "apart")
        a, b = people_by_name.get(a_name), people_by_name.get(b_name)
        if a is None or b is None or a.name == b.name:
            continue
        try:
            pair_weight = int(float(pair.get("weight") or 0))
        except (TypeError, ValueError):
            pair_weight = 0
        hard = pair_weight <= 0
        gate = ctx.add_hard_gate(f"Pairing: {a_name} & {b_name} ({mode})", "pairing", pair_index=idx) if hard else None

        for period in ctx.periods:
            da = ctx.did_anything_in_period(a, period.number)
            db = ctx.did_anything_in_period(b, period.number)
            if da is None or db is None:
                continue
            if mode == "together":
                if hard:
                    ctx.model.add(da == db).only_enforce_if(gate)
                else:
                    mismatch = ctx.model.new_bool_var(f"pair_mismatch|{idx}|{period.number}")
                    ctx.model.add(da + db == 1).only_enforce_if(mismatch)
                    ctx.model.add(da == db).only_enforce_if(mismatch.Not())
                    ctx.penalties.append(pair_weight * mismatch)
            else:  # "apart"
                if hard:
                    ctx.model.add(da + db <= 1).only_enforce_if(gate)
                else:
                    both = ctx.model.new_bool_var(f"pair_both|{idx}|{period.number}")
                    ctx.model.add(da + db >= 2).only_enforce_if(both)
                    ctx.model.add(da + db <= 1).only_enforce_if(both.Not())
                    ctx.penalties.append(pair_weight * both)


def _apply_noop(ctx: BuildContext, p: dict) -> None:
    """tag_matching / exclusions / availability are enforced in eligibility
    filtering (solver/eligibility.py), not here -- these entries exist only
    so the dashboard can show and toggle them alongside the rest of the pool."""
    return


# ---------------------------------------------------------------------------
# The pool
# ---------------------------------------------------------------------------

REGISTRY: list[ConstraintSpec] = [
    ConstraintSpec(
        id="tag_matching",
        label="Tag matching",
        description="Tasks that require a tag (e.g. 'has_car') only go to people who have it. Always a hard rule -- this defines who's even ELIGIBLE, not a preference.",
        default_enabled=True,
        params=[],
        apply=_apply_noop,
    ),
    ConstraintSpec(
        id="exclusions",
        label="Personal exclusions",
        description="Never assign someone a task on their personal excluded-tasks list. Always a hard rule.",
        default_enabled=True,
        params=[],
        apply=_apply_noop,
    ),
    ConstraintSpec(
        id="availability",
        label="Availability / absences",
        description="Don't assign someone during a window they're absent for the whole of. Always a hard rule.",
        default_enabled=True,
        params=[],
        apply=_apply_noop,
    ),
    ConstraintSpec(
        id="max_per_period",
        label="Cap tasks per person per week",
        description="No one gets more than N tasks in the same week.",
        default_enabled=True,
        params=[
            Param("max_n", "Max tasks/week", "int", 1, 1, 20),
            Param("over_weight", "How much to fight going over the cap", "weight", 5_000, 0, 10_000_000, hard_capable=True, default_hard=True),
        ],
        apply=_apply_max_per_period,
    ),
    ConstraintSpec(
        id="balance_load",
        label="Fair load balance",
        description="Keep everyone's total workload for the month roughly equal.",
        default_enabled=True,
        params=[
            Param("weight", "How much to fight an uneven workload", "weight", 100_000, 0, 10_000_000, hard_capable=True),
            Param("tolerance_tasks", "Hard mode only: allow this many tasks' worth of slack either way", "int", 1, 0, 10),
            Param("effort_weighted", "Weight by task effort (not just count)", "bool", False),
            Param("split_quorum_effort", "For multi-person tasks, split effort across the people doing it (uncheck to credit each person the full amount)", "bool", True),
        ],
        apply=_apply_balance_load,
    ),
    ConstraintSpec(
        id="no_consecutive_repeat",
        label="No back-to-back repeats",
        description="Avoid giving the same person the same task in two consecutive weeks.",
        default_enabled=True,
        params=[Param("weight", "How much to fight a back-to-back repeat", "weight", 50_000, 0, 10_000_000, hard_capable=True)],
        apply=_apply_no_consecutive_repeat,
    ),
    ConstraintSpec(
        id="no_multi_per_month",
        label="No repeats within the month",
        description="Avoid giving the same person the same task more than once a month.",
        default_enabled=True,
        params=[Param("weight", "How much to fight a within-month repeat", "weight", 10_000, 0, 10_000_000, hard_capable=True)],
        apply=_apply_no_multi_per_month,
    ),
    ConstraintSpec(
        id="respect_preferences",
        label="Likes / dislikes",
        description="Steer assignments toward each person's liked tasks and away from disliked ones.",
        default_enabled=True,
        params=[
            Param("dislike_weight", "How much to avoid disliked tasks", "weight", 100, 0, 100_000, hard_capable=True),
            Param(
                "neutral_weight", "How much to avoid neutral tasks (neither liked nor disliked)", "weight", 10, 0, 100_000,
                hard_capable=True,
                help="Hard mode here means 'only ever assign liked tasks' -- very strict, easily unsolvable unless likes are broad.",
            ),
        ],
        apply=_apply_respect_preferences,
    ),
    ConstraintSpec(
        id="avoid_close_assignments",
        label="Avoid close-together assignments",
        description="Penalize a person being on duty near the end of one week and again near the start of the next.",
        default_enabled=True,
        params=[
            Param("weight", "How much to fight close-together assignments", "weight", 1, 0, 100_000, hard_capable=True),
            Param("gap_days", "Treat as 'close' within this many days", "int", 3, 0, 14),
        ],
        apply=_apply_avoid_close_assignments,
    ),
    ConstraintSpec(
        id="cross_month_memory",
        label="Remember last month",
        description="Avoid repeating the exact same (person, task) pairing from last month's schedule.",
        default_enabled=True,
        params=[Param("weight", "How much to avoid repeating last month", "weight", 500, 0, 100_000, hard_capable=True)],
        apply=_apply_cross_month_memory,
    ),
    ConstraintSpec(
        id="pairing",
        label="Pair / separate people",
        description="Make two specific people always share a week's duty ('together'), or never ('apart'). Each pair has its own weight: 0 = hard rule, higher = a preference the solver can break if it has to.",
        default_enabled=False,
        params=[Param("pairs", "Pairs", "pairs", [])],
        apply=_apply_pairing,
    ),
]

BY_ID: dict[str, ConstraintSpec] = {c.id: c for c in REGISTRY}
