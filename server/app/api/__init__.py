"""FastAPI v2 路由装配与统一错误响应。"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..domain.models import DomainError, sanitize_validation_errors
from ..io import file_too_large_error

# DomainError 错误码 → HTTP 状态映射（未列出的 INVALID_* 为 422，其余为 400）
_ERROR_STATUS: dict[str, int] = {
    "NO_SCHEDULE": 404,
    "CONFIRM_REQUIRED": 400,
    "CONSTRAINT_VIOLATION": 409,
    "VERIFICATION_FAILED": 409,
    "PERSIST_FAILED": 409,
    "SCHEDULE_INFEASIBLE": 409,
    "SOLVER_UNAVAILABLE": 409,
    "PIN_OUT_OF_RANGE": 422,
    "CONFLICTING_TARGET_ID": 422,
    "SETTINGS_CONFLICT_WITH_PIN": 409,
    "SOLVER_UNKNOWN": 409,
    "SOLVER_MODEL_INVALID": 422,
    "FILE_TOO_LARGE": 413,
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
            content=jsonable_encoder(
                _error_body(exc.code, exc.detail, exc.details)
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = sanitize_validation_errors(exc.errors())
        parts = []
        for err in errors:
            loc = ".".join(p for p in err["loc"] if p not in ("body", "query", "path"))
            parts.append(f"{loc or '参数'}: {err['msg']}")
        detail = "请求参数错误：" + "；".join(parts) if parts else "请求参数错误"
        return JSONResponse(
            status_code=422,
            content=_error_body("VALIDATION_ERROR", detail, {"errors": errors}),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        if exc.status_code == 413:
            err = file_too_large_error()
            return JSONResponse(
                status_code=413,
                content=jsonable_encoder(_error_body(err.code, err.detail, err.details)),
            )
        return await http_exception_handler(request, exc)  # type: ignore[arg-type]

    @app.exception_handler(ValidationError)
    async def _pydantic_validation_handler(
        request: Request, exc: ValidationError
    ) -> JSONResponse:
        errors = sanitize_validation_errors(exc.errors(include_context=False))
        first = errors[0]["msg"] if errors else "参数错误"
        return JSONResponse(
            status_code=422,
            content=_error_body("INVALID_PAYLOAD", f"参数校验失败：{first}", {"errors": errors}),
        )


__all__ = ["http_status_for", "register_exception_handlers"]
