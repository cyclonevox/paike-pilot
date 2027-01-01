"""/api/v2 排课路由：求解、沙箱试算、冲突诊断、版本列表/查询/回滚。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from ..agent import apply_mutations_to_snapshot
from ..domain import DomainError, Mutation, RunId
from .deps import AppServices, get_services

router = APIRouter(prefix="/api/v2", tags=["v2-schedule"])


class RunRequest(BaseModel):
    base_run_id: str | None = None
    allow_partial: bool = True
    perturbation_weight: int = Field(default=50, ge=0)
    seed: int = 42
    note: str | None = None


class DryRunRequest(BaseModel):
    candidate_mutations: list[Mutation] = Field(default_factory=list)
    base_run_id: str | None = None
    allow_partial: bool = True


class DiagnoseRequest(BaseModel):
    candidate_mutations: list[Mutation] = Field(default_factory=list)
    time_limit_sec: float = Field(default=15.0, gt=0, le=300)


class RevertRequest(BaseModel):
    run_id: str


def _raise_tool_error(outcome: dict[str, Any], default_code: str, default_detail: str) -> None:
    error = outcome.get("error") or {}
    code = str(error.get("code") or default_code)
    detail = str(error.get("detail") or default_detail)
    details = error.get("details")
    raise DomainError(code, detail, details if isinstance(details, dict) else None)


@router.post("/schedule/run")
def run_schedule(
    payload: RunRequest | None = Body(default=None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    req = payload or RunRequest()
    record, result = services.command.run_schedule(
        base_run_id=RunId(req.base_run_id) if req.base_run_id else None,
        allow_partial=req.allow_partial,
        perturbation_weight=req.perturbation_weight,
        seed=req.seed,
        note=req.note,
    )
    return {
        "run": record.model_dump(mode="json"),
        "result": result.model_dump(mode="json"),
    }


@router.post("/schedule/dry-run")
def dry_run_schedule(
    payload: DryRunRequest | None = Body(default=None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    req = payload or DryRunRequest()
    arguments: dict[str, Any] = {
        "candidate_mutations": [
            mutation.model_dump(mode="json") for mutation in req.candidate_mutations
        ],
        "allow_partial": req.allow_partial,
    }
    if req.base_run_id is not None:
        arguments["base_run_id"] = req.base_run_id
    outcome = services.tool_executor.execute("dry_run_solve", arguments)
    if not outcome.get("ok"):
        _raise_tool_error(outcome, "DRY_RUN_FAILED", "沙箱试算失败")
    return {
        "base_run_id": outcome.get("base_run_id"),
        "mutation_count": outcome.get("mutation_count", 0),
        "report": outcome.get("report"),
    }


@router.post("/schedule/diagnose")
def diagnose_schedule(
    payload: DiagnoseRequest | None = Body(default=None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    req = payload or DiagnoseRequest()
    state = apply_mutations_to_snapshot(
        settings=services.query.get_settings(),
        teachers=services.query.list_teachers(),
        classes=services.query.list_classes(),
        courses=services.query.list_courses(),
        resource_pools=services.query.list_resource_pools(),
        events=services.query.list_events(),
        rules=services.query.list_rules(),
        mutations=req.candidate_mutations,
    )
    conflict_ids, stats = services.solver.diagnose_conflicts(
        state.events,
        state.rules,
        state.settings,
        time_limit_sec=req.time_limit_sec,
    )
    reason: str | None
    if stats.status in ("OPTIMAL", "FEASIBLE"):
        status = "feasible"
        feasible = True
        reason = None
        message = "当前条件可行"
    elif stats.status == "INFEASIBLE":
        status = "infeasible"
        feasible = False
        if conflict_ids:
            reason = "rule_conflict"
            message = "存在硬规则冲突"
        else:
            reason = "physical_overload"
            message = "物理容量或课时总量超载，非某条硬规则冲突"
    elif stats.status == "UNKNOWN":
        status = "unknown"
        feasible = False
        reason = "solver_unknown"
        message = "求解器超时或未判定可行性"
    elif stats.status == "MODEL_INVALID":
        status = "model_invalid"
        feasible = False
        reason = "model_invalid"
        message = "求解模型无效（MODEL_INVALID）"
    else:
        status = "unknown"
        feasible = False
        reason = "solver_unknown"
        message = f"求解器返回非可行/未判定状态：{stats.status}"
    return {
        "status": status,
        "feasible": feasible,
        "reason": reason,
        "message": message,
        "conflict_rule_ids": conflict_ids,
        "facts": {"event_count": len(state.events), "rule_count": len(state.rules)},
        "stats": stats.model_dump(mode="json"),
    }


@router.get("/schedule/runs")
def list_runs(services: AppServices = Depends(get_services)) -> dict[str, Any]:
    runs = services.query.list_runs()
    current = next((run.run_id for run in runs if run.is_current), None)
    return {
        "runs": [run.model_dump(mode="json") for run in runs],
        "current_run_id": current,
    }


@router.get("/schedule/current")
def get_current_schedule(
    run_id: str | None = Query(None),
    class_id: str | None = Query(None),
    teacher_id: str | None = Query(None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    from ..domain import ClassId, TeacherId

    record, placements, unplaced = services.query.get_schedule(
        run_id=RunId(run_id) if run_id is not None else None,
        class_id=ClassId(class_id) if class_id is not None else None,
        teacher_id=TeacherId(teacher_id) if teacher_id is not None else None,
    )
    if run_id is not None and record is None:
        raise DomainError("RUN_NOT_FOUND", f"课表版本不存在：{run_id}", {"run_id": run_id})
    return {
        "run": record.model_dump(mode="json") if record is not None else None,
        "placements": [p.model_dump(mode="json") for p in placements],
        "unplaced": [u.model_dump(mode="json") for u in unplaced],
    }


@router.post("/schedule/revert")
def revert_schedule(
    payload: RevertRequest = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    record = services.command.revert_schedule(RunId(payload.run_id))
    return {"run": record.model_dump(mode="json")}
