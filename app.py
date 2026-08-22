"""
ROSTER -- a generalized, configurable duty/chore scheduler dashboard.

Run with:  streamlit run app.py
"""
from __future__ import annotations

import os

import pandas as pd
import streamlit as st

import config as cfgmod
from config import (
    RosterConfig, TagConfig, WindowConfig, TaskConfig, PersonConfig, AbsenceRange,
    WEEKDAY_CODES, WEEKDAY_LABELS,
)
from solver.constraints import REGISTRY
from solver.core import solve, InfeasibleError
from data.history_loader import load_last_month
from exports.csv import to_dataframe, write_csv, write_xlsx
from exports.txt import build_message
from exports.png import render_png

st.set_page_config(page_title="Roster", layout="wide")

if "config" not in st.session_state:
    st.session_state.config = cfgmod.demo_config()
    st.session_state.config_version = 0


def load_config(new_config: RosterConfig) -> None:
    """Swap in a whole new config (Reset / Apply loaded file). Bumps
    config_version, which is baked into every widget key that reads a
    top-level config field (sidebar, constraints) -- Streamlit widgets keep
    showing their OLD value across a rerun unless their key changes, so
    without this a reset/load would silently keep displaying (and writing
    back) the previous config's settings. List-item widgets (windows, tags,
    tasks, people, absences, pairs) don't need this: they're keyed by
    id(item), and a freshly loaded config's items are fresh objects with
    fresh ids automatically.

    Also drops every other cached widget value. Every widget under the OLD
    version is about to become unreachable dead weight (nothing will ever
    render that key again), so leaving them in session_state just makes it
    grow without bound across repeated resets/loads in one sitting -- more
    for Streamlit to serialize on every single rerun, which is a real way
    a long session can genuinely get slower over time."""
    st.session_state.config = new_config
    st.session_state.config_version = st.session_state.get("config_version", 0) + 1
    for key in list(st.session_state.keys()):
        if key not in ("config", "config_version"):
            del st.session_state[key]


config: RosterConfig = st.session_state.config
V = st.session_state.config_version


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------

def clamp(value, lo, hi):
    """Keep a number_input's displayed value inside its widget bounds.
    Config files are meant to be hand-editable (see config.py), so a
    number outside a slider's usual range must never crash the page --
    clamp what's shown, the real value stays whatever was loaded until the
    user actually touches this field."""
    try:
        value = type(lo)(value)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, value))


def options_with_strays(registry_values: list[str], current_values: list[str]) -> list[str]:
    """Multiselect options = the registry, in its own order, plus any value
    currently set that ISN'T in the registry anymore (e.g. a window that got
    renamed) -- so it still shows up instead of crashing the widget, and the
    user can see and fix it rather than having it silently vanish."""
    stray = [v for v in current_values if v not in registry_values]
    return list(registry_values) + stray


def tag_captions(tag_names: list[str]) -> str:
    by_name = {t.name: t.description for t in config.tags}
    parts = [f"**{n}** -- {by_name[n]}" for n in tag_names if by_name.get(n)]
    return "  \n".join(parts)


# ---------------------------------------------------------------------------
# Weight-preset helper (shared by the Constraints tab and pairing rows)
# ---------------------------------------------------------------------------

def weight_for_level(level: str, default: int) -> int:
    return {"Gentle": max(1, round(default * 0.2)), "Moderate": default, "Strong": default * 5}.get(level, default)


def level_for_weight(weight, default: int, hard: bool) -> str:
    if hard:
        return "Hard rule"
    try:
        weight = float(weight)
    except (TypeError, ValueError):
        return "Custom"
    if default <= 0:
        return "Custom"
    ratio = weight / default
    if abs(ratio - 0.2) < 0.05 or (weight <= 1 and ratio < 0.5):
        return "Gentle"
    if abs(ratio - 1) < 0.15:
        return "Moderate"
    if abs(ratio - 5) < 1.0:
        return "Strong"
    return "Custom"


