from __future__ import annotations

import threading
import time

from ortools.sat.python import cp_model

from models import Assignment, Period, Person, Schedule, Slot, Task, Window
from solver.calendar import build_periods, expand_slots
from solver.eligibility import compute_eligibility
from solver.constraints import BY_ID, BuildContext, HardGate


class _StallStop(cp_model.CpSolverSolutionCallback):
    """Stop the search once the best schedule found hasn't improved for
    `stall_seconds`.

    Measured directly (see solver/core.py's git history / the analysis that
    added this): on a realistically-sized household (~20+ people, ~10+
    tasks), CP-SAT finds its best schedule within the first few seconds and
    then never improves it again -- but proving that schedule is optimal
    (tightening the bound) can take minutes, because the objective mixes
    huge terms (the unassigned-slot penalty) with tiny ones (some
    constraint weights are as small as 1), which makes the LP bound slow to
    tighten independent of how good the actual schedule already is.
    relative_gap_limit alone doesn't help here since it depends on that same
    slow-moving bound. This stops the pointless proving-time directly
    instead, with zero loss to schedule quality (confirmed empirically: the
    objective value is identical whether search runs for 4s or 120s)."""

    def __init__(self, stall_seconds: float):
        super().__init__()
        self._stall_seconds = stall_seconds
        self._best = None
        self._last_improve = time.time()

    def on_solution_callback(self):
        obj = self.objective_value
        if self._best is None or obj < self._best - 1e-6:
            self._best = obj
            self._last_improve = time.time()
        elif time.time() - self._last_improve > self._stall_seconds:
            self.stop_search()


class InfeasibleError(RuntimeError):
    """No schedule satisfies every hard rule. `conflicting` is the list of
    HardGate objects CP-SAT identified as being in conflict with each other
    (or with people's availability) -- relaxing any one of them may be
    enough. Each carries a human label plus enough (constraint_id,
    param_key/pair_index) to let a caller soften it programmatically."""

    def __init__(self, message: str, conflicting: list[HardGate]):
        super().__init__(message)
        self.conflicting = conflicting


def create_variables(
    model: cp_model.CpModel,
    slots: list[Slot],
    eligibility: dict[str, list[Person]],
) -> tuple[dict[tuple[str, str], cp_model.IntVar], dict[str, cp_model.IntVar]]:
    X: dict[tuple[str, str], cp_model.IntVar] = {}
    Y_unassigned: dict[str, cp_model.IntVar] = {}
    for slot in slots:
        for person in eligibility[slot.id]:
            X[(slot.id, person.name)] = model.new_bool_var(f"X|{slot.id}|{person.name}")
        Y_unassigned[slot.id] = model.new_bool_var(f"unassigned|{slot.id}")
    return X, Y_unassigned


def add_identity_constraints(
    model: cp_model.CpModel,
    X: dict[tuple[str, str], cp_model.IntVar],
    Y_unassigned: dict[str, cp_model.IntVar],
    slots: list[Slot],
    eligibility: dict[str, list[Person]],
) -> None:
    """Every slot is either fully staffed (people_needed people) or fully empty."""
    for slot in slots:
        assigned = [
            X[(slot.id, p.name)]
            for p in eligibility[slot.id]
            if (slot.id, p.name) in X
        ]
        k = slot.task.people_needed
        model.add(sum(assigned) + k * Y_unassigned[slot.id] == k)


