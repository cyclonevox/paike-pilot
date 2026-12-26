"""Structured timetable diff for incremental warm-start rescheduling.

Pure function over domain models; zero OR-Tools or persistence dependency.
"""
from __future__ import annotations

from collections import defaultdict

from ..domain.models import (
    DEFAULT_CHURN_COUNT_THRESHOLD,
    DEFAULT_CHURN_RATIO_THRESHOLD,
    ClassId,
    Event,
    EventId,
    Placement,
    ScheduleDiff,
    SlotMove,
    TeacherId,
)


def compute_diff(
    base_placements: list[Placement],
    new_placements: list[Placement],
    events_by_id: dict[EventId, Event],
    *,
    soft_penalty_delta: int = 0,
    churn_ratio_threshold: float = DEFAULT_CHURN_RATIO_THRESHOLD,
    churn_count_threshold: int = DEFAULT_CHURN_COUNT_THRESHOLD,
) -> ScheduleDiff:
    """Compare a base timetable against a new timetable per event cell set.

    A lesson cell is reported as moved when its (day, period) appears only on one
    side. ``moved_count`` is the number of displaced cells (sum over events of
    max(removed, added)); ``total_count`` is the size of the reference timetable
    (falling back to the new timetable when base is empty). ``churn_warning``
    triggers when the moved ratio exceeds ``churn_ratio_threshold`` or the moved
    count exceeds ``churn_count_threshold``.
    """
    base_by_event: dict[EventId, set[tuple[int, int]]] = defaultdict(set)
    new_by_event: dict[EventId, set[tuple[int, int]]] = defaultdict(set)
    base_pl_by_event: dict[EventId, Placement] = {}
    new_pl_by_event: dict[EventId, Placement] = {}

    for pl in base_placements:
        base_by_event[pl.event_id].add((pl.day, pl.period))
        base_pl_by_event.setdefault(pl.event_id, pl)
    for pl in new_placements:
        new_by_event[pl.event_id].add((pl.day, pl.period))
        new_pl_by_event.setdefault(pl.event_id, pl)

    changes: list[SlotMove] = []
    moved_count = 0
    affected_classes: set[ClassId] = set()
    affected_teachers: set[TeacherId] = set()

    for event_id in sorted(set(base_by_event) | set(new_by_event)):
        base_slots = base_by_event.get(event_id, set())
        new_slots = new_by_event.get(event_id, set())
        removed = tuple(sorted(base_slots - new_slots))
        added = tuple(sorted(new_slots - base_slots))
        if not removed and not added:
            continue

        ev = events_by_id.get(event_id)
        if ev is not None:
            course_name = ev.course_name
            class_ids = tuple(ev.class_ids)
            teacher_ids = tuple(ev.teacher_ids)
        else:
            pl = new_pl_by_event.get(event_id) or base_pl_by_event[event_id]
            course_name = pl.course_name
            class_ids = tuple(pl.class_ids)
            teacher_ids = tuple(pl.teacher_ids)

        moved_count += max(len(removed), len(added))
        affected_classes.update(class_ids)
        affected_teachers.update(teacher_ids)
        changes.append(
            SlotMove(
                event_id=event_id,
                course_name=course_name,
                class_ids=class_ids,
                teacher_ids=teacher_ids,
                removed_slots=removed,
                added_slots=added,
            )
        )

    reference_cells = {
        (pl.event_id, pl.day, pl.period)
        for pl in (base_placements if base_placements else new_placements)
    }
    total_count = len(reference_cells)
    moved_ratio = moved_count / total_count if total_count else 0.0
    churn_warning = (
        moved_ratio > churn_ratio_threshold
        or moved_count > churn_count_threshold
    )

    return ScheduleDiff(
        moved_count=moved_count,
        total_count=total_count,
        moved_ratio=moved_ratio,
        affected_class_ids=tuple(sorted(affected_classes)),
        affected_teacher_ids=tuple(sorted(affected_teachers)),
        soft_penalty_delta=soft_penalty_delta,
        churn_warning=churn_warning,
        changes=tuple(changes),
    )