def render_weight_param(spec_id: str, param, cfg_entry: dict) -> None:
    """One severity dial: a labeled slider from Gentle -> Hard rule (if the
    param supports it), an exact-number readout, and an escape hatch to type
    an exact value for anyone who wants precise control."""
    hard_key = f"{param.key}__hard"
    is_hard = bool(cfg_entry.get(hard_key, param.default_hard))
    current_weight = cfg_entry.get(param.key, param.default)
    current_level = level_for_weight(current_weight, param.default, is_hard)

    levels = ["Gentle", "Moderate", "Strong"]
    if current_level == "Custom":
        levels.append("Custom")
    if param.hard_capable:
        levels.append("Hard rule")

    col1, col2 = st.columns([3, 2])
    chosen = col1.select_slider(param.label, options=levels, value=current_level, key=f"{spec_id}_{param.key}_lvl_{V}")

    if chosen == "Hard rule":
        cfg_entry[hard_key] = True
    elif chosen == "Custom":
        cfg_entry[hard_key] = False
        # keep whatever numeric value is already stored
    else:
        cfg_entry[hard_key] = False
        cfg_entry[param.key] = weight_for_level(chosen, param.default)

    if chosen == "Hard rule":
        col2.caption("Absolute rule -- the solver will never break it. If that makes the schedule impossible, you'll be told exactly which hard rules to loosen.")
    else:
        lo = int(param.min) if param.min is not None else 0
        hi = int(param.max) if param.max is not None else 10_000_000
        # Keyed on `chosen`: moving the slider must force this box to
        # remount at the new level's value. A stable key here would make it
        # return its OWN stale cached number every rerun regardless of what
        # the slider just picked -- which silently overwrote cfg_entry right
        # back to the old value and made the slider look like it did nothing.
        exact = col2.number_input(
            "exact value", value=clamp(cfg_entry.get(param.key, param.default), lo, hi),
            min_value=lo, max_value=hi,
            key=f"{spec_id}_{param.key}_exact_{V}_{chosen}", label_visibility="collapsed",
        )
        cfg_entry[param.key] = exact
        ref = config.unassigned_weight
        col2.caption(f"{exact:,} points (leaving a slot empty costs {ref:,})")
    if param.help:
        st.caption(param.help)


PAIR_LEVELS = ["Hard (always)", "Strong preference", "Moderate preference", "Gentle preference"]
PAIR_LEVEL_TO_WEIGHT = {"Hard (always)": 0, "Strong preference": 5000, "Moderate preference": 1000, "Gentle preference": 100}


def pair_level_for_weight(weight) -> str:
    try:
        w = float(weight or 0)
    except (TypeError, ValueError):
        w = 0
    if w <= 0:
        return "Hard (always)"
    if w >= 3000:
        return "Strong preference"
    if w >= 300:
        return "Moderate preference"
    return "Gentle preference"


# ---------------------------------------------------------------------------
# Sidebar: household basics + file load/save
# ---------------------------------------------------------------------------

with st.sidebar:
    st.title("Roster")
    st.caption("Configurable duty/chore scheduler.")

    uploaded = st.file_uploader("Load a config file (.yaml)", type=["yaml", "yml"])
    if uploaded is not None:
        text = uploaded.getvalue().decode("utf-8")
        if st.button("Apply loaded file"):
            load_config(cfgmod.loads(text))
            st.rerun()

    st.download_button(
        "Download current config",
        data=cfgmod.dumps(config),
        file_name=f"{config.household_name.replace(' ', '_').lower()}_config.yaml",
        mime="text/yaml",
    )

    if st.button("Reset to demo household"):
        load_config(cfgmod.demo_config())
        st.rerun()

    st.divider()
    config.household_name = st.text_input("Household name", config.household_name, key=f"household_name_{V}", autocomplete="off")
    c1, c2 = st.columns(2)
    config.year = c1.number_input("Year", 2000, 2100, clamp(config.year, 2000, 2100), key=f"year_{V}")
    config.month = c2.number_input("Month", 1, 12, clamp(config.month, 1, 12), key=f"month_{V}")
    seed_val = st.number_input(
        "Random seed (same number = same schedule each time you regenerate)",
        value=config.seed or 0, key=f"seed_{V}",
    )
    config.seed = int(seed_val)
    config.time_limit_seconds = st.slider(
        "Solver time limit (seconds)", 10, 600, config.time_limit_seconds, key=f"time_limit_{V}",
    )

    with st.expander("Advanced: base weights"):
        st.caption("These apply to every task, before any constraint below is considered.")
        config.unassigned_weight = st.number_input(
            "Cost of leaving a slot unassigned", value=config.unassigned_weight, step=10_000, key=f"unassigned_weight_{V}",
        )
        config.high_priority_multiplier = st.number_input(
            "Multiplier for tasks marked 'high priority'", value=config.high_priority_multiplier, step=1, key=f"hp_mult_{V}",
        )


