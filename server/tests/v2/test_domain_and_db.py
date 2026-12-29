"""Wave 1 tests: domain models, 5 Tier-1 rules, L0 presets, ports DTOs, and v2 SQLite."""
from __future__ import annotations

import json
import sqlite3

import pytest
from app.domain import (
    AgentSessionRecord,
    AgentTurnResponse,
    ApprovalResult,
    AvailabilityRule,
    CardinalityRule,
    ClassGroup,
    Course,
    CustomRule,
    CustomRuleSpec,
    DomainError,
    DryRunReport,
    Event,
    EventSelector,
    LLMResponse,
    Mutation,
    PinRule,
    Placement,
    Proposal,
    ResourceCapacityRule,
    ResourcePool,
    ScheduleDiff,
    ScheduleRunRecord,
    SequenceRule,
    Settings,
    SlotMove,
    SlotSelector,
    SoftPenaltyItem,
    SolveResult,
    SolveStats,
    Teacher,
    ToolCallRequest,
    ToolDefinition,
    UnplacedItem,
    VerifyReport,
    Violation,
    build_default_school_presets,
    dump_rule,
    dump_rule_json,
    parse_rule,
    parse_rules,
)
from app.infra import (
    connect_v2,
    fetch_all,
    fetch_one,
    get_settings,
    init_v2_db,
    prune_schedule_runs,
    set_settings,
    transaction,
    wipe_all,
)
from pydantic import ValidationError

# ---- 1. Domain Models ----


def test_settings_and_entities_validation():
    s = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    assert s.all_days == (1, 2, 3, 4, 5)
    assert s.morning_period_tuple == (1, 2, 3, 4)
    assert s.afternoon_period_tuple == (5, 6, 7, 8)

    with pytest.raises(ValidationError):
        Settings(days_per_week=5, periods_per_day=6, morning_periods=7)

    t = Teacher(id="t_zhang", name=" 张建国 ", note="数学组")
    assert t.name == "张建国"
    with pytest.raises(ValidationError):
        Teacher(id="t_empty", name="   ")

    c = Course(id="co_7_math", name="数学", grade="七年级")
    assert c.label == "七年级·数学"

    cl = ClassGroup(id="cl_7_1", name="七年级1班", grade="七年级")
    assert cl.grade == "七年级"

    pool = ResourcePool(id="playground", name="操场", capacity=3)
    assert pool.capacity == 3
    with pytest.raises(ValidationError):
        ResourcePool(id="bad", name="操场", capacity=0)

    ev = Event(
        id="ev_pe_combined",
        course_id="co_7_pe",
        course_name="七年级·体育",
        course_short="体育",
        grade="七年级",
        class_ids=("cl_7_1", "cl_7_2", "cl_7_3", "cl_7_1"),
        teacher_ids=("t_zhao", "t_gao"),
        weekly_count=4,
        resource_demands={"playground": 3},
        tags=("combined", "pe"),
    )
    assert ev.class_ids == ("cl_7_1", "cl_7_2", "cl_7_3")
    with pytest.raises(ValidationError):
        Event(
            id="bad_ev",
            course_id="co_7_pe",
            class_ids=(),
            teacher_ids=("t_zhao",),
            weekly_count=2,
        )
    with pytest.raises(ValidationError):
        Event(
            id="bad_dem",
            course_id="co_7_pe",
            class_ids=("cl_7_1",),
            teacher_ids=("t_zhao",),
            weekly_count=2,
            resource_demands={"playground": 0},
        )


