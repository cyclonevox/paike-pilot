"""Wave 2 Track 2B tests: compact master & timetable Excel workbooks."""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from app.commands import SQLiteCommandService
from app.domain import (
    ClassGroup,
    Course,
    DomainError,
    Event,
    Placement,
    ResourcePool,
    ScheduleDiff,
    Settings,
    SolveResult,
    SolveStats,
    Teacher,
    UnplacedItem,
    VerifyReport,
)
from app.infra import connect_v2
from app.io import (
    MAX_MASTER_WORKBOOK_BYTES,
    export_master_workbook,
    export_timetable_workbook,
    import_master_workbook,
)
from app.queries import SQLiteQueryService
from openpyxl import Workbook, load_workbook


class MinimalSolver:
    def __init__(self) -> None:
        self.result: SolveResult | None = None

    def solve(self, events, rules, settings, **kwargs):
        assert self.result is not None
        return self.result

    def diagnose_conflicts(self, events, rules, settings, *, time_limit_sec=15.0):
        return [], SolveStats(status="INFEASIBLE", wall_time_sec=0.0)

    def compute_diff(
        self,
        base_placements,
        new_placements,
        *,
        base_soft_penalty=0,
        new_soft_penalty=0,
        **kwargs,
    ):
        return ScheduleDiff(
            moved_count=0, total_count=len(new_placements), moved_ratio=0.0,
        )


class MinimalVerifier:
    def __init__(self) -> None:
        self.report = VerifyReport()

    def verify_schedule(self, events, rules, placements, unplaced, settings, **kwargs):
        return self.report


@pytest.fixture()
def env(tmp_path):
    db_path = tmp_path / "v2_excel.db"
    solver = MinimalSolver()
    verifier = MinimalVerifier()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=verifier)
    query = SQLiteQueryService(db_path)
    return SimpleNamespace(
        db_path=db_path, cmd=cmd, q=query, solver=solver, verifier=verifier,
    )