# ---------------------------------------------------------------------------
# Main tabs
# ---------------------------------------------------------------------------

tab_help, tab_windows, tab_tags, tab_tasks, tab_people, tab_constraints, tab_generate = st.tabs(
    ["Quick start", "Windows", "Tags", "Tasks", "People", "Constraints", "Generate"]
)

with tab_help:
    st.markdown("""
Set this up in order: **Windows** → **Tags** → **Tasks** → **People** →
**Constraints** → **Generate**. A demo household is pre-loaded so every tab
has something to look at -- poke around, then replace it with your own.
Download your setup from the sidebar once it's ready, so you can reload it
next month instead of rebuilding from scratch.

Every list in this app (windows, tags, tasks, people, absences, pairs)
works the same way: click an item to open it, edit its fields, click
**Remove** to delete it. Click **+ Add** to create a new one. Nothing is a
spreadsheet -- there's no hidden gesture for deleting a row.

### Windows
A window is a named group of weekdays -- "Monday", "Weekend", "Early week".
Tasks reference windows by name, not by picking days directly. The
**Load standard windows** button gives you all 7 individual days plus
Weekday/Weekend/Early week/Late week in one click -- most households can
just use those directly and never need to define a custom one.

Each window also has a **strict_availability** switch: off (default) means
someone's still eligible if they're away for only *part* of the window
(gone 1 of a 2-day window's days is fine); on means they must be present
for the *entire* window -- use that for a window spanning most/all of the
week, like a daily task, where partial presence isn't good enough.

### Tags
A tag is a label -- like `has_car`, `handy`, `morning_person` -- that a
person can carry and a task can require. If a task has no required tags,
anyone can do it. If it requires one or more, only people who have ALL of
those tags are eligible. This is how you handle "only people with a car can
do the grocery run" or "this needs someone tech-savvy" without hardcoding
anything about your specific household -- define whatever tags make sense
for your situation here, with a description so anyone looking at the setup
later understands what they mean.

### Tasks
What needs doing. Each task picks which window(s) it happens in, whether it
requires tag(s), and how often it repeats: `every_n_weeks=1` = every week.
`every_n_weeks=2, phase=0` = weeks 1, 3, 5...; `phase=1` = weeks 2, 4, 6...
(handy for offsetting two similar tasks so they don't land the same week).
Want a task twice a week? Give it two windows -- no need for duplicate task
entries. **People needed** above 1 is for jobs that need several people at
once (a monthly deep clean); the solver either fully staffs it or leaves it
fully empty, never half-filled. **Effort** sets how much a task counts
toward fair-load-balance relative to other tasks -- a big job can outweigh
several small ones. **High priority** gets a task filled before others when
people are scarce.

### People
Who's around: their tags, which tasks they're excluded from, which they
like/dislike (steers the solver, doesn't forbid anything unless you push
that constraint to Hard rule), and their time off -- absences live inside
each person's own card, not a separate tab.

### Constraints
The pool of scheduling rules, each with an on/off toggle and (mostly) a
strength dial. The solver scores every possible schedule and picks the
lowest one; leaving a task unassigned scores worst by far, always the last
resort. Each dial goes Gentle → Moderate → Strong → **Hard rule**: the
first three add points when broken (bigger = fought harder), Hard rule
removes the possibility entirely -- the solver is not allowed to break it.
The three eligibility rules at the top (tag matching, exclusions,
availability) are always hard; they define who's even eligible, not a
preference. If your hard rules end up contradicting each other, Generate
names exactly which ones and offers a one-click fix to soften them.

### Generate
Validates your setup, runs the solver, and shows the result. **Formatting
options** let you pick a color scheme (colorful / black & white / one color
per person), turn header shading and per-date labels on or off, and export
extra file types (PDF, SVG, Excel, alongside the default CSV/PNG/text
message) -- none of that needs re-solving, so feel free to experiment after
generating. Every generate also saves a CSV into `schedules/` next to
`app.py`; that's what next month's **Remember last month** constraint reads
back, so keep that folder around.
""")

