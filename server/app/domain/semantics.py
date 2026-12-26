"""Pure domain validation & cascade semantics shared by CQRS persistence and Agent sandbox.

Both `app.commands` and `app.agent.tools` must enforce identical rules for:
- event foreign-key references;
- class/course/resource-pool uniqueness;
- settings shrink vs existing PinRule bounds;
- PinRule day/period bounds;
- delete cascades / orphan event cleanup.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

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
from .ports import unwrap_mutation_payload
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


UPSERT_TARGET_KEYS: dict[str, str] = {
    "upsert_teacher": "teacher_id",
    "upsert_class": "class_id",
    "upsert_course": "course_id",
    "upsert_resource_pool": "pool_id",
    "upsert_event": "event_id",
    "upsert_rule": "rule_id",
}


def prepare_upsert_payload(op: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Unwrap single-key wrapper and normalize typed target key into `id`."""
    raw = dict(unwrap_mutation_payload(op, dict(payload)))
    typed_key = UPSERT_TARGET_KEYS.get(op)
    if typed_key is not None:
        target_id = extract_target_id(raw, typed_key)
        raw = {k: v for k, v in raw.items() if k != typed_key}
        raw["id"] = target_id
    return raw


def normalize_upsert_rule_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize an upsert_rule payload (bare or `{"rule": ...}` wrapped)."""
    return prepare_upsert_payload("upsert_rule", payload)


def extract_target_id(payload: Mapping[str, Any], typed_key: str) -> str:
    """Resolve mutation target ID from `id` and/or a typed key (e.g. rule_id).

    - Both provided as non-empty strings but differ -> CONFLICTING_TARGET_ID.
    - Otherwise take the non-empty one; missing/non-string/blank -> INVALID_PAYLOAD.
    """
    id_present = "id" in payload and payload.get("id") is not None
    typed_present = typed_key != "id" and typed_key in payload and payload.get(typed_key) is not None
    if id_present and not isinstance(payload["id"], str):
        raise DomainError(
            "INVALID_PAYLOAD",
            f"字段 id 必须是非空字符串，收到 {payload['id']!r}",
            {"field": "id"},
        )
    if typed_present and not isinstance(payload[typed_key], str):
        raise DomainError(
            "INVALID_PAYLOAD",
            f"字段 {typed_key} 必须是非空字符串，收到 {payload[typed_key]!r}",
            {"field": typed_key},
        )
    id_value = payload["id"].strip() if id_present else ""
    typed_value = payload[typed_key].strip() if typed_present else ""
    if id_value and typed_value:
        if id_value != typed_value:
            raise DomainError(
                "CONFLICTING_TARGET_ID",
                f"目标 ID 冲突：id={id_value} 与 {typed_key}={typed_value} 不一致",
                {"id": id_value, typed_key: typed_value, "typed_key": typed_key},
            )
        return id_value
    value = id_value or typed_value
    if not value:
        raise DomainError(
            "INVALID_PAYLOAD",
            f"缺少有效的目标 ID（id/{typed_key}）",
            {"typed_key": typed_key},
        )
    return value


def parse_strict_bool(
    payload: Mapping[str, Any],
    key: str,
    *,
    required: bool = True,
    default: bool = False,
) -> bool:
    """Strict boolean parsing: only real Python bool is accepted."""
    if key not in payload:
        if required:
            raise DomainError(
                "INVALID_PAYLOAD",
                f"缺少布尔字段：{key}",
                {"field": key},
            )
        return default
    value = payload[key]
    if not isinstance(value, bool):
        raise DomainError(
            "INVALID_PAYLOAD",
            f"字段 {key} 必须是布尔值（true/false），收到 {value!r}",
            {"field": key, "value": value},
        )
    return value


def cascade_remove_teacher(
    events: Mapping[EventId, Event], teacher_id: TeacherId
) -> dict[EventId, Event]:
    result: dict[EventId, Event] = {}
    for event_id, event in events.items():
        if teacher_id not in event.teacher_ids:
            result[event_id] = event
            continue
        remaining = tuple(tid for tid in event.teacher_ids if tid != teacher_id)
        if remaining:
            result[event_id] = event.model_copy(update={"teacher_ids": remaining})
    return result


def cascade_remove_class(
    events: Mapping[EventId, Event], class_id: ClassId
) -> dict[EventId, Event]:
    result: dict[EventId, Event] = {}
    for event_id, event in events.items():
        if class_id not in event.class_ids:
            result[event_id] = event
            continue
        remaining = tuple(cid for cid in event.class_ids if cid != class_id)
        if remaining:
            result[event_id] = event.model_copy(update={"class_ids": remaining})
    return result


def cascade_delete_course(
    events: Mapping[EventId, Event], course_id: CourseId
) -> dict[EventId, Event]:
    return {
        event_id: event
        for event_id, event in events.items()
        if event.course_id != course_id
    }


def cascade_remove_pool_demand(
    events: Mapping[EventId, Event], pool_id: ResourcePoolId
) -> dict[EventId, Event]:
    result: dict[EventId, Event] = {}
    for event_id, event in events.items():
        if pool_id not in event.resource_demands:
            result[event_id] = event
            continue
        demands = {
            pid: demand
            for pid, demand in event.resource_demands.items()
            if pid != pool_id
        }
        result[event_id] = event.model_copy(update={"resource_demands": demands})
    return result


__all__ = [
    "UPSERT_TARGET_KEYS",
    "extract_target_id",
    "normalize_upsert_rule_payload",
    "parse_strict_bool",
    "prepare_upsert_payload",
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
