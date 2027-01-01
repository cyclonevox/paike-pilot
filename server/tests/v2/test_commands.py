"""Wave 2 Track 2B tests: commands, queries, presets, verifier gate, and Excel I/O."""
from __future__ import annotations

import inspect
import json
import threading
import time
from types import SimpleNamespace

import pytest
from app.agent import apply_mutations_to_snapshot
from app.commands import SQLiteCommandService
from app.domain import (
    AgentSessionRecord,
    AvailabilityRule,
    ClassGroup,
    Course,
    DomainError,
    Event,
    EventSelector,
    Mutation,
    Placement,
    Proposal,
    ResourcePool,
    ScheduleDiff,
    Settings,
    SlotMove,
    SlotSelector,
    SolveResult,
    SolveStats,
    Teacher,
    UnplacedItem,
    VerifyReport,
    Violation,
)
from app.domain.presets import build_default_school_presets
from app.infra import connect_v2, fetch_one
from app.queries import SQLiteQueryService


class StubSolver:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.result: SolveResult | None = None
        self.diff: ScheduleDiff | None = None

    def solve(self, events, rules, settings, **kwargs):
        self.calls.append(
            {
                "events": list(events),
                "rules": list(rules),
                "settings": settings,
                **kwargs,
            }
        )
        assert self.result is not None
        return self.result

    def diagnose_conflicts(self, events, rules, settings, *, time_limit_sec=15.0):
        return [], SolveStats(status="INFEASIBLE", wall_time_sec=0.01)

    def compute_diff(
        self,
        base_placements,
        new_placements,
        *,
        base_soft_penalty=0,
        new_soft_penalty=0,
        **kwargs,
    ):
        if self.diff is not None:
            return self.diff
        return ScheduleDiff(
            moved_count=0, total_count=len(new_placements), moved_ratio=0.0,
        )


class StubVerifier:
    def __init__(self) -> None:
        self.report = VerifyReport()
        self.calls: list[dict] = []

    def verify_schedule(self, events, rules, placements, unplaced, settings, **kwargs):
        self.calls.append(
            {
                "events": list(events),
                "rules": list(rules),
                "placements": list(placements),
                "unplaced": list(unplaced),
                "settings": settings,
            }
        )
        return self.report


@pytest.fixture()
def env(tmp_path):
    db_path = tmp_path / "v2_commands.db"
    solver = StubSolver()
    verifier = StubVerifier()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=verifier)
    query = SQLiteQueryService(db_path)
    return SimpleNamespace(
        db_path=db_path, cmd=cmd, q=query, solver=solver, verifier=verifier,
    )


def make_placement(ev: Event, day: int, period: int, meeting_index: int = 0) -> Placement:
    return Placement(
        event_id=ev.id,
        course_id=ev.course_id,
        course_name=ev.course_name,
        course_short=ev.course_short,
        grade=ev.grade,
        class_ids=ev.class_ids,
        teacher_ids=ev.teacher_ids,
        day=day,
        period=period,
        meeting_index=meeting_index,
    )


def make_result(
    placements: list[Placement],
    unplaced: list[UnplacedItem] | None = None,
    *,
    status: str = "OPTIMAL",
    soft_penalty: int = 0,
) -> SolveResult:
    return SolveResult(
        status=status,
        placements=placements,
        unplaced=unplaced or [],
        total_soft_penalty=soft_penalty,
        stats=SolveStats(status=status, wall_time_sec=0.01),
    )


def seed_roster(cmd: SQLiteCommandService) -> dict[str, Event]:
    cmd.update_settings(Settings(days_per_week=5, periods_per_day=8, morning_periods=4))
    cmd.upsert_teacher(Teacher(id="t_zhao", name="赵敏"))
    cmd.upsert_teacher(Teacher(id="t_gao", name="高峰"))
    cmd.upsert_teacher(Teacher(id="t_wang", name="王芳"))
    cmd.upsert_class(ClassGroup(id="cl_7_1", name="七年级1班", grade="七年级"))
    cmd.upsert_class(ClassGroup(id="cl_7_2", name="七年级2班", grade="七年级"))
    cmd.upsert_course(Course(id="co_math", name="数学", grade="七年级"))
    cmd.upsert_course(Course(id="co_pe", name="体育", grade="七年级"))
    cmd.upsert_resource_pool(ResourcePool(id="playground", name="操场", capacity=3))
    math = cmd.upsert_event(
        Event(
            id="ev_math",
            course_id="co_math",
            class_ids=("cl_7_1",),
            teacher_ids=("t_wang",),
            weekly_count=2,
            tags=("core",),
        )
    )
    pe = cmd.upsert_event(
        Event(
            id="ev_pe",
            course_id="co_pe",
            class_ids=("cl_7_1", "cl_7_2"),
            teacher_ids=("t_zhao", "t_gao"),
            weekly_count=1,
            resource_demands={"playground": 2},
            tags=("combined", "pe"),
        )
    )
    return {"math": math, "pe": pe}


