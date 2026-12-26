"""复审阻塞项回归：沙箱/落库对拍、Pin 越界防护与 diagnose 可行性语义。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.agent import ScriptedLLMTransport, apply_mutations_to_snapshot
from app.commands import SQLiteCommandService
from app.domain import (
    AvailabilityRule,
    ClassGroup,
    Course,
    DomainError,
    Event,
    EventSelector,
    Mutation,
    PinRule,
    ResourcePool,
    Rule,
    SequenceRule,
    Settings,
    SlotSelector,
    SolveResult,
    SolveStats,
    Teacher,
    parse_rule,
)
from app.domain.semantics import (
    cascade_delete_course,
    cascade_remove_class,
    cascade_remove_pool_demand,
    cascade_remove_teacher,
)
from app.main import create_app
from app.queries.views import SQLiteQueryService
from app.solver import diagnose_conflicts, solve
from app.verifier import ScheduleVerifier
from fastapi.testclient import TestClient

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _project(
    settings: Settings,
    teachers: list[Teacher],
    classes: list[ClassGroup],
    courses: list[Course],
    pools: list[ResourcePool],
    events: list[Event],
    rules: list[Rule],
) -> dict[str, Any]:
    return {
        "settings": settings.model_dump(mode="json"),
        "teachers": sorted((t.model_dump(mode="json") for t in teachers), key=lambda x: x["id"]),
        "classes": sorted((c.model_dump(mode="json") for c in classes), key=lambda x: x["id"]),
        "courses": sorted((c.model_dump(mode="json") for c in courses), key=lambda x: x["id"]),
        "pools": sorted((p.model_dump(mode="json") for p in pools), key=lambda x: x["id"]),
        "events": sorted((e.model_dump(mode="json") for e in events), key=lambda x: x["id"]),
        "rules": sorted((r.model_dump(mode="json") for r in rules), key=lambda x: x["id"]),
    }


def _project_query(q: SQLiteQueryService) -> dict[str, Any]:
    return _project(
        q.get_settings(),
        q.list_teachers(),
        q.list_classes(),
        q.list_courses(),
        q.list_resource_pools(),
        q.list_events(),
        q.list_rules(),
    )


def _project_snapshot(state: Any) -> dict[str, Any]:
    return _project(
        state.settings,
        list(state.teachers),
        list(state.classes),
        list(state.courses),
        list(state.resource_pools),
        list(state.events),
        list(state.rules),
    )


def _seed_pair(tmp_path: Path) -> tuple[SQLiteCommandService, SQLiteQueryService]:
    db_path = tmp_path / "parity.db"
    cmd = SQLiteCommandService(db_path)
    q = SQLiteQueryService(db_path)
    cmd.update_settings(Settings(days_per_week=5, periods_per_day=8, morning_periods=4))
    cmd.upsert_teacher(Teacher(id="t1", name="张老师"))
    cmd.upsert_teacher(Teacher(id="t2", name="李老师"))
    cmd.upsert_class(ClassGroup(id="cl1", name="七年级1班", grade="七年级"))
    cmd.upsert_class(ClassGroup(id="cl2", name="七年级2班", grade="七年级"))
    cmd.upsert_course(Course(id="co_math", name="数学", grade="七年级"))
    cmd.upsert_course(Course(id="co_chinese", name="语文", grade="七年级"))
    cmd.upsert_resource_pool(ResourcePool(id="playground", name="操场", capacity=2))
    cmd.upsert_resource_pool(ResourcePool(id="lab", name="实验室", capacity=2))
    cmd.upsert_event(Event(
        id="ev_math",
        course_id="co_math",
        class_ids=("cl1",),
        teacher_ids=("t1",),
        weekly_count=2,
    ))
    cmd.upsert_event(Event(
        id="ev_combined",
        course_id="co_chinese",
        class_ids=("cl1", "cl2"),
        teacher_ids=("t1", "t2"),
        weekly_count=1,
        resource_demands={"playground": 1, "lab": 1},
        tags=("combined",),
    ))
    cmd.upsert_rule(PinRule(
        id="r_pin_day5",
        selector=EventSelector(event_ids=("ev_math",)),
        day=5,
        period=8,
        hard=True,
        source="manual",
        note="钉在周五第8节",
    ))
    cmd.upsert_rule(parse_rule({
        "id": "preset_core_prefer_morning",
        "kind": "availability",
        "selector": {"course_shorts": ["数学"]},
        "slots": {"days": None, "periods": [5, 6, 7, 8]},
        "hard": False,
        "weight": 99,
        "enabled": True,
        "source": "preset",
        "note": "自定义保留",
    }))
    return cmd, q


def _apply_both(
    cmd: SQLiteCommandService,
    q: SQLiteQueryService,
    mutations: list[Mutation],
) -> tuple[dict[str, Any], Any, DomainError | None, DomainError | None]:
    before = _project_query(q)
    snap_state = None
    snap_exc: DomainError | None = None
    try:
        settings = q.get_settings()
        snap_state = apply_mutations_to_snapshot(
            settings=settings,
            teachers=q.list_teachers(),
            classes=q.list_classes(),
            courses=q.list_courses(),
            resource_pools=q.list_resource_pools(),
            events=q.list_events(),
            rules=q.list_rules(),
            mutations=mutations,
        )
    except DomainError as exc:
        snap_exc = exc
    db_exc: DomainError | None = None
    try:
        cmd.apply_mutations(mutations)
    except DomainError as exc:
        db_exc = exc
    return before, snap_state, snap_exc, db_exc


def _assert_parity_success(
    cmd: SQLiteCommandService,
    q: SQLiteQueryService,
    mutations: list[Mutation],
) -> Any:
    _before, snap_state, snap_exc, db_exc = _apply_both(cmd, q, mutations)
    assert snap_exc is None, f"snapshot raised {snap_exc}"
    assert db_exc is None, f"DB raised {db_exc}"
    assert _project_snapshot(snap_state) == _project_query(q)
    return snap_state


def _assert_parity_error(
    cmd: SQLiteCommandService,
    q: SQLiteQueryService,
    mutations: list[Mutation],
    code: str,
) -> tuple[DomainError, DomainError]:
    before, _snap_state, snap_exc, db_exc = _apply_both(cmd, q, mutations)
    assert snap_exc is not None, f"snapshot did not raise for {code}"
    assert db_exc is not None, f"DB did not raise for {code}"
    assert snap_exc.code == db_exc.code == code
    assert snap_exc.detail == db_exc.detail
    assert snap_exc.details == db_exc.details
    assert _project_query(q) == before
    return snap_exc, db_exc


def test_parity_upsert_event_foreign_key_validation(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path)
    base = {
        "id": "ev_bad",
        "course_id": "co_math",
        "class_ids": ["cl1"],
        "teacher_ids": ["t1"],
        "weekly_count": 1,
    }
    for patch, code in [
        ({"course_id": "co_missing"}, "COURSE_NOT_FOUND"),
        ({"class_ids": ["cl_missing"]}, "CLASS_NOT_FOUND"),
        ({"teacher_ids": ["t_missing"]}, "TEACHER_NOT_FOUND"),
        ({"resource_demands": {"pool_missing": 1}}, "RESOURCE_POOL_NOT_FOUND"),
    ]:
        payload = {**base, **patch}
        _assert_parity_error(
            cmd,
            q,
            [Mutation(op="upsert_event", payload=payload, summary="坏事件")],
            code,
        )

    _assert_parity_success(
        cmd,
        q,
        [Mutation(op="upsert_event", payload=base, summary="合法事件")],
    )
    assert any(event.id == "ev_bad" for event in q.list_events())


def test_parity_unique_constraints(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path)
    _assert_parity_error(
        cmd,
        q,
        [Mutation(
            op="upsert_class",
            payload={"id": "cl_dup", "name": "七年级1班", "grade": "七年级"},
            summary="重复班级名",
        )],
        "CONSTRAINT_VIOLATION",
    )
    _assert_parity_error(
        cmd,
        q,
        [Mutation(
            op="upsert_course",
            payload={"id": "co_dup", "name": "数学", "grade": "七年级"},
            summary="重复课程",
        )],
        "CONSTRAINT_VIOLATION",
    )
    _assert_parity_error(
        cmd,
        q,
        [Mutation(
            op="upsert_resource_pool",
            payload={"id": "pool_dup", "name": "操场", "capacity": 1},
            summary="重复资源池",
        )],
        "CONSTRAINT_VIOLATION",
    )
    # 同 id 覆盖自身不算重名
    _assert_parity_success(
        cmd,
        q,
        [Mutation(
            op="upsert_class",
            payload={
                "id": "cl1",
                "name": "七年级1班",
                "grade": "七年级",
                "note": "允许自覆盖",
            },
            summary="同 id 更新",
        )],
    )
    assert next(c for c in q.list_classes() if c.id == "cl1").note == "允许自覆盖"


def test_parity_apply_presets_overwrite_existing(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path / "keep")
    _assert_parity_success(
        cmd,
        q,
        [Mutation(
            op="apply_presets",
            payload={"overwrite_existing": False},
            summary="保留已有预设",
        )],
    )
    kept = next(r for r in q.list_rules() if r.id == "preset_core_prefer_morning")
    assert kept.weight == 99
    assert kept.note == "自定义保留"

    cmd2, q2 = _seed_pair(tmp_path / "overwrite")
    _assert_parity_success(
        cmd2,
        q2,
        [Mutation(
            op="apply_presets",
            payload={"overwrite_existing": True},
            summary="覆盖已有预设",
        )],
    )
    overwritten = next(r for r in q2.list_rules() if r.id == "preset_core_prefer_morning")
    assert overwritten.weight == 10
    assert overwritten.note != "自定义保留"


def test_parity_delete_cascades_and_orphan_cleanup(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path / "pool_teacher")
    _assert_parity_error(
        cmd,
        q,
        [Mutation(op="delete_teacher", payload={"teacher_id": "t_missing"}, summary="删不存在教师")],
        "TEACHER_NOT_FOUND",
    )
    _assert_parity_success(
        cmd,
        q,
        [Mutation(op="delete_resource_pool", payload={"pool_id": "lab"}, summary="删实验室")],
    )
    combined = next(e for e in q.list_events() if e.id == "ev_combined")
    assert combined.resource_demands == {"playground": 1}

    _assert_parity_success(
        cmd,
        q,
        [Mutation(op="delete_teacher", payload={"teacher_id": "t1"}, summary="删张老师")],
    )
    remaining_ids = {e.id for e in q.list_events()}
    assert "ev_math" not in remaining_ids  # 唯一教师被删 → 事件成为孤儿并清理
    combined = next(e for e in q.list_events() if e.id == "ev_combined")
    assert combined.teacher_ids == ("t2",)

    _assert_parity_success(
        cmd,
        q,
        [Mutation(op="delete_teacher", payload={"teacher_id": "t2"}, summary="删李老师")],
    )
    assert all(e.id != "ev_combined" for e in q.list_events())

    cmd_cls, q_cls = _seed_pair(tmp_path / "class")
    _assert_parity_success(
        cmd_cls,
        q_cls,
        [Mutation(op="delete_class", payload={"class_id": "cl2"}, summary="删七年级2班")],
    )
    combined = next(e for e in q_cls.list_events() if e.id == "ev_combined")
    assert combined.class_ids == ("cl1",)
    _assert_parity_success(
        cmd_cls,
        q_cls,
        [Mutation(op="delete_class", payload={"class_id": "cl1"}, summary="删七年级1班")],
    )
    assert q_cls.list_events() == []

    cmd_course, q_course = _seed_pair(tmp_path / "course")
    _assert_parity_success(
        cmd_course,
        q_course,
        [Mutation(op="delete_course", payload={"course_id": "co_chinese"}, summary="删语文课")],
    )
    assert {e.id for e in q_course.list_events()} == {"ev_math"}


def test_parity_conflicting_id_is_rejected(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path / "conflicting_ids")
    for mutation in (
        Mutation(
            op="delete_teacher",
            payload={"id": "t1", "teacher_id": "t2"},
            summary="冲突删除教师",
        ),
        Mutation(
            op="toggle_rule",
            payload={
                "id": "r_pin_day5",
                "rule_id": "preset_core_prefer_morning",
                "enabled": False,
            },
            summary="冲突开关",
        ),
        Mutation(
            op="delete_rule",
            payload={"id": "preset_core_prefer_morning", "rule_id": "r_pin_day5"},
            summary="冲突删除规则",
        ),
    ):
        _assert_parity_error(cmd, q, [mutation], "CONFLICTING_TARGET_ID")
    assert {t.id for t in q.list_teachers()} == {"t1", "t2"}
    rules_by_id = {r.id: r for r in q.list_rules()}
    assert rules_by_id["r_pin_day5"].enabled is True
    assert rules_by_id["preset_core_prefer_morning"].enabled is True


def test_parity_settings_pin_conflict_and_pin_bounds(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path / "settings")
    _assert_parity_error(
        cmd,
        q,
        [Mutation(
            op="update_settings",
            payload={"days_per_week": 4},
            summary="缩为4天",
        )],
        "SETTINGS_CONFLICT_WITH_PIN",
    )
    _assert_parity_success(
        cmd,
        q,
        [Mutation(
            op="update_settings",
            payload={"days_per_week": 6},
            summary="扩为6天",
        )],
    )
    assert q.get_settings().days_per_week == 6

    for hard in (True, False):
        payload = {
            "id": f"r_pin_oob_{hard}",
            "kind": "pin",
            "selector": {"event_ids": ["ev_math"]},
            "day": 7,
            "period": 8,
            "hard": hard,
            "weight": 10,
            "enabled": True,
            "source": "manual",
            "note": "越界 pin",
        }
        _assert_parity_error(
            cmd,
            q,
            [Mutation(op="upsert_rule", payload=payload, summary="越界 pin")],
            "PIN_OUT_OF_RANGE",
        )
    _assert_parity_success(
        cmd,
        q,
        [Mutation(
            op="upsert_rule",
            payload={
                "id": "r_pin_day6",
                "kind": "pin",
                "selector": {"event_ids": ["ev_math"]},
                "day": 6,
                "period": 8,
                "hard": True,
                "enabled": True,
                "source": "manual",
                "note": "6天内合法 pin",
            },
            summary="合法 pin",
        )],
    )


def test_pin_solver_defense_and_soft_penalty_parity() -> None:
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    events = [
        Event(
            id="ev1",
            course_id="co1",
            class_ids=("c1",),
            teacher_ids=("t1",),
            weekly_count=2,
        )
    ]
    hard_pin = PinRule(
        id="pin_oob_hard",
        selector=EventSelector(event_ids=("ev1",)),
        day=7,
        period=8,
        hard=True,
        source="manual",
    )
    result = solve(
        events, [hard_pin], settings, allow_partial=True, time_limit_sec=2.0
    )
    assert result.status == "INFEASIBLE"
    core, stats = diagnose_conflicts(events, [hard_pin], settings, time_limit_sec=2.0)
    assert stats.status == "INFEASIBLE"
    assert "pin_oob_hard" in core

    soft_pin = PinRule(
        id="pin_oob_soft",
        selector=EventSelector(event_ids=("ev1",)),
        day=7,
        period=8,
        hard=False,
        weight=10,
        source="manual",
    )
    soft_result = solve(
        events, [soft_pin], settings, allow_partial=True, time_limit_sec=2.0
    )
    assert soft_result.status in ("OPTIMAL", "FEASIBLE")
    assert soft_result.total_soft_penalty == 10
    report = ScheduleVerifier().verify_schedule(
        events,
        [soft_pin],
        soft_result.placements,
        soft_result.unplaced,
        settings,
    )
    assert report.passed is True
    assert report.recomputed_soft_penalty == soft_result.total_soft_penalty == 10


def _post_json(client: TestClient, path: str, payload: dict[str, Any], expected: int = 201):
    response = client.post(path, json=payload)
    assert response.status_code == expected, response.text
    return response.json()


def _seed_api_minimal(client: TestClient) -> None:
    _post_json(client, "/api/v2/teachers", {"id": "t1", "name": "张老师"})
    _post_json(client, "/api/v2/classes", {"id": "cl1", "name": "七年级1班", "grade": "七年级"})
    _post_json(client, "/api/v2/courses", {"id": "co1", "name": "数学", "grade": "七年级"})
    _post_json(
        client,
        "/api/v2/events",
        {
            "id": "ev1",
            "course_id": "co1",
            "class_ids": ["cl1"],
            "teacher_ids": ["t1"],
            "weekly_count": 2,
        },
    )


def test_pin_bounds_api_and_dry_run(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "pin_api.db", llm_transport=ScriptedLLMTransport([]))
    ) as client:
        _seed_api_minimal(client)
        oob_pin = {
            "id": "r_pin_oob",
            "kind": "pin",
            "selector": {"event_ids": ["ev1"]},
            "day": 7,
            "period": 8,
            "hard": True,
            "enabled": True,
            "source": "manual",
            "note": "越界 pin",
        }
        hard_resp = client.post("/api/v2/rules", json=oob_pin)
        assert hard_resp.status_code == 422, hard_resp.text
        assert hard_resp.json()["code"] == "PIN_OUT_OF_RANGE"
        soft_resp = client.post(
            "/api/v2/rules", json={**oob_pin, "id": "r_pin_oob_soft", "hard": False}
        )
        assert soft_resp.status_code == 422, soft_resp.text
        assert soft_resp.json()["code"] == "PIN_OUT_OF_RANGE"

        dry_run = client.post(
            "/api/v2/schedule/dry-run",
            json={"candidate_mutations": [{
                "op": "upsert_rule",
                "payload": oob_pin,
                "summary": "沙箱越界 pin",
            }]},
        )
        assert dry_run.status_code == 422, dry_run.text
        assert dry_run.json()["code"] == "PIN_OUT_OF_RANGE"

        expand = client.put("/api/v2/settings", json={"days_per_week": 7})
        assert expand.status_code == 200, expand.text
        created = client.post(
            "/api/v2/rules", json={**oob_pin, "id": "r_pin_day7"}
        )
        assert created.status_code == 201, created.text
        shrink = client.put("/api/v2/settings", json={"days_per_week": 5})
        assert shrink.status_code == 409, shrink.text
        assert shrink.json()["code"] == "SETTINGS_CONFLICT_WITH_PIN"
        assert "r_pin_day7" in shrink.json()["details"]["rule_ids"]
        assert client.get("/api/v2/settings").json()["days_per_week"] == 7


def test_diagnose_distinguishes_feasible_infeasible_and_physical_overload(
    tmp_path: Path,
) -> None:
    with TestClient(
        create_app(tmp_path / "diag_api.db", llm_transport=ScriptedLLMTransport([]))
    ) as client:
        _seed_api_minimal(client)
        feasible = client.post("/api/v2/schedule/diagnose", json={})
        assert feasible.status_code == 200, feasible.text
        body = feasible.json()
        assert body["feasible"] is True
        assert body["status"] == "feasible"
        assert body["reason"] is None
        assert body["stats"]["status"] in ("OPTIMAL", "FEASIBLE")
        assert body["conflict_rule_ids"] == []

        # 物理容量/课时自身超载（50 > 5×8=40），无任何硬规则冲突
        _post_json(
            client,
            "/api/v2/events",
            {
                "id": "ev_overloaded",
                "course_id": "co1",
                "class_ids": ["cl1"],
                "teacher_ids": ["t1"],
                "weekly_count": 50,
            },
        )
        overloaded = client.post("/api/v2/schedule/diagnose", json={})
        assert overloaded.status_code == 200, overloaded.text
        over_body = overloaded.json()
        assert over_body["feasible"] is False
        assert over_body["status"] == "infeasible"
        assert over_body["reason"] == "physical_overload"
        assert over_body["stats"]["status"] == "INFEASIBLE"
        assert over_body["conflict_rule_ids"] == []
        assert "物理容量" in over_body["message"]


def test_diagnose_rule_conflict_and_unknown_timeout(tmp_path: Path, monkeypatch) -> None:
    with TestClient(
        create_app(tmp_path / "diag_rule.db", llm_transport=ScriptedLLMTransport([]))
    ) as client:
        _seed_api_minimal(client)
        _post_json(
            client,
            "/api/v2/rules",
            {
                "id": "r_diag_pin",
                "kind": "pin",
                "selector": {"event_ids": ["ev1"]},
                "day": 1,
                "period": 1,
                "hard": True,
                "source": "manual",
                "note": "钉在周一第1节",
            },
        )
        _post_json(
            client,
            "/api/v2/rules",
            {
                "id": "r_diag_unavail",
                "kind": "availability",
                "selector": {"teacher_ids": ["t1"]},
                "slots": {"days": [1], "periods": [1]},
                "hard": True,
                "source": "manual",
                "note": "张老师周一第1节禁排",
            },
        )
        conflict = client.post("/api/v2/schedule/diagnose", json={})
        assert conflict.status_code == 200, conflict.text
        cbody = conflict.json()
        assert cbody["feasible"] is False
        assert cbody["status"] == "infeasible"
        assert cbody["reason"] == "rule_conflict"
        assert {"r_diag_pin", "r_diag_unavail"} <= set(cbody["conflict_rule_ids"])

        services = client.app.state.services
        monkeypatch.setattr(
            services.solver,
            "diagnose_conflicts",
            lambda *args, **kwargs: (
                [],
                SolveStats(status="UNKNOWN", wall_time_sec=0.01),
            ),
        )
        unknown = client.post("/api/v2/schedule/diagnose", json={})
        assert unknown.status_code == 200, unknown.text
        ubody = unknown.json()
        assert ubody["feasible"] is False
        assert ubody["status"] == "unknown"
        assert ubody["reason"] == "solver_unknown"
        assert ubody["stats"]["status"] == "UNKNOWN"

        monkeypatch.setattr(
            services.solver,
            "diagnose_conflicts",
            lambda *args, **kwargs: (
                [],
                SolveStats(status="MODEL_INVALID", wall_time_sec=0.01),
            ),
        )
        model_invalid = client.post("/api/v2/schedule/diagnose", json={})
        assert model_invalid.status_code == 200, model_invalid.text
        mbody = model_invalid.json()
        assert mbody["feasible"] is False
        assert mbody["status"] == "model_invalid"
        assert mbody["reason"] == "model_invalid"
        assert "超时" not in mbody["message"]
        assert mbody["stats"]["status"] == "MODEL_INVALID"


def test_parity_target_id_conflicts_and_strict_booleans(tmp_path: Path) -> None:
    cmd, q = _seed_pair(tmp_path)
    _assert_parity_error(
        cmd,
        q,
        [Mutation(
            op="toggle_rule",
            payload={
                "id": "r_pin_day5",
                "rule_id": "preset_core_prefer_morning",
                "enabled": True,
            },
            summary="冲突目标 ID",
        )],
        "CONFLICTING_TARGET_ID",
    )
    _assert_parity_error(
        cmd,
        q,
        [Mutation(
            op="delete_teacher",
            payload={"id": "t1", "teacher_id": "t2"},
            summary="冲突删除教师",
        )],
        "CONFLICTING_TARGET_ID",
    )
    for bad_enabled in ("false", 0, 1, "true", None):
        _assert_parity_error(
            cmd,
            q,
            [Mutation(
                op="toggle_rule",
                payload={"rule_id": "r_pin_day5", "enabled": bad_enabled},
                summary="非布尔开关",
            )],
            "INVALID_PAYLOAD",
        )
    for bad_overwrite in ("true", 0, 1, "false", None):
        _assert_parity_error(
            cmd,
            q,
            [Mutation(
                op="apply_presets",
                payload={"overwrite_existing": bad_overwrite},
                summary="非布尔覆盖开关",
            )],
            "INVALID_PAYLOAD",
        )


def test_multiple_block_rules_solve_verify_and_diagnose() -> None:
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    ev = Event(
        id="ev1",
        course_id="co1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=4,
    )
    blk2 = SequenceRule(
        id="blk2",
        mode="block",
        selector=EventSelector(event_ids=("ev1",)),
        size=2,
        min_blocks=2,
        hard=True,
        source="manual",
    )
    blk4 = SequenceRule(
        id="blk4",
        mode="block",
        selector=EventSelector(event_ids=("ev1",)),
        size=4,
        min_blocks=1,
        hard=True,
        source="manual",
    )
    result = solve([ev], [blk2, blk4], settings, allow_partial=False, time_limit_sec=5.0)
    assert result.status == "OPTIMAL"
    assert len(result.placements) == 4
    report = ScheduleVerifier().verify_schedule(
        [ev], [blk2, blk4], result.placements, result.unplaced, settings
    )
    assert report.passed is True

    # 两条互斥 hard block 规则：2天×3节，weekly_count=4，blk2(min2) 与 blk3(min1)
    settings2 = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    ev2 = Event(
        id="ev2",
        course_id="co1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=4,
    )
    blk2b = SequenceRule(
        id="blk2",
        mode="block",
        selector=EventSelector(event_ids=("ev2",)),
        size=2,
        min_blocks=2,
        hard=True,
        source="manual",
    )
    blk3 = SequenceRule(
        id="blk3",
        mode="block",
        selector=EventSelector(event_ids=("ev2",)),
        size=3,
        min_blocks=1,
        hard=True,
        source="manual",
    )
    assert solve(
        [ev2], [blk2b], settings2, allow_partial=False, time_limit_sec=5.0
    ).status == "OPTIMAL"
    assert solve(
        [ev2], [blk3], settings2, allow_partial=False, time_limit_sec=5.0
    ).status == "OPTIMAL"
    core, stats = diagnose_conflicts(
        [ev2], [blk2b, blk3], settings2, time_limit_sec=5.0
    )
    assert stats.status == "INFEASIBLE"
    assert set(core) == {"blk2", "blk3"}
    combined = solve(
        [ev2], [blk2b, blk3], settings2, allow_partial=True, time_limit_sec=5.0
    )
    assert combined.status == "INFEASIBLE"

    # hard block + soft block 并存：软罚分与 verifier 对账一致
    soft_blk3 = SequenceRule(
        id="blk3_soft",
        mode="block",
        selector=EventSelector(event_ids=("ev2",)),
        size=3,
        min_blocks=1,
        hard=False,
        weight=7,
        source="manual",
    )
    soft_result = solve(
        [ev2], [blk2b, soft_blk3], settings2, allow_partial=False, time_limit_sec=5.0
    )
    assert soft_result.status in ("OPTIMAL", "FEASIBLE")
    soft_report = ScheduleVerifier().verify_schedule(
        [ev2],
        [blk2b, soft_blk3],
        soft_result.placements,
        soft_result.unplaced,
        settings2,
    )
    assert soft_report.passed is True
    assert soft_report.recomputed_soft_penalty == soft_result.total_soft_penalty == 7


def test_cascade_helpers_are_pure_and_never_mutate_input_mapping() -> None:
    ev = Event(
        id="ev1",
        course_id="co1",
        class_ids=("cl1", "cl2"),
        teacher_ids=("t1", "t2"),
        weekly_count=1,
        resource_demands={"p1": 1, "p2": 1},
    )
    original = {"ev1": ev}
    by_teacher = cascade_remove_teacher(original, "t1")
    assert original["ev1"].teacher_ids == ("t1", "t2")
    assert by_teacher["ev1"].teacher_ids == ("t2",)
    by_class = cascade_remove_class(original, "cl2")
    assert original["ev1"].class_ids == ("cl1", "cl2")
    assert by_class["ev1"].class_ids == ("cl1",)
    without_course = cascade_delete_course(original, "co1")
    assert "ev1" in original and without_course == {}
    by_pool = cascade_remove_pool_demand(original, "p2")
    assert original["ev1"].resource_demands == {"p1": 1, "p2": 1}
    assert by_pool["ev1"].resource_demands == {"p1": 1}


def test_diagnose_block_rule_feasible_boundaries(tmp_path: Path) -> None:
    settings = Settings(days_per_week=1, periods_per_day=3, morning_periods=1)
    ev = Event(
        id="ev1",
        course_id="co1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=2,
    )
    blk2 = SequenceRule(
        id="blk2",
        mode="block",
        selector=EventSelector(event_ids=("ev1",)),
        size=2,
        min_blocks=1,
        hard=True,
        source="manual",
    )
    no_p1 = AvailabilityRule(
        id="no_p1",
        selector=EventSelector(event_ids=("ev1",)),
        slots=SlotSelector(periods=(1,)),
        hard=True,
        source="manual",
    )
    result = solve(
        [ev], [blk2, no_p1], settings, allow_partial=False, time_limit_sec=5.0
    )
    assert result.status == "OPTIMAL"
    assert len(result.placements) == 2
    core, stats = diagnose_conflicts(
        [ev], [blk2, no_p1], settings, time_limit_sec=5.0
    )
    assert core == []
    assert stats.status in ("OPTIMAL", "FEASIBLE")

    with TestClient(
        create_app(
            tmp_path / "diag_block_1x3.db", llm_transport=ScriptedLLMTransport([])
        )
    ) as client:
        res = client.put(
            "/api/v2/settings",
            json={"days_per_week": 1, "periods_per_day": 3, "morning_periods": 1},
        )
        assert res.status_code == 200, res.text
        _seed_api_minimal(client)
        _post_json(client, "/api/v2/rules", {
            "id": "blk2",
            "kind": "sequence",
            "mode": "block",
            "selector": {"event_ids": ["ev1"]},
            "size": 2,
            "min_blocks": 1,
            "hard": True,
            "source": "manual",
            "note": "两节连堂",
        })
        _post_json(client, "/api/v2/rules", {
            "id": "no_p1",
            "kind": "availability",
            "selector": {"event_ids": ["ev1"]},
            "slots": {"days": None, "periods": [1]},
            "hard": True,
            "source": "manual",
            "note": "禁第1节",
        })
        diag = client.post("/api/v2/schedule/diagnose", json={})
        assert diag.status_code == 200, diag.text
        body = diag.json()
        assert body["feasible"] is True
        assert body["status"] == "feasible"
        assert body["conflict_rule_ids"] == []
        run = client.post("/api/v2/schedule/run", json={})
        assert run.status_code == 200, run.text
        assert run.json()["run"]["status"] == "OPTIMAL"
        assert run.json()["run"]["placed"] == 2

    settings_full = Settings()
    ev_day = Event(
        id="ev_day",
        course_id="co1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=8,
    )
    blk8 = SequenceRule(
        id="whole_day_block",
        mode="block",
        selector=EventSelector(event_ids=("ev_day",)),
        size=8,
        min_blocks=1,
        hard=True,
        source="manual",
    )
    day_result = solve(
        [ev_day], [blk8], settings_full, allow_partial=False, time_limit_sec=5.0
    )
    assert day_result.status == "OPTIMAL"
    assert len(day_result.placements) == 8
    day_core, day_stats = diagnose_conflicts(
        [ev_day], [blk8], settings_full, time_limit_sec=5.0
    )
    assert day_core == []
    assert day_stats.status in ("OPTIMAL", "FEASIBLE")

    with TestClient(
        create_app(
            tmp_path / "diag_block_8x8.db", llm_transport=ScriptedLLMTransport([])
        )
    ) as client2:
        _post_json(client2, "/api/v2/teachers", {"id": "t1", "name": "张老师"})
        _post_json(client2, "/api/v2/classes", {
            "id": "cl1", "name": "七年级1班", "grade": "七年级",
        })
        _post_json(client2, "/api/v2/courses", {
            "id": "co1", "name": "数学", "grade": "七年级",
        })
        _post_json(client2, "/api/v2/events", {
            "id": "ev_day",
            "course_id": "co1",
            "class_ids": ["cl1"],
            "teacher_ids": ["t1"],
            "weekly_count": 8,
        })
        _post_json(client2, "/api/v2/rules", {
            "id": "whole_day_block",
            "kind": "sequence",
            "mode": "block",
            "selector": {"event_ids": ["ev_day"]},
            "size": 8,
            "min_blocks": 1,
            "hard": True,
            "source": "manual",
            "note": "全天连堂",
        })
        diag = client2.post("/api/v2/schedule/diagnose", json={})
        assert diag.status_code == 200, diag.text
        body = diag.json()
        assert body["feasible"] is True
        assert body["conflict_rule_ids"] == []


def test_api_rules_strict_bool_and_null_consistency(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            tmp_path / "rules_strict_bool.db", llm_transport=ScriptedLLMTransport([])
        )
    ) as client:
        _seed_api_minimal(client)
        created = client.post("/api/v2/rules", json={
            "id": "r_toggle",
            "kind": "availability",
            "selector": {"teacher_ids": ["t1"]},
            "slots": {"days": [3], "periods": [5]},
            "hard": False,
            "weight": 10,
            "enabled": True,
            "source": "manual",
            "note": "待开关规则",
        })
        assert created.status_code == 201, created.text
        for bad in ("false", 0, 1, "true", None):
            toggle = client.post(
                "/api/v2/rules/r_toggle/toggle", json={"enabled": bad}
            )
            assert toggle.status_code == 422, toggle.text
            assert toggle.json()["code"] == "INVALID_PAYLOAD"
            presets = client.post(
                "/api/v2/rules/presets/apply",
                json={"overwrite_existing": bad},
            )
            assert presets.status_code == 422, presets.text
            assert presets.json()["code"] == "INVALID_PAYLOAD"
        toggled = client.post(
            "/api/v2/rules/r_toggle/toggle", json={"enabled": False}
        )
        assert toggled.status_code == 200, toggled.text
        assert toggled.json()["enabled"] is False
        applied = client.post(
            "/api/v2/rules/presets/apply", json={"overwrite_existing": True}
        )
        assert applied.status_code == 200, applied.text
        applied_default = client.post("/api/v2/rules/presets/apply")
        assert applied_default.status_code == 200, applied_default.text
        applied_empty = client.post("/api/v2/rules/presets/apply", json={})
        assert applied_empty.status_code == 200, applied_empty.text


def test_solve_passes_through_unknown_and_model_invalid(monkeypatch) -> None:
    from ortools.sat.python import cp_model

    settings = Settings()
    ev = Event(
        id="ev1",
        course_id="co1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=2,
    )
    monkeypatch.setattr(cp_model.CpSolver, "NumBranches", lambda self: 0)
    monkeypatch.setattr(cp_model.CpSolver, "NumConflicts", lambda self: 0)
    for status_const, expected in (
        (cp_model.UNKNOWN, "UNKNOWN"),
        (cp_model.MODEL_INVALID, "MODEL_INVALID"),
    ):
        monkeypatch.setattr(
            cp_model.CpSolver,
            "Solve",
            lambda self, model, _c=status_const: _c,
        )
        result = solve([ev], [], settings, allow_partial=True, time_limit_sec=1.0)
        assert result.status == expected
        assert result.stats.status == expected
        assert result.placements == []
        assert result.unplaced == []


def test_api_run_and_dry_run_passthrough_unknown_and_model_invalid(
    tmp_path: Path, monkeypatch
) -> None:
    with TestClient(
        create_app(
            tmp_path / "status_passthrough.db", llm_transport=ScriptedLLMTransport([])
        )
    ) as client:
        _seed_api_minimal(client)
        services = client.app.state.services
        for status, expected_code, http_status in (
            ("UNKNOWN", "SOLVER_UNKNOWN", 409),
            ("MODEL_INVALID", "SOLVER_MODEL_INVALID", 422),
        ):
            def fake_solve(*args, _status=status, **kwargs):
                return SolveResult(
                    status=_status,
                    stats=SolveStats(status=_status, wall_time_sec=0.01),
                )

            monkeypatch.setattr(services.solver, "solve", fake_solve)
            run_resp = client.post("/api/v2/schedule/run", json={})
            assert run_resp.status_code == http_status, run_resp.text
            assert run_resp.json()["code"] == expected_code
            dry_resp = client.post("/api/v2/schedule/dry-run", json={})
            assert dry_resp.status_code == 200, dry_resp.text
            report = dry_resp.json()["report"]
            assert report["status"] == status
            assert report["feasible"] is False
            assert report["verifier_passed"] is False
            assert report["conflict_rule_ids"] == []