def solve(
    household_name: str,
    tasks: list[Task],
    people: list[Person],
    windows: dict[str, Window],
    year: int,
    month: int,
    constraint_config: dict[str, dict],
    unassigned_weight: int = 1_000_000,
    high_priority_multiplier: int = 10,
    seed: int | None = None,
    time_limit: int = 120,
    num_workers: int = 8,
    stall_seconds: float = 8.0,
    last_month: set[tuple[str, str]] = frozenset(),
) -> Schedule:
    periods = build_periods(year, month)
    slots = expand_slots(tasks, periods, windows)
    if not slots:
        raise RuntimeError("No slots were generated -- check task frequencies and windows.")

    check_tags = constraint_config.get("tag_matching", {}).get("enabled", True)
    check_exclusions = constraint_config.get("exclusions", {}).get("enabled", True)
    check_availability = constraint_config.get("availability", {}).get("enabled", True)

    non_exempt = [p for p in people if not p.exempt]
    eligibility = compute_eligibility(
        slots, people, windows,
        check_tags=check_tags,
        check_exclusions=check_exclusions,
        check_availability=check_availability,
    )

    model = cp_model.CpModel()
    X, Y_unassigned = create_variables(model, slots, eligibility)
    add_identity_constraints(model, X, Y_unassigned, slots, eligibility)

    ctx = BuildContext(
        model=model, X=X, Y_unassigned=Y_unassigned, slots=slots,
        people=non_exempt, periods=periods, windows=windows,
        eligibility=eligibility, last_month=last_month,
    )

    # --- Base objective: unassigned-slot penalty (always present) ---
    for slot in slots:
        w = unassigned_weight * (high_priority_multiplier if slot.task.high_priority else 1)
        ctx.penalties.append(w * Y_unassigned[slot.id])

    # --- Pool constraints selected by config ---
    for spec_id, spec in BY_ID.items():
        cfg = constraint_config.get(spec_id, {})
        enabled = cfg.get("enabled", spec.default_enabled)
        if not enabled:
            continue
        params = {p.key: cfg.get(p.key, p.default) for p in spec.params}
        for p in spec.params:
            if p.hard_capable:
                params[f"{p.key}__hard"] = cfg.get(f"{p.key}__hard", p.default_hard)
        spec.apply(ctx, params)

    model.minimize(sum(ctx.penalties))

    if ctx.hard_gates:
        model.add_assumptions([hg.gate for hg in ctx.hard_gates.values()])

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_search_workers = num_workers
    # Objectives here mix huge terms (unassigned-slot penalty) with tiny ones
    # (e.g. avoid_close_assignments weight=1) -- CP-SAT often finds a solution
    # within a whisker of optimal almost immediately, then burns the rest of
    # the time budget closing a negligible last-mile gap. Stop once within
    # 0.1% of the best proven bound instead of always exhausting time_limit.
    solver.parameters.relative_gap_limit = 0.001
    if seed is not None:
        solver.parameters.random_seed = seed

    t0 = time.time()
    callback = _StallStop(stall_seconds)
    # The callback's own stop_search() call only works if CP-SAT keeps
    # reporting solution events -- observed in practice: for a realistic
    # household size, it stops calling the callback AT ALL once no worker
    # finds anything new (not just "stops improving"), so the callback alone
    # never gets a chance to fire again and never stops the search. A
    # watchdog thread checks wall-clock time independently of whether any
    # callback has fired, and stop_search() is documented as safe to call
    # from another thread while solve() is running.
    stop_event = threading.Event()

    def _watchdog():
        while not stop_event.wait(0.5):
            if time.time() - callback._last_improve > stall_seconds:
                solver.stop_search()
                return

    watchdog = threading.Thread(target=_watchdog, daemon=True)
    watchdog.start()
    try:
        status = solver.solve(model, callback)
    finally:
        stop_event.set()
    elapsed = time.time() - t0

    if status == cp_model.INFEASIBLE and ctx.hard_gates:
        gate_index_to_info = {hg.gate.index: hg for hg in ctx.hard_gates.values()}
        conflicting = [
            gate_index_to_info[i]
            for i in solver.sufficient_assumptions_for_infeasibility()
            if i in gate_index_to_info
        ]
        if conflicting:
            raise InfeasibleError(
                "No schedule satisfies every hard rule -- some of them conflict.",
                conflicting=conflicting,
            )
        # CP-SAT couldn't pin it on a specific hard rule (the problem is
        # infeasible even ignoring all of them) -- fall through to the
        # generic message below.

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(
            f"Solver found no feasible solution "
            f"(status={solver.status_name(status)}, {elapsed:.1f}s elapsed).\n"
            "Check that enough non-exempt people are eligible for each task."
        )

    assignments = _extract_assignments(solver, X, Y_unassigned, slots, eligibility)

    return Schedule(
        household_name=household_name,
        year=year,
        month=month,
        periods=periods,
        windows=windows,
        assignments=assignments,
        objective_value=int(solver.objective_value),
        solve_time_seconds=elapsed,
    )


def _extract_assignments(
    solver: cp_model.CpSolver,
    X: dict[tuple[str, str], cp_model.IntVar],
    Y_unassigned: dict[str, cp_model.IntVar],
    slots: list[Slot],
    eligibility: dict[str, list[Person]],
) -> list[Assignment]:
    assignments = []
    for slot in slots:
        people: list[Person] = []
        if not solver.value(Y_unassigned[slot.id]):
            for person in eligibility[slot.id]:
                if (slot.id, person.name) in X and solver.value(X[(slot.id, person.name)]):
                    people.append(person)
        assignments.append(Assignment(slot=slot, people=people))
    return assignments