# ---- roster CRUD, filters, cascade ----


def test_roster_crud_filters_and_cascades(env):
    seed_roster(env.cmd)

    assert env.q.list_teachers(name="赵敏")[0].id == "t_zhao"
    assert [c.id for c in env.q.list_classes(grade="七年级")] == ["cl_7_1", "cl_7_2"]
    assert [c.label for c in env.q.list_courses(grade="七年级")] == [
        "七年级·数学", "七年级·体育",
    ]

    pe = next(e for e in env.q.list_events() if e.id == "ev_pe")
    assert pe.course_name == "七年级·体育"
    assert pe.course_short == "体育"
    assert pe.class_ids == ("cl_7_1", "cl_7_2")
    assert pe.teacher_ids == ("t_zhao", "t_gao")
    assert pe.resource_demands == {"playground": 2}
    assert pe.tags == ("combined", "pe")
    assert [e.id for e in env.q.list_events(teacher_id="t_wang")] == ["ev_math"]
    assert [e.id for e in env.q.list_events(class_id="cl_7_2")] == ["ev_pe"]
    assert [e.id for e in env.q.list_events(course_short="数学")] == ["ev_math"]
    assert [e.id for e in env.q.list_events(grade="七年级")] == ["ev_math", "ev_pe"]

    updated = env.cmd.upsert_event(
        pe.model_copy(
            update={
                "weekly_count": 2,
                "resource_demands": {"playground": 1},
                "tags": ("pe",),
                "note": "合班体育",
            }
        )
    )
    assert updated.weekly_count == 2
    assert updated.resource_demands == {"playground": 1}
    assert updated.tags == ("pe",)
    reloaded = next(e for e in env.q.list_events() if e.id == "ev_pe")
    assert reloaded == updated

    for kwargs, code in [
        ({"course_id": "co_missing"}, "COURSE_NOT_FOUND"),
        ({"class_ids": ("cl_missing",)}, "CLASS_NOT_FOUND"),
        ({"teacher_ids": ("t_missing",)}, "TEACHER_NOT_FOUND"),
        ({"resource_demands": {"pool_missing": 1}}, "RESOURCE_POOL_NOT_FOUND"),
    ]:
        base = {
            "id": "ev_bad",
            "course_id": "co_math",
            "class_ids": ("cl_7_1",),
            "teacher_ids": ("t_wang",),
            "weekly_count": 1,
        }
        base.update(kwargs)
        with pytest.raises(DomainError) as exc:
            env.cmd.upsert_event(Event(**base))
        assert exc.value.code == code
    assert all(e.id != "ev_bad" for e in env.q.list_events())

    env.cmd.delete_teacher("t_gao")
    remaining = next(e for e in env.q.list_events() if e.id == "ev_pe")
    assert remaining.teacher_ids == ("t_zhao",)
    env.cmd.delete_teacher("t_zhao")
    assert all(e.id != "ev_pe" for e in env.q.list_events())

    env.cmd.upsert_resource_pool(ResourcePool(id="lab", name="实验室", capacity=2))
    pe2 = env.cmd.upsert_event(
        Event(
            id="ev_pe2",
            course_id="co_pe",
            class_ids=("cl_7_1", "cl_7_2"),
            teacher_ids=("t_wang",),
            weekly_count=1,
            resource_demands={"lab": 1, "playground": 1},
        )
    )
    env.cmd.delete_resource_pool("lab")
    assert next(e for e in env.q.list_events() if e.id == pe2.id).resource_demands == {
        "playground": 1,
    }
    env.cmd.delete_class("cl_7_2")
    assert next(e for e in env.q.list_events() if e.id == pe2.id).class_ids == ("cl_7_1",)
    env.cmd.delete_class("cl_7_1")
    assert env.q.list_events() == []

    env.cmd.upsert_class(ClassGroup(id="cl_tmp", name="临时班", grade="七年级"))
    env.cmd.upsert_course(Course(id="co_tmp", name="阅读", grade="七年级"))
    env.cmd.upsert_event(
        Event(
            id="ev_tmp",
            course_id="co_tmp",
            class_ids=("cl_tmp",),
            teacher_ids=("t_wang",),
            weekly_count=1,
        )
    )
    env.cmd.delete_course("co_tmp")
    assert env.q.list_events() == []

    for call, code in [
        (lambda: env.cmd.delete_teacher("t_missing"), "TEACHER_NOT_FOUND"),
        (lambda: env.cmd.delete_class("cl_missing"), "CLASS_NOT_FOUND"),
        (lambda: env.cmd.delete_course("co_missing"), "COURSE_NOT_FOUND"),
        (lambda: env.cmd.delete_resource_pool("p_missing"), "RESOURCE_POOL_NOT_FOUND"),
        (lambda: env.cmd.delete_event("ev_missing"), "EVENT_NOT_FOUND"),
    ]:
        with pytest.raises(DomainError) as exc:
            call()
        assert exc.value.code == code

    with pytest.raises(DomainError) as exc:
        env.cmd.reset_all()
    assert exc.value.code == "CONFIRM_REQUIRED"
    env.cmd.reset_all(confirm=True)
    assert env.q.get_settings() == Settings()
    assert env.q.list_teachers() == []
    assert env.q.list_classes() == []
    assert env.q.list_courses() == []
    assert env.q.list_resource_pools() == []
    assert env.q.list_events() == []


