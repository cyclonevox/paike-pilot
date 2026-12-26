"""Pure domain validation & cascade semantics shared by CQRS persistence and Agent sandbox.

Both `app.commands` and `app.agent.tools` must enforce identical rules for:
- event foreign-key references;
- class/course/resource-pool uniqueness;
- settings shrink vs existing PinRule bounds;
- PinRule day/period bounds;
- delete cascades / orphan event cleanup.
"""
from __future__ import annotations

from collections.abc import Iterable

from .models import (
    ClassGroup,
    ClassId,
    Course,
    CourseId,
    DomainError,
    Event,
    EventId,
    ResourcePool,
    ResourcePoolId,
    Settings,
    TeacherId,
)
from .rules import PinRule, Rule


def entity_not_found(code: str, label: str, rid: str, table: str) -> DomainError:
    return DomainError(code, f"{label}不存在：{rid}", {"id": rid, "table": table})


def require_event_references(
    event: Event,
    *,
    course_ids: Iterable[str],
    class_ids: Iterable[str],
    teacher_ids: Iterable[str],
    pool_ids: Iterable[str],
) -> None:
    """Validate every FK referenced by an Event, raising roster-identical codes."""
    if event.course_id not in set(course_ids):
        raise entity_not_found(
            "COURSE_NOT_FOUND", "课程", str(event.course_id), "courses"
        )
    existing_classes = set(class_ids)
    for cid in event.class_ids:
        if cid not in existing_classes:
            raise entity_not_found("CLASS_NOT_FOUND", "班级", str(cid), "classes")
    existing_teachers = set(teacher_ids)
    for tid in event.teacher_ids:
        if tid not in existing_teachers:
            raise entity_not_found("TEACHER_NOT_FOUND", "教师", str(tid), "teachers")
    existing_pools = set(pool_ids)
    for pid in event.resource_demands:
        if pid not in existing_pools:
            raise entity_not_found(
                "RESOURCE_POOL_NOT_FOUND", "资源池", str(pid), "resource_pools"
            )


def ensure_unique_class_name(
    existing: Iterable[ClassGroup], candidate: ClassGroup
) -> None:
    for item in existing:
        if item.id != candidate.id and item.name == candidate.name:
            raise DomainError(
                "CONSTRAINT_VIOLATION",
                f"数据约束冲突：班级名称已存在：{candidate.name}",
                {
                    "entity": "classes",
                    "field": "name",
                    "value": candidate.name,
                    "existing_id": str(item.id),
                },
            )


def ensure_unique_course(existing: Iterable[Course], candidate: Course) -> None:
    for item in existing:
        if (
            item.id != candidate.id
            and item.name == candidate.name
            and item.grade == candidate.grade
        ):
            raise DomainError(
                "CONSTRAINT_VIOLATION",
                f"数据约束冲突：同年级课程名称已存在：{candidate.grade}·{candidate.name}",
                {
                    "entity": "courses",
                    "field": "name,grade",
                    "value": [candidate.name, candidate.grade],
                    "existing_id": str(item.id),
                },
            )


def ensure_unique_pool_name(
    existing: Iterable[ResourcePool], candidate: ResourcePool
) -> None:
    for item in existing:
        if item.id != candidate.id and item.name == candidate.name:
            raise DomainError(
                "CONSTRAINT_VIOLATION",
                f"数据约束冲突：资源池名称已存在：{candidate.name}",
                {
                    "entity": "resource_pools",
                    "field": "name",
                    "value": candidate.name,
                    "existing_id": str(item.id),
                },
            )


def is_pin_in_bounds(rule: PinRule, settings: Settings) -> bool:
    return (
        1 <= rule.day <= settings.days_per_week
        and 1 <= rule.period <= settings.periods_per_day
    )


def validate_pin_bounds(rule: Rule, settings: Settings) -> None:
    if not isinstance(rule, PinRule):
        return
    if is_pin_in_bounds(rule, settings):
        return
    raise DomainError(
        "PIN_OUT_OF_RANGE",
        f"PinRule {rule.id} 越界：day={rule.day} 须在 1..{settings.days_per_week}，"
        f"period={rule.period} 须在 1..{settings.periods_per_day}",
        {
            "rule_id": str(rule.id),
            "day": rule.day,
            "period": rule.period,
            "days_per_week": settings.days_per_week,
            "periods_per_day": settings.periods_per_day,
        },
    )


def find_out_of_range_pins(
    rules: Iterable[Rule], settings: Settings
) -> list[PinRule]:
    return [
        rule
        for rule in rules
        if isinstance(rule, PinRule) and rule.enabled and not is_pin_in_bounds(rule, settings)
    ]


def validate_settings_pin_conflicts(
    settings: Settings, rules: Iterable[Rule]
) -> None:
    conflicts = find_out_of_range_pins(rules, settings)
    if not conflicts:
        return
    rule_ids = [str(rule.id) for rule in conflicts]
    raise DomainError(
        "SETTINGS_CONFLICT_WITH_PIN",
        "新设置与既有置课(Pin)规则冲突：" + "、".join(rule_ids),
        {
            "rule_ids": rule_ids,
            "conflict_rule_ids": rule_ids,
            "days_per_week": settings.days_per_week,
            "periods_per_day": settings.periods_per_day,
        },
    )


def cascade_remove_teacher(
    events: dict[EventId, Event], teacher_id: TeacherId
) -> None:
    for event_id, event in list(events.items()):
        if teacher_id not in event.teacher_ids:
            continue
        remaining = tuple(tid for tid in event.teacher_ids if tid != teacher_id)
        if not remaining:
            del events[event_id]
        else:
            events[event_id] = event.model_copy(update={"teacher_ids": remaining})


def cascade_remove_class(
    events: dict[EventId, Event], class_id: ClassId
) -> None:
    for event_id, event in list(events.items()):
        if class_id not in event.class_ids:
            continue
        remaining = tuple(cid for cid in event.class_ids if cid != class_id)
        if not remaining:
            del events[event_id]
        else:
            events[event_id] = event.model_copy(update={"class_ids": remaining})


def cascade_delete_course(
    events: dict[EventId, Event], course_id: CourseId
) -> None:
    for event_id, event in list(events.items()):
        if event.course_id == course_id:
            del events[event_id]


def cascade_remove_pool_demand(
    events: dict[EventId, Event], pool_id: ResourcePoolId
) -> None:
    for event_id, event in list(events.items()):
        if pool_id not in event.resource_demands:
            continue
        demands = {
            pid: demand
            for pid, demand in event.resource_demands.items()
            if pid != pool_id
        }
        events[event_id] = event.model_copy(update={"resource_demands": demands})


__all__ = [
    "cascade_delete_course",
    "cascade_remove_class",
    "cascade_remove_pool_demand",
    "cascade_remove_teacher",
    "ensure_unique_class_name",
    "ensure_unique_course",
    "ensure_unique_pool_name",
    "entity_not_found",
    "find_out_of_range_pins",
    "is_pin_in_bounds",
    "require_event_references",
    "validate_pin_bounds",
    "validate_settings_pin_conflicts",
]
