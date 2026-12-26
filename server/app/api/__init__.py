"""FastAPI v2 路由装配与统一错误响应。"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ..domain.models import DomainError

# DomainError 错误码 → HTTP 状态映射（未列出的 INVALID_* 为 422，其余为 400）
_ERROR_STATUS: dict[str, int] = {
    "NO_SCHEDULE": 404,
    "CONFIRM_REQUIRED": 400,
    "CONSTRAINT_VIOLATION": 409,
    "VERIFICATION_FAILED": 409,
    "PERSIST_FAILED": 409,
    "SCHEDULE_INFEASIBLE": 409,
    "SOLVER_UNAVAILABLE": 409,
}


def http_status_for(code: str) -> int:
    if code in _ERROR_STATUS:
        return _ERROR_STATUS[code]
    if code.endswith("_NOT_FOUND"):
        return 404
    if code.startswith("INVALID_"):
        return 422
    if code in ("CONFLICT", "DUPLICATE", "STALE_PROPOSAL"):
        return 409
    return 400


def _error_body(code: str, detail: str, details: dict | None = None) -> dict:
    return {"code": code, "detail": detail, "details": dict(details or {})}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=http_status_for(exc.code),
            content=_error_body(exc.code, exc.detail, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "参数错误")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        parts = []
        for err in errors:
            loc = ".".join(p for p in err["loc"] if p not in ("body", "query", "path"))
            parts.append(f"{loc or '参数'}: {err['msg']}")
        detail = "请求参数错误：" + "；".join(parts) if parts else "请求参数错误"
        return JSONResponse(
            status_code=422,
            content=_error_body("VALIDATION_ERROR", detail, {"errors": errors}),
        )

    @app.exception_handler(ValidationError)
    async def _pydantic_validation_handler(
        request: Request, exc: ValidationError
    ) -> JSONResponse:
        errors = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "参数错误")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        first = errors[0]["msg"] if errors else "参数错误"
        return JSONResponse(
            status_code=422,
            content=_error_body("INVALID_PAYLOAD", f"参数校验失败：{first}", {"errors": errors}),
        )


__all__ = ["http_status_for", "register_exception_handlers"]