# ---- rules & L0 presets ----


def test_rules_upsert_toggle_delete_and_strict_validation(env):
    rule = AvailabilityRule(
        id="r_avail",
        selector=EventSelector(teacher_ids=("t_zhao",)),
        slots=SlotSelector(days=(3,), periods=(5, 6)),
        source="manual",
        note="周三下午教研",
    )
    assert env.cmd.upsert_rule(rule) == rule
    assert env.q.list_rules() == [rule]
    assert env.q.list_rules(source="manual", kind="availability", enabled=True) == [rule]
    assert env.q.list_rules(enabled=False) == []

    toggled = env.cmd.toggle_rule("r_avail", enabled=False)
    assert toggled.enabled is False
    assert env.q.list_rules(enabled=False) == [toggled]
    assert env.q.list_rules(enabled=True) == []
    for invalid in ("false", 1, 0, None):
        with pytest.raises(DomainError) as bad_toggle:
            env.cmd.toggle_rule("r_avail", enabled=invalid)  # type: ignore[arg-type]
        assert bad_toggle.value.code == "INVALID_PAYLOAD"
    assert env.q.list_rules(enabled=False) == [toggled]

    with pytest.raises(DomainError) as exc:
        env.cmd.upsert_rule({"id": "bad", "kind": "cardinality", "group_by": "class"})
    assert exc.value.code == "INVALID_RULE"

    env.cmd.delete_rule("r_avail")
    assert env.q.list_rules() == []
    with pytest.raises(DomainError) as exc2:
        env.cmd.toggle_rule("r_avail", enabled=True)
    assert exc2.value.code == "RULE_NOT_FOUND"


def test_apply_default_presets_idempotent_and_overwrite_switch(env):
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    env.cmd.update_settings(settings)
    expected = build_default_school_presets(settings)

    first = env.cmd.apply_default_presets()
    assert [r.id for r in first] == [r.id for r in expected]
    rules = env.q.list_rules()
    assert {r.id for r in rules} >= {r.id for r in expected}
    assert all(r.source == "preset" and r.enabled for r in rules)

    assert env.cmd.apply_default_presets() == []
    assert len(env.q.list_rules()) == len(rules)

    env.cmd.toggle_rule("preset_even_daily_spread", enabled=False)
    assert env.cmd.apply_default_presets() == []
    by_id = {r.id: r for r in env.q.list_rules()}
    assert by_id["preset_even_daily_spread"].enabled is False

    overwritten = env.cmd.apply_default_presets(overwrite_existing=True)
    assert [r.id for r in overwritten] == [r.id for r in expected]
    assert all(r.enabled for r in env.q.list_rules())


