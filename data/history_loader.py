from __future__ import annotations

import csv
from pathlib import Path


def load_last_month(exports_dir: str | Path, year: int, month: int) -> set[tuple[str, str]]:
    """
    Return (person_name, task_id_lower) pairs from the previous month's schedule CSV.
    Returns an empty set if the file does not exist. A slot with multiple people
    (people_needed > 1) contributes one pair per person.
    """
    exports_dir = Path(exports_dir)

    if month == 1:
        prev_year, prev_month = year - 1, 12
    else:
        prev_year, prev_month = year, month - 1

    csv_path = exports_dir / f"schedule_{prev_year:04d}-{prev_month:02d}.csv"
    if not csv_path.exists():
        return set()

    result: set[tuple[str, str]] = set()
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        week_cols = [c for c in fieldnames if c.startswith("Week ")]
        for row in reader:
            task_id = row.get("Task", "").strip()
            if not task_id:
                continue
            task_lower = task_id.lower()
            for col in week_cols:
                cell = row.get(col, "").strip()
                if not cell:
                    continue
                for name in cell.split(" + "):
                    name = name.strip()
                    if name:
                        result.add((name, task_lower))

    return result