def test_schedule_diff_verify_report_and_domain_error():
    diff = ScheduleDiff(
        moved_count=4,
        total_count=685,
        moved_ratio=4 / 685,
        affected_class_ids=("cl_7_1", "cl_7_2"),
        affected_teacher_ids=("t_wang",),
        soft_penalty_delta=30,
        churn_warning=False,
        changes=(
            SlotMove(
                event_id="ev_1",
                course_name="七年级·英语",
                class_ids=("cl_7_1",),
                teacher_ids=("t_wang",),
                removed_slots=((2, 1),),
                added_slots=((2, 6),),
            ),
        ),
    )
    assert diff.moved_count == 4
    assert not diff.churn_warning
    assert diff.soft_penalty_delta == 30

    rep = VerifyReport(
        violations=[],
        warnings=[Violation(code="SOFT_AVAIL", severity="soft", message="下午主科", penalty=10)],
        recomputed_soft_penalty=10,
        checked_rules=5,
    )
    assert rep.passed
    assert "PASS" in rep.summary()

    res = SolveResult(
        status="PARTIAL",
        placements=[
            Placement(
                event_id="ev_1", class_ids=("cl_7_1",), teacher_ids=("t_wang",), day=2, period=6,
            )
        ],
        unplaced=[UnplacedItem(event_id="ev_2", missing=1, reason="测试")],
        soft_penalties=[SoftPenaltyItem(rule_id="r1", violations=1, weight=10, penalty=10)],
        total_soft_penalty=10,
        stats=SolveStats(status="PARTIAL", wall_time_sec=0.5),
        diff=diff,
    )
    assert res.status == "PARTIAL"
    assert res.unplaced[0].event_id == "ev_2"

    err = DomainError("CONFLICT", "固定课冲突", {"rule_ids": ["r1", "r2"]})
    assert err.to_dict() == {
        "code": "CONFLICT",
        "detail": "固定课冲突",
        "details": {"rule_ids": ["r1", "r2"]},
    }

    spec = CustomRuleSpec(id="c1", source_code="x <= 1")
    assert spec.engine == "starlark"


# ---- 2. Declarative Rules & Selectors ----


