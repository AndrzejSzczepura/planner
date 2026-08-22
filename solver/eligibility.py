from __future__ import annotations

from models import Person, Slot, Window


def compute_eligibility(
    slots: list[Slot],
    people: list[Person],
    windows: dict[str, Window],
    *,
    check_tags: bool = True,
    check_exclusions: bool = True,
    check_availability: bool = True,
) -> dict[str, list[Person]]:
    """
    Return a mapping of slot_id -> list of eligible people.

    Eligibility is computed in one pass; only people present in these lists
    ever get a solver variable created for that slot. The check_* flags let
    the 'tag_matching' / 'exclusions' / 'availability' constraints in the
    pool be switched off without touching this function's callers.
    """
    eligible_people = [p for p in people if not p.exempt]
    return {
        slot.id: [
            p for p in eligible_people
            if _is_eligible(p, slot, windows, check_tags, check_exclusions, check_availability)
        ]
        for slot in slots
    }


def _is_eligible(
    person: Person,
    slot: Slot,
    windows: dict[str, Window],
    check_tags: bool,
    check_exclusions: bool,
    check_availability: bool,
) -> bool:
    if check_exclusions and slot.task.id.lower() in person.excluded_tasks:
        return False

    if check_tags and not slot.task.requires_tags.issubset(person.tags):
        return False

    if check_availability:
        window = windows[slot.window_name]
        window_dates = slot.period.window_dates(window)
        if window.strict_availability:
            if not person.present_for_all(window_dates):
                return False
        elif not person.available_in_window(window_dates):
            return False

    return True
