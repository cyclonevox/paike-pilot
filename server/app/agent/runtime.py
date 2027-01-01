"""有状态 ReAct 循环 + HITL 审批中断 + 代码级确定性防偏护栏（v2 Agent Runtime）。"""
from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from ..domain import (
    AgentSessionRecord,
    AgentTurnResponse,
    ApprovalResult,
    CommandPort,
    DomainError,
    DryRunReport,
    LLMTransport,
    Proposal,
    ProposalClaimResult,
    QueryPort,
    RunId,
    SessionId,
    SolverPort,
    ToolDefinition,
    VerifierPort,
)
from .guardrails import (
    audit_proposal_warnings,
    forced_dry_run_required,
    fuzzy_preference_guardrail,
    store_dry_run_cache,
    verifier_failure_feedback,
)
from .prompts import SYSTEM_PROMPT
from .tools import (
    ToolExecutor,
    mutation_fingerprint,
    normalize_mutations,
)

_MessageList = list[dict[str, Any]]
_ToolCallTuple = tuple[str, str, dict[str, Any]]


def _conversation_user_messages(
    messages: _MessageList,
    guardrail_cursor: int,
    current_user_message: str,
) -> list[str]:
    """Collect role=user messages after server-controlled guardrail_cursor only."""
    start = max(0, min(int(guardrail_cursor), len(messages)))
    collected = [
        str(message.get("content") or "")
        for message in messages[start:]
        if message.get("role") == "user" and str(message.get("content") or "").strip()
    ]
    if current_user_message.strip():
        collected.append(current_user_message)
    return collected


def _schedule_failure_summary(applied_count: int, error: dict[str, Any]) -> str:
    return (
        f"已应用 {applied_count} 项变更，但自动重排失败"
        f"（{error.get('code', 'SCHEDULE_FAILED')}）：{error.get('detail', '')}。"
        "变更已落库，当前课表未更新；请人工诊断冲突后重新排课，或手工回滚本次变更。"
    )