def seed_master(cmd: SQLiteCommandService) -> None:
    cmd.update_settings(Settings(days_per_week=5, periods_per_day=6, morning_periods=3))
    for t in (
        Teacher(id="t_zhao", name="赵敏", note="体育组"),
        Teacher(id="t_gao", name="高峰"),
        Teacher(id="t_wang", name="王芳", note="数学组"),
    ):
        cmd.upsert_teacher(t)
    for cls in (
        ClassGroup(id="cl_7_1", name="七年级1班", grade="七年级"),
        ClassGroup(id="cl_7_2", name="七年级2班", grade="七年级"),
    ):
        cmd.upsert_class(cls)
    for course in (
        Course(id="co_math", name="数学", grade="七年级", note="主科"),
        Course(id="co_pe", name="体育", grade="七年级"),
    ):
        cmd.upsert_course(course)
    cmd.upsert_resource_pool(
        ResourcePool(id="playground", name="操场", capacity=3, note="室外"),
    )
    cmd.upsert_event(
        Event(
            id="ev_math",
            course_id="co_math",
            class_ids=("cl_7_1",),
            teacher_ids=("t_wang",),
            weekly_count=2,
            tags=("core",),
            note="数学课",
        )
    )
    cmd.upsert_event(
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


def snapshot(query: SQLiteQueryService) -> dict:
    return {
        "settings": query.get_settings(),
        "teachers": query.list_teachers(),
        "classes": query.list_classes(),
        "courses": query.list_courses(),
        "pools": query.list_resource_pools(),
        "events": query.list_events(),
    }


def to_bytes(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_master_export_roundtrip_with_combined_event_and_pool(env):
    seed_master(env.cmd)
    before = snapshot(env.q)

    data = export_master_workbook(env.q)
    assert isinstance(data, bytes) and len(data) > 1000
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == [
        "Settings", "Teachers", "Classes", "Courses", "ResourcePools", "Events",
    ]
    settings_rows = {
        row[0]: row[1]
        for row in wb["Settings"].iter_rows(min_row=2, values_only=True)
    }
    assert settings_rows == {
        "days_per_week": 5,
        "periods_per_day": 6,
        "morning_periods": 3,
    }
    headers = [c.value for c in wb["Events"][1]]
    assert headers == [
        "id", "course_id", "class_ids", "teacher_ids",
        "weekly_count", "resource_demands", "tags", "note",
    ]
    event_rows = {
        r[0]: r for r in wb["Events"].iter_rows(min_row=2, values_only=True)
    }
    assert event_rows["ev_pe"][2] == "cl_7_1,cl_7_2"
    assert event_rows["ev_pe"][3] == "t_zhao,t_gao"
    assert event_rows["ev_pe"][4] == 1
    assert event_rows["ev_pe"][5] == "playground:2"
    assert event_rows["ev_pe"][6] == "combined,pe"

    env.cmd.reset_all(confirm=True)
    assert snapshot(env.q)["events"] == []
    assert env.q.get_settings() == Settings()

    counts = import_master_workbook(data, env.cmd)
    assert counts == {
        "settings": 1,
        "teachers": 3,
        "classes": 2,
        "courses": 2,
        "resource_pools": 1,
        "events": 2,
    }
    assert snapshot(env.q) == before


def test_import_replace_existing_replaces_previous_data(env, tmp_path):
    seed_master(env.cmd)
    db2 = tmp_path / "other.db"
    cmd2 = SQLiteCommandService(db2)
    cmd2.update_settings(Settings(days_per_week=4, periods_per_day=5, morning_periods=2))
    cmd2.upsert_teacher(Teacher(id="t_new", name="新老师"))
    cmd2.upsert_class(ClassGroup(id="cl_x", name="三年级1班", grade="三年级"))
    cmd2.upsert_course(Course(id="co_x", name="语文", grade="三年级"))
    cmd2.upsert_resource_pool(ResourcePool(id="room", name="教室", capacity=1))
    cmd2.upsert_event(
        Event(
            id="ev_new",
            course_id="co_x",
            class_ids=("cl_x",),
            teacher_ids=("t_new",),
            weekly_count=3,
        )
    )
    data = export_master_workbook(SQLiteQueryService(db2))

    counts = import_master_workbook(data, env.cmd, replace_existing=True)
    assert counts["teachers"] == 1
    assert counts["events"] == 1
    assert [t.id for t in env.q.list_teachers()] == ["t_new"]
    assert [e.id for e in env.q.list_events()] == ["ev_new"]
    assert env.q.get_settings().days_per_week == 4
    assert env.q.get_settings().morning_periods == 2


def test_import_validation_errors_include_sheet_and_row(env):
    seed_master(env.cmd)
    original = snapshot(env.q)
    data = export_master_workbook(env.q)

    with pytest.raises(DomainError) as exc_garbage:
        import_master_workbook(b"not an xlsx file", env.cmd)
    assert exc_garbage.value.code == "INVALID_EXCEL"

    wb_missing_col = load_workbook(io.BytesIO(data))
    wb_missing_col["Teachers"].delete_cols(2)
    with pytest.raises(DomainError) as exc_col:
        import_master_workbook(to_bytes(wb_missing_col), env.cmd, replace_existing=True)
    assert exc_col.value.code == "INVALID_EXCEL"
    assert exc_col.value.details["sheet"] == "Teachers"
    assert "Teachers" in exc_col.value.detail
    assert "缺少必填列" in exc_col.value.detail

    wb_missing_sheet = load_workbook(io.BytesIO(data))
    wb_missing_sheet.remove(wb_missing_sheet["ResourcePools"])
    with pytest.raises(DomainError) as exc_sheet:
        import_master_workbook(to_bytes(wb_missing_sheet), env.cmd, replace_existing=True)
    assert exc_sheet.value.code == "INVALID_EXCEL"
    assert "ResourcePools" in exc_sheet.value.detail

    wb_bad_fk = load_workbook(io.BytesIO(data))
    wb_bad_fk["Events"].cell(row=2, column=3, value="cl_missing")
    with pytest.raises(DomainError) as exc_fk:
        import_master_workbook(to_bytes(wb_bad_fk), env.cmd, replace_existing=True)
    assert exc_fk.value.code == "INVALID_EXCEL"
    assert exc_fk.value.details["sheet"] == "Events"
    assert exc_fk.value.details["row"] == 2
    assert "Events" in exc_fk.value.detail
    assert "第 2 行" in exc_fk.value.detail
    assert "cl_missing" in exc_fk.value.detail

    wb_bad_pool = load_workbook(io.BytesIO(data))
    wb_bad_pool["Events"].cell(row=2, column=6, value="unknown_pool:1")
    with pytest.raises(DomainError) as exc_pool:
        import_master_workbook(to_bytes(wb_bad_pool), env.cmd, replace_existing=True)
    assert exc_pool.value.code == "INVALID_EXCEL"
    assert exc_pool.value.details["row"] == 2

    wb_bad_int = load_workbook(io.BytesIO(data))
    wb_bad_int["Events"].cell(row=2, column=5, value="abc")
    with pytest.raises(DomainError) as exc_int:
        import_master_workbook(to_bytes(wb_bad_int), env.cmd, replace_existing=True)
    assert exc_int.value.code == "INVALID_EXCEL"
    assert exc_int.value.details["sheet"] == "Events"
    assert exc_int.value.details["row"] == 2
    assert "weekly_count" in exc_int.value.detail

    wb_bad_demand = load_workbook(io.BytesIO(data))
    wb_bad_demand["Events"].cell(row=2, column=6, value="playground")
    with pytest.raises(DomainError) as exc_demand:
        import_master_workbook(to_bytes(wb_bad_demand), env.cmd, replace_existing=True)
    assert exc_demand.value.code == "INVALID_EXCEL"
    assert exc_demand.value.details["row"] == 2

    # Validation failures happen before replace_existing wipes anything.
    assert snapshot(env.q) == original


def test_import_master_rejects_oversized_workbook(env):
    seed_master(env.cmd)
    original = snapshot(env.q)
    oversized = b"0" * (MAX_MASTER_WORKBOOK_BYTES + 1)

    with pytest.raises(DomainError) as exc:
        import_master_workbook(oversized, env.cmd, replace_existing=True)

    assert exc.value.code == "FILE_TOO_LARGE"
    assert exc.value.details["max_bytes"] == MAX_MASTER_WORKBOOK_BYTES
    assert "10MB" in exc.value.detail
    assert snapshot(env.q) == original


def test_import_replace_existing_rolls_back_reset_on_apply_failure(env, tmp_path):
    seed_master(env.cmd)
    original = snapshot(env.q)
    db2 = tmp_path / "replacement.db"
    cmd2 = SQLiteCommandService(db2)
    cmd2.update_settings(Settings(days_per_week=4, periods_per_day=5, morning_periods=2))
    cmd2.upsert_teacher(Teacher(id="t_new", name="新老师"))
    cmd2.upsert_class(ClassGroup(id="cl_x", name="三年级1班", grade="三年级"))
    cmd2.upsert_course(Course(id="co_x", name="语文", grade="三年级"))
    cmd2.upsert_resource_pool(ResourcePool(id="room", name="教室", capacity=1))
    cmd2.upsert_event(
        Event(
            id="ev_new",
            course_id="co_x",
            class_ids=("cl_x",),
            teacher_ids=("t_new",),
            weekly_count=3,
        )
    )
    data = export_master_workbook(SQLiteQueryService(db2))

    with connect_v2(env.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER fail_event_insert BEFORE INSERT ON events "
            "BEGIN SELECT RAISE(ABORT, 'injected import failure'); END"
        )
    with pytest.raises(DomainError) as exc:
        import_master_workbook(data, env.cmd, replace_existing=True)

    assert exc.value.code == "CONSTRAINT_VIOLATION"
    assert "injected import failure" in exc.value.detail
    assert snapshot(env.q) == original


def test_timetable_export_structure_combined_marker_and_run_selection(env):
    seed_master(env.cmd)
    events = {e.id: e for e in env.q.list_events()}
    math, pe = events["ev_math"], events["ev_pe"]

    def place(ev, day, period):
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
        )

    env.solver.result = SolveResult(
        status="PARTIAL",
        placements=[place(math, 2, 3), place(pe, 1, 1)],
        unplaced=[UnplacedItem(event_id=math.id, missing=1, reason="教师时段冲突")],
        total_soft_penalty=5,
        stats=SolveStats(status="PARTIAL", wall_time_sec=0.1),
    )
    record, _ = env.cmd.run_schedule(note="导出测试")

    data = export_timetable_workbook(env.q)
    wb = load_workbook(io.BytesIO(data))
    assert "总表" in wb.sheetnames
    assert "班级·七年级1班" in wb.sheetnames
    assert "班级·七年级2班" in wb.sheetnames
    assert "教师·赵敏" in wb.sheetnames
    assert "教师·高峰" in wb.sheetnames
    assert "教师·王芳" in wb.sheetnames
    assert "未排课表" in wb.sheetnames

    summary = wb["总表"]
    assert record.run_id in summary["A1"].value
    summary_rows = list(summary.iter_rows(min_row=3, values_only=True))
    pe_row = next(r for r in summary_rows if r[3] == "七年级·体育")
    assert pe_row[0] == "周一"
    assert pe_row[1] == "第1节"
    assert pe_row[2] == "七年级1班、七年级2班"
    assert pe_row[4] == "赵敏、高峰"
    assert "是（" in pe_row[5] and "七年级1班" in pe_row[5]

    class_sheet = wb["班级·七年级1班"]
    assert "体育" in class_sheet["B3"].value
    assert "赵敏、高峰" in class_sheet["B3"].value
    assert "合班" in class_sheet["B3"].value
    assert "数学" in class_sheet["C5"].value
    class2_sheet = wb["班级·七年级2班"]
    assert "体育" in class2_sheet["B3"].value
    assert "合班" in class2_sheet["B3"].value

    teacher_sheet = wb["教师·赵敏"]
    assert "体育" in teacher_sheet["B3"].value
    assert "七年级1班" in teacher_sheet["B3"].value
    assert "[合班]" in teacher_sheet["B3"].value

    unplaced_rows = list(wb["未排课表"].iter_rows(min_row=2, values_only=True))
    assert unplaced_rows[0][0] == "ev_math"
    assert unplaced_rows[0][4] == 1
    assert "冲突" in unplaced_rows[0][5]

    env.solver.result = SolveResult(
        status="OPTIMAL",
        placements=[place(math, 3, 4), place(pe, 2, 5)],
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.1),
    )
    record2, _ = env.cmd.run_schedule()
    assert record2.run_id != record.run_id

    old_wb = load_workbook(io.BytesIO(export_timetable_workbook(env.q, run_id=record.run_id)))
    assert record.run_id in old_wb["总表"]["A1"].value
    assert "数学" in old_wb["班级·七年级1班"]["C5"].value
    assert old_wb["班级·七年级1班"]["D6"].value in (None, "")

    new_wb = load_workbook(io.BytesIO(export_timetable_workbook(env.q)))
    assert record2.run_id in new_wb["总表"]["A1"].value
    assert "数学" in new_wb["班级·七年级1班"]["D6"].value

    with pytest.raises(DomainError) as exc:
        export_timetable_workbook(env.q, run_id="run_missing")
    assert exc.value.code == "RUN_NOT_FOUND"