with tab_windows:
    st.caption("A window is a named group of weekdays -- tasks pick which window(s) they happen in.")
    if st.button("Load standard windows (7 days + Weekday/Weekend/Early/Late week)"):
        existing_names = {w.name for w in config.windows}
        for w in cfgmod.standard_windows():
            if w.name not in existing_names:
                config.windows.append(w)
        st.rerun()

    for w in list(config.windows):
        title = w.name.strip() or "(unnamed window)"
        with st.expander(title, expanded=not w.name.strip()):
            w.name = st.text_input("Name", w.name, key=f"win_name_{id(w)}", autocomplete="off")
            w.days = st.multiselect(
                "Days", options=WEEKDAY_CODES, default=[d for d in w.days if d in WEEKDAY_CODES],
                format_func=lambda code: WEEKDAY_LABELS.get(code, code), key=f"win_days_{id(w)}",
            )
            w.strict_availability = st.checkbox(
                "Needs someone present the WHOLE window (not just part of it)", w.strict_availability,
                key=f"win_strict_{id(w)}",
                help="Off (default): a person is still eligible if they're away for only part of the window "
                     "(e.g. a 2-day window, gone 1 of the 2 days is fine). On: use for a window spanning most/all "
                     "of the week where partial presence isn't good enough, like a daily task.",
            )
            if st.button("Remove this window", key=f"win_remove_{id(w)}"):
                config.windows.remove(w)
                st.rerun()

    if st.button("+ Add custom window"):
        config.windows.append(WindowConfig(name="", days=[]))
        st.rerun()

with tab_tags:
    st.caption(
        "A tag connects people to tasks that need a specific kind of person -- e.g. a task "
        "requiring the has_car tag only goes to people who have it. Describe each tag so it's "
        "clear to anyone using this later."
    )
    for tg in list(config.tags):
        title = tg.name.strip() or "(unnamed tag)"
        with st.expander(title, expanded=not tg.name.strip()):
            tg.name = st.text_input("Name", tg.name, key=f"tag_name_{id(tg)}", autocomplete="off")
            tg.description = st.text_input("What does this tag mean?", tg.description, key=f"tag_desc_{id(tg)}", autocomplete="off")
            if st.button("Remove this tag", key=f"tag_remove_{id(tg)}"):
                config.tags.remove(tg)
                st.rerun()

    if st.button("+ Add tag"):
        config.tags.append(TagConfig(name="", description=""))
        st.rerun()

with tab_tasks:
    window_names = [w.name for w in config.windows if w.name.strip()]
    tag_names_all = [t.name for t in config.tags if t.name.strip()]
    if not window_names:
        st.warning("No windows defined yet -- add some in the Windows tab first.")

    for t in list(config.tasks):
        title = t.id.strip() or "(unnamed task)"
        with st.expander(title, expanded=not t.id.strip()):
            t.id = st.text_input("Name", t.id, key=f"task_id_{id(t)}", autocomplete="off")
            t.windows = st.multiselect(
                "Happens during", options=options_with_strays(window_names, t.windows),
                default=t.windows, key=f"task_windows_{id(t)}",
                help="Which window(s) this task occupies each time it's active.",
            )
            c1, c2 = st.columns(2)
            t.every_n_weeks = c1.number_input("Every N weeks", 1, 520, clamp(t.every_n_weeks, 1, 520), key=f"task_enw_{id(t)}")
            t.phase = c2.number_input(
                "Starting week (0-indexed)", 0, max(t.every_n_weeks - 1, 0), min(t.phase, max(t.every_n_weeks - 1, 0)),
                key=f"task_phase_{id(t)}", help="0 = starts week 1; 1 = starts week 2, etc. Only matters if every_n_weeks > 1.",
            )
            t.requires_tags = st.multiselect(
                "Requires tag(s)", options=options_with_strays(tag_names_all, t.requires_tags),
                default=t.requires_tags, key=f"task_tags_{id(t)}",
                help="Leave empty for 'anyone'. If set, only people with ALL of these tags are eligible.",
            )
            if t.requires_tags:
                cap = tag_captions(t.requires_tags)
                if cap:
                    st.caption(cap)
            c3, c4, c5 = st.columns(3)
            t.people_needed = c3.number_input("People needed at once", 1, 50, clamp(t.people_needed, 1, 50), key=f"task_pn_{id(t)}")
            t.effort_weight = c4.number_input("Effort (relative size of this task)", 1, 1000, clamp(t.effort_weight, 1, 1000), key=f"task_ew_{id(t)}")
            t.high_priority = c5.checkbox("High priority", t.high_priority, key=f"task_hp_{id(t)}",
                                           help="Gets filled before other tasks when people are scarce.")
            if st.button("Remove this task", key=f"task_remove_{id(t)}"):
                config.tasks.remove(t)
                st.rerun()

    if st.button("+ Add task"):
        config.tasks.append(TaskConfig(id="", windows=[]))
        st.rerun()