# ---- atomic mutations ----


def test_apply_mutations_success_and_atomic_rollback(env):
    mutations = [
        Mutation(
            op="update_settings",
            payload={"days_per_week": 6, "periods_per_day": 8, "morning_periods": 4},
        ),
        Mutation(op="upsert_teacher", payload={"id": "t_1", "name": "李老师"}),
        Mutation(
            op="upsert_class",
            payload={"id": "cl_1", "name": "一年级1班", "grade": "一年级"},
        ),
        Mutation(
            op="upsert_course",
            payload={"id": "co_1", "name": "语文", "grade": "一年级"},
        ),
        Mutation(
            op="upsert_resource_pool",
            payload={"id": "lab", "name": "实验室", "capacity": 2},
        ),
        Mutation(
            op="upsert_event",
            payload={
                "id": "ev_1",
                "course_id": "co_1",
                "class_ids": ["cl_1"],
                "teacher_ids": ["t_1"],
                "weekly_count": 2,
                "resource_demands": {"lab": 1},
                "tags": ["x"],
            },
        ),
        Mutation(
            op="upsert_rule",
            payload={
                "id": "r_1",
                "kind": "pin",
                "selector": {"teacher_ids": ["t_1"]},
                "day": 1,
                "period": 2,
            },
        ),
        Mutation(op="toggle_rule", payload={"id": "r_1", "enabled": False}),
    ]
    assert env.cmd.apply_mutations(mutations) == len(mutations)
    assert env.q.get_settings().days_per_week == 6
    assert env.q.list_events()[0].resource_demands == {"lab": 1}
    assert env.q.list_rules()[0].enabled is False

    assert env.cmd.apply_mutations(
        [
            Mutation(op="apply_presets", payload={}),
            Mutation(op="delete_rule", payload={"id": "r_1"}),
        ]
    ) == 2
    assert all(r.id != "r_1" for r in env.q.list_rules())
    assert len(env.q.list_rules()) >= 5

    with pytest.raises(DomainError) as exc:
        env.cmd.apply_mutations(
            [
                Mutation(op="upsert_teacher", payload={"id": "t_ghost", "name": "幽灵"}),
                Mutation(
                    op="upsert_event",
                    payload={
                        "id": "ev_bad",
                        "course_id": "missing",
                        "class_ids": ["cl_1"],
                        "teacher_ids": ["t_1"],
                        "weekly_count": 1,
                    },
                ),
            ]
        )
    assert exc.value.code == "COURSE_NOT_FOUND"
    assert env.q.list_teachers(name="幽灵") == []
    assert all(e.id != "ev_bad" for e in env.q.list_events())

    with pytest.raises(DomainError) as exc2:
        env.cmd.apply_mutations(
            [
                Mutation(op="upsert_teacher", payload={"id": "t_rb2", "name": "回滚"}),
                Mutation(op="upsert_teacher", payload={"id": "t_bad", "name": "   "}),
            ]
        )
    assert exc2.value.code == "INVALID_PAYLOAD"
    assert env.q.list_teachers(name="回滚") == []

    assert env.cmd.apply_mutations(
        [
            Mutation(op="delete_event", payload={"event_id": "ev_1"}),
            Mutation(op="delete_rule", payload={"rule_id": "preset_even_daily_spread"}),
        ]
    ) == 2
    assert env.q.list_events() == []
    assert all(r.id != "preset_even_daily_spread" for r in env.q.list_rules())


# ---- scheduling commands ----