def test_historical_timetable_export_retains_snapshot_master_info(env):
    seed_master(env.cmd)
    events = {e.id: e for e in env.q.list_events()}
    math, pe = events["ev_math"], events["ev_pe"]

    def place(ev, day, period):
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
        )

    env.solver.result = SolveResult(
        status="PARTIAL",
        placements=[place(pe, 1, 1)],
        unplaced=[UnplacedItem(event_id=math.id, missing=1, reason="时段不足")],
        stats=SolveStats(status="PARTIAL", wall_time_sec=0.1),
    )
    record, _ = env.cmd.run_schedule(note="历史导出快照")

    env.cmd.delete_event("ev_math")
    env.cmd.delete_class("cl_7_2")
    env.cmd.delete_teacher("t_wang")
    env.cmd.upsert_class(ClassGroup(id="cl_7_1", name="改名后的班级", grade="七年级"))

    wb = load_workbook(io.BytesIO(export_timetable_workbook(env.q, run_id=record.run_id)))
    assert "班级·七年级1班" in wb.sheetnames
    assert "班级·七年级2班" in wb.sheetnames
    assert "班级·改名后的班级" not in wb.sheetnames
    assert "教师·王芳" in wb.sheetnames
    assert "教师·赵敏" in wb.sheetnames
    assert "教师·高峰" in wb.sheetnames

    summary_rows = list(wb["总表"].iter_rows(min_row=3, values_only=True))
    pe_row = next(r for r in summary_rows if r[3] == "七年级·体育")
    assert pe_row[2] == "七年级1班、七年级2班"
    assert pe_row[4] == "赵敏、高峰"

    class_sheet = wb["班级·七年级1班"]
    assert "体育" in class_sheet["B3"].value
    assert "赵敏、高峰" in class_sheet["B3"].value

    unplaced_rows = list(wb["未排课表"].iter_rows(min_row=2, values_only=True))
    assert unplaced_rows == [
        ("ev_math", "七年级·数学", "七年级1班", "王芳", 1, "时段不足"),
    ]


def test_timetable_export_without_schedule_raises(env):
    with pytest.raises(DomainError) as exc:
        export_timetable_workbook(env.q)
    assert exc.value.code == "NO_SCHEDULE"
