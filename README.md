# Roster

A configurable duty/chore scheduler. Solves a fair rotation with [Google
OR-Tools](https://developers.google.com/optimization) (CP-SAT); everything
about your household: people, tasks, how often they happen, which rules
apply etc is set up through a browser dashboard.

## Setup

Needs Python 3.10+.

```
pip install -r requirements.txt
streamlit run app.py
```

Opens in your browser. A demo household is pre-loaded so every tab has
something in it - poke around, then replace it with your own.

## Using it

Everything is edited as a list of cards - click one open, edit its fields,
click **Remove** to delete it, click **+ Add** for a new one. Nothing is a
spreadsheet grid; there's no hidden gesture for deleting a row.

Tabs, in the order you'd normally fill them in:

- **Windows** - the named day-groups things can happen in (e.g. "Weekend" =
  Sat+Sun). The **Load standard windows** button gives you all 7 individual
  days plus Weekday/Weekend/Early week/Late week in one click - most
  households can just use those directly.
- **Tags** - labels like `has_car` or `handy` that connect people to tasks
  that need that kind of person. Give each one a description; it shows up
  wherever the tag is picked so the setup stays self-explanatory.
- **Tasks** - what needs doing. Each task picks window(s), how often it
  repeats, whether it requires tag(s), and whether it needs more than one
  person at once.
- **People** - who's around, their tags, per-task likes/dislikes/exclusions,
  and their time off (absences live inside each person's card now, not a
  separate tab).
- **Constraints** - the pool of scheduling rules. Each has an on/off toggle
  and a strength dial from **Gentle** to **Hard rule** - see below.
- **Generate** - validates your setup, runs the solver, shows the result,
  and gives you CSV / PNG / plain-text-message downloads (PDF, SVG, and
  Excel are available too under **Formatting options**, along with a color
  scheme - colorful, black & white, or one color per person - and a toggle
  for bold/shaded headers). Every generate also saves a plain CSV copy into
  `schedules/` next to `app.py` - that's what the **Remember last month**
  constraint reads the following month, so keep that folder around (it's
  separate from the `exports/` *code* folder on purpose, so cleaning up old
  schedules never touches the app itself).

Save your setup with the **Download current config** button in the sidebar
- it's a single YAML file. Load it back with the file uploader next time
(e.g. next month) instead of rebuilding from scratch. `sample_config.yaml`
in this folder is the demo household's config, saved, as a worked example.

## Concepts

**Tags** connect people to tasks that need a specific kind of person - e.g.
a task with `requires_tags: [has_car]` only goes to people who have the
`has_car` tag. No tags required = anyone eligible. Define your own tags in
the Tags tab; there's nothing hardcoded about what a tag can mean.

**Frequency** (`every_n_weeks` / `phase`) - `1, 0` means every week.
`2, 0` means weeks 1, 3, 5…; `2, 1` means weeks 2, 4, 6… (useful for
alternating two similar tasks so they don't land the same week).

**strict_availability** on a window (Windows tab) - off (default) means a
person is still eligible if they're absent for *part* of the window (e.g.
a 2-day window, gone one of the two days is fine). On means they must be
present for the *entire* window - use this for a window that spans most or
all of the week, where partial presence isn't enough.

**people_needed** on a task - set above 1 for jobs that need two+ people at
once (e.g. a monthly deep clean). The solver either fully staffs it or
leaves it fully empty - no half-filled slots. `effort_weight` sets how much
that task counts toward the fair-load-balance constraint; for a multi-person
task, `split_quorum_effort` (on the Fair load balance constraint) decides
whether that weight is the task's *total* worth (split between the people
doing it, the default) or credited in *full* to each of them.

**Constraint weights, and Hard rule** - the solver scores every possible
schedule and picks the lowest-scoring one; leaving a task unassigned scores
worst by far, always the last resort. Each constraint's dial goes
Gentle → Moderate → Strong → **Hard rule**. The first three add points when
broken (bigger = fought harder). Hard rule removes the possibility
entirely - the solver is not allowed to break it, full stop. If your hard
rules end up contradicting each other (or contradicting people's
availability), Generate tells you exactly which ones and offers a one-click
fix to soften them.

## Command line / tests

```
python test_core.py     # regression + smoke tests, no browser needed
```

## What's not here

This is a generalized rewrite of a specific household's original scheduler.
Dropped on purpose since they were tied to one flat's infrastructure:
Google Sheets sync, the absences web form, and email notifications. Add
them back per-household if you need them - the config file and solver
don't depend on any of that.
