"""/api/v2 规则路由：5 类声明式原语 CRUD、启停与 L0 常识预设。"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel

from ..domain import DomainError, RuleId, dump_rule, parse_rule
from .deps import AppServices, get_services

router = APIRouter(prefix="/api/v2", tags=["v2-rules"])


class ToggleRequest(BaseModel):
    enabled: bool


class ApplyPresetsRequest(BaseModel):
    overwrite_existing: bool = False


@router.get("/rules")
def list_rules(
    enabled: bool | None = Query(None),
    source: Literal["manual", "agent", "preset"] | None = Query(None),
    kind: str | None = Query(None),
    services: AppServices = Depends(get_services),
) -> list[dict[str, Any]]:
    rules = services.query.list_rules(enabled=enabled, source=source, kind=kind)
    return [dump_rule(rule) for rule in rules]


@router.post("/rules", status_code=201)
def upsert_rule(
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    return dump_rule(services.command.upsert_rule(parse_rule(payload)))


@router.post("/rules/presets/apply")
def apply_presets(
    payload: ApplyPresetsRequest | None = Body(default=None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    overwrite = bool(payload.overwrite_existing) if payload is not None else False
    applied = services.command.apply_default_presets(overwrite_existing=overwrite)
    return {"count": len(applied), "applied": [dump_rule(rule) for rule in applied]}


@router.get("/rules/{rule_id}")
def get_rule(
    rule_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    for rule in services.query.list_rules():
        if rule.id == rule_id:
            return dump_rule(rule)
    raise DomainError("RULE_NOT_FOUND", f"规则不存在：{rule_id}", {"id": rule_id})


@router.put("/rules/{rule_id}")
def update_rule(
    rule_id: str,
    payload: dict[str, Any] = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    return dump_rule(services.command.upsert_rule(parse_rule({**payload, "id": rule_id})))


@router.delete("/rules/{rule_id}")
def delete_rule(
    rule_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    services.command.delete_rule(RuleId(rule_id))
    return {"ok": True, "id": rule_id}


@router.post("/rules/{rule_id}/toggle")
def toggle_rule(
    rule_id: str,
    payload: ToggleRequest = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    return dump_rule(services.command.toggle_rule(RuleId(rule_id), enabled=payload.enabled))
