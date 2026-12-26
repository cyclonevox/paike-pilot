"""Track 2C 离线测试：ReAct 工具循环、HITL 审批中断与代码级防偏护栏。

全部使用 `ScriptedLLMTransport` + 内存 stub ports + 注入 fake HTTP client，
100% 离线，不依赖任何真实 LLM API Key。
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from app.agent import (
    SYSTEM_PROMPT,
    TOOL_DEFINITIONS,
    AgentRuntime,
    LLMClientError,
    OpenAICompatibleTransport,
    ScriptedLLMTransport,
    ToolExecutor,
    apply_mutations_to_snapshot,
)
from app.api.deps import _default_transport
from app.config import load_llm_settings
from app.domain import (
    DEFAULT_CHURN_COUNT_THRESHOLD,
    DEFAULT_CHURN_RATIO_THRESHOLD,
    AgentSessionRecord,
    ClassGroup,
    Course,
    DomainError,
    Event,
    LLMResponse,
    Mutation,
    Placement,
    ResourcePool,
    ScheduleDiff,
    ScheduleRunRecord,
    Settings,
    SlotMove,
    SolveResult,
    SolveStats,
    Teacher,
    UnplacedItem,
    VerifyReport,
    Violation,
    parse_rule,
)


class StubSolver:
    """SolverPort stub：默认贪心排格，可注入固定结果/冲突核。"""

    def __init__(self) -> None:
        self.solve_calls: list[dict[str, Any]] = []
        self.diagnose_calls: list[dict[str, Any]] = []
        self.compute_diff_calls = 0
        self.force_result: SolveResult | None = None
        self.solve_handler: Callable[..., SolveResult] | None = None
        self.diagnose_rule_ids: list[str] = []
        self.slot_offset = 0

    def solve(
        self,
        events: list[Event],
        rules: list[Any],
        settings: Settings,
        *,
        allow_partial: bool = True,
        base_placements: list[Placement] | None = None,
        base_soft_penalty: int | None = None,
        perturbation_weight: int = 50,
        time_limit_sec: float = 30.0,
        num_workers: int = 8,
        seed: int = 42,
        custom_rules: list[Any] | None = None,
    ) -> SolveResult:
        self.solve_calls.append({
            "events": list(events),
            "rules": list(rules),
            "settings": settings,
            "allow_partial": allow_partial,
            "base_placements": list(base_placements) if base_placements is not None else None,
            "base_soft_penalty": base_soft_penalty,
            "custom_rules": custom_rules,
        })
        if self.solve_handler is not None:
            return self.solve_handler(
                events=list(events),
                rules=list(rules),
                settings=settings,
                base_placements=base_placements,
            )
        if self.force_result is not None:
            return self.force_result
        placements: list[Placement] = []
        unplaced: list[UnplacedItem] = []
        slots = [
            (day, period)
            for day in settings.all_days
            for period in settings.all_periods
        ]
        cursor = self.slot_offset
        for event in events:
            count = event.weekly_count
            if count > len(slots):
                unplaced.append(UnplacedItem(
                    event_id=event.id,
                    missing=count - len(slots),
                    reason="时段不足",
                ))
                count = len(slots)
            for meeting_index in range(count):
                day, period = slots[(cursor + meeting_index) % len(slots)]
                placements.append(placement_for(
                    event, day, period, meeting_index=meeting_index
                ))
            cursor += count
        status = "PARTIAL" if unplaced else "OPTIMAL"
        return SolveResult(
            status=status,
            placements=placements,
            unplaced=unplaced,
            soft_penalties=[],
            total_soft_penalty=0,
            stats=SolveStats(status=status, wall_time_sec=0.01),
            conflict_rule_ids=[],
        )

    def diagnose_conflicts(
        self,
        events: list[Event],
        rules: list[Any],
        settings: Settings,
        *,
        time_limit_sec: float = 15.0,
    ) -> tuple[list[str], SolveStats]:
        self.diagnose_calls.append({
            "events": list(events),
            "rules": list(rules),
            "settings": settings,
        })
        return list(self.diagnose_rule_ids), SolveStats(
            status="INFEASIBLE", wall_time_sec=0.01
        )

    def compute_diff(
        self,
        base_placements: list[Placement],
        new_placements: list[Placement],
        *,
        base_soft_penalty: int = 0,
        new_soft_penalty: int = 0,
        churn_ratio_threshold: float = DEFAULT_CHURN_RATIO_THRESHOLD,
        churn_count_threshold: int = DEFAULT_CHURN_COUNT_THRESHOLD,
    ) -> ScheduleDiff:
        self.compute_diff_calls += 1
        base_keys = {(item.event_id, item.day, item.period) for item in base_placements}
        new_keys = {(item.event_id, item.day, item.period) for item in new_placements}
        removed = base_keys - new_keys
        added = new_keys - base_keys
        changes: list[SlotMove] = []
        event_ids = sorted(
            {item.event_id for item in [*base_placements, *new_placements]}
        )
        for event_id in event_ids:
            removed_slots = tuple(sorted(
                (day, period)
                for (eid, day, period) in removed
                if eid == event_id
            ))
            added_slots = tuple(sorted(
                (day, period)
                for (eid, day, period) in added
                if eid == event_id
            ))
            if not removed_slots and not added_slots:
                continue
            sample = next(
                (item for item in new_placements if item.event_id == event_id),
                None,
            ) or next(
                (item for item in base_placements if item.event_id == event_id),
                None,
            )
            changes.append(SlotMove(
                event_id=event_id,
                course_name=sample.course_name if sample else "",
                class_ids=sample.class_ids if sample else (),
                teacher_ids=sample.teacher_ids if sample else (),
                removed_slots=removed_slots,
                added_slots=added_slots,
            ))
        total_count = len(base_placements)
        moved_count = len(removed)
        moved_ratio = moved_count / total_count if total_count else 0.0
        churn_warning = moved_count >= churn_count_threshold or (
            moved_count > 0 and moved_ratio > churn_ratio_threshold
        )
        return ScheduleDiff(
            moved_count=moved_count,
            total_count=total_count,
            moved_ratio=moved_ratio,
            affected_class_ids=tuple(sorted({
                cid for change in changes for cid in change.class_ids
            })),
            affected_teacher_ids=tuple(sorted({
                tid for change in changes for tid in change.teacher_ids
            })),
            soft_penalty_delta=new_soft_penalty - base_soft_penalty,
            churn_warning=churn_warning,
            changes=tuple(changes),
        )


class StubVerifier:
    """VerifierPort stub：可配置固定违例或按规则内容生成违例。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.violations: list[Violation] = []
        self.violation_fn: Callable[..., list[Violation]] | None = None

    def verify_schedule(
        self,
        events: list[Event],
        rules: list[Any],
        placements: list[Placement],
        unplaced: list[UnplacedItem],
        settings: Settings,
        *,
        custom_rules: list[Any] | None = None,
    ) -> VerifyReport:
        self.calls.append({
            "events": list(events),
            "rules": list(rules),
            "placements": list(placements),
            "unplaced": list(unplaced),
            "settings": settings,
            "custom_rules": custom_rules,
        })
        if self.violation_fn is not None:
            violations = list(self.violation_fn(
                events=list(events),
                rules=list(rules),
                placements=list(placements),
                unplaced=list(unplaced),
                settings=settings,
            ))
        else:
            violations = list(self.violations)
        return VerifyReport(
            violations=violations,
            warnings=[],
            recomputed_soft_penalty=0,
            checked_rules=len(rules),
        )