def test_run_schedule_verifier_gate_hot_start_and_revert(env):
    events = seed_roster(env.cmd)
    env.cmd.upsert_event(
        Event(
            id="ev_art",
            course_id="co_pe",
            class_ids=("cl_7_2",),
            teacher_ids=("t_wang",),
            weekly_count=1,
        )
    )
    placements = [
        make_placement(events["math"], 1, 1, 0),
        make_placement(events["math"], 2, 1, 1),
        make_placement(events["pe"], 1, 2, 0),
    ]
    unplaced = [UnplacedItem(event_id="ev_art", missing=1, reason="时段不足")]
    env.solver.result = make_result(
        placements, unplaced, status="PARTIAL", soft_penalty=15,
    )

    record, result = env.cmd.run_schedule(note="首次排课", seed=7)
    assert record.is_current is True
    assert record.status == "PARTIAL"
    assert record.placed == 3
    assert record.unplaced_count == 1
    assert record.soft_penalty == 15
    assert record.note == "首次排课"
    assert record.seed == 7
    assert record.base_run_id is None
    assert record.diff is None
    assert result.diff is None
    assert env.q.get_current_run() == record
    assert env.q.list_runs() == [record]

    call = env.solver.calls[-1]
    assert call["settings"].days_per_week == 5
    assert {e.id for e in call["events"]} == {"ev_math", "ev_pe", "ev_art"}
    assert call["rules"] == []
    assert call["base_placements"] is None
    assert call["base_soft_penalty"] is None
    assert call["seed"] == 7
    assert call["allow_partial"] is True
    assert env.verifier.calls[-1]["placements"] == placements
    assert env.verifier.calls[-1]["unplaced"] == unplaced

    run_record, got_placements, got_unplaced = env.q.get_schedule()
    assert run_record == record
    assert {(p.event_id, p.day, p.period) for p in got_placements} == {
        ("ev_math", 1, 1),
        ("ev_math", 2, 1),
        ("ev_pe", 1, 2),
    }
    assert [u.event_id for u in got_unplaced] == ["ev_art"]

    _, by_class, unplaced_by_class = env.q.get_schedule(class_id="cl_7_2")
    assert {p.event_id for p in by_class} == {"ev_pe"}
    assert [u.event_id for u in unplaced_by_class] == ["ev_art"]
    _, by_teacher, unplaced_by_teacher = env.q.get_schedule(teacher_id="t_wang")
    assert {p.event_id for p in by_teacher} == {"ev_math"}
    assert [u.event_id for u in unplaced_by_teacher] == ["ev_art"]
    _, by_pool, unplaced_by_pool = env.q.get_schedule(pool_id="playground")
    assert {p.event_id for p in by_pool} == {"ev_pe"}
    assert unplaced_by_pool == []
    assert env.q.get_schedule(run_id="run_missing") == (None, [], [])

    # Verifier failure must raise and leave the old current run untouched.
    new_placements = [
        make_placement(events["math"], 4, 4, 0),
        make_placement(events["math"], 5, 4, 1),
        make_placement(events["pe"], 2, 5, 0),
    ]
    env.solver.result = make_result(new_placements, [], soft_penalty=20)
    env.verifier.report = VerifyReport(
        violations=[
            Violation(
                code="TEACHER_CLASH",
                severity="hard",
                message="王芳同一节同时上两门课",
                event_id="ev_math",
                day=4,
                period=4,
            )
        ],
        checked_rules=2,
    )
    with pytest.raises(DomainError) as exc:
        env.cmd.run_schedule()
    assert exc.value.code == "VERIFICATION_FAILED"
    assert exc.value.details["violations"][0]["code"] == "TEACHER_CLASH"
    assert env.q.get_current_run() == record
    assert env.q.list_runs() == [record]
    assert {(p.event_id, p.day, p.period) for p in env.q.get_schedule()[1]} == {
        ("ev_math", 1, 1),
        ("ev_math", 2, 1),
        ("ev_pe", 1, 2),
    }

    # Infeasible solver result raises with conflict_rule_ids and writes nothing.
    env.verifier.report = VerifyReport()
    infeasible = SolveResult(
        status="INFEASIBLE",
        stats=SolveStats(status="INFEASIBLE", wall_time_sec=0.02),
        conflict_rule_ids=["r_conflict_1", "r_conflict_2"],
    )
    env.solver.result = infeasible
    with pytest.raises(DomainError) as exc_inf:
        env.cmd.run_schedule()
    assert exc_inf.value.code == "SCHEDULE_INFEASIBLE"
    assert exc_inf.value.details["conflict_rule_ids"] == [
        "r_conflict_1", "r_conflict_2",
    ]
    assert env.q.list_runs() == [record]

    # Hot start from base_run_id persists diff_json and passes base context.
    diff = ScheduleDiff(
        moved_count=2,
        total_count=3,
        moved_ratio=2 / 3,
        affected_class_ids=("cl_7_1",),
        affected_teacher_ids=("t_wang",),
        soft_penalty_delta=5,
        churn_warning=False,
        changes=(
            SlotMove(
                event_id="ev_math",
                course_name="七年级·数学",
                class_ids=("cl_7_1",),
                teacher_ids=("t_wang",),
                removed_slots=((1, 1),),
                added_slots=((4, 4),),
            ),
        ),
    )
    env.solver.diff = diff
    env.solver.result = make_result(new_placements, [], soft_penalty=20)
    record2, result2 = env.cmd.run_schedule(
        base_run_id=record.run_id, perturbation_weight=80, seed=99, note="调课",
    )
    assert result2.diff == diff
    assert record2.diff == diff
    assert record2.base_run_id == record.run_id
    assert record2.is_current is True
    assert record2.soft_penalty == 20
    call2 = env.solver.calls[-1]
    assert call2["base_soft_penalty"] == 15
    assert {(p.event_id, p.day, p.period) for p in call2["base_placements"]} == {
        ("ev_math", 1, 1),
        ("ev_math", 2, 1),
        ("ev_pe", 1, 2),
    }
    assert call2["perturbation_weight"] == 80
    assert call2["seed"] == 99
    assert env.q.get_current_run() == record2
    assert env.q.get_current_run().diff == diff
    assert env.q.get_schedule()[0].is_current is True

    # Enabled rules are passed to solver; disabled rules are ignored.
    env.cmd.upsert_rule(
        AvailabilityRule(id="r_on", selector=EventSelector(), slots=SlotSelector(days=(5,)))
    )
    env.cmd.upsert_rule(
        AvailabilityRule(
            id="r_off", selector=EventSelector(), slots=SlotSelector(days=(4,)), enabled=False,
        )
    )
    env.solver.diff = None
    env.solver.result = make_result(new_placements, [], soft_penalty=20)
    env.cmd.run_schedule()
    assert [r.id for r in env.solver.calls[-1]["rules"]] == ["r_on"]

    with pytest.raises(DomainError) as exc_base:
        env.cmd.run_schedule(base_run_id="run_missing")
    assert exc_base.value.code == "RUN_NOT_FOUND"

    reverted = env.cmd.revert_schedule(record.run_id)
    assert reverted.is_current is True
    assert reverted.run_id == record.run_id
    assert env.q.get_current_run().run_id == record.run_id
    assert sum(1 for r in env.q.list_runs() if r.is_current) == 1
    with pytest.raises(DomainError) as exc_rev:
        env.cmd.revert_schedule("run_missing")
    assert exc_rev.value.code == "RUN_NOT_FOUND"


