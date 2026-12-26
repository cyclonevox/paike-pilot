"""6 个原子工具 + 纯内存沙箱试算 + 提案防偏审计（v2 ReAct Agent）。

工具只依赖 `app.domain` 的端口协议与外层 DTO，不依赖任何具体存储/求解实现：
- query_roster / query_rules / query_schedule：按需只读查询；
- dry_run_solve：纯内存快照 + 变更校验 + 求解 + 独立校验 + 冲突诊断，绝不写库；
- propose_changes / ask_user：由 `AgentRuntime` 拦截进入 HITL 审批或追问中断。
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast, get_args

from pydantic import ValidationError

from ..domain import (
    ClassGroup,
    ClassId,
    CommandPort,
    Course,
    CourseId,
    DomainError,
    DryRunReport,
    Event,
    EventId,
    Mutation,
    MutationOp,
    Placement,
    QueryPort,
    ResourcePool,
    ResourcePoolId,
    Rule,
    RuleId,
    RuleSource,
    RunId,
    ScheduleDiff,
    ScheduleRunRecord,
    Settings,
    SolverPort,
    Teacher,
    TeacherId,
    ToolDefinition,
    VerifierPort,
    VerifyReport,
    build_default_school_presets,
    dump_rule,
    parse_rule,
    unwrap_mutation_payload,
)
from ..domain.semantics import (
    cascade_delete_course,
    cascade_remove_class,
    cascade_remove_pool_demand,
    cascade_remove_teacher,
    ensure_unique_class_name,
    ensure_unique_course,
    ensure_unique_pool_name,
    entity_not_found,
    require_event_references,
    validate_pin_bounds,
    validate_settings_pin_conflicts,
)
from .guardrails import fuzzy_preference_guardrail

MUTATION_OPS: tuple[str, ...] = tuple(get_args(MutationOp))
_ROSTER_ENTITIES = ("teachers", "classes", "courses", "resource_pools", "events")
_RULE_SOURCES = ("manual", "agent", "preset")
_RULE_KINDS = ("availability", "pin", "cardinality", "resource_capacity", "sequence", "custom")
_SCHEDULE_SCOPES = ("current", "run", "unplaced")

_MUTATION_PAYLOAD_GUIDE = (
    "每个 mutation 为 {op, payload, summary}。payload 约定："
    "update_settings=Settings 字段；"
    "upsert_teacher/upsert_class/upsert_course/upsert_resource_pool/upsert_event=对应实体字段；"
    "delete_teacher={teacher_id}、delete_class={class_id}、delete_course={course_id}、"
    "delete_resource_pool={pool_id}、delete_event={event_id}；"
    "upsert_rule=完整 Rule JSON（id、kind、hard、weight、enabled、source、note 及规则字段；"
    "口语模糊偏好必须 hard=false 并给出 weight）；toggle_rule={rule_id, enabled}；"
    "delete_rule={rule_id}；apply_presets={}。"
)
_MUTATION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": list(MUTATION_OPS)},
        "payload": {"type": "object"},
        "summary": {"type": "string"},
    },
    "required": ["op", "payload"],
}

QUERY_ROSTER_TOOL = ToolDefinition(
    name="query_roster",
    description=(
        "按需查询老师/班级/课程/资源池/事件，避免全量灌入上下文；"
        "支持按年级(grade)、姓名/名称(name)、学科(subject)、class_id、teacher_id 过滤。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "entity": {"type": "string", "enum": list(_ROSTER_ENTITIES)},
            "filters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "姓名/名称/ID 模糊过滤"},
                    "grade": {"type": "string", "description": "年级精确过滤"},
                    "subject": {"type": "string", "description": "学科/课程名/短名过滤"},
                    "course_short": {"type": "string", "description": "课程短名过滤"},
                    "class_id": {"type": "string"},
                    "teacher_id": {"type": "string"},
                },
            },
        },
        "required": ["entity"],
    },
)

QUERY_RULES_TOOL = ToolDefinition(
    name="query_rules",
    description="查询现有规则，可按 enabled、source(manual/agent/preset)、kind、hard 过滤。",
    parameters={
        "type": "object",
        "properties": {
            "filters": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean"},
                    "source": {"type": "string", "enum": list(_RULE_SOURCES)},
                    "kind": {"type": "string", "enum": list(_RULE_KINDS)},
                    "hard": {"type": "boolean"},
                },
            },
        },
    },
)

QUERY_SCHEDULE_TOOL = ToolDefinition(
    name="query_schedule",
    description=(
        "查询当前或指定版本课表与未排摘要。scope=current 查当前版本；scope=run 需给 run_id；"
        "scope=unplaced 仅返回未排摘要。filter_id 可为班级 ID 或老师 ID。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "scope": {"type": "string", "enum": list(_SCHEDULE_SCOPES), "default": "current"},
            "run_id": {"type": "string"},
            "filter_id": {"type": "string", "description": "按班级 ID 或老师 ID 过滤"},
        },
        "required": ["scope"],
    },
)

DRY_RUN_SOLVE_TOOL = ToolDefinition(
    name="dry_run_solve",
    description=(
        "纯内存沙箱试算，绝不写库：读取当前 settings/events/rules 快照并在内存应用 "
        "candidate_mutations，校验每条 mutation 合法性，求解并独立校验；"
        "当 INFEASIBLE 或存在未排项时自动诊断冲突规则。若存在当前课表且未指定 base_run_id，"
        "默认以当前版本为基准热启动并返回相对基准的 diff 与 churn_warning。"
        "返回 {ok, base_run_id, mutation_count, report: DryRunReport}；"
        "非法 mutation 返回结构化错误供自纠。" + _MUTATION_PAYLOAD_GUIDE
    ),
    parameters={
        "type": "object",
        "properties": {
            "candidate_mutations": {
                "type": "array",
                "items": _MUTATION_ITEM_SCHEMA,
            },
            "base_run_id": {"type": "string", "description": "可选基准版本；省略则默认当前版本"},
            "allow_partial": {"type": "boolean", "default": True},
        },
        "required": ["candidate_mutations"],
    },
)

PROPOSE_CHANGES_TOOL = ToolDefinition(
    name="propose_changes",
    description=(
        "提交变更提案并触发人工审批（HITL 中断），不会直接写库；只有人 approve 后才应用。"
        "若本轮尚未基于相同 mutations 跑过 dry_run_solve，运行时将强制补跑沙箱试算，"
        "并把高扰动、不可行/缺排、修改/移除已有硬规则等告警注入 Proposal.warnings；"
        "独立校验未通过时提案会被拦截并返回违例供修正。" + _MUTATION_PAYLOAD_GUIDE
    ),
    parameters={
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "简洁中文方案摘要：改什么、为什么、影响与风险"},
            "mutations": {"type": "array", "items": _MUTATION_ITEM_SCHEMA},
            "auto_run_schedule": {
                "type": "boolean",
                "default": True,
                "description": "审批通过后是否自动重排生成新版本",
            },
        },
        "required": ["summary", "mutations"],
    },
)

ASK_USER_TOOL = ToolDefinition(
    name="ask_user",
    description="需求存在真歧义（指代不明/缺关键参数）时向人追问并结束本轮，不要猜测。",
    parameters={
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
            },
        },
        "required": ["questions"],
    },
)

TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    QUERY_ROSTER_TOOL,
    QUERY_RULES_TOOL,
    QUERY_SCHEDULE_TOOL,
    DRY_RUN_SOLVE_TOOL,
    PROPOSE_CHANGES_TOOL,
    ASK_USER_TOOL,
)
TOOLS = TOOL_DEFINITIONS


@dataclass(frozen=True)
class SandboxState:
    settings: Settings
    teachers: list[Teacher]
    classes: list[ClassGroup]
    courses: list[Course]
    resource_pools: list[ResourcePool]
    events: list[Event]
    rules: list[Rule]


@dataclass(frozen=True)
class ProposalRequest:
    summary: str
    mutations: list[Mutation]
    auto_run_schedule: bool = True


def _pydantic_detail(exc: ValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return str(exc)
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = str(first.get("msg", str(exc)))
    return f"{location}: {message}" if location else message


def _require_arguments(arguments: Any) -> dict[str, Any]:
    if arguments is None:
        return {}
    if not isinstance(arguments, dict):
        raise DomainError("INVALID_ARGUMENTS", "工具参数必须是 JSON 对象")
    return dict(arguments)


def _opt_str(args: dict[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise DomainError("INVALID_ARGUMENTS", f"参数 {key} 必须是字符串")
    cleaned = value.strip()
    return cleaned or None


def _req_str(args: dict[str, Any], key: str) -> str:
    value = _opt_str(args, key)
    if value is None:
        raise DomainError("INVALID_ARGUMENTS", f"缺少必填字符串参数 {key}")
    return value


def _opt_bool(args: dict[str, Any], key: str, default: bool | None = None) -> bool | None:
    if key not in args or args.get(key) is None:
        return default
    value = args[key]
    if not isinstance(value, bool):
        raise DomainError("INVALID_ARGUMENTS", f"参数 {key} 必须是布尔值")
    return value


def _filters_dict(args: dict[str, Any]) -> dict[str, Any]:
    raw = args.get("filters")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise DomainError("INVALID_ARGUMENTS", "filters 必须是对象")
    return dict(raw)


def normalize_mutations(raw: Any) -> list[Mutation]:
    """把模型传入的 mutations 数组规范化为 `Mutation` 列表。"""
    if not isinstance(raw, list):
        raise DomainError("INVALID_ARGUMENTS", "mutations 必须是数组")
    normalized: list[Mutation] = []
    for index, item in enumerate(raw):
        if isinstance(item, Mutation):
            normalized.append(item)
            continue
        if not isinstance(item, dict):
            raise DomainError(
                "INVALID_MUTATION",
                f"第 {index + 1} 条 mutation 必须是对象",
                {"mutation_index": index},
            )
        try:
            normalized.append(Mutation.model_validate(item))
        except ValidationError as exc:
            raise DomainError(
                "INVALID_MUTATION",
                f"第 {index + 1} 条 mutation 无效：{_pydantic_detail(exc)}",
                {"mutation_index": index},
            ) from exc
    return normalized


def mutation_fingerprint(mutations: Sequence[Mutation]) -> str:
    """忽略 summary 的规范化指纹，用于判断是否已对相同 mutations 跑过沙箱试算。"""
    canonical = [{"op": mutation.op, "payload": mutation.payload} for mutation in mutations]
    return json.dumps(canonical, ensure_ascii=False, sort_keys=True, default=str)


def _try_extract_id(payload: dict[str, Any], key: str) -> str | None:
    for field in (key, "id"):
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_id(payload: dict[str, Any], key: str) -> str:
    value = _try_extract_id(payload, key)
    if value is None:
        raise DomainError("INVALID_MUTATION", f"缺少有效的 {key}")
    return value


_PASSTHROUGH_MUTATION_ERROR_CODES: frozenset[str] = frozenset({
    "COURSE_NOT_FOUND",
    "CLASS_NOT_FOUND",
    "TEACHER_NOT_FOUND",
    "RESOURCE_POOL_NOT_FOUND",
    "EVENT_NOT_FOUND",
    "CONSTRAINT_VIOLATION",
    "PIN_OUT_OF_RANGE",
    "SETTINGS_CONFLICT_WITH_PIN",
})


def apply_mutations_to_snapshot(
    *,
    settings: Settings,
    teachers: Sequence[Teacher],
    classes: Sequence[ClassGroup],
    courses: Sequence[Course],
    resource_pools: Sequence[ResourcePool],
    events: Sequence[Event],
    rules: Sequence[Rule],
    mutations: Sequence[Mutation],
) -> SandboxState:
    """在纯内存快照上顺序应用 mutations；任一非法则抛结构化 `DomainError`。"""
    current_settings = settings
    teacher_map = {item.id: item for item in teachers}
    class_map = {item.id: item for item in classes}
    course_map = {item.id: item for item in courses}
    pool_map = {item.id: item for item in resource_pools}
    event_map = {item.id: item for item in events}
    rule_map = {item.id: item for item in rules}

    for index, mutation in enumerate(mutations):
        op = mutation.op
        payload = dict(mutation.payload or {})
        try:
            if op == "update_settings":
                raw_settings = unwrap_mutation_payload(op, payload)
                new_settings = Settings.model_validate({
                    **current_settings.model_dump(),
                    **raw_settings,
                })
                validate_settings_pin_conflicts(new_settings, rule_map.values())
                current_settings = new_settings
            elif op == "upsert_teacher":
                teacher = Teacher.model_validate(unwrap_mutation_payload(op, payload))
                teacher_map[teacher.id] = teacher
            elif op == "delete_teacher":
                teacher_id = TeacherId(_extract_id(payload, "teacher_id"))
                if teacher_id not in teacher_map:
                    raise entity_not_found(
                        "TEACHER_NOT_FOUND", "教师", teacher_id, "teachers"
                    )
                del teacher_map[teacher_id]
                cascade_remove_teacher(event_map, teacher_id)
            elif op == "upsert_class":
                class_group = ClassGroup.model_validate(unwrap_mutation_payload(op, payload))
                ensure_unique_class_name(list(class_map.values()), class_group)
                class_map[class_group.id] = class_group
            elif op == "delete_class":
                class_id = ClassId(_extract_id(payload, "class_id"))
                if class_id not in class_map:
                    raise entity_not_found("CLASS_NOT_FOUND", "班级", class_id, "classes")
                del class_map[class_id]
                cascade_remove_class(event_map, class_id)
            elif op == "upsert_course":
                course = Course.model_validate(unwrap_mutation_payload(op, payload))
                ensure_unique_course(list(course_map.values()), course)
                course_map[course.id] = course
                for event_id, event in list(event_map.items()):
                    if event.course_id == course.id:
                        event_map[event_id] = event.model_copy(update={
                            "course_name": f"{course.grade}·{course.name}",
                            "course_short": course.name,
                            "grade": course.grade,
                        })
            elif op == "delete_course":
                course_id = CourseId(_extract_id(payload, "course_id"))
                if course_id not in course_map:
                    raise entity_not_found(
                        "COURSE_NOT_FOUND", "课程", course_id, "courses"
                    )
                del course_map[course_id]
                cascade_delete_course(event_map, course_id)
            elif op == "upsert_resource_pool":
                pool = ResourcePool.model_validate(unwrap_mutation_payload(op, payload))
                ensure_unique_pool_name(list(pool_map.values()), pool)
                pool_map[pool.id] = pool
            elif op == "delete_resource_pool":
                pool_id = ResourcePoolId(_extract_id(payload, "pool_id"))
                if pool_id not in pool_map:
                    raise entity_not_found(
                        "RESOURCE_POOL_NOT_FOUND", "资源池", pool_id, "resource_pools"
                    )
                del pool_map[pool_id]
                cascade_remove_pool_demand(event_map, pool_id)
            elif op == "upsert_event":
                event = Event.model_validate(unwrap_mutation_payload(op, payload))
                require_event_references(
                    event,
                    course_ids=course_map.keys(),
                    class_ids=class_map.keys(),
                    teacher_ids=teacher_map.keys(),
                    pool_ids=pool_map.keys(),
                )
                course = course_map[event.course_id]
                event = event.model_copy(update={
                    "course_name": f"{course.grade}·{course.name}",
                    "course_short": course.name,
                    "grade": course.grade,
                })
                event_map[event.id] = event
            elif op == "delete_event":
                event_id = EventId(_extract_id(payload, "event_id"))
                if event_id not in event_map:
                    raise entity_not_found("EVENT_NOT_FOUND", "事件", event_id, "events")
                del event_map[event_id]
            elif op == "upsert_rule":
                rule = parse_rule(unwrap_mutation_payload(op, payload))
                validate_pin_bounds(rule, current_settings)
                rule_map[rule.id] = rule
            elif op == "toggle_rule":
                rule_id = RuleId(_extract_id(payload, "rule_id"))
                if rule_id not in rule_map:
                    raise DomainError("RULE_NOT_FOUND", f"规则 {rule_id} 不存在")
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise DomainError(
                        "INVALID_MUTATION", "toggle_rule 的 payload.enabled 必须是布尔值"
                    )
                updated_rule = rule_map[rule_id].model_copy(
                    update={"enabled": enabled}
                )
                if updated_rule.enabled:
                    validate_pin_bounds(updated_rule, current_settings)
                rule_map[rule_id] = updated_rule
            elif op == "delete_rule":
                rule_id = RuleId(_extract_id(payload, "rule_id"))
                if rule_id not in rule_map:
                    raise DomainError("RULE_NOT_FOUND", f"规则 {rule_id} 不存在")
                del rule_map[rule_id]
            elif op == "apply_presets":
                overwrite = bool(payload.get("overwrite_existing", False))
                for preset in build_default_school_presets(current_settings):
                    if preset.id in rule_map and not overwrite:
                        continue
                    rule_map[preset.id] = preset
            else:
                raise DomainError("INVALID_MUTATION", f"不支持的 mutation op：{op}")
        except DomainError as exc:
            if (
                exc.code == "INVALID_MUTATION"
                and exc.details.get("mutation_index") == index
            ):
                raise
            if exc.code in _PASSTHROUGH_MUTATION_ERROR_CODES:
                raise
            details = dict(exc.details)
            details.update({"mutation_index": index, "op": op, "cause_code": exc.code})
            raise DomainError(
                "INVALID_MUTATION",
                f"第 {index + 1} 条 mutation（{op}）无效：{exc.detail}",
                details,
            ) from exc
        except ValidationError as exc:
            raise DomainError(
                "INVALID_MUTATION",
                f"第 {index + 1} 条 mutation（{op}）字段校验失败：{_pydantic_detail(exc)}",
                {"mutation_index": index, "op": op},
            ) from exc

    return SandboxState(
        settings=current_settings,
        teachers=list(teacher_map.values()),
        classes=list(class_map.values()),
        courses=list(course_map.values()),
        resource_pools=list(pool_map.values()),
        events=list(event_map.values()),
        rules=list(rule_map.values()),
    )


class ToolExecutor:
    """6 个原子工具的统一分发器（只读查询 + 纯内存沙箱试算）。"""

    def __init__(
        self,
        command_port: CommandPort,
        query_port: QueryPort,
        solver_port: SolverPort,
        verifier_port: VerifierPort,
    ) -> None:
        self.command_port = command_port
        self.query_port = query_port
        self.solver_port = solver_port
        self.verifier_port = verifier_port
        self.definitions: list[ToolDefinition] = list(TOOL_DEFINITIONS)

    @property
    def tools(self) -> list[ToolDefinition]:
        return list(self.definitions)

    def dispatch(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        user_messages: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        return self.execute(name, arguments, user_messages=user_messages)

    def execute(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        user_messages: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        try:
            args = _require_arguments(arguments)
            if name == "query_roster":
                return self._query_roster(args)
            if name == "query_rules":
                return self._query_rules(args)
            if name == "query_schedule":
                return self._query_schedule(args)
            if name == "dry_run_solve":
                return self._dry_run_solve(args)
            if name == "propose_changes":
                request = self.prepare_proposal(args)
                context: list[str] = [str(m) for m in (user_messages or ()) if str(m).strip()]
                for key in ("user_message", "user_messages"):
                    raw = args.get(key)
                    if isinstance(raw, str) and raw.strip():
                        context.append(raw)
                    elif isinstance(raw, list):
                        context.extend(
                            str(item) for item in raw if isinstance(item, str) and item.strip()
                        )
                guard_error = fuzzy_preference_guardrail(
                    context,
                    request.mutations,
                    summary=request.summary,
                    existing_rules=list(self.query_port.list_rules()),
                )
                if guard_error is not None:
                    raise guard_error
                return {
                    "ok": True,
                    "kind": "proposal_request",
                    "summary": request.summary,
                    "mutations": [
                        mutation.model_dump(mode="json") for mutation in request.mutations
                    ],
                    "auto_run_schedule": request.auto_run_schedule,
                }
            if name == "ask_user":
                return self._ask_user(args)
            return {
                "ok": False,
                "error": {"code": "UNKNOWN_TOOL", "detail": f"未知工具：{name}"},
            }
        except DomainError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except ValidationError as exc:
            return {
                "ok": False,
                "error": {"code": "INVALID_ARGUMENTS", "detail": _pydantic_detail(exc)},
            }

    def prepare_proposal(
        self, arguments: dict[str, Any] | None = None
    ) -> ProposalRequest:
        args = _require_arguments(arguments)
        summary = _req_str(args, "summary")
        if "mutations" not in args or args.get("mutations") is None:
            raise DomainError("INVALID_ARGUMENTS", "缺少 mutations 数组")
        mutations = normalize_mutations(args.get("mutations"))
        auto_run_schedule = _opt_bool(args, "auto_run_schedule", True)
        assert auto_run_schedule is not None
        return ProposalRequest(
            summary=summary,
            mutations=mutations,
            auto_run_schedule=auto_run_schedule,
        )

    def _ask_user(self, args: dict[str, Any]) -> dict[str, Any]:
        raw = args.get("questions")
        if not isinstance(raw, list) or not raw:
            raise DomainError("INVALID_ARGUMENTS", "questions 必须是非空字符串数组")
        questions: list[str] = []
        for index, item in enumerate(raw):
            if not isinstance(item, str) or not item.strip():
                raise DomainError(
                    "INVALID_ARGUMENTS", f"questions 第 {index + 1} 项必须是非空字符串"
                )
            questions.append(item.strip())
        return {"ok": True, "kind": "ask_user", "questions": questions}

    def _query_roster(self, args: dict[str, Any]) -> dict[str, Any]:
        entity = _req_str(args, "entity")
        if entity not in _ROSTER_ENTITIES:
            raise DomainError(
                "INVALID_ARGUMENTS", f"entity 必须是 {_ROSTER_ENTITIES} 之一"
            )
        filters = _filters_dict(args)
        for key in ("name", "grade", "subject", "course_short", "class_id", "teacher_id"):
            if key in args and key not in filters and args.get(key) is not None:
                filters[key] = args[key]
        name = _opt_str(filters, "name")
        grade = _opt_str(filters, "grade")
        subject = _opt_str(filters, "subject") or _opt_str(filters, "course_short")
        class_id = _opt_str(filters, "class_id")
        teacher_id = _opt_str(filters, "teacher_id")
        name_needle = name.lower() if name else None
        subject_needle = subject.lower() if subject else None

        def name_hit(value_id: str, value_name: str) -> bool:
            if name_needle is None:
                return True
            return name_needle in value_id.lower() or name_needle in value_name.lower()

        items: list[Any]
        if entity == "teachers":
            items = [
                teacher for teacher in self.query_port.list_teachers()
                if name_hit(teacher.id, teacher.name)
            ]
        elif entity == "classes":
            raw_classes = self.query_port.list_classes(grade=grade) if grade else (
                self.query_port.list_classes()
            )
            items = [
                class_group for class_group in raw_classes
                if (not grade or class_group.grade == grade)
                and name_hit(class_group.id, class_group.name)
            ]
        elif entity == "courses":
            raw_courses = self.query_port.list_courses(grade=grade) if grade else (
                self.query_port.list_courses()
            )
            items = []
            for course in raw_courses:
                if grade and course.grade != grade:
                    continue
                if name_needle is not None and not (
                    name_hit(course.id, course.name)
                    or name_needle in course.label.lower()
                ):
                    continue
                if subject_needle is not None and not any(
                    subject_needle in value
                    for value in (course.name.lower(), course.label.lower(), course.id.lower())
                ):
                    continue
                items.append(course)
        elif entity == "resource_pools":
            items = [
                pool for pool in self.query_port.list_resource_pools()
                if name_hit(pool.id, pool.name)
            ]
        else:
            raw_events = self.query_port.list_events(
                grade=grade,
                class_id=ClassId(class_id) if class_id else None,
                teacher_id=TeacherId(teacher_id) if teacher_id else None,
            )
            items = []
            for event in raw_events:
                if grade and event.grade != grade:
                    continue
                if class_id and class_id not in event.class_ids:
                    continue
                if teacher_id and teacher_id not in event.teacher_ids:
                    continue
                if subject_needle is not None:
                    haystack = (
                        event.course_short.lower(),
                        event.course_name.lower(),
                        event.course_id.lower(),
                    )
                    if not any(
                        value and (subject_needle in value or value in subject_needle)
                        for value in haystack
                    ):
                        continue
                if name_needle is not None:
                    haystack = (
                        event.id.lower(),
                        event.course_name.lower(),
                        event.course_short.lower(),
                    )
                    if not any(name_needle in value for value in haystack):
                        continue
                items.append(event)
        serialized = [item.model_dump(mode="json") for item in items]
        applied = {
            key: value for key, value in {
                "name": name,
                "grade": grade,
                "subject": subject,
                "class_id": class_id,
                "teacher_id": teacher_id,
            }.items() if value
        }
        return {
            "ok": True,
            "entity": entity,
            "filters": applied,
            "count": len(serialized),
            "items": serialized,
        }

    def _query_rules(self, args: dict[str, Any]) -> dict[str, Any]:
        filters = _filters_dict(args)
        for key in ("enabled", "source", "kind", "hard"):
            if key in args and key not in filters and args.get(key) is not None:
                filters[key] = args[key]
        enabled = _opt_bool(filters, "enabled", None)
        hard = _opt_bool(filters, "hard", None)
        source = _opt_str(filters, "source")
        kind = _opt_str(filters, "kind")
        if source is not None and source not in _RULE_SOURCES:
            raise DomainError(
                "INVALID_ARGUMENTS", f"source 必须是 {_RULE_SOURCES} 之一"
            )
        if kind is not None and kind not in _RULE_KINDS:
            raise DomainError("INVALID_ARGUMENTS", f"kind 必须是 {_RULE_KINDS} 之一")
        source_filter = cast(RuleSource, source) if source is not None else None
        rules = self.query_port.list_rules(
            enabled=enabled, source=source_filter, kind=kind
        )
        filtered = [
            rule for rule in rules
            if (enabled is None or rule.enabled == enabled)
            and (source is None or rule.source == source)
            and (kind is None or rule.kind == kind)
            and (hard is None or rule.hard == hard)
        ]
        applied = {
            key: value for key, value in {
                "enabled": enabled,
                "source": source,
                "kind": kind,
                "hard": hard,
            }.items() if value is not None
        }
        return {
            "ok": True,
            "filters": applied,
            "count": len(filtered),
            "rules": [dump_rule(rule) for rule in filtered],
        }

    def _query_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        scope = _opt_str(args, "scope") or "current"
        if scope not in _SCHEDULE_SCOPES:
            raise DomainError(
                "INVALID_ARGUMENTS", f"scope 必须是 {_SCHEDULE_SCOPES} 之一"
            )
        run_id = _opt_str(args, "run_id")
        filter_id = _opt_str(args, "filter_id")
        if scope == "run" and not run_id:
            raise DomainError("INVALID_ARGUMENTS", "scope='run' 时必须提供 run_id")
        class_id: ClassId | None = None
        teacher_id: TeacherId | None = None
        if filter_id:
            class_ids = {item.id for item in self.query_port.list_classes()}
            teacher_ids = {item.id for item in self.query_port.list_teachers()}
            if filter_id in class_ids:
                class_id = ClassId(filter_id)
            elif filter_id in teacher_ids:
                teacher_id = TeacherId(filter_id)
            else:
                raise DomainError(
                    "UNKNOWN_FILTER_ID",
                    f"filter_id「{filter_id}」既不是已知班级也不是已知老师",
                )
        record, placements, unplaced = self.query_port.get_schedule(
            run_id=RunId(run_id) if run_id else None,
            class_id=class_id,
            teacher_id=teacher_id,
        )
        if run_id and record is None:
            raise DomainError("RUN_NOT_FOUND", f"未找到排课版本 {run_id}")
        payload: dict[str, Any] = {
            "ok": True,
            "scope": scope,
            "run": record.model_dump(mode="json") if record is not None else None,
            "filters": {"class_id": class_id, "teacher_id": teacher_id},
            "placed_count": len(placements),
            "unplaced_count": len(unplaced),
            "unplaced_missing_total": sum(item.missing for item in unplaced),
            "unplaced": [item.model_dump(mode="json") for item in unplaced],
        }
        if scope == "unplaced":
            payload["placements"] = []
            payload["message"] = "仅返回未排摘要" if unplaced else "当前版本没有未排课程"
        else:
            payload["placements"] = [item.model_dump(mode="json") for item in placements]
            if record is None and not placements:
                payload["message"] = "当前尚无已排课表"
        return payload

    def _dry_run_solve(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_mutations = args.get("candidate_mutations")
        if raw_mutations is None:
            raw_mutations = args.get("mutations")
        if raw_mutations is None:
            raise DomainError("INVALID_ARGUMENTS", "缺少 candidate_mutations 数组")
        mutations = normalize_mutations(raw_mutations)
        raw_base_run_id = _opt_str(args, "base_run_id")
        base_run_id = RunId(raw_base_run_id) if raw_base_run_id else None
        allow_partial = _opt_bool(args, "allow_partial", True)
        assert allow_partial is not None

        snapshot_settings = self.query_port.get_settings()
        snapshot_teachers = list(self.query_port.list_teachers())
        snapshot_classes = list(self.query_port.list_classes())
        snapshot_courses = list(self.query_port.list_courses())
        snapshot_pools = list(self.query_port.list_resource_pools())
        snapshot_events = list(self.query_port.list_events())
        snapshot_rules = list(self.query_port.list_rules())

        base_record: ScheduleRunRecord | None = None
        base_placements: list[Placement] = []
        effective_base_run_id: RunId | None = None
        if base_run_id:
            record, placements, _ = self.query_port.get_schedule(run_id=base_run_id)
            if record is None:
                raise DomainError(
                    "BASE_RUN_NOT_FOUND", f"基准排课版本 {base_run_id} 不存在"
                )
            base_record = record
            base_placements = list(placements)
            effective_base_run_id = record.run_id or base_run_id
        else:
            current = self.query_port.get_current_run()
            if current is not None:
                record, placements, _ = self.query_port.get_schedule(
                    run_id=current.run_id
                )
                base_record = record or current
                base_placements = list(placements)
                effective_base_run_id = current.run_id

        state = apply_mutations_to_snapshot(
            settings=snapshot_settings,
            teachers=snapshot_teachers,
            classes=snapshot_classes,
            courses=snapshot_courses,
            resource_pools=snapshot_pools,
            events=snapshot_events,
            rules=snapshot_rules,
            mutations=mutations,
        )
        base_soft_penalty = (
            base_record.soft_penalty if base_record is not None else None
        )
        try:
            result = self.solver_port.solve(
                state.events,
                state.rules,
                state.settings,
                allow_partial=allow_partial,
                base_placements=base_placements or None,
                base_soft_penalty=base_soft_penalty,
            )
        except DomainError:
            raise
        except Exception as exc:
            raise DomainError("SOLVER_ERROR", f"沙箱求解失败：{exc}") from exc

        diff: ScheduleDiff | None = result.diff
        if diff is None and base_placements:
            try:
                diff = self.solver_port.compute_diff(
                    base_placements,
                    result.placements,
                    base_soft_penalty=base_soft_penalty or 0,
                    new_soft_penalty=result.total_soft_penalty,
                )
            except Exception as exc:
                raise DomainError("DIFF_ERROR", f"计算方案差异失败：{exc}") from exc

        if result.status == "INFEASIBLE" and not result.placements:
            # 无解时没有可校验的课表格；冲突已由 conflict_rule_ids 如实呈现，
            # 真正落库仍由 run_schedule 的独立校验门禁把关。
            verify_report = VerifyReport(
                violations=[],
                warnings=[],
                recomputed_soft_penalty=0,
                checked_rules=sum(1 for rule in state.rules if rule.enabled),
            )
        else:
            try:
                verify_report = self.verifier_port.verify_schedule(
                    state.events,
                    state.rules,
                    result.placements,
                    result.unplaced,
                    state.settings,
                )
            except DomainError:
                raise
            except Exception as exc:
                raise DomainError("VERIFIER_ERROR", f"沙箱独立校验失败：{exc}") from exc

        conflict_rule_ids: list[str] = []

        def add_conflict(rule_id: Any) -> None:
            cleaned = str(rule_id).strip()
            if cleaned and cleaned not in conflict_rule_ids:
                conflict_rule_ids.append(cleaned)

        for rule_id in result.conflict_rule_ids:
            add_conflict(rule_id)
        if result.status == "INFEASIBLE" or result.unplaced:
            try:
                diagnosed_ids, _ = self.solver_port.diagnose_conflicts(
                    state.events, state.rules, state.settings
                )
            except Exception:
                diagnosed_ids = []
            for rule_id in diagnosed_ids or []:
                add_conflict(rule_id)

        rule_by_id = {rule.id: rule for rule in state.rules}
        conflict_notes: dict[str, str] = {}
        for rule_id in conflict_rule_ids:
            rule = rule_by_id.get(RuleId(rule_id))
            if rule is None:
                conflict_notes[rule_id] = (
                    f"规则 {rule_id} 未在当前规则集中找到（可能已被删除或由隐式条件触发），"
                    "请核对后再调整相关约束。"
                )
                continue
            label = rule.note.strip() or f"{rule.kind} 规则"
            hardness = "硬约束" if rule.hard else "软约束"
            conflict_notes[rule_id] = (
                f"规则 {rule_id}（{label}，类型 {rule.kind}，{hardness}，权重 {rule.weight}）"
                "与当前排课条件冲突，导致无法完整排课，请考虑放宽、调权或停用该规则。"
            )

        unplaced = list(result.unplaced)
        feasible = result.status != "INFEASIBLE" and not unplaced
        if diff is not None:
            soft_penalty_delta = diff.soft_penalty_delta
        elif base_record is not None:
            soft_penalty_delta = result.total_soft_penalty - base_record.soft_penalty
        else:
            soft_penalty_delta = 0
        report = DryRunReport(
            feasible=feasible,
            status=result.status,
            placed_count=len(result.placements),
            unplaced=unplaced,
            conflict_rule_ids=conflict_rule_ids,
            conflict_notes=conflict_notes,
            soft_penalties=list(result.soft_penalties),
            total_soft_penalty=result.total_soft_penalty,
            soft_penalty_delta=soft_penalty_delta,
            diff=diff,
            churn_warning=bool(diff.churn_warning) if diff is not None else False,
            verifier_passed=verify_report.passed,
            verifier_violations=list(verify_report.violations),
            wall_time_sec=result.stats.wall_time_sec if result.stats is not None else 0.0,
        )
        return {
            "ok": True,
            "base_run_id": effective_base_run_id,
            "mutation_count": len(mutations),
            "report": report.model_dump(mode="json"),
        }