class MemoryPorts:
    """内存 CommandPort + QueryPort stub，记录所有写操作调用。"""

    def __init__(self) -> None:
        self.settings = Settings()
        self.teachers: dict[str, Teacher] = {}
        self.classes: dict[str, ClassGroup] = {}
        self.courses: dict[str, Course] = {}
        self.resource_pools: dict[str, ResourcePool] = {}
        self.events: dict[str, Event] = {}
        self.rules: dict[str, Any] = {}
        self.runs: list[ScheduleRunRecord] = []
        self.schedules: dict[str, tuple[list[Placement], list[UnplacedItem]]] = {}
        self.sessions: dict[str, AgentSessionRecord] = {}
        self.apply_calls: list[list[Mutation]] = []
        self.run_calls: list[dict[str, Any]] = []
        self.saved_sessions: list[AgentSessionRecord] = []
        self.run_error: Exception | None = None
        self._run_counter = 0

    def seed_basic(self) -> None:
        self.teachers = {
            "t_zhang": Teacher(id="t_zhang", name="张建国", note="数学组"),
            "t_li": Teacher(id="t_li", name="李华", note="体育组"),
            "t_wang": Teacher(id="t_wang", name="王芳", note="语文组"),
        }
        self.classes = {
            "cl_7_1": ClassGroup(id="cl_7_1", name="七年级1班", grade="七年级"),
            "cl_8_1": ClassGroup(id="cl_8_1", name="八年级1班", grade="八年级"),
        }
        self.courses = {
            "co_7_math": Course(id="co_7_math", name="数学", grade="七年级"),
            "co_7_pe": Course(id="co_7_pe", name="体育", grade="七年级"),
            "co_8_math": Course(id="co_8_math", name="数学", grade="八年级"),
        }
        self.resource_pools = {
            "playground": ResourcePool(id="playground", name="操场", capacity=3),
        }
        self.events = {
            "ev_7_math": Event(
                id="ev_7_math",
                course_id="co_7_math",
                course_name="七年级·数学",
                course_short="数学",
                grade="七年级",
                class_ids=("cl_7_1",),
                teacher_ids=("t_zhang",),
                weekly_count=2,
            ),
            "ev_7_pe": Event(
                id="ev_7_pe",
                course_id="co_7_pe",
                course_name="七年级·体育",
                course_short="体育",
                grade="七年级",
                class_ids=("cl_7_1",),
                teacher_ids=("t_li",),
                weekly_count=2,
            ),
            "ev_8_math": Event(
                id="ev_8_math",
                course_id="co_8_math",
                course_name="八年级·数学",
                course_short="数学",
                grade="八年级",
                class_ids=("cl_8_1",),
                teacher_ids=("t_wang",),
                weekly_count=2,
            ),
        }

    # ---- QueryPort ----

    def get_settings(self) -> Settings:
        return self.settings

    def list_teachers(self, *, name: str | None = None) -> list[Teacher]:
        items = list(self.teachers.values())
        if name is not None:
            items = [item for item in items if item.name == name]
        return items

    def list_classes(self, *, grade: str | None = None) -> list[ClassGroup]:
        items = list(self.classes.values())
        if grade is not None:
            items = [item for item in items if item.grade == grade]
        return items

    def list_courses(self, *, grade: str | None = None) -> list[Course]:
        items = list(self.courses.values())
        if grade is not None:
            items = [item for item in items if item.grade == grade]
        return items

    def list_resource_pools(self) -> list[ResourcePool]:
        return list(self.resource_pools.values())

    def list_events(
        self,
        *,
        grade: str | None = None,
        class_id: str | None = None,
        teacher_id: str | None = None,
        course_short: str | None = None,
    ) -> list[Event]:
        items = list(self.events.values())
        if grade is not None:
            items = [item for item in items if item.grade == grade]
        if class_id is not None:
            items = [item for item in items if class_id in item.class_ids]
        if teacher_id is not None:
            items = [item for item in items if teacher_id in item.teacher_ids]
        if course_short is not None:
            items = [item for item in items if item.course_short == course_short]
        return items

    def list_rules(
        self,
        *,
        enabled: bool | None = None,
        source: str | None = None,
        kind: str | None = None,
    ) -> list[Any]:
        items = list(self.rules.values())
        if enabled is not None:
            items = [item for item in items if item.enabled == enabled]
        if source is not None:
            items = [item for item in items if item.source == source]
        if kind is not None:
            items = [item for item in items if item.kind == kind]
        return items

    def get_current_run(self) -> ScheduleRunRecord | None:
        for run in reversed(self.runs):
            if run.is_current:
                return run
        return None

    def list_runs(self) -> list[ScheduleRunRecord]:
        return list(self.runs)

    def get_schedule(
        self,
        *,
        run_id: str | None = None,
        class_id: str | None = None,
        teacher_id: str | None = None,
    ) -> tuple[ScheduleRunRecord | None, list[Placement], list[UnplacedItem]]:
        if run_id is None:
            record = self.get_current_run()
        else:
            record = next((run for run in self.runs if run.run_id == run_id), None)
        if record is None:
            return None, [], []
        placements, unplaced = self.schedules.get(record.run_id, ([], []))
        filtered_placements = list(placements)
        if class_id is not None:
            filtered_placements = [
                item for item in filtered_placements if class_id in item.class_ids
            ]
        if teacher_id is not None:
            filtered_placements = [
                item for item in filtered_placements if teacher_id in item.teacher_ids
            ]
        filtered_unplaced = list(unplaced)
        if class_id is not None or teacher_id is not None:
            def matches(item: UnplacedItem) -> bool:
                event = self.events.get(item.event_id)
                if event is None:
                    return True
                if class_id is not None and class_id not in event.class_ids:
                    return False
                if teacher_id is not None and teacher_id not in event.teacher_ids:
                    return False
                return True

            filtered_unplaced = [
                item for item in filtered_unplaced if matches(item)
            ]
        return record, filtered_placements, filtered_unplaced

    def get_session(self, session_id: str) -> AgentSessionRecord | None:
        return self.sessions.get(session_id)

    # ---- CommandPort ----

    def update_settings(self, settings: Settings) -> Settings:
        self.settings = settings
        return settings

    def upsert_teacher(self, teacher: Teacher) -> Teacher:
        self.teachers[teacher.id] = teacher
        return teacher

    def delete_teacher(self, teacher_id: str) -> None:
        self.teachers.pop(teacher_id, None)

    def upsert_class(self, cls: ClassGroup) -> ClassGroup:
        self.classes[cls.id] = cls
        return cls

    def delete_class(self, class_id: str) -> None:
        self.classes.pop(class_id, None)

    def upsert_course(self, course: Course) -> Course:
        self.courses[course.id] = course
        return course

    def delete_course(self, course_id: str) -> None:
        self.courses.pop(course_id, None)

    def upsert_resource_pool(self, pool: ResourcePool) -> ResourcePool:
        self.resource_pools[pool.id] = pool
        return pool

    def delete_resource_pool(self, pool_id: str) -> None:
        self.resource_pools.pop(pool_id, None)

    def upsert_event(self, event: Event) -> Event:
        self.events[event.id] = event
        return event

    def delete_event(self, event_id: str) -> None:
        self.events.pop(event_id, None)

    def upsert_rule(self, rule: Any) -> Any:
        self.rules[rule.id] = rule
        return rule

    def toggle_rule(self, rule_id: str, *, enabled: bool) -> Any:
        rule = self.rules[rule_id].model_copy(update={"enabled": enabled})
        self.rules[rule_id] = rule
        return rule

    def delete_rule(self, rule_id: str) -> None:
        self.rules.pop(rule_id, None)

    def apply_default_presets(self) -> list[Any]:
        presets = []
        for rule in self.rules.values():
            if rule.source == "preset":
                presets.append(rule)
        return presets

    def apply_mutations(self, mutations: list[Mutation]) -> int:
        self.apply_calls.append(list(mutations))
        state = apply_mutations_to_snapshot(
            settings=self.settings,
            teachers=list(self.teachers.values()),
            classes=list(self.classes.values()),
            courses=list(self.courses.values()),
            resource_pools=list(self.resource_pools.values()),
            events=list(self.events.values()),
            rules=list(self.rules.values()),
            mutations=mutations,
        )
        self.settings = state.settings
        self.teachers = {item.id: item for item in state.teachers}
        self.classes = {item.id: item for item in state.classes}
        self.courses = {item.id: item for item in state.courses}
        self.resource_pools = {item.id: item for item in state.resource_pools}
        self.events = {item.id: item for item in state.events}
        self.rules = {item.id: item for item in state.rules}
        return len(mutations)

    def run_schedule(
        self,
        *,
        base_run_id: str | None = None,
        allow_partial: bool = True,
        perturbation_weight: int = 50,
        seed: int = 42,
        note: str | None = None,
    ) -> tuple[ScheduleRunRecord, SolveResult]:
        self.run_calls.append({
            "base_run_id": base_run_id,
            "allow_partial": allow_partial,
            "perturbation_weight": perturbation_weight,
            "seed": seed,
            "note": note,
        })
        if self.run_error is not None:
            raise self.run_error
        self._run_counter += 1
        run_id = f"run_{self._run_counter}"
        placements: list[Placement] = []
        slots = [
            (day, period)
            for day in self.settings.all_days
            for period in self.settings.all_periods
        ]
        cursor = 0
        for event in self.events.values():
            for meeting_index in range(event.weekly_count):
                day, period = slots[cursor % len(slots)]
                cursor += 1
                placements.append(placement_for(
                    event, day, period, meeting_index=meeting_index
                ))
        diff = ScheduleDiff(
            moved_count=0,
            total_count=len(placements),
            moved_ratio=0.0,
            churn_warning=False,
        )
        record = ScheduleRunRecord(
            run_id=run_id,
            base_run_id=base_run_id,
            status="OPTIMAL",
            placed=len(placements),
            unplaced_count=0,
            soft_penalty=0,
            diff=diff,
            seed=seed,
            note=note,
            is_current=True,
            created_at="2026-01-01T00:00:00Z",
        )
        self.runs = [
            run.model_copy(update={"is_current": False}) for run in self.runs
        ]
        self.runs.append(record)
        self.schedules[run_id] = (placements, [])
        result = SolveResult(
            status="OPTIMAL",
            placements=placements,
            unplaced=[],
            soft_penalties=[],
            total_soft_penalty=0,
            stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
            conflict_rule_ids=[],
            diff=diff,
        )
        return record, result

    def revert_schedule(self, run_id: str) -> ScheduleRunRecord:
        target = next(run for run in self.runs if run.run_id == run_id)
        self.runs = [
            run.model_copy(update={"is_current": run.run_id == run_id})
            for run in self.runs
        ]
        return target

    def reset_all(self, *, confirm: bool = False) -> None:
        if confirm:
            self.teachers.clear()
            self.classes.clear()
            self.courses.clear()
            self.resource_pools.clear()
            self.events.clear()
            self.rules.clear()

    def save_session(self, session: AgentSessionRecord) -> AgentSessionRecord:
        self.sessions[session.session_id] = session
        self.saved_sessions.append(session)
        return session