def test_schedule_requires_injected_ports_and_prunes_history(env):
    events = seed_roster(env.cmd)
    env.solver.result = make_result(
        [make_placement(events["math"], 1, 1), make_placement(events["pe"], 1, 2)],
    )
    runs = []
    for i in range(22):
        record, _ = env.cmd.run_schedule(seed=i)
        runs.append(record)

    history = env.q.list_runs()
    assert len(history) == 20
    ids = {r.run_id for r in history}
    assert ids == {r.run_id for r in runs[2:]}
    assert history[0].run_id == runs[-1].run_id
    assert history[0].is_current is True
    assert sum(1 for r in history if r.is_current) == 1
    assert env.q.get_schedule(run_id=runs[0].run_id) == (None, [], [])
    assert env.q.get_schedule(run_id=runs[1].run_id) == (None, [], [])
    with connect_v2(env.db_path) as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS c FROM timetable")["c"] == 40

    no_ports = SQLiteCommandService(env.db_path)
    with pytest.raises(DomainError) as exc:
        no_ports.run_schedule()
    assert exc.value.code == "SOLVER_UNAVAILABLE"


def test_invalid_payload_errors_are_json_serializable(env):
    with pytest.raises(DomainError) as settings_error:
        env.cmd.apply_mutations([
            Mutation(
                op="update_settings",
                payload={
                    "days_per_week": 5,
                    "periods_per_day": 8,
                    "morning_periods": 9,
                },
                summary="非法设置",
            )
        ])
    assert settings_error.value.code == "INVALID_PAYLOAD"
    json.dumps(settings_error.value.details, ensure_ascii=False)
    error = settings_error.value.details["errors"][0]
    assert set(error) == {"loc", "msg", "type"}
    assert "morning_periods" in error["msg"]

    with pytest.raises(DomainError) as empty_field_error:
        env.cmd.apply_mutations([
            Mutation(
                op="upsert_teacher",
                payload={"id": "t_empty", "name": "   "},
                summary="空姓名",
            )
        ])
    assert empty_field_error.value.code == "INVALID_PAYLOAD"
    json.dumps(empty_field_error.value.details, ensure_ascii=False)
    field_error = empty_field_error.value.details["errors"][0]
    assert set(field_error) == {"loc", "msg", "type"}
    assert "name" in field_error["msg"]