with tab_people:
    task_ids_all = [t.id for t in config.tasks if t.id.strip()]
    tag_names_all = [t.name for t in config.tags if t.name.strip()]

    for p in list(config.people):
        title = p.name.strip() or "(unnamed person)"
        with st.expander(title, expanded=not p.name.strip()):
            p.name = st.text_input("Name", p.name, key=f"person_name_{id(p)}", autocomplete="off")
            p.tags = st.multiselect(
                "Tags", options=options_with_strays(tag_names_all, p.tags), default=p.tags, key=f"person_tags_{id(p)}",
            )
            if p.tags:
                cap = tag_captions(p.tags)
                if cap:
                    st.caption(cap)
            p.exempt = st.checkbox("Exempt (never assigned anything)", p.exempt, key=f"person_exempt_{id(p)}")
            p.excluded_tasks = st.multiselect(
                "Never assign these tasks", options=options_with_strays(task_ids_all, p.excluded_tasks),
                default=p.excluded_tasks, key=f"person_excl_{id(p)}",
            )
            p.liked_tasks = st.multiselect(
                "Likes", options=options_with_strays(task_ids_all, p.liked_tasks),
                default=p.liked_tasks, key=f"person_likes_{id(p)}",
            )
            p.disliked_tasks = st.multiselect(
                "Dislikes", options=options_with_strays(task_ids_all, p.disliked_tasks),
                default=p.disliked_tasks, key=f"person_dislikes_{id(p)}",
            )

            st.markdown("**Time off**")
            for a in list(p.absences):
                ac1, ac2, ac3 = st.columns([2, 2, 1])
                try:
                    start_default = pd.to_datetime(a.start).date()
                except Exception:
                    start_default = None
                try:
                    end_default = pd.to_datetime(a.end).date()
                except Exception:
                    end_default = None
                new_start = ac1.date_input("From", value=start_default, key=f"abs_start_{id(a)}")
                new_end = ac2.date_input("To", value=end_default, key=f"abs_end_{id(a)}")
                a.start = new_start.isoformat() if new_start else a.start
                a.end = new_end.isoformat() if new_end else a.end
                if ac3.button("Remove", key=f"abs_remove_{id(a)}"):
                    p.absences.remove(a)
                    st.rerun()
            if st.button("+ Add time off", key=f"abs_add_{id(p)}"):
                import datetime
                today = datetime.date.today().isoformat()
                p.absences.append(AbsenceRange(start=today, end=today))
                st.rerun()

            st.divider()
            if st.button("Remove this person", key=f"person_remove_{id(p)}"):
                config.people.remove(p)
                st.rerun()

    if st.button("+ Add person"):
        config.people.append(PersonConfig(name=""))
        st.rerun()

person_options = [p.name for p in config.people if p.name.strip()]