def placement_for(
    event: Event,
    day: int,
    period: int,
    *,
    meeting_index: int = 0,
) -> Placement:
    return Placement(
        event_id=event.id,
        course_id=event.course_id,
        course_name=event.course_name,
        course_short=event.course_short,
        grade=event.grade,
        class_ids=event.class_ids,
        teacher_ids=event.teacher_ids,
        day=day,
        period=period,
        meeting_index=meeting_index,
        duration=1,
    )


def availability_rule_payload(
    rule_id: str,
    *,
    hard: bool = False,
    weight: int = 8,
    enabled: bool = True,
    source: str = "agent",
    note: str = "软偏好：数学尽量避开周五最后两节",
) -> dict[str, Any]:
    return {
        "id": rule_id,
        "kind": "availability",
        "hard": hard,
        "weight": weight,
        "enabled": enabled,
        "source": source,
        "note": note,
        "selector": {"course_shorts": ["数学"]},
        "slots": {"days": [5], "periods": [7, 8]},
    }


def upsert_rule_mutation(
    rule_id: str,
    *,
    hard: bool = False,
    summary: str = "新增规则",
    **kwargs: Any,
) -> dict[str, Any]:
    return {
        "op": "upsert_rule",
        "payload": availability_rule_payload(rule_id, hard=hard, **kwargs),
        "summary": summary,
    }


def seed_run(
    ports: MemoryPorts,
    run_id: str,
    placements: list[Placement],
    *,
    unplaced: list[UnplacedItem] | None = None,
    soft_penalty: int = 0,
) -> ScheduleRunRecord:
    unplaced_items = list(unplaced or [])
    record = ScheduleRunRecord(
        run_id=run_id,
        base_run_id=None,
        status="PARTIAL" if unplaced_items else "OPTIMAL",
        placed=len(placements),
        unplaced_count=len(unplaced_items),
        soft_penalty=soft_penalty,
        diff=None,
        seed=42,
        note=None,
        is_current=True,
        created_at="2026-01-01T00:00:00Z",
    )
    ports.runs = [
        run.model_copy(update={"is_current": False}) for run in ports.runs
    ]
    ports.runs.append(record)
    ports.schedules[run_id] = (list(placements), unplaced_items)
    return record


def make_runtime(
    ports: MemoryPorts,
    script: list[Any],
    *,
    solver: StubSolver | None = None,
    verifier: StubVerifier | None = None,
    max_steps: int = 8,
) -> tuple[AgentRuntime, ScriptedLLMTransport, StubSolver, StubVerifier]:
    solver = solver or StubSolver()
    verifier = verifier or StubVerifier()
    transport = ScriptedLLMTransport(script)
    runtime = AgentRuntime(
        ports,
        ports,
        solver,
        verifier,
        transport,
        max_steps=max_steps,
    )
    return runtime, transport, solver, verifier


# ---- 1. 完整闭环与 HITL 审批 ----


