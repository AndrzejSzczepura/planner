from __future__ import annotations

from collections import defaultdict

import pandas as pd

from models import Schedule
from exports._common import window_order


def to_dataframe(schedule: Schedule) -> pd.DataFrame:
    """Flat DataFrame with Task, Window, Week 1..N columns."""
    period_numbers = sorted({a.slot.period.number for a in schedule.assignments})
    order = window_order(schedule)
    order_rank = {name: i for i, name in enumerate(order)}

    table: dict[tuple[str, str], dict[int, str]] = defaultdict(dict)
    for assignment in schedule.assignments:
        slot = assignment.slot
        names = " + ".join(p.name for p in assignment.people) if assignment.people else ""
        table[(slot.task.id, slot.window_name)][slot.period.number] = names

    def sort_key(item):
        (task_id, window_name), _ = item
        return (order_rank.get(window_name, 999), task_id)

    rows = []
    for (task_id, window_name), period_map in sorted(table.items(), key=sort_key):
        row: dict = {"Task": task_id, "Window": window_name}
        for w in period_numbers:
            row[f"Week {w}"] = period_map.get(w, "")
        rows.append(row)

    return pd.DataFrame(rows)


def write_csv(schedule: Schedule, path: str) -> None:
    to_dataframe(schedule).to_csv(path, index=False, encoding="utf-8")


def write_xlsx(schedule: Schedule, path: str, *, bold_headers: bool = True) -> None:
    df = to_dataframe(schedule)
    df.to_excel(path, index=False, sheet_name="Schedule")
    if bold_headers:
        from openpyxl import load_workbook
        from openpyxl.styles import Font, PatternFill
        wb = load_workbook(path)
        ws = wb.active
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid")
        for column_cells in ws.columns:
            width = max(len(str(c.value)) if c.value is not None else 0 for c in column_cells) + 2
            ws.column_dimensions[column_cells[0].column_letter].width = width
        wb.save(path)