with tab_constraints:
    st.caption(
        "Turn rules on/off and dial their strength. See Quick start for what the weight scale means. "
        "The three eligibility rules at the top (tag matching, exclusions, availability) are always hard -- "
        "they define who's even eligible, not a preference."
    )
    for spec in REGISTRY:
        cfg_entry = config.constraints.setdefault(spec.id, {"enabled": spec.default_enabled})
        with st.container(border=True):
            enabled = st.checkbox(f"**{spec.label}**", value=cfg_entry.get("enabled", spec.default_enabled), key=f"en_{spec.id}_{V}")
            st.caption(spec.description)
            cfg_entry["enabled"] = enabled
            if not enabled or not spec.params:
                continue

            for param in spec.params:
                if param.kind == "weight":
                    render_weight_param(spec.id, param, cfg_entry)
                elif param.kind == "bool":
                    cfg_entry[param.key] = st.checkbox(param.label, value=cfg_entry.get(param.key, param.default), key=f"{spec.id}_{param.key}_{V}")
                elif param.kind == "int":
                    lo = int(param.min) if param.min is not None else -10_000_000
                    hi = int(param.max) if param.max is not None else 10_000_000
                    cfg_entry[param.key] = int(st.number_input(
                        param.label, value=clamp(cfg_entry.get(param.key, param.default), lo, hi),
                        min_value=lo, max_value=hi, key=f"{spec.id}_{param.key}_{V}",
                    ))
                elif param.kind == "pairs":
                    st.markdown(f"**{param.label}**")
                    pairs = cfg_entry.get(param.key) or []
                    for i, pair in enumerate(list(pairs)):
                        pc1, pc2, pc3, pc4, pc5 = st.columns([2, 2, 2, 2, 1])
                        pair["a"] = pc1.selectbox("Person A", options=person_options,
                                                   index=person_options.index(pair["a"]) if pair.get("a") in person_options else 0,
                                                   key=f"pair_a_{spec.id}_{i}_{V}") if person_options else None
                        pair["b"] = pc2.selectbox("Person B", options=person_options,
                                                   index=person_options.index(pair["b"]) if pair.get("b") in person_options else 0,
                                                   key=f"pair_b_{spec.id}_{i}_{V}") if person_options else None
                        pair["mode"] = pc3.selectbox("Mode", options=["apart", "together"],
                                                      index=0 if pair.get("mode", "apart") == "apart" else 1,
                                                      key=f"pair_mode_{spec.id}_{i}_{V}")
                        level = pc4.selectbox("Strength", options=PAIR_LEVELS,
                                               index=PAIR_LEVELS.index(pair_level_for_weight(pair.get("weight", 0))),
                                               key=f"pair_weight_{spec.id}_{i}_{V}")
                        pair["weight"] = PAIR_LEVEL_TO_WEIGHT[level]
                        if pc5.button("Remove", key=f"pair_remove_{spec.id}_{i}_{V}"):
                            pairs.pop(i)
                            cfg_entry[param.key] = pairs
                            st.rerun()
                    cfg_entry[param.key] = pairs
                    if not person_options:
                        st.info("Add at least 2 people in the People tab first.")
                    elif st.button("+ Add pair", key=f"pair_add_{spec.id}_{V}"):
                        pairs.append({"a": person_options[0], "b": person_options[-1], "mode": "apart", "weight": 0})
                        cfg_entry[param.key] = pairs
                        st.rerun()