def test_full_loop_query_dry_run_propose_then_approve():
    ports = MemoryPorts()
    ports.seed_basic()
    mutation = upsert_rule_mutation("r_new_soft", hard=False)
    mutations = [mutation]
    script = [
        {
            "tool": "query_roster",
            "arguments": {"entity": "teachers", "filters": {"name": "张"}},
        },
        {"tool": "query_rules", "arguments": {"filters": {"hard": True}}},
        {"tool": "dry_run_solve", "arguments": {"candidate_mutations": mutations}},
        {
            "tool": "propose_changes",
            "arguments": {
                "summary": "新增软偏好规则：数学尽量避开周五最后两节",
                "mutations": mutations,
                "auto_run_schedule": True,
            },
        },
    ]
    runtime, transport, solver, verifier = make_runtime(ports, script)
    response = runtime.handle_message("sess_full", "数学尽量别排周五最后两节")

    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    assert proposal.summary == "新增软偏好规则：数学尽量避开周五最后两节"
    assert proposal.dry_run is not None
    assert proposal.dry_run.feasible is True
    assert proposal.dry_run.status == "OPTIMAL"
    assert proposal.dry_run.placed_count == 6
    assert proposal.dry_run.unplaced == []
    assert proposal.dry_run.verifier_passed is True
    assert proposal.dry_run.verifier_violations == []
    assert proposal.warnings == []
    assert proposal.auto_run_schedule is True
    assert proposal.base_run_id is None
    assert [entry["name"] for entry in response.tool_trace] == [
        "query_roster",
        "query_rules",
        "dry_run_solve",
        "propose_changes",
    ]
    assert len(solver.solve_calls) == 1
    assert solver.diagnose_calls == []
    assert len(verifier.calls) == 1

    # 沙箱与提案阶段绝不写库
    assert ports.apply_calls == []
    assert ports.run_calls == []
    assert "r_new_soft" not in ports.rules
    assert ports.get_current_run() is None

    saved = ports.sessions["sess_full"]
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal is not None
    assert saved.pending_proposal.proposal_id == proposal.proposal_id
    assert saved.updated_at != ""

    # 只读查询结果已回传给模型
    second_call_tools = [
        message for message in transport.calls[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert second_call_tools
    roster_content = json.loads(second_call_tools[-1]["content"])
    assert roster_content["count"] == 1
    assert roster_content["items"][0]["id"] == "t_zhang"

    # 审批后原子落库并自动重排
    result = runtime.approve("sess_full")
    assert result.approved is True
    assert result.applied_count == 1
    assert result.run_id == "run_1"
    assert result.status == "idle"
    assert result.diff is not None
    assert len(ports.apply_calls) == 1
    assert ports.apply_calls[0] == proposal.mutations
    assert ports.run_calls[0]["base_run_id"] is None
    assert "r_new_soft" in ports.rules
    assert ports.rules["r_new_soft"].hard is False
    assert ports.rules["r_new_soft"].weight == 8
    final_session = ports.sessions["sess_full"]
    assert final_session.status == "idle"
    assert final_session.pending_proposal is None
    assert ports.get_current_run() is not None
    assert ports.get_current_run().run_id == "run_1"

    again = runtime.approve("sess_full")
    assert again.approved is False
    assert again.summary == "当前没有待审批的提案。"


def test_approve_without_auto_run_skips_reschedule():
    ports = MemoryPorts()
    ports.seed_basic()
    mutation = upsert_rule_mutation("r_only_rule", hard=False)
    script = [{
        "tool": "propose_changes",
        "arguments": {
            "summary": "只改规则不重排",
            "mutations": [mutation],
            "auto_run_schedule": False,
        },
    }]
    runtime, _, solver, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_no_run", "加一条软规则")
    assert response.status == "waiting_approval"
    assert response.proposal is not None
    assert response.proposal.auto_run_schedule is False

    result = runtime.approve("sess_no_run")
    assert result.approved is True
    assert result.applied_count == 1
    assert result.run_id is None
    assert result.status == "idle"
    assert ports.run_calls == []
    assert "r_only_rule" in ports.rules
    assert ports.sessions["sess_no_run"].status == "idle"
    assert ports.sessions["sess_no_run"].pending_proposal is None
    assert len(solver.solve_calls) == 1


def test_approve_rejects_stale_proposal_before_applying_mutations():
    ports = MemoryPorts()
    ports.seed_basic()
    math_event = ports.events["ev_7_math"]
    seed_run(ports, "run_base", [placement_for(math_event, 1, 1, meeting_index=0)])
    mutation = upsert_rule_mutation("r_stale_rule", hard=False)
    script = [{
        "tool": "propose_changes",
        "arguments": {"summary": "基于旧版本重排", "mutations": [mutation]},
    }]
    runtime, _, _, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_stale", "帮我加条软规则")
    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None and proposal.base_run_id == "run_base"

    seed_run(ports, "run_other", [placement_for(math_event, 2, 2, meeting_index=0)])
    with pytest.raises(DomainError) as exc:
        runtime.approve("sess_stale")

    assert exc.value.code == "STALE_PROPOSAL"
    assert exc.value.details == {
        "proposal_id": proposal.proposal_id,
        "base_run_id": "run_base",
        "current_run_id": "run_other",
    }
    assert ports.apply_calls == []
    assert ports.run_calls == []
    assert "r_stale_rule" not in ports.rules
    saved = ports.sessions["sess_stale"]
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal == proposal


def test_approve_reports_schedule_failure_after_mutations_applied():
    ports = MemoryPorts()
    ports.seed_basic()
    ports.run_error = DomainError(
        "SCHEDULE_INFEASIBLE",
        "当前约束条件下无可行排课方案",
        {"conflict_rule_ids": ["r_hard_conflict"]},
    )
    mutation = upsert_rule_mutation("r_applied_but_no_run", hard=False)
    script = [{
        "tool": "propose_changes",
        "arguments": {"summary": "应用后重排失败", "mutations": [mutation]},
    }]
    runtime, _, _, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_schedule_fail", "加条软规则并重排")
    assert response.status == "waiting_approval"

    result = runtime.approve("sess_schedule_fail")

    assert result.approved is True
    assert result.applied_count == 1
    assert result.run_id is None
    assert result.status == "idle"
    assert result.diff is None
    assert result.schedule_error is not None
    assert result.schedule_error["code"] == "SCHEDULE_INFEASIBLE"
    assert result.schedule_error["details"]["conflict_rule_ids"] == ["r_hard_conflict"]
    assert "已应用 1 项变更" in result.summary
    assert "自动重排失败" in result.summary
    assert "人工诊断" in result.summary
    assert "r_applied_but_no_run" in ports.rules
    assert len(ports.apply_calls) == 1
    assert len(ports.run_calls) == 1
    saved = ports.sessions["sess_schedule_fail"]
    assert saved.status == "idle"
    assert saved.pending_proposal is None


def test_approve_marks_stale_when_current_run_appears_after_proposal():
    ports = MemoryPorts()
    ports.seed_basic()
    mutation = upsert_rule_mutation("r_no_base", hard=False)
    runtime, _, _, _ = make_runtime(ports, [{
        "tool": "propose_changes",
        "arguments": {"summary": "无基准版本时提案", "mutations": [mutation]},
    }])
    response = runtime.handle_message("sess_stale_none", "加条软规则")
    assert response.proposal is not None
    assert response.proposal.base_run_id is None

    seed_run(
        ports,
        "run_new_current",
        [placement_for(ports.events["ev_7_math"], 1, 1, meeting_index=0)],
    )
    with pytest.raises(DomainError) as exc:
        runtime.approve("sess_stale_none")

    assert exc.value.code == "STALE_PROPOSAL"
    assert exc.value.details["base_run_id"] is None
    assert exc.value.details["current_run_id"] == "run_new_current"
    assert ports.apply_calls == []
    assert "r_no_base" not in ports.rules


# ---- 2. 裸奔拦截与 dry_run 复用 ----


def test_propose_without_dry_run_forces_sandbox():
    ports = MemoryPorts()
    ports.seed_basic()
    mutation = upsert_rule_mutation("r_forced", hard=False)
    script = [{
        "tool": "propose_changes",
        "arguments": {"summary": "跳过试算直接提案", "mutations": [mutation]},
    }]
    runtime, _, solver, verifier = make_runtime(ports, script)
    response = runtime.handle_message("sess_force", "直接帮我加一条软规则")

    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    assert proposal.dry_run is not None
    assert proposal.dry_run.feasible is True
    assert proposal.dry_run.verifier_passed is True
    assert len(solver.solve_calls) == 1
    assert len(verifier.calls) == 1
    assert [entry["name"] for entry in response.tool_trace] == [
        "dry_run_solve",
        "propose_changes",
    ]
    assert response.tool_trace[0]["auto"] is True
    assert response.tool_trace[1]["auto_dry_run"] is True
    assert ports.apply_calls == []
    assert "r_forced" not in ports.rules
    saved = ports.sessions["sess_force"]
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal is not None
    assert saved.pending_proposal.dry_run is not None


def test_existing_matching_dry_run_is_reused_and_mismatch_forces_rerun():
    mutation_a = upsert_rule_mutation("r_a", hard=False)
    mutation_b = upsert_rule_mutation("r_b", hard=False)

    ports = MemoryPorts()
    ports.seed_basic()
    script = [
        {"tool": "dry_run_solve", "arguments": {"candidate_mutations": [mutation_a]}},
        {
            "tool": "propose_changes",
            "arguments": {"summary": "方案 A", "mutations": [mutation_a]},
        },
    ]
    runtime, _, solver, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_cache", "加规则 A")
    assert response.status == "waiting_approval"
    assert len(solver.solve_calls) == 1
    assert not any(entry.get("auto") for entry in response.tool_trace)
    assert [entry["name"] for entry in response.tool_trace] == [
        "dry_run_solve",
        "propose_changes",
    ]

    ports2 = MemoryPorts()
    ports2.seed_basic()
    script2 = [
        {"tool": "dry_run_solve", "arguments": {"candidate_mutations": [mutation_a]}},
        {
            "tool": "propose_changes",
            "arguments": {"summary": "方案 B", "mutations": [mutation_b]},
        },
    ]
    runtime2, _, solver2, _ = make_runtime(ports2, script2)
    response2 = runtime2.handle_message("sess_mismatch", "改成加规则 B")
    assert response2.status == "waiting_approval"
    assert len(solver2.solve_calls) == 2
    assert [entry["name"] for entry in response2.tool_trace] == [
        "dry_run_solve",
        "dry_run_solve",
        "propose_changes",
    ]
    assert response2.tool_trace[1]["auto"] is True
    assert response2.tool_trace[2]["auto_dry_run"] is True


# ---- 3. 代码级防偏护栏 ----


def test_churn_warning_injected_and_current_run_used_as_base():
    ports = MemoryPorts()
    ports.seed_basic()
    math_event = ports.events["ev_7_math"]
    base_placements = [
        placement_for(math_event, 1, 1, meeting_index=0),
        placement_for(math_event, 1, 2, meeting_index=1),
    ]
    seed_run(ports, "run_base", base_placements)
    solver = StubSolver()
    solver.slot_offset = 4  # 新方案全部移动到其它时段，制造高扰动
    mutation = upsert_rule_mutation("r_churn_soft", hard=False)
    script = [{
        "tool": "propose_changes",
        "arguments": {"summary": "重排并新增软规则", "mutations": [mutation]},
    }]
    runtime, _, _, _ = make_runtime(ports, script, solver=solver)
    response = runtime.handle_message("sess_churn", "帮我整体重排一下")

    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    assert proposal.base_run_id == "run_base"
    assert proposal.dry_run is not None
    assert proposal.dry_run.churn_warning is True
    assert proposal.dry_run.diff is not None
    assert proposal.dry_run.diff.moved_count == 2
    assert proposal.dry_run.diff.total_count == 2
    assert proposal.dry_run.diff.moved_ratio == 1.0
    assert solver.solve_calls[0]["base_placements"] == base_placements
    assert solver.solve_calls[0]["base_soft_penalty"] == 0
    assert solver.compute_diff_calls == 1
    assert any(
        "高扰动预警" in warning and "2/2" in warning
        for warning in proposal.warnings
    )
    assert any("100.0%" in warning for warning in proposal.warnings)

    result = runtime.approve("sess_churn")
    assert result.approved is True
    assert ports.run_calls[0]["base_run_id"] == "run_base"


def test_hard_rule_delete_and_disable_warnings_injected():
    ports = MemoryPorts()
    ports.seed_basic()
    ports.rules["r_hard_existing"] = parse_rule(availability_rule_payload(
        "r_hard_existing",
        hard=True,
        weight=100,
        note="数学不得排在周五最后两节",
    ))
    ports.rules["r_soft_existing"] = parse_rule(availability_rule_payload(
        "r_soft_existing",
        hard=False,
        weight=5,
        note="数学尽量上午",
        source="preset",
    ))
    mutations = [
        {
            "op": "delete_rule",
            "payload": {"rule_id": "r_hard_existing"},
            "summary": "删除硬规则",
        },
        {
            "op": "toggle_rule",
            "payload": {"rule_id": "r_soft_existing", "enabled": False},
            "summary": "停用软规则",
        },
    ]
    script = [
        {"tool": "dry_run_solve", "arguments": {"candidate_mutations": mutations}},
        {
            "tool": "propose_changes",
            "arguments": {"summary": "删除硬规则并停用软规则", "mutations": mutations},
        },
    ]
    runtime, _, _, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_hard", "把那条硬规则删掉")

    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    hard_warnings = [
        warning for warning in proposal.warnings
        if "提案将修改/移除已有硬约束" in warning
    ]
    assert len(hard_warnings) == 1
    assert "r_hard_existing" in hard_warnings[0]
    assert "删除" in hard_warnings[0]
    assert "r_soft_existing" not in hard_warnings[0]

    # 审批前数据库未变（仅沙箱内存应用）
    assert "r_hard_existing" in ports.rules
    assert ports.rules["r_hard_existing"].enabled is True
    assert ports.rules["r_soft_existing"].enabled is True
    assert ports.apply_calls == []

    result = runtime.approve("sess_hard")
    assert result.approved is True
    assert result.applied_count == 2
    assert "r_hard_existing" not in ports.rules
    assert ports.rules["r_soft_existing"].enabled is False


@pytest.mark.parametrize(
    ("mutation", "expected_action"),
    [
        (
            {
                "op": "toggle_rule",
                "payload": {"rule_id": "r_hard_existing", "enabled": False},
                "summary": "停用硬规则",
            },
            "停用",
        ),
        (
            {
                "op": "upsert_rule",
                "payload": availability_rule_payload(
                    "r_hard_existing",
                    hard=False,
                    weight=1,
                    note="数学不得排在周五最后两节",
                ),
                "summary": "把硬规则降级为软规则",
            },
            "降级为软约束",
        ),
    ],
)
def test_disable_or_soften_hard_rule_warns(mutation: dict[str, Any], expected_action: str):
    ports = MemoryPorts()
    ports.seed_basic()
    ports.rules["r_hard_existing"] = parse_rule(availability_rule_payload(
        "r_hard_existing",
        hard=True,
        weight=100,
        note="数学不得排在周五最后两节",
    ))
    script = [{
        "tool": "propose_changes",
        "arguments": {"summary": "调整已有硬规则", "mutations": [mutation]},
    }]
    runtime, _, _, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_soften", "改一下硬规则")
    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    hard_warnings = [
        warning for warning in proposal.warnings
        if "提案将修改/移除已有硬约束" in warning
    ]
    assert len(hard_warnings) == 1
    assert "r_hard_existing" in hard_warnings[0]
    assert expected_action in hard_warnings[0]


@pytest.mark.parametrize("status,missing", [("INFEASIBLE", 0), ("PARTIAL", 1)])
def test_infeasible_or_unplaced_triggers_diagnose_and_surfaces_conflicts(
    status: str,
    missing: int,
):
    ports = MemoryPorts()
    ports.seed_basic()
    ports.rules["r_hard_existing"] = parse_rule(availability_rule_payload(
        "r_hard_existing",
        hard=True,
        weight=100,
        note="数学不得排在周五最后两节",
    ))
    solver = StubSolver()
    solver.diagnose_rule_ids = ["r_hard_existing"]
    placements = [] if status == "INFEASIBLE" else [
        placement_for(ports.events["ev_7_math"], 1, 1, meeting_index=0)
    ]
    unplaced = [] if missing == 0 else [
        UnplacedItem(
            event_id="ev_7_math",
            missing=missing,
            reason="老师与时段硬冲突",
        )
    ]
    solver.force_result = SolveResult(
        status=status,
        placements=placements,
        unplaced=unplaced,
        soft_penalties=[],
        total_soft_penalty=0,
        stats=SolveStats(status=status, wall_time_sec=0.05),
        conflict_rule_ids=[],
    )
    mutation = upsert_rule_mutation("r_extra_soft", hard=False)
    script = [
        {"tool": "dry_run_solve", "arguments": {"candidate_mutations": [mutation]}},
        {
            "tool": "propose_changes",
            "arguments": {"summary": "保持冲突状态", "mutations": [mutation]},
        },
    ]
    runtime, transport, _, _ = make_runtime(ports, script, solver=solver)
    response = runtime.handle_message("sess_conflict", "把数学排一下")

    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    dry = proposal.dry_run
    assert dry is not None
    assert dry.feasible is False
    assert dry.status == status
    assert dry.unplaced == unplaced
    assert dry.conflict_rule_ids == ["r_hard_existing"]
    assert "r_hard_existing" in dry.conflict_notes
    assert "冲突" in dry.conflict_notes["r_hard_existing"]
    assert "数学不得排在周五最后两节" in dry.conflict_notes["r_hard_existing"]
    assert dry.verifier_passed is True
    assert len(solver.diagnose_calls) == 1
    assert any(
        "不可行/缺排告警" in warning and "r_hard_existing" in warning
        for warning in proposal.warnings
    )

    # 沙箱不可行也不改 DB
    assert ports.apply_calls == []
    assert ports.run_calls == []
    assert "r_extra_soft" not in ports.rules
    assert "r_hard_existing" in ports.rules

    # 模型在 dry_run 工具结果中看到了冲突核与中文冲突说明
    tool_messages = [
        message for message in transport.calls[1]["messages"]
        if message.get("role") == "tool"
    ]
    dry_payload = json.loads(tool_messages[-1]["content"])
    assert dry_payload["ok"] is True
    assert dry_payload["report"]["conflict_rule_ids"] == ["r_hard_existing"]
    assert "r_hard_existing" in dry_payload["report"]["conflict_notes"]


@pytest.mark.parametrize("status", ["UNKNOWN", "MODEL_INVALID"])
def test_dry_run_unknown_or_model_invalid_reports_verifier_not_passed(
    status: str,
) -> None:
    ports = MemoryPorts()
    ports.seed_basic()
    solver = StubSolver()
    solver.force_result = SolveResult(
        status=status,
        placements=[],
        unplaced=[],
        soft_penalties=[],
        total_soft_penalty=0,
        stats=SolveStats(status=status, wall_time_sec=0.01),
        conflict_rule_ids=[],
    )
    runtime, _, _, _ = make_runtime(ports, [], solver=solver)
    outcome = runtime.executor.execute(
        "dry_run_solve",
        {"candidate_mutations": [upsert_rule_mutation("r_extra_soft", hard=False)]},
    )
    assert outcome["ok"] is True
    report = outcome["report"]
    assert report["status"] == status
    assert report["verifier_passed"] is False


def _bad_hard_rule_violation(
    *,
    events: list[Event],
    rules: list[Any],
    placements: list[Placement],
    unplaced: list[UnplacedItem],
    settings: Settings,
) -> list[Violation]:
    if any(rule.id == "r_bad_hard" for rule in rules):
        return [Violation(
            code="HARD_RULE_VIOLATED",
            severity="hard",
            message="违反硬规则 r_bad_hard：数学被排到了周五最后两节",
            rule_id="r_bad_hard",
        )]
    return []


def test_verifier_failure_blocks_proposal_and_returns_violations_to_model():
    ports = MemoryPorts()
    ports.seed_basic()
    verifier = StubVerifier()
    verifier.violation_fn = _bad_hard_rule_violation
    bad_mutation = upsert_rule_mutation(
        "r_bad_hard", hard=True, weight=100, note="数学不得排在周五最后两节"
    )
    good_mutation = upsert_rule_mutation("r_good_soft", hard=False, weight=4)
    script = [
        {
            "tool": "propose_changes",
            "arguments": {"summary": "坏方案", "mutations": [bad_mutation]},
        },
        {
            "tool": "propose_changes",
            "arguments": {"summary": "修正后的方案", "mutations": [good_mutation]},
        },
    ]
    runtime, transport, solver, _ = make_runtime(ports, script, verifier=verifier)
    response = runtime.handle_message("sess_verify", "帮我排一下数学")

    assert response.status == "waiting_approval"
    proposal = response.proposal
    assert proposal is not None
    assert proposal.summary == "修正后的方案"
    assert proposal.mutations[0].payload["id"] == "r_good_soft"
    assert proposal.dry_run is not None
    assert proposal.dry_run.verifier_passed is True
    assert len(solver.solve_calls) == 2
    assert len(verifier.calls) == 2
    assert ports.apply_calls == []
    assert "r_bad_hard" not in ports.rules
    assert "r_good_soft" not in ports.rules
    assert [entry["name"] for entry in response.tool_trace] == [
        "dry_run_solve",
        "propose_changes",
        "dry_run_solve",
        "propose_changes",
    ]
    assert response.tool_trace[1]["ok"] is False
    assert response.tool_trace[2]["auto"] is True

    # 第一次提案的校验违例已返还模型供自纠
    second_call_tools = [
        json.loads(message["content"])
        for message in transport.calls[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert any(
        payload.get("error", {}).get("code") == "VERIFIER_FAILED"
        for payload in second_call_tools
    )
    assert any(
        "HARD_RULE_VIOLATED" in json.dumps(payload, ensure_ascii=False)
        for payload in second_call_tools
    )


def test_verifier_failure_without_retry_returns_idle():
    ports = MemoryPorts()
    ports.seed_basic()
    verifier = StubVerifier()
    verifier.violation_fn = _bad_hard_rule_violation
    bad_mutation = upsert_rule_mutation(
        "r_bad_hard", hard=True, weight=100, note="数学不得排在周五最后两节"
    )
    script = [
        {
            "tool": "propose_changes",
            "arguments": {"summary": "坏方案", "mutations": [bad_mutation]},
        },
        "校验没有通过，我先不提交提案。",
    ]
    runtime, _, _, _ = make_runtime(ports, script, verifier=verifier)
    response = runtime.handle_message("sess_verify_idle", "排一下")

    assert response.status == "idle"
    assert response.proposal is None
    assert response.reply == "校验没有通过，我先不提交提案。"
    assert ports.apply_calls == []
    assert ports.run_calls == []
    saved = ports.sessions["sess_verify_idle"]
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    assert "VERIFIER_FAILED" in json.dumps(saved.messages, ensure_ascii=False)


# ---- 4. 拒绝、追问、步数上限与悬空提案 ----


def test_reject_clears_proposal_and_records_reason_for_next_turn():
    ports = MemoryPorts()
    ports.seed_basic()
    ports.rules["r_hard_existing"] = parse_rule(availability_rule_payload(
        "r_hard_existing",
        hard=True,
        weight=100,
        note="数学不得排在周五最后两节",
    ))
    mutations = [{
        "op": "delete_rule",
        "payload": {"rule_id": "r_hard_existing"},
        "summary": "删除硬规则",
    }]
    runtime, _, solver, verifier = make_runtime(ports, [{
        "tool": "propose_changes",
        "arguments": {"summary": "删除硬规则", "mutations": mutations},
    }])
    response = runtime.handle_message("sess_reject", "删掉那条硬规则")
    assert response.status == "waiting_approval"
    assert response.proposal is not None

    rejected = runtime.reject("sess_reject", "先不要动这条硬规则")
    assert rejected.status == "idle"
    assert rejected.proposal is None
    assert rejected.questions == []
    assert "先不要动这条硬规则" in rejected.reply
    saved = ports.sessions["sess_reject"]
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    assert any(
        "先不要动这条硬规则" in str(message.get("content", ""))
        for message in saved.messages
    )
    assert "r_hard_existing" in ports.rules
    assert ports.apply_calls == []
    assert ports.run_calls == []

    # 拒绝后下一轮能继续，且历史中带有拒绝理由
    transport2 = ScriptedLLMTransport(["好的，保留硬规则，我们改用软偏好。"])
    runtime2 = AgentRuntime(ports, ports, solver, verifier, transport2)
    followup = runtime2.handle_message("sess_reject", "那数学尽量排在上午，权重轻一点")
    assert followup.status == "idle"
    assert followup.reply == "好的，保留硬规则，我们改用软偏好。"
    sent_messages = transport2.calls[0]["messages"]
    assert any(
        "先不要动这条硬规则" in str(message.get("content", ""))
        for message in sent_messages
    )
    assert any(
        "那数学尽量排在上午" in str(message.get("content", ""))
        for message in sent_messages
    )
    assert ports.sessions["sess_reject"].status == "idle"

    no_proposal = runtime2.reject("sess_reject")
    assert no_proposal.status == "idle"
    assert no_proposal.proposal is None
    assert "没有待拒绝" in no_proposal.reply


def test_ask_user_interrupts_turn_and_returns_questions():
    ports = MemoryPorts()
    ports.seed_basic()
    script = [
        {
            "content": "需要先确认两个问题。",
            "tool_calls": [{
                "name": "ask_user",
                "arguments": {
                    "questions": [
                        "优先保证哪位老师的上午空档？",
                        "是否允许同一天连排？",
                    ],
                },
            }],
        },
        "这一句不应该被调用",
    ]
    runtime, transport, _, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_ask", "帮我调一下课")

    assert response.status == "idle"
    assert response.proposal is None
    assert response.questions == [
        "优先保证哪位老师的上午空档？",
        "是否允许同一天连排？",
    ]
    assert "优先保证哪位老师的上午空档？" in response.reply
    assert "是否允许同一天连排？" in response.reply
    assert len(transport.calls) == 1
    assert transport.remaining == 1
    assert [entry["name"] for entry in response.tool_trace] == ["ask_user"]
    saved = ports.sessions["sess_ask"]
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    assert ports.apply_calls == []
    assert ports.run_calls == []


def test_invalid_tool_arguments_are_fed_back_for_self_correction():
    ports = MemoryPorts()
    ports.seed_basic()
    script = [
        {"tool": "ask_user", "arguments": {"questions": []}},
        "请补充说明您要调整什么。",
    ]
    runtime, transport, _, _ = make_runtime(ports, script)
    response = runtime.handle_message("sess_bad_args", "/")
    assert response.status == "idle"
    assert response.reply == "请补充说明您要调整什么。"
    tool_messages = [
        json.loads(message["content"])
        for message in transport.calls[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert tool_messages
    assert tool_messages[-1]["ok"] is False
    assert tool_messages[-1]["error"]["code"] == "INVALID_ARGUMENTS"


def test_max_steps_guard_stops_runaway_loop():
    ports = MemoryPorts()
    ports.seed_basic()
    script = [
        {"tool": "query_rules", "arguments": {"filters": {"hard": True}}}
        for _ in range(5)
    ]
    runtime, transport, solver, verifier = make_runtime(
        ports, script, max_steps=3
    )
    response = runtime.handle_message("sess_loop", "一直查规则")

    assert response.status == "idle"
    assert response.proposal is None
    assert "最大推理步数（3 步）" in response.reply
    assert len(transport.calls) == 3
    assert transport.remaining == 2
    assert len(response.tool_trace) == 3
    assert all(entry["name"] == "query_rules" for entry in response.tool_trace)
    assert ports.apply_calls == []
    assert ports.run_calls == []
    saved = ports.sessions["sess_loop"]
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    assert len(ports.saved_sessions) == 1

    with pytest.raises(ValueError):
        AgentRuntime(ports, ports, solver, verifier, transport, max_steps=0)


def test_handle_message_while_waiting_approval_requires_decision():
    ports = MemoryPorts()
    ports.seed_basic()
    mutation = upsert_rule_mutation("r_pending", hard=False)
    runtime, _, solver, verifier = make_runtime(ports, [{
        "tool": "propose_changes",
        "arguments": {"summary": "待审批提案", "mutations": [mutation]},
    }])
    first = runtime.handle_message("sess_wait", "加条软规则")
    assert first.status == "waiting_approval"
    assert first.proposal is not None
    proposal_id = first.proposal.proposal_id

    transport2 = ScriptedLLMTransport(["不应该被调用"])
    runtime2 = AgentRuntime(ports, ports, solver, verifier, transport2)
    second = runtime2.handle_message("sess_wait", "换个方案")
    assert second.status == "waiting_approval"
    assert second.proposal is not None
    assert second.proposal.proposal_id == proposal_id
    assert "approve" in second.reply
    assert "reject" in second.reply
    assert transport2.calls == []
    assert transport2.remaining == 1
    saved = ports.sessions["sess_wait"]
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal is not None
    assert saved.pending_proposal.proposal_id == proposal_id


# ---- 5. 工具查询与沙箱校验 ----


def test_tool_definitions_and_query_tools_filter():
    ports = MemoryPorts()
    ports.seed_basic()
    ports.rules["r_hard"] = parse_rule(availability_rule_payload(
        "r_hard", hard=True, weight=100, note="硬规则"
    ))
    ports.rules["r_soft"] = parse_rule(availability_rule_payload(
        "r_soft", hard=False, weight=5, note="软规则", source="preset", enabled=False
    ))
    executor = ToolExecutor(ports, ports, StubSolver(), StubVerifier())

    names = [tool.name for tool in TOOL_DEFINITIONS]
    assert names == [
        "query_roster",
        "query_rules",
        "query_schedule",
        "dry_run_solve",
        "propose_changes",
        "ask_user",
    ]
    assert [tool.name for tool in executor.tools] == names
    for tool in TOOL_DEFINITIONS:
        assert tool.parameters["type"] == "object"

    teachers = executor.execute(
        "query_roster", {"entity": "teachers", "filters": {"name": "张"}}
    )
    assert teachers["ok"] is True
    assert teachers["count"] == 1
    assert teachers["items"][0]["id"] == "t_zhang"

    classes = executor.execute(
        "query_roster", {"entity": "classes", "filters": {"grade": "七年级"}}
    )
    assert [item["id"] for item in classes["items"]] == ["cl_7_1"]

    courses = executor.execute("query_roster", {
        "entity": "courses",
        "filters": {"grade": "八年级", "subject": "数学"},
    })
    assert [item["id"] for item in courses["items"]] == ["co_8_math"]

    events = executor.execute("query_roster", {
        "entity": "events",
        "filters": {"subject": "数学", "grade": "七年级"},
    })
    assert [item["id"] for item in events["items"]] == ["ev_7_math"]

    pools = executor.execute(
        "query_roster", {"entity": "resource_pools", "filters": {"name": "操"}}
    )
    assert pools["count"] == 1
    assert pools["items"][0]["id"] == "playground"

    bad_entity = executor.execute("query_roster", {"entity": "unknown"})
    assert bad_entity["ok"] is False
    assert bad_entity["error"]["code"] == "INVALID_ARGUMENTS"

    hard_rules = executor.execute("query_rules", {"filters": {"hard": True}})
    assert [rule["id"] for rule in hard_rules["rules"]] == ["r_hard"]

    disabled_rules = executor.execute("query_rules", {"filters": {"enabled": False}})
    assert [rule["id"] for rule in disabled_rules["rules"]] == ["r_soft"]

    preset_rules = executor.execute(
        "query_rules", {"filters": {"source": "preset", "hard": False}}
    )
    assert [rule["id"] for rule in preset_rules["rules"]] == ["r_soft"]

    bad_source = executor.execute("query_rules", {"filters": {"source": "robot"}})
    assert bad_source["ok"] is False
    assert bad_source["error"]["code"] == "INVALID_ARGUMENTS"

    unknown_tool = executor.execute("no_such_tool", {})
    assert unknown_tool["ok"] is False
    assert unknown_tool["error"]["code"] == "UNKNOWN_TOOL"


def test_query_schedule_scopes_and_filters():
    ports = MemoryPorts()
    ports.seed_basic()
    math_7 = placement_for(ports.events["ev_7_math"], 1, 1, meeting_index=0)
    math_8 = placement_for(ports.events["ev_8_math"], 1, 2, meeting_index=0)
    unplaced = [UnplacedItem(
        event_id="ev_7_pe", missing=1, reason="场地不足"
    )]
    seed_run(ports, "run_x", [math_7, math_8], unplaced=unplaced)
    executor = ToolExecutor(ports, ports, StubSolver(), StubVerifier())

    current = executor.execute("query_schedule", {"scope": "current"})
    assert current["ok"] is True
    assert current["run"]["run_id"] == "run_x"
    assert current["placed_count"] == 2
    assert current["unplaced_count"] == 1
    assert current["unplaced_missing_total"] == 1
    assert len(current["placements"]) == 2

    by_class_71 = executor.execute(
        "query_schedule", {"scope": "current", "filter_id": "cl_7_1"}
    )
    assert [item["event_id"] for item in by_class_71["placements"]] == ["ev_7_math"]
    assert by_class_71["unplaced_count"] == 1

    by_class_81 = executor.execute(
        "query_schedule", {"scope": "current", "filter_id": "cl_8_1"}
    )
    assert [item["event_id"] for item in by_class_81["placements"]] == ["ev_8_math"]
    assert by_class_81["unplaced_count"] == 0

    by_teacher = executor.execute(
        "query_schedule", {"scope": "current", "filter_id": "t_zhang"}
    )
    assert [item["event_id"] for item in by_teacher["placements"]] == ["ev_7_math"]
    assert by_teacher["unplaced_count"] == 0

    explicit = executor.execute(
        "query_schedule", {"scope": "run", "run_id": "run_x"}
    )
    assert explicit["ok"] is True
    assert explicit["run"]["run_id"] == "run_x"

    only_unplaced = executor.execute("query_schedule", {"scope": "unplaced"})
    assert only_unplaced["ok"] is True
    assert only_unplaced["placements"] == []
    assert only_unplaced["unplaced"][0]["event_id"] == "ev_7_pe"

    missing_run_id = executor.execute("query_schedule", {"scope": "run"})
    assert missing_run_id["ok"] is False
    assert missing_run_id["error"]["code"] == "INVALID_ARGUMENTS"

    unknown_run = executor.execute(
        "query_schedule", {"scope": "run", "run_id": "run_missing"}
    )
    assert unknown_run["ok"] is False
    assert unknown_run["error"]["code"] == "RUN_NOT_FOUND"

    unknown_filter = executor.execute(
        "query_schedule", {"scope": "current", "filter_id": "nobody"}
    )
    assert unknown_filter["ok"] is False
    assert unknown_filter["error"]["code"] == "UNKNOWN_FILTER_ID"


def test_dry_run_invalid_mutation_returns_structured_error_without_db_write():
    ports = MemoryPorts()
    ports.seed_basic()
    solver = StubSolver()
    verifier = StubVerifier()
    executor = ToolExecutor(ports, ports, solver, verifier)

    invalid_rule = executor.execute("dry_run_solve", {
        "candidate_mutations": [{
            "op": "upsert_rule",
            "payload": {"id": "r_bad", "kind": "nope"},
            "summary": "坏规则",
        }],
    })
    assert invalid_rule["ok"] is False
    assert invalid_rule["error"]["code"] == "INVALID_RULE"
    assert invalid_rule["error"]["details"]["errors"]
    assert solver.solve_calls == []
    assert ports.apply_calls == []

    missing_rule = executor.execute("dry_run_solve", {
        "candidate_mutations": [{
            "op": "delete_rule",
            "payload": {"rule_id": "r_missing"},
            "summary": "删除不存在规则",
        }],
    })
    assert missing_rule["ok"] is False
    assert missing_rule["error"]["code"] == "RULE_NOT_FOUND"
    assert "r_missing" in missing_rule["error"]["detail"]

    bad_op = executor.execute("dry_run_solve", {
        "candidate_mutations": [{
            "op": "rewrite_universe",
            "payload": {},
            "summary": "坏操作",
        }],
    })
    assert bad_op["ok"] is False
    assert bad_op["error"]["code"] == "INVALID_MUTATION"

    bad_toggle = executor.execute("dry_run_solve", {
        "candidate_mutations": [{
            "op": "toggle_rule",
            "payload": {"rule_id": "r_x", "enabled": "no"},
            "summary": "坏开关",
        }],
    })
    assert bad_toggle["ok"] is False
    assert bad_toggle["error"]["code"] == "INVALID_PAYLOAD"
    assert solver.solve_calls == []

    good_mutation = upsert_rule_mutation("r_memory_only", hard=False)
    ok_result = executor.execute(
        "dry_run_solve", {"candidate_mutations": [good_mutation]}
    )
    assert ok_result["ok"] is True
    assert ok_result["report"]["feasible"] is True
    assert ok_result["report"]["verifier_passed"] is True
    assert "r_memory_only" not in ports.rules
    assert ports.apply_calls == []
    assert ports.run_calls == []
    assert len(solver.solve_calls) == 1
    assert solver.solve_calls[0]["base_placements"] is None
    assert any(
        rule.id == "r_memory_only" for rule in solver.solve_calls[0]["rules"]
    )
    assert any(rule.id == "r_memory_only" for rule in verifier.calls[0]["rules"])


def test_dry_run_explicit_base_run_id_and_missing_base_error():
    ports = MemoryPorts()
    ports.seed_basic()
    math_event = ports.events["ev_7_math"]
    base = [placement_for(math_event, 1, 1, meeting_index=0)]
    seed_run(ports, "run_old", base)
    solver = StubSolver()
    executor = ToolExecutor(ports, ports, solver, StubVerifier())

    missing = executor.execute("dry_run_solve", {
        "candidate_mutations": [],
        "base_run_id": "run_missing",
    })
    assert missing["ok"] is False
    assert missing["error"]["code"] == "BASE_RUN_NOT_FOUND"
    assert solver.solve_calls == []

    found = executor.execute("dry_run_solve", {
        "candidate_mutations": [],
        "base_run_id": "run_old",
    })
    assert found["ok"] is True
    assert found["base_run_id"] == "run_old"
    assert solver.solve_calls[0]["base_placements"] == base
    assert found["report"]["diff"] is not None


def test_dry_run_update_settings_merges_with_current_settings_and_wrapper():
    ports = MemoryPorts()
    ports.seed_basic()
    ports.settings = Settings(days_per_week=4, periods_per_day=6, morning_periods=2)
    solver = StubSolver()
    executor = ToolExecutor(ports, ports, solver, StubVerifier())

    partial = executor.execute("dry_run_solve", {
        "candidate_mutations": [{
            "op": "update_settings",
            "payload": {"periods_per_day": 7},
            "summary": "只调整每天节数",
        }],
    })
    assert partial["ok"] is True
    assert solver.solve_calls[-1]["settings"] == Settings(
        days_per_week=4, periods_per_day=7, morning_periods=2
    )

    wrapped = executor.execute("dry_run_solve", {
        "candidate_mutations": [{
            "op": "update_settings",
            "payload": {"settings": {"periods_per_day": 8, "morning_periods": 3}},
            "summary": "包装 settings 局部更新",
        }],
    })
    assert wrapped["ok"] is True
    assert solver.solve_calls[-1]["settings"] == Settings(
        days_per_week=4, periods_per_day=8, morning_periods=3
    )
    assert ports.settings == Settings(
        days_per_week=4, periods_per_day=6, morning_periods=2
    )
    assert ports.apply_calls == []


# ---- 6. LLM 客户端与 Prompt ----


_LLM_ENV_NAMES = (
    "PAIKE_LLM_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "PAIKE_LLM_BASE_URL",
    "DEEPSEEK_BASE_URL",
    "OPENAI_BASE_URL",
    "PAIKE_LLM_MODEL",
    "DEEPSEEK_MODEL",
    "OPENAI_MODEL",
    "PAIKE_LLM_API_STYLE",
    "LLM_API_STYLE",
    "LLM_TIMEOUT_SECONDS",
    "LLM_REASONING_EFFORT",
)


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _LLM_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_load_llm_settings_defaults_reasoning_effort_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PAIKE_LLM_API_KEY", "test-key")
    monkeypatch.setenv("PAIKE_LLM_BASE_URL", "https://opencode.ai/zen/go/v1")
    monkeypatch.setenv("PAIKE_LLM_MODEL", "gpt-5.6-luna")

    responses = load_llm_settings()
    assert responses.api_style == "responses"
    assert responses.reasoning_effort == "xhigh"
    assert responses.timeout_seconds == 240.0

    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "300")
    assert load_llm_settings().timeout_seconds == 300.0
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "not-a-number")
    assert load_llm_settings().timeout_seconds == 240.0
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "0")
    assert load_llm_settings().timeout_seconds == 240.0
    monkeypatch.delenv("LLM_TIMEOUT_SECONDS")
    monkeypatch.setenv("LLM_REASONING_EFFORT", "high")
    explicit_effort = load_llm_settings()
    assert explicit_effort.reasoning_effort == "high"
    assert explicit_effort.timeout_seconds == 240.0

    monkeypatch.delenv("LLM_REASONING_EFFORT")
    monkeypatch.setenv("PAIKE_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("PAIKE_LLM_MODEL", "deepseek-chat")
    chat = load_llm_settings()
    assert chat.api_style == "chat"
    assert chat.reasoning_effort == ""
    assert chat.timeout_seconds == 60.0
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "bad")
    assert load_llm_settings().timeout_seconds == 60.0


def test_default_transport_and_resolved_config_carry_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PAIKE_LLM_API_KEY", "test-key")
    monkeypatch.setenv("PAIKE_LLM_BASE_URL", "https://opencode.ai/zen/go/v1")
    monkeypatch.setenv("PAIKE_LLM_MODEL", "gpt-5.6-luna")

    from app.agent import resolve_llm_config

    resolved = resolve_llm_config()
    assert resolved.api_style == "responses"
    assert resolved.reasoning_effort == "xhigh"
    assert resolved.timeout_sec == 240.0

    transport = _default_transport()
    assert transport.api_style == "responses"
    assert transport.reasoning_effort == "xhigh"
    assert transport.timeout_sec == 240.0


def test_explicit_transport_resolves_default_reasoning_effort_from_config(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("PAIKE_LLM_API_KEY", "env-key")
    monkeypatch.setenv("PAIKE_LLM_BASE_URL", "https://opencode.ai/zen/go/v1")
    monkeypatch.setenv("PAIKE_LLM_MODEL", "gpt-5.6-luna")

    transport = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
    )
    assert transport.api_key == "explicit-key"
    assert transport.base_url == "https://llm.example/v1"
    assert transport.timeout_sec == 5.0
    assert transport.reasoning_effort == "xhigh"

    blank = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
        reasoning_effort="",
    )
    assert blank.reasoning_effort == ""


def test_explicit_transport_default_effort_follows_explicit_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    _clear_llm_env(monkeypatch)
    monkeypatch.setattr(
        "app.config.OPENCODE_AUTH_PATH", tmp_path / "missing-auth.json"
    )

    responses = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
    )
    assert responses.api_style == "responses"
    assert responses.reasoning_effort == "xhigh"

    chat = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="deepseek-chat",
        timeout_sec=5.0,
    )
    assert chat.api_style == "chat"
    assert chat.reasoning_effort == ""

    # Explicit model decides the default even when env config points at another model.
    monkeypatch.setenv("PAIKE_LLM_API_KEY", "env-key")
    monkeypatch.setenv("PAIKE_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("PAIKE_LLM_MODEL", "deepseek-chat")
    mismatched = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
    )
    assert mismatched.api_style == "responses"
    assert mismatched.reasoning_effort == "xhigh"

    monkeypatch.setenv("LLM_REASONING_EFFORT", "medium")
    env_effort = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
    )
    assert env_effort.reasoning_effort == "medium"

    explicit_effort = OpenAICompatibleTransport(
        api_key="explicit-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
        reasoning_effort="high",
    )
    assert explicit_effort.reasoning_effort == "high"


class FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        return None


class FakeHTTPClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        json: dict[str, Any],
        timeout: float,
    ) -> FakeHTTPResponse:
        self.calls.append({
            "url": url,
            "headers": headers,
            "json": json,
            "timeout": timeout,
        })
        return FakeHTTPResponse(self.payload)


def test_openai_compatible_transport_parses_chat_and_responses_tool_calls():
    chat_payload = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "先查一下老师。",
                "tool_calls": [{
                    "id": "call_chat_1",
                    "type": "function",
                    "function": {
                        "name": "query_roster",
                        "arguments": "{\"entity\": \"teachers\"}",
                    },
                }],
            },
            "finish_reason": "tool_calls",
        }],
    }
    fake_chat = FakeHTTPClient(chat_payload)
    chat_transport = OpenAICompatibleTransport(
        api_key="test-key",
        base_url="https://llm.example/v1",
        model="deepseek-chat",
        timeout_sec=5.0,
        http_client=fake_chat,
    )
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "查老师"},
    ]
    chat_response = chat_transport.complete(
        messages, tools=[TOOL_DEFINITIONS[0]]
    )
    assert chat_response.content == "先查一下老师。"
    assert chat_response.finish_reason == "tool_calls"
    assert len(chat_response.tool_calls) == 1
    call = chat_response.tool_calls[0]
    assert call.call_id == "call_chat_1"
    assert call.name == "query_roster"
    assert call.arguments == {"entity": "teachers"}
    chat_request = fake_chat.calls[0]
    assert chat_request["url"] == "https://llm.example/v1/chat/completions"
    assert chat_request["headers"]["Authorization"] == "Bearer test-key"
    assert chat_request["json"]["model"] == "deepseek-chat"
    assert chat_request["json"]["messages"] == messages
    assert chat_request["json"]["tools"][0]["type"] == "function"
    assert chat_request["json"]["tools"][0]["function"]["name"] == "query_roster"

    responses_payload = {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "我先在沙箱试算。"}],
            },
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_resp_1",
                "name": "dry_run_solve",
                "arguments": "{\"candidate_mutations\": []}",
            },
        ],
    }
    fake_responses = FakeHTTPClient(responses_payload)
    responses_transport = OpenAICompatibleTransport(
        api_key="test-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        timeout_sec=5.0,
        http_client=fake_responses,
    )
    history = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "排课"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_prev",
                "type": "function",
                "function": {
                    "name": "query_roster",
                    "arguments": "{\"entity\": \"teachers\"}",
                },
            }],
        },
        {
            "role": "tool",
            "tool_call_id": "call_prev",
            "name": "query_roster",
            "content": "{\"ok\": true}",
        },
    ]
    responses_result = responses_transport.complete(
        history, tools=[TOOL_DEFINITIONS[0]]
    )
    assert responses_transport.api_style == "responses"
    assert responses_result.content == "我先在沙箱试算。"
    assert responses_result.tool_calls[0].call_id == "call_resp_1"
    assert responses_result.tool_calls[0].name == "dry_run_solve"
    assert responses_result.tool_calls[0].arguments == {"candidate_mutations": []}
    responses_request = fake_responses.calls[0]
    assert responses_request["url"] == "https://llm.example/v1/responses"
    assert responses_request["json"]["instructions"] == "SYS"
    assert responses_request["json"]["tools"][0]["name"] == "query_roster"
    assert "function" not in responses_request["json"]["tools"][0]
    input_items = responses_request["json"]["input"]
    assert {"role": "user", "content": "排课"} in input_items
    assert any(
        item.get("type") == "function_call" and item.get("call_id") == "call_prev"
        for item in input_items
    )
    assert any(
        item.get("type") == "function_call_output"
        and item.get("call_id") == "call_prev"
        for item in input_items
    )

    no_key = OpenAICompatibleTransport(
        api_key="",
        base_url="https://llm.example/v1",
        model="deepseek-chat",
        timeout_sec=5.0,
        http_client=FakeHTTPClient(chat_payload),
    )
    with pytest.raises(LLMClientError):
        no_key.complete(messages, tools=None)


