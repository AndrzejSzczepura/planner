from __future__ import annotations

import calendar as _cal
from collections import defaultdict

import matplotlib.pyplot as plt

from models import Schedule
from exports._common import ordinal as _ordinal, window_order as _window_order

C_HEADER     = "#d9d9d9"
C_DATE_ROW   = "#cfcfcf"
C_TASK_LABEL = "#ffffff"
C_BORDER     = "#888888"
C_WHITE      = "#ffffff"
SECTION_COLORS = ["#dfeafe", "#fff6d5", "#e8f5e9", "#fde2e2", "#ede2fd", "#e2f6fd"]
PERSON_COLORS = [
    "#dfeafe", "#ffe4cc", "#e8f5e9", "#fde2e2", "#ede2fd", "#fff6d5",
    "#e2f6fd", "#f2e6cc", "#e6f2e6", "#f5e0ec", "#e0f0f5", "#f5ece0",
]

COLOR_SCHEMES = ("colorful", "bw", "per_person")


def render_png(
    schedule: Schedule, path: str, *,
    color_scheme: str = "colorful", bold_headers: bool = True, show_dates: bool = True,
) -> None:
    """Render the schedule grid to an image (or a vector file -- matplotlib
    infers the format from `path`'s extension, so a .pdf or .svg path works
    the same way as .png).

    color_scheme:
      "colorful"   -- one color per window (the original look).
      "bw"         -- no fills at all, just borders/text -- cheap to print.
      "per_person" -- one color per assigned person, consistent across the
                       whole grid, so scanning for "what does X do this
                       month" is a color-match instead of a text search. A
                       quorum slot with several people takes the first
                       assigned person's color.
    bold_headers: the week-number row and window/date rows are shaded and
      bold when True (the original look); when False they're plain text on
      white, matching a bw scheme's spirit even if color_scheme is left on.
    show_dates: each window's row normally shows the actual calendar dates
      (e.g. "Mon 27th"). Off removes just that per-date text -- the window
      name (e.g. "Monday") stays, so sections are still labeled -- for a
      more generic, date-agnostic-looking export.
    """
    if color_scheme not in COLOR_SCHEMES:
        raise ValueError(f"Unknown color_scheme {color_scheme!r}, expected one of {COLOR_SCHEMES}")

    periods = sorted(schedule.periods, key=lambda pd: pd.number)
    order = _window_order(schedule)
    window_colors = {name: SECTION_COLORS[i % len(SECTION_COLORS)] for i, name in enumerate(order)}

    people_names = sorted({p.name for a in schedule.assignments for p in a.people})
    person_colors = {name: PERSON_COLORS[i % len(PERSON_COLORS)] for i, name in enumerate(people_names)}

    # (label, first-assigned-person-or-None) per (window, task, period)
    rows_by_window: dict[str, dict[str, dict[int, tuple[str, str | None]]]] = {name: defaultdict(dict) for name in order}
    for assignment in schedule.assignments:
        slot = assignment.slot
        label = " + ".join(p.name for p in assignment.people) if assignment.people else "-"
        first_person = assignment.people[0].name if assignment.people else None
        rows_by_window[slot.window_name][slot.task.id][slot.period.number] = (label, first_person)

    def data_cell_color(window_name: str, first_person: str | None) -> str:
        if color_scheme == "bw":
            return C_WHITE
        if color_scheme == "per_person":
            return person_colors[first_person] if first_person else C_WHITE
        return window_colors[window_name]

    header_fill = C_HEADER if bold_headers else C_WHITE
    date_fill = C_DATE_ROW if bold_headers else C_WHITE

    n_periods = len(periods)
    active_sections = [name for name in order if rows_by_window[name]]
    n_data_rows = sum(len(rows_by_window[name]) for name in active_sections)
    n_rows = 1 + len(active_sections) + n_data_rows

    fig_w = max(10, 6 + 1.4 * n_periods)
    cell_h_norm = 1.0 / (n_rows + 2)
    fig_h = max(5, (n_rows + 3) * 0.52)

    fig, ax = plt.subplots(figsize=(fig_w, fig_h), dpi=200)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    w_task = 0.28
    w_week = (1.0 - w_task) / max(n_periods, 1)
    col_x = [0.0] + [w_task + i * w_week for i in range(n_periods)]
    col_w = [w_task] + [w_week] * n_periods

    def draw_cell(row_idx, col_idx, text, color, bold=False, left_align=False, font_size=11):
        y = 1.0 - (row_idx + 2) * cell_h_norm
        ax.add_patch(plt.Rectangle(
            (col_x[col_idx], y), col_w[col_idx], cell_h_norm,
            facecolor=color, edgecolor=C_BORDER, linewidth=0.6,
        ))
        ha = "left" if left_align else "center"
        x_pos = col_x[col_idx] + (0.006 if left_align else col_w[col_idx] / 2)
        ax.text(
            x_pos, y + cell_h_norm / 2, str(text),
            fontsize=font_size, fontweight="bold" if bold else "normal",
            va="center", ha=ha,
        )

    month_name = _cal.month_name[schedule.month]
    ax.text(
        0.5, 1 - 0.4 * cell_h_norm,
        f"{schedule.household_name} - {month_name} {schedule.year}",
        fontsize=15, ha="center", va="center", fontweight="bold" if bold_headers else "normal",
    )

    row = 0
    draw_cell(row, 0, "", header_fill, bold=bold_headers)
    for j, period in enumerate(periods, start=1):
        draw_cell(row, j, f"Week {period.number}", header_fill, bold=bold_headers)
    row += 1

    for window_name in active_sections:
        window = schedule.windows[window_name]
        draw_cell(row, 0, window_name, date_fill, font_size=9, left_align=True, bold=bold_headers)
        for j, period in enumerate(periods, start=1):
            if show_dates:
                dates = sorted(period.window_dates(window))
                label = " / ".join(f"{_cal.day_name[d.weekday()][:3]} {_ordinal(d.day)}" for d in dates)
            else:
                label = ""
            draw_cell(row, j, label, date_fill, font_size=8, bold=bold_headers)
        row += 1
        for task_id, period_map in sorted(rows_by_window[window_name].items()):
            draw_cell(row, 0, task_id, C_TASK_LABEL, left_align=True)
            for j, period in enumerate(periods, start=1):
                text, first_person = period_map.get(period.number, ("", None))
                draw_cell(row, j, text, data_cell_color(window_name, first_person))
            row += 1

    plt.savefig(path, bbox_inches="tight", dpi=200)
    plt.close(fig)