def test_all_five_tier1_rules_and_custom_rule_roundtrip():
    s = Settings()
    rules = [
        AvailabilityRule(
            id="r_avail",
            selector=EventSelector(teacher_ids=("t_zhang",)),
            slots=SlotSelector(days=(3,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="张建国周三下午教研",
        ),
        PinRule(
            id="r_pin",
            selector=EventSelector(course_shorts=("班会",)),
            day=1,
            period=1,
            hard=True,
            source="agent",
        ),
        CardinalityRule(
            id="r_card",
            selector=EventSelector(course_shorts=("语文", "数学", "英语")),
            group_by="class",
            window="day",
            max_n=3,
            slots=SlotSelector(periods=(1, 2, 3, 4)),
            hard=True,
        ),
        ResourceCapacityRule(
            id="r_cap",
            selector=EventSelector(course_shorts=("体育",)),
            capacity=3,
            demand_mode="class_count",
            pool_id="playground",
            hard=True,
        ),
        SequenceRule(
            id="r_seq_same",
            mode="same_slot",
            groups=(
                EventSelector(teacher_ids=("t_chen",), grades=("七年级",)),
                EventSelector(teacher_ids=("t_liu",), grades=("七年级",)),
            ),
            hard=True,
        ),
        CustomRule(
            id="r_custom",
            engine="starlark",
            source_code="def apply(ctx): pass",
            hard=False,
            weight=50,
            enabled=False,
            source="agent",
        ),
    ]

    dumped = [dump_rule(r) for r in rules]
    restored = parse_rules(dumped)
    assert restored == rules

    for r in rules:
        assert parse_rule(dump_rule_json(r)) == r

    assert len(rules[0].slots.expand(s)) == 4
    ev_match = Event(
        id="e1", course_id="c1", course_name="七年级·数学", course_short="数学",
        grade="七年级", class_ids=("cl_7_1",), teacher_ids=("t_zhang",), weekly_count=5,
    )
    assert rules[0].selector.matches(ev_match)
    assert not rules[1].selector.matches(ev_match)


def test_rule_validation_rejects_illegal_states():
    # Empty selector list must be rejected (omit/None for wildcard)
    with pytest.raises(DomainError) as exc:
        parse_rule({
            "id": "bad_sel",
            "kind": "availability",
            "selector": {"teacher_ids": []},
            "slots": {},
        })
    assert exc.value.code == "INVALID_RULE"

    # CardinalityRule without min_n and max_n
    with pytest.raises(DomainError):
        parse_rule({
            "id": "bad_card",
            "kind": "cardinality",
            "group_by": "class",
        })

    # CardinalityRule with min_n > max_n
    with pytest.raises(DomainError):
        parse_rule({
            "id": "bad_card2",
            "kind": "cardinality",
            "group_by": "event",
            "min_n": 3,
            "max_n": 1,
        })

    # ResourceCapacityRule pool mode missing pool_id
    with pytest.raises(DomainError):
        parse_rule({
            "id": "bad_cap",
            "kind": "resource_capacity",
            "capacity": 2,
            "demand_mode": "pool",
        })

    # SequenceRule same_slot with < 2 groups
    with pytest.raises(DomainError):
        parse_rule({
            "id": "bad_seq",
            "kind": "sequence",
            "mode": "same_slot",
            "groups": [{"teacher_ids": ["t1"]}],
        })

    # SequenceRule no_follow with != 2 groups
    with pytest.raises(DomainError):
        parse_rule({
            "id": "bad_nf",
            "kind": "sequence",
            "mode": "no_follow",
            "groups": [{"course_shorts": ["体育"]}],
        })

    # Invalid JSON string
    with pytest.raises(DomainError) as exc_json:
        parse_rule("{not-json")
    assert exc_json.value.code == "INVALID_RULE_JSON"


# ---- 3. L0 Default School Presets ----


def test_default_school_presets_cover_all_l0_commonsense_rules():
    s = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    presets = build_default_school_presets(s)
    ids = {r.id for r in presets}

    assert {
        "preset_even_daily_spread",
        "preset_core_prefer_morning",
        "preset_no_core_after_pe",
        "preset_teacher_daily_load",
        "preset_teacher_morning_saturation",
        "preset_teacher_afternoon_saturation",
    } <= ids

    for r in presets:
        assert r.source == "preset"
        assert r.hard is False
        assert r.enabled is True
        assert r.weight > 0
        assert r.note.startswith("L0常识：")
        # Roundtrip through strict JSON parser
        assert parse_rule(dump_rule_json(r)) == r


# ---- 4. Ports & Agent DTOs ----


def test_agent_and_port_dtos_serialization():
    dry_run = DryRunReport(
        feasible=True,
        status="OPTIMAL",
        placed_count=685,
        unplaced=[UnplacedItem(event_id="ev_2", missing=1, reason="测试")],
        conflict_rule_ids=[],
        total_soft_penalty=230,
        soft_penalty_delta=0,
        churn_warning=False,
        verifier_passed=True,
        wall_time_sec=1.2,
    )
    prop = Proposal(
        proposal_id="prop_1",
        summary="新增张建国周三下午教研禁排",
        mutations=[Mutation(op="upsert_rule", payload={"id": "r1"}, summary="加规则 r1")],
        dry_run=dry_run,
    )
    turn = AgentTurnResponse(
        session_id="sess_1",
        status="waiting_approval",
        reply="已试算，可排且仅动 2 节课，请确认。",
        proposal=prop,
    )
    assert turn.proposal is not None and turn.proposal.dry_run is not None
    assert turn.proposal.dry_run.feasible

    sess = AgentSessionRecord(session_id="sess_1", status="waiting_approval", pending_proposal=prop)
    assert sess.pending_proposal == prop

    ap = ApprovalResult(session_id="sess_1", approved=True, applied_count=1, run_id="run_1")
    assert ap.approved

    run_rec = ScheduleRunRecord(
        run_id="run_1", status="OPTIMAL", placed=685, unplaced_count=0, soft_penalty=230,
    )
    assert run_rec.placed == 685

    llm_resp = LLMResponse(
        content="",
        tool_calls=[ToolCallRequest(call_id="c1", name="query_roster", arguments={"entity": "teachers"})],
        finish_reason="tool_calls",
    )
    td = ToolDefinition(name="query_roster", description="查询名单", parameters={"type": "object"})
    assert llm_resp.tool_calls[0].name == td.name


# ---- 5. Clean v2 SQLite Infra ----


def test_v2_sqlite_schema_cascades_transactions_and_pruning(tmp_path):
    db_path = tmp_path / "v2_test.db"
    init_v2_db(db_path)

    with connect_v2(db_path) as conn:
        # Default settings seeded
        s = get_settings(conn)
        assert s == Settings()
        updated = set_settings(conn, Settings(days_per_week=6, periods_per_day=9, morning_periods=5))
        assert updated.days_per_week == 6

        # Insert Event-Resource entities (including N-teacher M-class co-teaching)
        conn.execute("INSERT INTO teachers(id, name) VALUES ('t_zhao', '赵敏'), ('t_gao', '高峰')")
        conn.execute(
            "INSERT INTO classes(id, name, grade) VALUES "
            "('cl_7_1', '七年级1班', '七年级'), ('cl_7_2', '七年级2班', '七年级')"
        )
        conn.execute("INSERT INTO courses(id, name, grade) VALUES ('co_7_pe', '体育', '七年级')")
        conn.execute(
            "INSERT INTO resource_pools(id, name, capacity) VALUES ('playground', '操场', 3)"
        )
        conn.execute(
            "INSERT INTO events(id, course_id, weekly_count, resource_demands_json, tags_json) "
            "VALUES ('ev_pe', 'co_7_pe', 4, ?, ?)",
            (json.dumps({"playground": 2}), json.dumps(["combined", "pe"])),
        )
        conn.execute(
            "INSERT INTO event_classes(event_id, class_id) VALUES ('ev_pe', 'cl_7_1'), ('ev_pe', 'cl_7_2')"
        )
        conn.execute(
            "INSERT INTO event_teachers(event_id, teacher_id) VALUES ('ev_pe', 't_zhao'), ('ev_pe', 't_gao')"
        )

        # Rules table accepts manual, agent, preset; rejects invalid source
        for idx, src in enumerate(("manual", "agent", "preset"), 1):
            conn.execute(
                "INSERT INTO rules(id, kind, spec_json, hard, weight, enabled, source, note) "
                "VALUES (?, 'availability', '{}', 0, 10, 1, ?, 'ok')",
                (f"r_{idx}", src),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO rules(id, kind, spec_json, source) "
                "VALUES ('r_bad', 'availability', '{}', 'invalid_source')"
            )

        # Nested savepoint rollback leaves prior data intact
        with pytest.raises(RuntimeError):
            with transaction(conn):
                conn.execute("INSERT INTO teachers(id, name) VALUES ('t_tmp', '临时')")
                raise RuntimeError("boom")
        assert fetch_one(conn, "SELECT * FROM teachers WHERE id = 't_tmp'") is None

        # Schedule runs + timetable + unplaced + pruning cascade
        for i in range(1, 5):
            rid = f"run_{i}"
            conn.execute(
                "INSERT INTO schedule_runs(run_id, status, placed, unplaced_count, is_current) "
                "VALUES (?, 'OPTIMAL', 1, 0, ?)",
                (rid, 1 if i == 4 else 0),
            )
            conn.execute(
                "INSERT INTO timetable(run_id, event_id, day, period) VALUES (?, 'ev_pe', 1, ?)",
                (rid, i),
            )
            conn.execute(
                "INSERT INTO unplaced(run_id, event_id, missing, reason) VALUES (?, 'ev_pe', 1, 'x')",
                (rid,),
            )

        dropped = prune_schedule_runs(conn, keep=2)
        assert dropped == 2
        kept_runs = [r["run_id"] for r in fetch_all(conn, "SELECT run_id FROM schedule_runs")]
        assert kept_runs == ["run_3", "run_4"]
        # FK cascade cleaned timetable and unplaced of run_1/run_2
        assert len(fetch_all(conn, "SELECT * FROM timetable")) == 2
        assert len(fetch_all(conn, "SELECT * FROM unplaced")) == 2

        # Deleting course cascades to events -> event_classes, event_teachers; run details persist
        conn.execute("DELETE FROM courses WHERE id = 'co_7_pe'")
        assert fetch_all(conn, "SELECT * FROM events") == []
        assert fetch_all(conn, "SELECT * FROM event_classes") == []
        assert fetch_all(conn, "SELECT * FROM event_teachers") == []
        assert len(fetch_all(conn, "SELECT * FROM timetable")) == 2
        assert len(fetch_all(conn, "SELECT * FROM unplaced")) == 2

        # Agent sessions
        conn.execute(
            "INSERT INTO agent_sessions(session_id, status, messages_json) "
            "VALUES ('s1', 'waiting_approval', '[]')"
        )
        assert fetch_one(conn, "SELECT status FROM agent_sessions WHERE session_id = 's1'") == {
            "status": "waiting_approval",
        }

        # Wipe clears everything and resets settings
        wipe_all(conn, reset_settings=True)
        assert fetch_all(conn, "SELECT * FROM teachers") == []
        assert fetch_all(conn, "SELECT * FROM rules") == []
        assert fetch_all(conn, "SELECT * FROM agent_sessions") == []
        assert get_settings(conn) == Settings()