def test_openai_compatible_transport_passes_reasoning_effort_and_timeout_in_responses_payload():
    payload = {
        "status": "completed",
        "output": [{
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "done"}],
        }],
    }
    fake = FakeHTTPClient(payload)
    transport = OpenAICompatibleTransport(
        api_key="test-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        reasoning_effort="xhigh",
        timeout_sec=240.0,
        http_client=fake,
    )
    result = transport.complete([{"role": "user", "content": "排课"}])

    assert result.content == "done"
    assert transport.reasoning_effort == "xhigh"
    request = fake.calls[0]
    assert request["url"] == "https://llm.example/v1/responses"
    assert request["json"]["reasoning"] == {"effort": "xhigh"}
    assert request["timeout"] == 240.0

    blank_fake = FakeHTTPClient(payload)
    blank_transport = OpenAICompatibleTransport(
        api_key="test-key",
        base_url="https://llm.example/v1",
        model="gpt-5.6-luna",
        reasoning_effort="",
        timeout_sec=5.0,
        http_client=blank_fake,
    )
    blank_transport.complete([{"role": "user", "content": "排课"}])
    assert "reasoning" not in blank_fake.calls[0]["json"]


def test_scripted_llm_transport_supports_script_variants_and_records_calls():
    transport = ScriptedLLMTransport([
        {"tool": "query_roster", "arguments": {"entity": "teachers"}},
        {"name": "query_rules", "arguments": {"filters": {"hard": True}}},
        {
            "content": "试算中",
            "tool_calls": [{
                "name": "dry_run_solve",
                "arguments": {"candidate_mutations": []},
            }],
        },
        "完成",
        LLMResponse(content="结束"),
        lambda messages, tools: LLMResponse(content="回调"),
    ])
    messages = [{"role": "user", "content": "hi"}]
    first = transport.complete(messages, tools=None)
    assert first.tool_calls[0].name == "query_roster"
    assert first.tool_calls[0].arguments == {"entity": "teachers"}
    assert first.finish_reason == "tool_calls"
    second_tool = transport.complete(messages, tools=None)
    assert second_tool.tool_calls[0].name == "query_rules"
    assert second_tool.tool_calls[0].arguments == {"filters": {"hard": True}}
    third = transport.complete(messages, tools=None)
    assert third.content == "试算中"
    assert third.tool_calls[0].name == "dry_run_solve"
    assert transport.complete(messages).content == "完成"
    assert transport.complete(messages).content == "结束"
    assert transport.complete(messages).content == "回调"
    assert transport.remaining == 0
    assert len(transport.calls) == 6
    assert transport.calls[0]["messages"] == messages
    with pytest.raises(LLMClientError):
        transport.complete(messages)


def test_system_prompt_has_redlines_and_stays_compact():
    line_count = len(SYSTEM_PROMPT.splitlines())
    assert line_count <= 45
    assert len(SYSTEM_PROMPT) <= 1500
    for phrase in (
        "hard=False",
        "dry_run_solve",
        "propose_changes",
        "ask_user",
        "conflict_rule_ids",
        "严禁",
    ):
        assert phrase in SYSTEM_PROMPT