def test_update_settings_mutation_merges_with_stored_settings(env):
    env.cmd.update_settings(
        Settings(days_per_week=4, periods_per_day=6, morning_periods=2)
    )

    env.cmd.apply_mutations([
        Mutation(
            op="update_settings",
            payload={"periods_per_day": 7},
            summary="只调整每天节数",
        )
    ])
    assert env.q.get_settings() == Settings(
        days_per_week=4, periods_per_day=7, morning_periods=2
    )

    env.cmd.apply_mutations([
        Mutation(
            op="update_settings",
            payload={"settings": {"morning_periods": 3}},
            summary="包装 payload 局部更新",
        )
    ])
    assert env.q.get_settings() == Settings(
        days_per_week=4, periods_per_day=7, morning_periods=3
    )

    with pytest.raises(DomainError) as exc:
        env.cmd.apply_mutations([
            Mutation(
                op="update_settings",
                payload={"periods_per_day": 2, "morning_periods": 3},
                summary="非法组合",
            )
        ])
    assert exc.value.code == "INVALID_PAYLOAD"
    assert env.q.get_settings() == Settings(
        days_per_week=4, periods_per_day=7, morning_periods=3
    )


@pytest.mark.parametrize(
    "update_call",
    [
        pytest.param(
            lambda cmd: cmd.merge_settings({"morning_periods": 3}),
            id="merge_settings",
        ),
        pytest.param(
            lambda cmd: cmd.apply_mutations([
                Mutation(
                    op="update_settings",
                    payload={"morning_periods": 3},
                    summary="并发更新上午节数",
                )
            ]),
            id="apply_mutations",
        ),
    ],
)
def test_partial_settings_update_serializes_with_concurrent_writer(env, update_call):
    started = threading.Event()
    finished = threading.Event()

    def worker() -> None:
        started.set()
        update_call(env.cmd)
        finished.set()

    with connect_v2(env.db_path, immediate=True) as conn:
        conn.execute(
            "UPDATE settings SET value_json = ? WHERE key = ?",
            (json.dumps(7), "periods_per_day"),
        )
        thread = threading.Thread(target=worker)
        thread.start()
        assert started.wait(timeout=2)
        time.sleep(0.2)
        assert not finished.is_set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert env.q.get_settings() == Settings(
        days_per_week=5, periods_per_day=7, morning_periods=3
    )