with tab_generate:
    errors = cfgmod.validate(config)
    if errors:
        st.error("Before generating, fix:\n\n" + "\n".join(f"- {e}" for e in errors))
    else:
        st.success("Setup looks good.")

    heads_up = cfgmod.warnings(config)
    if heads_up:
        st.warning("Won't stop you, but worth a look:\n\n" + "\n".join(f"- {w}" for w in heads_up))

    if st.button("Generate schedule", type="primary", disabled=bool(errors)):
        tasks, people, windows = cfgmod.to_domain(config)
        last_month = load_last_month("schedules", config.year, config.month)
        with st.spinner("Solving..."):
            schedule = None
            try:
                schedule = solve(
                    household_name=config.household_name,
                    tasks=tasks, people=people, windows=windows,
                    year=config.year, month=config.month,
                    constraint_config=config.constraints,
                    unassigned_weight=config.unassigned_weight,
                    high_priority_multiplier=config.high_priority_multiplier,
                    seed=config.seed,
                    time_limit=config.time_limit_seconds,
                    last_month=last_month,
                )
            except InfeasibleError as exc:
                st.session_state.infeasible = exc
                st.session_state.pop("schedule", None)
            except RuntimeError as exc:
                st.error(
                    "Couldn't find any schedule that works. This usually means not enough people "
                    "are eligible for one or more tasks -- check the People and Tasks tabs for tasks "
                    "with narrow tag requirements or lots of exclusions/absences."
                )
                st.session_state.pop("schedule", None)
            else:
                st.session_state.pop("infeasible", None)

        if schedule is not None:
            st.session_state.schedule = schedule

    infeasible = st.session_state.get("infeasible")
    if infeasible is not None:
        st.error(
            "No schedule satisfies every hard rule you've set -- these are pulling in different directions:\n\n"
            + "\n".join(f"- **{hg.label}**" for hg in infeasible.conflicting)
            + "\n\nSwitch one of them to a softer preference in the Constraints tab, or use the quick fix below."
        )
        if st.button("Quick fix: soften these rules and try again"):
            for hg in infeasible.conflicting:
                entry = config.constraints.setdefault(hg.constraint_id, {})
                if hg.pair_index is not None:
                    pairs = entry.get("pairs") or []
                    if hg.pair_index < len(pairs):
                        pairs[hg.pair_index]["weight"] = 1000
                elif hg.param_key:
                    entry[f"{hg.param_key}__hard"] = False
            # The Constraints tab's widgets have stable keys and won't
            # re-read these new values on their own (see load_config) --
            # bump the version so they remount and show what we just set.
            st.session_state.config_version += 1
            st.session_state.pop("infeasible", None)
            st.rerun()

    schedule = st.session_state.get("schedule")
    if schedule is not None:
        unassigned = sum(1 for a in schedule.assignments if not a.people)
        st.info(f"Solved in {schedule.solve_time_seconds:.1f}s -- objective {schedule.objective_value:,}, {unassigned} unassigned slot(s).")

        df = to_dataframe(schedule)
        st.dataframe(df, width="stretch")

        with st.expander("Formatting options", expanded=False):
            fc1, fc2 = st.columns(2)
            color_label = fc1.selectbox(
                "Color scheme (image/PDF/SVG)",
                options=["Colorful", "Black & white", "Color per person"],
                key="export_color_scheme",
            )
            color_scheme = {"Colorful": "colorful", "Black & white": "bw", "Color per person": "per_person"}[color_label]
            extra_formats = fc2.multiselect(
                "Also export as", options=["PDF", "SVG", "XLSX"], key="export_extra_formats",
                help="CSV, PNG, and a plain-text message are always included.",
            )
            fc3, fc4 = st.columns(2)
            bold_headers = fc3.checkbox("Bold/shaded headers", value=True, key="export_bold_headers")
            show_dates = fc4.checkbox(
                "Show calendar dates per window", value=True, key="export_show_dates",
                help="Off keeps the window name (e.g. 'Monday') but drops the specific date (e.g. 'Mon 27th').",
            )

        stamp = f"{schedule.year:04d}-{schedule.month:02d}"
        out_dir = "schedules"  # deliberately NOT "exports" -- that's the exports/ package directory
        os.makedirs(out_dir, exist_ok=True)
        csv_path = os.path.join(out_dir, f"schedule_{stamp}.csv")
        png_path = os.path.join(out_dir, f"schedule_{stamp}.png")
        txt_path = os.path.join(out_dir, f"schedule_{stamp}.txt")
        write_csv(schedule, csv_path)  # always a plain CSV -- this is what cross-month memory reads back
        render_png(schedule, png_path, color_scheme=color_scheme, bold_headers=bold_headers, show_dates=show_dates)
        txt = build_message(schedule)
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(txt)

        extra_paths: dict[str, tuple[str, str]] = {}  # format -> (path, mime)
        if "PDF" in extra_formats:
            pdf_path = os.path.join(out_dir, f"schedule_{stamp}.pdf")
            render_png(schedule, pdf_path, color_scheme=color_scheme, bold_headers=bold_headers, show_dates=show_dates)
            extra_paths["PDF"] = (pdf_path, "application/pdf")
        if "SVG" in extra_formats:
            svg_path = os.path.join(out_dir, f"schedule_{stamp}.svg")
            render_png(schedule, svg_path, color_scheme=color_scheme, bold_headers=bold_headers, show_dates=show_dates)
            extra_paths["SVG"] = (svg_path, "image/svg+xml")
        if "XLSX" in extra_formats:
            xlsx_path = os.path.join(out_dir, f"schedule_{stamp}.xlsx")
            write_xlsx(schedule, xlsx_path, bold_headers=bold_headers)
            extra_paths["XLSX"] = (xlsx_path, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        st.caption(
            f"Saved to {out_dir}/schedule_{stamp}.* -- this is what next month's "
            "'Remember last month' constraint reads, so keep this folder around."
        )

        cols = st.columns(3 + len(extra_paths))
        with open(csv_path, "rb") as f:
            cols[0].download_button("Download CSV", f.read(), file_name=f"schedule_{stamp}.csv", mime="text/csv")
        with open(png_path, "rb") as f:
            cols[1].download_button("Download PNG", f.read(), file_name=f"schedule_{stamp}.png", mime="image/png")
        cols[2].download_button("Download TXT message", txt, file_name=f"schedule_{stamp}.txt", mime="text/plain")
        for i, (fmt, (path, mime)) in enumerate(extra_paths.items(), start=3):
            with open(path, "rb") as f:
                cols[i].download_button(f"Download {fmt}", f.read(), file_name=os.path.basename(path), mime=mime)

        st.image(png_path, width="stretch")
        with st.expander("Plain-text message (for group chat)"):
            st.text(txt)
