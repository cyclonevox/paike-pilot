"""/api/v2 Agent 路由：会话查询、对话驱动、HITL 审批与拒绝。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel

from ..domain import DomainError, SessionId
from .deps import AppServices, get_services

router = APIRouter(prefix="/api/v2/agent", tags=["v2-agent"])


class MessageRequest(BaseModel):
    message: str


class RejectRequest(BaseModel):
    reason: str = ""


@router.get("/sessions/{session_id}")
def get_session(
    session_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    session = services.query.get_session(SessionId(session_id))
    if session is None:
        raise DomainError(
            "SESSION_NOT_FOUND", f"会话不存在：{session_id}", {"session_id": session_id}
        )
    return session.model_dump(mode="json")


@router.post("/sessions/{session_id}/message")
def send_message(
    session_id: str,
    payload: MessageRequest = Body(...),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    if not payload.message.strip():
        raise DomainError("INVALID_PAYLOAD", "message 不能为空")
    response = services.runtime.handle_message(SessionId(session_id), payload.message)
    return response.model_dump(mode="json")


@router.post("/sessions/{session_id}/approve")
def approve_proposal(
    session_id: str, services: AppServices = Depends(get_services)
) -> dict[str, Any]:
    result = services.runtime.approve(SessionId(session_id))
    return result.model_dump(mode="json")


@router.post("/sessions/{session_id}/reject")
def reject_proposal(
    session_id: str,
    payload: RejectRequest | None = Body(default=None),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    reason = payload.reason if payload is not None else ""
    response = services.runtime.reject(SessionId(session_id), reason)
    return response.model_dump(mode="json")