def test_mutation_payload_wrapping_parity_between_dry_run_and_commit(env):
    env.cmd.update_settings(
        Settings(days_per_week=4, periods_per_day=6, morning_periods=2)
    )
    mutations = [
        Mutation(
            op="update_settings",
            payload={"settings": {"periods_per_day": 7}},
            summary="包装 settings",
        ),
        Mutation(
            op="upsert_teacher",
            payload={"teacher": {"id": "t_wrap", "name": "包装老师"}},
            summary="包装 teacher",
        ),
        Mutation(
            op="upsert_class",
            payload={"class": {"id": "cl_wrap", "name": "包装1班", "grade": "七年级"}},
            summary="包装 class",
        ),
        Mutation(
            op="upsert_course",
            payload={"course": {"id": "co_wrap", "name": "包装课", "grade": "七年级"}},
            summary="包装 course",
        ),
        Mutation(
            op="upsert_resource_pool",
            payload={"resource_pool": {"id": "pool_wrap", "name": "包装操场", "capacity": 2}},
            summary="包装 resource_pool",
        ),
        Mutation(
            op="upsert_event",
            payload={
                "event": {
                    "id": "ev_wrap",
                    "course_id": "co_wrap",
                    "class_ids": ["cl_wrap"],
                    "teacher_ids": ["t_wrap"],
                    "weekly_count": 1,
                }
            },
            summary="包装 event",
        ),
        Mutation(
            op="upsert_rule",
            payload={"rule": {"id": "r_wrap", "kind": "availability"}},
            summary="包装 rule",
        ),
    ]

    snapshot = apply_mutations_to_snapshot(
        settings=env.q.get_settings(),
        teachers=env.q.list_teachers(),
        classes=env.q.list_classes(),
        courses=env.q.list_courses(),
        resource_pools=env.q.list_resource_pools(),
        events=env.q.list_events(),
        rules=env.q.list_rules(),
        mutations=mutations,
    )
    assert snapshot.settings == Settings(
        days_per_week=4, periods_per_day=7, morning_periods=2
    )
    assert [t.id for t in snapshot.teachers] == ["t_wrap"]
    assert [c.id for c in snapshot.classes] == ["cl_wrap"]
    assert [c.id for c in snapshot.courses] == ["co_wrap"]
    assert [p.id for p in snapshot.resource_pools] == ["pool_wrap"]
    assert [e.id for e in snapshot.events] == ["ev_wrap"]
    assert [r.id for r in snapshot.rules] == ["r_wrap"]

    assert env.cmd.apply_mutations(mutations) == len(mutations)
    assert env.q.get_settings() == snapshot.settings
    assert env.q.list_teachers() == snapshot.teachers
    assert env.q.list_classes() == snapshot.classes
    assert env.q.list_courses() == snapshot.courses
    assert env.q.list_resource_pools() == snapshot.resource_pools
    persisted_events = env.q.list_events()
    assert [
        (e.id, e.course_id, e.class_ids, e.teacher_ids, e.weekly_count)
        for e in persisted_events
    ] == [
        (e.id, e.course_id, e.class_ids, e.teacher_ids, e.weekly_count)
        for e in snapshot.events
    ]
    assert env.q.list_rules() == snapshot.rules


def test_save_and_get_agent_session(env):
    proposal = Proposal(
        proposal_id="prop_1",
        summary="新增规则",
        mutations=[Mutation(op="upsert_rule", payload={"id": "r1"})],
        base_run_id=None,
    )
    session = AgentSessionRecord(
        session_id="sess_1",
        status="waiting_approval",
        messages=[{"role": "user", "content": "周三下午不排"}],
        pending_proposal=proposal,
    )
    saved = env.cmd.save_session(session)
    assert saved.updated_at
    assert saved.pending_proposal == proposal
    assert env.q.get_session("sess_1") == saved

    done = saved.model_copy(update={"status": "completed", "pending_proposal": None})
    env.cmd.save_session(done)
    loaded = env.q.get_session("sess_1")
    assert loaded is not None
    assert loaded.status == "completed"
    assert loaded.pending_proposal is None
    assert env.q.get_session("sess_missing") is None


def test_persist_session_turn_removed_unused_base_revision(env):
    from app.commands import roster
    from app.domain.ports import CommandPort

    for method in (
        CommandPort.persist_session_turn,
        SQLiteCommandService.persist_session_turn,
        roster.persist_session_turn,
    ):
        assert "base_revision" not in inspect.signature(method).parameters

    saved = env.cmd.save_session(
        AgentSessionRecord(session_id="sess_turn", status="idle", messages=[])
    )
    assert saved.revision == 1
    updated = env.cmd.persist_session_turn(
        "sess_turn",
        status="idle",
        appended_messages=[{"role": "user", "content": "继续"}],
        pending_proposal=None,
        guardrail_cursor=0,
        updated_at="2026-01-01 00:00:00",
    )
    assert updated.revision == 2
    assert updated.messages == [{"role": "user", "content": "继续"}]
    assert env.q.get_session("sess_turn") == updated


def test_run_schedule_passes_through_unknown_and_model_invalid(env):
    for status, expected_code in (
        ("UNKNOWN", "SOLVER_UNKNOWN"),
        ("MODEL_INVALID", "SOLVER_MODEL_INVALID"),
    ):
        env.solver.result = make_result([], [], status=status)
        with pytest.raises(DomainError) as exc:
            env.cmd.run_schedule()
        assert exc.value.code == expected_code
        assert exc.value.details["solver_status"] == status
        assert env.q.list_runs() == []