class AgentRuntime:
    """ReAct 工具循环 Agent：只读查询 → 沙箱试算 → 人审批中断 → 原子落库。"""

    def __init__(
        self,
        command_port: CommandPort,
        query_port: QueryPort,
        solver_port: SolverPort,
        verifier_port: VerifierPort,
        transport: LLMTransport,
        *,
        max_steps: int = 8,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps 必须 >= 1")
        self.command_port = command_port
        self.query_port = query_port
        self.solver_port = solver_port
        self.verifier_port = verifier_port
        self.transport = transport
        self.max_steps = max_steps
        self._session_locks_guard = threading.Lock()
        self._session_locks: dict[SessionId, threading.RLock] = {}
        self._session_lock_users: dict[SessionId, int] = {}
        self.executor = ToolExecutor(
            command_port, query_port, solver_port, verifier_port
        )
        self.tools: list[ToolDefinition] = list(self.executor.definitions)

    # ---- Public API ----

    @contextmanager
    def _session_lock(self, session_id: SessionId) -> Iterator[None]:
        with self._session_locks_guard:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = threading.RLock()
                self._session_locks[session_id] = lock
            self._session_lock_users[session_id] = (
                self._session_lock_users.get(session_id, 0) + 1
            )
        try:
            lock.acquire()
        except BaseException:
            with self._session_locks_guard:
                self._release_session_lock_ref(session_id)
            raise
        try:
            yield
        finally:
            lock.release()
            with self._session_locks_guard:
                self._release_session_lock_ref(session_id)

    def _release_session_lock_ref(self, session_id: SessionId) -> None:
        remaining = self._session_lock_users.get(session_id, 0) - 1
        if remaining <= 0:
            self._session_lock_users.pop(session_id, None)
            self._session_locks.pop(session_id, None)
        else:
            self._session_lock_users[session_id] = remaining

    def handle_message(self, session_id: SessionId, user_message: str) -> AgentTurnResponse:
        with self._session_lock(session_id):
            return self._handle_message_locked(session_id, user_message)

    def _handle_message_locked(
        self, session_id: SessionId, user_message: str
    ) -> AgentTurnResponse:
        session = self.query_port.get_session(session_id)
        if session is None:
            session = AgentSessionRecord(
                session_id=session_id,
                status="idle",
                messages=[],
                pending_proposal=None,
                updated_at=self._now(),
            )
        if session.status == "waiting_approval" and session.pending_proposal is not None:
            return AgentTurnResponse(
                session_id=session_id,
                status="waiting_approval",
                reply=(
                    "当前有一份待审批的提案尚未处理，请先执行 approve 确认应用，"
                    "或执行 reject 拒绝后再继续对话。"
                ),
                proposal=session.pending_proposal,
                questions=[],
                tool_trace=[],
            )

        history: _MessageList = [dict(message) for message in session.messages]
        history.append({"role": "user", "content": user_message})
        trace: list[dict[str, Any]] = []
        dry_run_cache: dict[str, tuple[DryRunReport, RunId | None]] = {}

        for step in range(1, self.max_steps + 1):
            llm_messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history]
            try:
                response = self.transport.complete(llm_messages, self.tools)
            except Exception as exc:
                reply = f"大模型调用失败：{exc}"
                history.append({"role": "assistant", "content": reply})
                self._persist_turn(
                    session, status="idle", messages=history, pending_proposal=None
                )
                return AgentTurnResponse(
                    session_id=session_id,
                    status="idle",
                    reply=reply,
                    proposal=None,
                    questions=[],
                    tool_trace=trace,
                )

            content = (response.content or "").strip()
            raw_calls = list(response.tool_calls or [])
            if not raw_calls:
                reply = content or "模型未返回可处理的回复，请补充需求后重试。"
                history.append({"role": "assistant", "content": reply})
                self._persist_turn(
                    session, status="idle", messages=history, pending_proposal=None
                )
                return AgentTurnResponse(
                    session_id=session_id,
                    status="idle",
                    reply=reply,
                    proposal=None,
                    questions=[],
                    tool_trace=trace,
                )

            calls: list[_ToolCallTuple] = []
            for index, call in enumerate(raw_calls):
                call_id = call.call_id or f"call_{step}_{index}"
                arguments = call.arguments if isinstance(call.arguments, dict) else {}
                calls.append((call_id, call.name, arguments))
            history.append({
                "role": "assistant",
                "content": content,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(
                                arguments, ensure_ascii=False, default=str
                            ),
                        },
                    }
                    for call_id, name, arguments in calls
                ],
            })

            for index, (call_id, name, arguments) in enumerate(calls):
                if name == "ask_user":
                    outcome = self._execute_tool(name, arguments)
                    if outcome.get("ok"):
                        questions = [str(item) for item in outcome.get("questions", [])]
                        history.append(self._tool_message(call_id, name, outcome))
                        self._append_interrupted(
                            history,
                            calls[index + 1:],
                            "本轮已通过 ask_user 向用户追问并结束",
                        )
                        reply = self._format_ask_user_reply(content, questions)
                        history.append({"role": "assistant", "content": reply})
                        trace.append({
                            "step": step,
                            "name": name,
                            "arguments": arguments,
                            "ok": True,
                            "questions": questions,
                        })
                        self._persist_turn(
                            session,
                            status="idle",
                            messages=history,
                            pending_proposal=None,
                        )
                        return AgentTurnResponse(
                            session_id=session_id,
                            status="idle",
                            reply=reply,
                            proposal=None,
                            questions=questions,
                            tool_trace=trace,
                        )
                    history.append(self._tool_message(call_id, name, outcome))
                    trace.append({
                        "step": step,
                        "name": name,
                        "arguments": arguments,
                        "ok": False,
                        "error": outcome.get("error"),
                    })
                    continue

                if name == "propose_changes":
                    terminal = self._handle_propose_changes(
                        session=session,
                        session_id=session_id,
                        history=history,
                        trace=trace,
                        dry_run_cache=dry_run_cache,
                        calls=calls,
                        call_index=index,
                        step=step,
                        user_message=user_message,
                        arguments=arguments,
                    )
                    if terminal is not None:
                        return terminal
                    continue

                outcome = self._execute_tool(name, arguments)
                ok = bool(outcome.get("ok"))
                if name == "dry_run_solve" and ok:
                    try:
                        report = DryRunReport.model_validate(outcome["report"])
                        raw_mutations = arguments.get("candidate_mutations")
                        if raw_mutations is None:
                            raw_mutations = arguments.get("mutations")
                        parsed = normalize_mutations(
                            raw_mutations if raw_mutations is not None else []
                        )
                        store_dry_run_cache(
                            dry_run_cache,
                            parsed,
                            report,
                            outcome.get("base_run_id"),
                            mutation_fingerprint(parsed),
                        )
                    except (DomainError, KeyError, ValueError):
                        pass
                history.append(self._tool_message(call_id, name, outcome))
                entry: dict[str, Any] = {
                    "step": step,
                    "name": name,
                    "arguments": arguments,
                    "ok": ok,
                }
                if not ok:
                    entry["error"] = outcome.get("error")
                trace.append(entry)

        reply = (
            f"已达到最大推理步数（{self.max_steps} 步），本轮已自动中止，"
            "未生成待审批提案。请补充或简化需求后重试。"
        )
        history.append({"role": "assistant", "content": reply})
        self._persist_turn(
            session,
            status="idle",
            messages=history,
            pending_proposal=None,
        )
        return AgentTurnResponse(
            session_id=session_id,
            status="idle",
            reply=reply,
            proposal=None,
            questions=[],
            tool_trace=trace,
        )

    def approve(self, session_id: SessionId) -> ApprovalResult:
        with self._session_lock(session_id):
            return self._approve_locked(session_id)

    def _approve_locked(self, session_id: SessionId) -> ApprovalResult:
        claim = getattr(self.command_port, "claim_and_apply_proposal", None)
        if callable(claim):
            return self._approve_atomic(session_id, claim)
        return self._approve_legacy(session_id)

    def _approve_atomic(
        self, session_id: SessionId, claim: Any
    ) -> ApprovalResult:
        try:
            result: ProposalClaimResult = claim(session_id)
        except Exception as exc:
            if isinstance(exc, DomainError) and exc.code == "STALE_PROPOSAL":
                raise
            return ApprovalResult(
                session_id=session_id,
                approved=False,
                applied_count=0,
                run_id=None,
                status="waiting_approval",
                summary=f"应用变更失败，提案仍保留待审批：{exc}",
            )
        if not result.claimed or result.proposal is None:
            return ApprovalResult(
                session_id=session_id,
                approved=False,
                applied_count=0,
                run_id=None,
                status=result.status or "idle",
                summary="当前没有待审批的提案。",
            )
        applied_count = int(result.applied_count)
        proposal = result.proposal
        run_id: RunId | None = None
        diff = None
        schedule_error: dict[str, Any] | None = None
        if proposal.auto_run_schedule:
            try:
                record, solve_result = self.command_port.run_schedule(
                    base_run_id=proposal.base_run_id,
                    note=f"agent proposal {proposal.proposal_id}",
                )
            except DomainError as exc:
                schedule_error = exc.to_dict()
                summary = _schedule_failure_summary(applied_count, schedule_error)
            except Exception as exc:
                schedule_error = {"code": "SCHEDULE_FAILED", "detail": str(exc)}
                summary = _schedule_failure_summary(applied_count, schedule_error)
            else:
                run_id = record.run_id
                diff = record.diff or solve_result.diff
                summary = (
                    f"已应用 {applied_count} 项变更，并生成排课版本 "
                    f"{record.run_id}（{record.status}）。"
                )
        else:
            summary = f"已应用 {applied_count} 项变更（未自动重排）。"
        if schedule_error is not None:
            approval_summary = (
                f"审批已完成：已批准并应用 {applied_count} 项变更，"
                "但自动重排失败，当前课表未更新。"
            )
        elif run_id is not None:
            approval_summary = (
                f"审批已完成：已批准并应用 {applied_count} 项变更，"
                "并已生成新的排课版本。"
            )
        else:
            approval_summary = (
                f"审批已完成：已批准并应用 {applied_count} 项变更（未自动重排）。"
            )
        finalize = getattr(self.command_port, "finalize_proposal_approval", None)
        if callable(finalize):
            finalize(
                session_id,
                approved_proposal_id=proposal.proposal_id,
                appended_messages=[
                    {"role": "assistant", "content": approval_summary}
                ],
                updated_at=self._now(),
            )
        else:
            session = self.query_port.get_session(session_id)
            if session is None:
                session = AgentSessionRecord(
                    session_id=session_id,
                    status="idle",
                    messages=[],
                    pending_proposal=None,
                    updated_at=self._now(),
                )
            history = [dict(message) for message in session.messages]
            history.append({"role": "assistant", "content": approval_summary})
            current = session
            if (
                current is not None
                and current.status == "idle"
                and (
                    current.pending_proposal is None
                    or current.pending_proposal.proposal_id == proposal.proposal_id
                )
            ):
                self._persist(
                    session,
                    status="idle",
                    pending_proposal=None,
                    messages=history,
                    guardrail_cursor=len(history),
                )
        return ApprovalResult(
            session_id=session_id,
            approved=True,
            applied_count=applied_count,
            run_id=run_id,
            status="idle",
            summary=summary,
            diff=diff,
            schedule_error=schedule_error,
        )

    def _approve_legacy(self, session_id: SessionId) -> ApprovalResult:
        session = self.query_port.get_session(session_id)
        if (
            session is None
            or session.status != "waiting_approval"
            or session.pending_proposal is None
        ):
            current_status = session.status if session is not None else "idle"
            return ApprovalResult(
                session_id=session_id,
                approved=False,
                applied_count=0,
                run_id=None,
                status=current_status,
                summary="当前没有待审批的提案。",
            )
        proposal = session.pending_proposal
        current_run = self.query_port.get_current_run()
        current_run_id = current_run.run_id if current_run is not None else None
        if current_run_id != proposal.base_run_id:
            raise DomainError(
                "STALE_PROPOSAL",
                "提案已过期：生成时的基准课表版本为 "
                f"{proposal.base_run_id or '无'}，当前版本为 {current_run_id or '无'}；"
                "请拒绝该提案后重新生成。",
                {
                    "proposal_id": proposal.proposal_id,
                    "base_run_id": proposal.base_run_id,
                    "current_run_id": current_run_id,
                },
            )
        try:
            applied_count = int(
                self.command_port.apply_mutations(proposal.mutations)
            )
        except Exception as exc:
            return ApprovalResult(
                session_id=session_id,
                approved=False,
                applied_count=0,
                run_id=None,
                status="waiting_approval",
                summary=f"应用变更失败，提案仍保留待审批：{exc}",
            )

        run_id: RunId | None = None
        diff = None
        schedule_error: dict[str, Any] | None = None
        if proposal.auto_run_schedule:
            try:
                record, solve_result = self.command_port.run_schedule(
                    base_run_id=proposal.base_run_id,
                    note=f"agent proposal {proposal.proposal_id}",
                )
            except DomainError as exc:
                schedule_error = exc.to_dict()
                summary = _schedule_failure_summary(applied_count, schedule_error)
            except Exception as exc:
                schedule_error = {"code": "SCHEDULE_FAILED", "detail": str(exc)}
                summary = _schedule_failure_summary(applied_count, schedule_error)
            else:
                run_id = record.run_id
                diff = record.diff or solve_result.diff
                summary = (
                    f"已应用 {applied_count} 项变更，并生成排课版本 "
                    f"{record.run_id}（{record.status}）。"
                )
        else:
            summary = f"已应用 {applied_count} 项变更（未自动重排）。"
        history = [dict(message) for message in session.messages]
        if schedule_error is not None:
            approval_summary = (
                f"审批已完成：已批准并应用 {applied_count} 项变更，"
                "但自动重排失败，当前课表未更新。"
            )
        elif run_id is not None:
            approval_summary = (
                f"审批已完成：已批准并应用 {applied_count} 项变更，"
                "并已生成新的排课版本。"
            )
        else:
            approval_summary = (
                f"审批已完成：已批准并应用 {applied_count} 项变更（未自动重排）。"
            )
        history.append({"role": "assistant", "content": approval_summary})
        self._persist(
            session,
            status="idle",
            pending_proposal=None,
            messages=history,
            guardrail_cursor=len(history),
        )
        return ApprovalResult(
            session_id=session_id,
            approved=True,
            applied_count=applied_count,
            run_id=run_id,
            status="idle",
            summary=summary,
            diff=diff,
            schedule_error=schedule_error,
        )

    def reject(self, session_id: SessionId, reason: str = "") -> AgentTurnResponse:
        with self._session_lock(session_id):
            return self._reject_locked(session_id, reason)

    def _reject_locked(
        self, session_id: SessionId, reason: str = ""
    ) -> AgentTurnResponse:
        session = self.query_port.get_session(session_id)
        clean_reason = (reason or "").strip()
        if session is None or session.pending_proposal is None:
            status = session.status if session is not None else "idle"
            if status not in ("idle", "waiting_approval", "completed"):
                status = "idle"
            return AgentTurnResponse(
                session_id=session_id,
                status=status,
                reply="当前没有待拒绝的提案。",
                proposal=None,
                questions=[],
                tool_trace=[],
            )
        proposal = session.pending_proposal
        note = f"【已拒绝提案】{proposal.proposal_id}（{proposal.summary}）。"
        note += f"拒绝理由：{clean_reason}" if clean_reason else "拒绝理由：未说明。"
        reply = f"已拒绝提案「{proposal.summary}」"
        if clean_reason:
            reply += f"（理由：{clean_reason}）"
        reply += "，未写入任何变更；如需调整方案请直接说明。"
        reject_op = getattr(self.command_port, "reject_proposal", None)
        if callable(reject_op):
            rejected = reject_op(
                session_id,
                expected_proposal_id=proposal.proposal_id,
                expected_revision=session.revision,
                appended_messages=[
                    {"role": "user", "content": note},
                    {"role": "assistant", "content": reply},
                ],
                updated_at=self._now(),
            )
            if not rejected:
                latest = self.query_port.get_session(session_id)
                current_status = latest.status if latest is not None else "idle"
                return AgentTurnResponse(
                    session_id=session_id,
                    status=current_status,
                    reply="提案状态已变化，未拒绝任何提案。",
                    proposal=latest.pending_proposal if latest is not None else None,
                    questions=[],
                    tool_trace=[],
                )
        else:
            history: _MessageList = [dict(message) for message in session.messages]
            history.append({"role": "user", "content": note})
            history.append({"role": "assistant", "content": reply})
            self._persist(
                session,
                status="idle",
                messages=history,
                pending_proposal=None,
                guardrail_cursor=len(history),
            )
        return AgentTurnResponse(
            session_id=session_id,
            status="idle",
            reply=reply,
            proposal=None,
            questions=[],
            tool_trace=[],
        )

    # ---- Internal helpers ----

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _persist(
        self, session: AgentSessionRecord, **updates: Any
    ) -> AgentSessionRecord:
        updates.setdefault("updated_at", self._now())
        record = session.model_copy(update=updates)
        self.command_port.save_session(record)
        return record

    def _persist_turn(
        self,
        session: AgentSessionRecord,
        *,
        status: Literal["idle", "waiting_approval", "completed"],
        messages: _MessageList,
        pending_proposal: Proposal | None,
    ) -> AgentSessionRecord:
        base_count = len(session.messages)
        appended = [dict(message) for message in messages[base_count:]]
        persist_turn = getattr(self.command_port, "persist_session_turn", None)
        if callable(persist_turn):
            return persist_turn(
                session.session_id,
                status=status,
                appended_messages=appended,
                pending_proposal=pending_proposal,
                guardrail_cursor=session.guardrail_cursor,
                updated_at=self._now(),
            )
        return self._persist(
            session,
            status=status,
            messages=messages,
            pending_proposal=pending_proposal,
        )

    def _execute_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.executor.execute(name, arguments)
        except Exception as exc:
            return {
                "ok": False,
                "error": {
                    "code": "TOOL_EXECUTION_ERROR",
                    "detail": f"工具 {name} 执行异常：{exc}",
                },
            }

    @staticmethod
    def _tool_message(
        call_id: str, name: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": json.dumps(payload, ensure_ascii=False, default=str),
        }

    def _append_interrupted(
        self,
        history: _MessageList,
        remaining_calls: list[_ToolCallTuple] | list[Any],
        reason: str,
    ) -> None:
        for call_id, name, _ in remaining_calls:
            history.append(
                self._tool_message(
                    call_id,
                    name,
                    {
                        "ok": False,
                        "error": {"code": "TURN_INTERRUPTED", "detail": reason},
                    },
                )
            )

    def _handle_propose_changes(
        self,
        *,
        session: AgentSessionRecord,
        session_id: SessionId,
        history: _MessageList,
        trace: list[dict[str, Any]],
        dry_run_cache: dict[str, tuple[DryRunReport, RunId | None]],
        calls: list[_ToolCallTuple],
        call_index: int,
        step: int,
        user_message: str,
        arguments: dict[str, Any],
    ) -> AgentTurnResponse | None:
        call_id, name, _ = calls[call_index]
        try:
            request = self.executor.prepare_proposal(arguments)
        except DomainError as exc:
            error_outcome = {"ok": False, "error": exc.to_dict()}
            history.append(self._tool_message(call_id, name, error_outcome))
            trace.append({
                "step": step,
                "name": name,
                "arguments": arguments,
                "ok": False,
                "error": error_outcome["error"],
            })
            return None

        guard_error = fuzzy_preference_guardrail(
            _conversation_user_messages(
                session.messages, session.guardrail_cursor, user_message
            ),
            request.mutations,
            summary=request.summary,
            existing_rules=list(self.query_port.list_rules()),
        )
        if guard_error is not None:
            guard_outcome = {"ok": False, "error": guard_error.to_dict()}
            history.append(self._tool_message(call_id, name, guard_outcome))
            trace.append({
                "step": step,
                "name": name,
                "arguments": arguments,
                "ok": False,
                "error": guard_outcome["error"],
            })
            return None

        fingerprint = mutation_fingerprint(request.mutations)
        cached = dry_run_cache.get(fingerprint)
        auto_dry_run = forced_dry_run_required(cached)
        if cached is None:
            forced_args = {
                "candidate_mutations": [
                    mutation.model_dump(mode="json") for mutation in request.mutations
                ],
                "allow_partial": True,
            }
            forced_outcome = self._execute_tool("dry_run_solve", forced_args)
            forced_ok = bool(forced_outcome.get("ok"))
            dry_run_entry: dict[str, Any] = {
                "step": step,
                "name": "dry_run_solve",
                "arguments": forced_args,
                "ok": forced_ok,
                "auto": True,
            }
            if not forced_ok:
                dry_run_entry["error"] = forced_outcome.get("error")
            trace.append(dry_run_entry)
            if not forced_ok:
                error_outcome = {
                    "ok": False,
                    "error": forced_outcome.get("error"),
                    "detail": "自动沙箱试算失败，未生成提案；请先修正 mutations。",
                    "auto_dry_run": True,
                }
                history.append(self._tool_message(call_id, name, error_outcome))
                trace.append({
                    "step": step,
                    "name": name,
                    "arguments": arguments,
                    "ok": False,
                    "error": forced_outcome.get("error"),
                })
                return None
            report = DryRunReport.model_validate(forced_outcome["report"])
            base_run_raw = forced_outcome.get("base_run_id")
            base_run_typed: RunId | None = (
                RunId(str(base_run_raw)) if base_run_raw else None
            )
            store_dry_run_cache(
                dry_run_cache,
                request.mutations,
                report,
                base_run_typed,
                fingerprint,
            )
            cached = (report, base_run_typed)

        report, base_run_id = cached
        verifier_feedback = verifier_failure_feedback(report)
        if verifier_feedback is not None:
            verifier_outcome = {**verifier_feedback, "auto_dry_run": auto_dry_run}
            history.append(self._tool_message(call_id, name, verifier_outcome))
            trace.append({
                "step": step,
                "name": name,
                "arguments": arguments,
                "ok": False,
                "error": verifier_outcome["error"],
            })
            return None

        existing_rules = list(self.query_port.list_rules())
        warnings = audit_proposal_warnings(
            request.mutations,
            existing_rules=existing_rules,
            dry_run=report,
            settings=self.query_port.get_settings(),
        )
        proposal = Proposal(
            proposal_id=f"prop_{uuid4().hex[:12]}",
            summary=request.summary,
            mutations=list(request.mutations),
            base_run_id=base_run_id,
            dry_run=report,
            auto_run_schedule=request.auto_run_schedule,
            warnings=warnings,
        )
        proposal_outcome = {
            "ok": True,
            "status": "waiting_approval",
            "proposal_id": proposal.proposal_id,
            "summary": proposal.summary,
            "warnings": proposal.warnings,
        }
        history.append(self._tool_message(call_id, name, proposal_outcome))
        self._append_interrupted(
            history,
            calls[call_index + 1:],
            "本轮已生成待审批提案并中断等待人工审批",
        )
        reply = self._format_proposal_reply(proposal)
        history.append({"role": "assistant", "content": reply})
        trace_entry: dict[str, Any] = {
            "step": step,
            "name": name,
            "arguments": arguments,
            "ok": True,
            "proposal_id": proposal.proposal_id,
            "warnings": warnings,
        }
        if auto_dry_run:
            trace_entry["auto_dry_run"] = True
        trace.append(trace_entry)
        persisted = self._persist_turn(
            session,
            status="waiting_approval",
            messages=history,
            pending_proposal=proposal,
        )
        persisted_proposal = persisted.pending_proposal
        if (
            persisted_proposal is not None
            and persisted_proposal.proposal_id != proposal.proposal_id
        ):
            # Dual-proposal CAS conflict: another runtime already stored a newer
            # pending proposal. Surface that persisted state, never the discarded
            # proposal from this turn.
            trace_entry["superseded_by"] = persisted_proposal.proposal_id
            reply = (
                "检测到已有更新的待审批提案，本次提案未保存。\n"
                + self._format_proposal_reply(persisted_proposal)
            )
            return AgentTurnResponse(
                session_id=session_id,
                status=persisted.status,
                reply=reply,
                proposal=persisted_proposal,
                questions=[],
                tool_trace=trace,
            )
        return AgentTurnResponse(
            session_id=session_id,
            status=persisted.status,
            reply=reply,
            proposal=persisted_proposal or proposal,
            questions=[],
            tool_trace=trace,
        )

    @staticmethod
    def _format_ask_user_reply(content: str, questions: list[str]) -> str:
        numbered = "\n".join(
            f"{index}. {question}" for index, question in enumerate(questions, 1)
        )
        if content and all(question in content for question in questions):
            return content
        if content:
            return f"{content}\n{numbered}"
        return f"需要向您确认以下问题：\n{numbered}"

    @staticmethod
    def _format_proposal_reply(proposal: Proposal) -> str:
        lines = [f"已生成待审批提案：{proposal.summary}"]
        dry_run = proposal.dry_run
        if dry_run is not None:
            lines.append(
                f"沙箱试算：状态 {dry_run.status}，已排 {dry_run.placed_count} 节，"
                f"未排 {len(dry_run.unplaced)} 项，"
                f"独立校验{'通过' if dry_run.verifier_passed else '未通过'}。"
            )
            if dry_run.churn_warning and dry_run.diff is not None:
                lines.append(
                    f"预计移动 {dry_run.diff.moved_count}/{dry_run.diff.total_count} "
                    f"个课时格（{dry_run.diff.moved_ratio * 100:.1f}%）。"
                )
            if dry_run.conflict_rule_ids:
                lines.append("冲突规则：" + "、".join(dry_run.conflict_rule_ids))
        if proposal.warnings:
            lines.append("风险提示：")
            lines.extend(f"- {warning}" for warning in proposal.warnings)
        lines.append("请确认后调用 approve 应用，或调用 reject 拒绝。")
        return "\n".join(lines)
