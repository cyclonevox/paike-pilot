"""/api/v2 主数据路由：设置、教师、班级、课程、资源池、事件与一键清空。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ValidationError

from ..domain import (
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
    Teacher,
    TeacherId,
    sanitize_validation_errors,
)
from .deps import AppServices, get_services

router = APIRouter(prefix="/api/v2", tags=["v2-roster"])


def _find(items: list[Any], entity_id: str, code: str, label: str) -> Any:
    for item in items:
        if item.id == entity_id:
            return item
    raise DomainError(code, f"{label}不存在：{entity_id}", {"id": entity_id})


class ResetRequest(BaseModel):
    confirm: bool = False


# ---- settings ----


@router.get("/settings")
def get_settings(services: AppServices = Depends(get_services)) -> dict[str, Any]:
    return services.query.get_settings().model_dump(mode="json")


@router.put("/settings")
def update_settings(
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    merged = services.query.get_settings().model_dump()
    merged.update(payload)
    try:
        settings = Settings.model_validate(merged)
    except ValidationError as exc:
        raise DomainError(
            "INVALID_PAYLOAD",
            "设置参数校验失败",
            {"errors": sanitize_validation_errors(exc.errors(include_context=False))},
        ) from exc
    return services.command.update_settings(settings).model_dump(mode="json")


# ---- teachers ----


@router.get("/teachers")
def list_teachers(
    name: str | None = Query(None), services: AppServices = Depends(get_services)
) -> list[dict[str, Any]]:
    return [t.model_dump(mode="json") for t in services.query.list_teachers(name=name)]


@router.post("/teachers", status_code=201)
def upsert_teacher(
    payload: Teacher = Body(...), services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    return services.command.upsert_teacher(payload).model_dump(mode="json")


@router.get("/teachers/{teacher_id}")
def get_teacher(
    teacher_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    teacher = _find(services.query.list_teachers(), teacher_id, "TEACHER_NOT_FOUND", "教师")
    return teacher.model_dump(mode="json")


@router.put("/teachers/{teacher_id}")
def update_teacher(
    teacher_id: str,
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    teacher = Teacher.model_validate({**payload, "id": teacher_id})
    return services.command.upsert_teacher(teacher).model_dump(mode="json")


@router.delete("/teachers/{teacher_id}")
def delete_teacher(
    teacher_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    services.command.delete_teacher(TeacherId(teacher_id))
    return {"ok": True, "id": teacher_id}


# ---- classes ----


@router.get("/classes")
def list_classes(
    grade: str | None = Query(None), services: AppServices = Depends(get_services)
) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json") for c in services.query.list_classes(grade=grade)]


@router.post("/classes", status_code=201)
def upsert_class(
    payload: ClassGroup = Body(...), services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    return services.command.upsert_class(payload).model_dump(mode="json")


@router.get("/classes/{class_id}")
def get_class(
    class_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    found = _find(services.query.list_classes(), class_id, "CLASS_NOT_FOUND", "班级")
    return found.model_dump(mode="json")


@router.put("/classes/{class_id}")
def update_class(
    class_id: str,
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    cls = ClassGroup.model_validate({**payload, "id": class_id})
    return services.command.upsert_class(cls).model_dump(mode="json")


@router.delete("/classes/{class_id}")
def delete_class(
    class_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    services.command.delete_class(ClassId(class_id))
    return {"ok": True, "id": class_id}


# ---- courses ----


@router.get("/courses")
def list_courses(
    grade: str | None = Query(None), services: AppServices = Depends(get_services)
) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json") for c in services.query.list_courses(grade=grade)]


@router.post("/courses", status_code=201)
def upsert_course(
    payload: Course = Body(...), services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    return services.command.upsert_course(payload).model_dump(mode="json")


@router.get("/courses/{course_id}")
def get_course(
    course_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    course = _find(services.query.list_courses(), course_id, "COURSE_NOT_FOUND", "课程")
    return course.model_dump(mode="json")


@router.put("/courses/{course_id}")
def update_course(
    course_id: str,
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    course = Course.model_validate({**payload, "id": course_id})
    return services.command.upsert_course(course).model_dump(mode="json")


@router.delete("/courses/{course_id}")
def delete_course(
    course_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    services.command.delete_course(CourseId(course_id))
    return {"ok": True, "id": course_id}


# ---- resource pools ----


@router.get("/resources")
def list_resources(
    services: AppServices = Depends(get_services),
) -> list[dict[str, Any]]:
    return [p.model_dump(mode="json") for p in services.query.list_resource_pools()]


@router.post("/resources", status_code=201)
def upsert_resource(
    payload: ResourcePool = Body(...), services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    return services.command.upsert_resource_pool(payload).model_dump(mode="json")


@router.get("/resources/{pool_id}")
def get_resource(
    pool_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    pool = _find(
        services.query.list_resource_pools(), pool_id, "RESOURCE_POOL_NOT_FOUND", "资源池"
    )
    return pool.model_dump(mode="json")


@router.put("/resources/{pool_id}")
def update_resource(
    pool_id: str,
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    pool = ResourcePool.model_validate({**payload, "id": pool_id})
    return services.command.upsert_resource_pool(pool).model_dump(mode="json")


@router.delete("/resources/{pool_id}")
def delete_resource(
    pool_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    services.command.delete_resource_pool(ResourcePoolId(pool_id))
    return {"ok": True, "id": pool_id}


# ---- events ----


@router.get("/events")
def list_events(
    grade: str | None = Query(None),
    class_id: str | None = Query(None),
    teacher_id: str | None = Query(None),
    course_short: str | None = Query(None),
    services: AppServices = Depends(get_services),
) -> list[dict[str, Any]]:
    events = services.query.list_events(
        grade=grade,
        class_id=ClassId(class_id) if class_id is not None else None,
        teacher_id=TeacherId(teacher_id) if teacher_id is not None else None,
        course_short=course_short,
    )
    return [e.model_dump(mode="json") for e in events]


@router.post("/events", status_code=201)
def upsert_event(
    payload: Event = Body(...), services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    return services.command.upsert_event(payload).model_dump(mode="json")


@router.get("/events/{event_id}")
def get_event(
    event_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    event = _find(services.query.list_events(), event_id, "EVENT_NOT_FOUND", "事件")
    return event.model_dump(mode="json")


@router.put("/events/{event_id}")
def update_event(
    event_id: str,
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    event = Event.model_validate({**payload, "id": event_id})
    return services.command.upsert_event(event).model_dump(mode="json")


@router.delete("/events/{event_id}")
def delete_event(
    event_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    services.command.delete_event(EventId(event_id))
    return {"ok": True, "id": event_id}


# ---- reset ----


@router.post("/reset")
def reset_all(
    payload: ResetRequest | None = Body(default=None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    confirm = bool(payload.confirm) if payload is not None else False
    services.command.reset_all(confirm=confirm)
    return {"ok": True}
