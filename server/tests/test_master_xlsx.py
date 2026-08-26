"""L2：主数据 Excel 模板 / 导入 / 导出回得 / 清空。"""
import io
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from app import master_xlsx  # noqa: E402

from harness import fixtures, realistic_school  # noqa: E402
from harness.master_io import fill_template, post_import, verify_current  # noqa: E402


def _snapshot(client):
    teachers = [
        (t["name"], t.get("subject") or "", t.get("note") or "",
         t.get("max_periods_per_day"))
        for t in client.get("/api/teachers").json()
    ]
    classes = [
        (c["name"], c.get("grade") or "", c.get("note") or "")
        for c in client.get("/api/classes").json()
    ]
    courses = [
        (c["name"], c["grade"], c.get("note") or "")
        for c in client.get("/api/courses").json()
    ]
    plans = [
        (p["class_name"], p["course_label"], p["teacher_name"], int(p["weekly_count"]))
        for p in client.get("/api/plans").json()
    ]
    return {
        "teachers": sorted(teachers),
        "classes": sorted(classes),
        "courses": sorted(courses),
        "plans": sorted(plans),
        "settings": client.get("/api/settings").json(),
    }


def _fill_template_from_fixtures() -> bytes:
    return fill_template(
        master_xlsx.build_template(),
        teachers=fixtures.TEACHERS,
        classes=fixtures.CLASSES,
        courses=fixtures.COURSES,
        plans=fixtures.seed_plans(),
    )


def test_empty_teacher_name_rejected(client):
    r = client.post("/api/teachers", json={"name": "  "})
    assert r.status_code == 400
    assert "姓名" in r.json()["detail"]
    r = client.post("/api/classes", json={"name": ""})
    assert r.status_code == 400


def test_template_sheets(client):
    r = client.get("/api/export/master-template.xlsx")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    for name in master_xlsx.REQUIRED_SHEETS:
        assert name in wb.sheetnames
    assert master_xlsx.SHEET_SETTINGS in wb.sheetnames
    assert master_xlsx.SHEET_HELP in wb.sheetnames


def test_import_preview_does_not_write(client, seeded):
    before = _snapshot(client)
    data = _fill_template_from_fixtures()
    r = post_import(client, data, dry_run=True)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and body["dry_run"] and not body["applied"]
    assert body["counts"]["teachers"] == len(fixtures.TEACHERS)
    assert _snapshot(client) == before


def test_import_replace_from_template(client):
    data = _fill_template_from_fixtures()
    r = post_import(client, data)  # dry_run 默认 true
    assert r.status_code == 200 and not r.json()["applied"]
    assert client.get("/api/teachers").json() == []

    r = post_import(client, data, dry_run=False, mode="replace")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["applied"]
    names = {t["name"] for t in client.get("/api/teachers").json()}
    assert names == {t["name"] for t in fixtures.TEACHERS}
    assert len(client.get("/api/plans").json()) == len(fixtures.seed_plans())


def test_roundtrip_realistic_school(client):
    realistic_school.seed_via_api(client)
    before = _snapshot(client)
    exported = client.get("/api/export/master.xlsx")
    assert exported.status_code == 200
    wb = load_workbook(io.BytesIO(exported.content))
    assert master_xlsx.SHEET_HELP not in wb.sheetnames

    r = client.post("/api/meta/reset", json={"confirm": True})
    assert r.status_code == 200
    assert client.get("/api/teachers").json() == []
    assert client.get("/api/plans").json() == []
    assert client.get("/api/schedule/runs").json() == []

    r = post_import(client, exported.content, dry_run=False, mode="replace")
    assert r.status_code == 200, r.text
    after = _snapshot(client)
    assert after["teachers"] == before["teachers"]
    assert after["classes"] == before["classes"]
    assert after["courses"] == before["courses"]
    assert after["plans"] == before["plans"]
    assert after["settings"] == before["settings"]
    run = client.post("/api/schedule/run", json={})
    assert run.status_code == 200, run.text
    verify_current(client)


def test_grade_mismatch_and_missing_teacher(client):
    wb = load_workbook(io.BytesIO(master_xlsx.build_template()))
    wb[master_xlsx.SHEET_TEACHERS].append(["甲", "", "", ""])
    wb[master_xlsx.SHEET_CLASSES].append(["八1", "八年级", ""])
    wb[master_xlsx.SHEET_COURSES].append(["数学", "七年级", ""])
    wb[master_xlsx.SHEET_PLANS].append(["八1", "七年级·数学", "甲", 2, ""])
    buf = io.BytesIO()
    wb.save(buf)
    r = post_import(client, buf.getvalue(), dry_run=False)
    assert r.status_code == 400
    msgs = " ".join(e["message"] for e in r.json()["errors"])
    assert "年级" in msgs
    assert client.get("/api/teachers").json() == []

    wb = load_workbook(io.BytesIO(master_xlsx.build_template()))
    wb[master_xlsx.SHEET_TEACHERS].append(["甲", "", "", ""])
    wb[master_xlsx.SHEET_CLASSES].append(["八1", "八年级", ""])
    wb[master_xlsx.SHEET_COURSES].append(["数学", "八年级", ""])
    wb[master_xlsx.SHEET_PLANS].append(["八1", "数学", "幽灵", 2, ""])
    buf = io.BytesIO()
    wb.save(buf)
    r = post_import(client, buf.getvalue(), dry_run=False)
    assert r.status_code == 400
    msgs = " ".join(e["message"] for e in r.json()["errors"])
    assert "幽灵" in msgs
    assert any(e.get("row") for e in r.json()["errors"])
    assert client.get("/api/classes").json() == []


def test_duplicate_teacher_without_note(client):
    wb = load_workbook(io.BytesIO(master_xlsx.build_template()))
    tws = wb[master_xlsx.SHEET_TEACHERS]
    tws.append(["张三", "数学", "", ""])
    tws.append(["张三", "语文", "", ""])
    wb[master_xlsx.SHEET_CLASSES].append(["一班", "一年级", ""])
    wb[master_xlsx.SHEET_COURSES].append(["数学", "一年级", ""])
    buf = io.BytesIO()
    wb.save(buf)
    r = post_import(client, buf.getvalue(), dry_run=True)
    assert r.status_code == 400
    errs = r.json()["errors"]
    assert any("同名" in e["message"] and e.get("row") for e in errs)
    assert client.get("/api/teachers").json() == []


def test_merge_keeps_constraints_and_other_plans(client, seeded):
    ids = seeded
    r = client.post("/api/constraints", json={
        "type": "teacher_unavailable",
        "teacher_id": ids["teachers"]["张建国"],
        "day": 5, "period_start": 1, "period_end": 8, "locked": True,
    })
    assert r.status_code == 201
    cons_before = client.get("/api/constraints").json()
    plans_before = client.get("/api/plans").json()
    target = next(
        p for p in plans_before
        if p["class_name"] == "三年级1班" and p["course_name"] == "数学"
    )
    new_n = int(target["weekly_count"]) + 1

    exported = client.get("/api/export/master.xlsx").content
    wb = load_workbook(io.BytesIO(exported))
    pws = wb[master_xlsx.SHEET_PLANS]
    headers = [c.value for c in pws[1]]
    col_class = headers.index("班级") + 1
    col_course = headers.index("课程") + 1
    col_wc = headers.index("周节数") + 1
    for row in pws.iter_rows(min_row=2):
        if row[col_class - 1].value == "三年级1班" and "数学" in str(row[col_course - 1].value):
            row[col_wc - 1].value = new_n
            break
    buf = io.BytesIO()
    wb.save(buf)

    r = post_import(client, buf.getvalue(), dry_run=False, mode="merge")
    assert r.status_code == 200, r.text
    cons_after = client.get("/api/constraints").json()
    assert len(cons_after) == len(cons_before)
    assert cons_after[0]["type"] == "teacher_unavailable"
    plans_after = client.get("/api/plans").json()
    assert len(plans_after) == len(plans_before)
    changed = next(
        p for p in plans_after
        if p["class_name"] == "三年级1班" and p["course_name"] == "数学"
    )
    assert int(changed["weekly_count"]) == new_n
    untouched = next(
        p for p in plans_after
        if p["class_name"] == "三年级1班" and p["course_name"] == "语文"
    )
    old = next(
        p for p in plans_before
        if p["class_name"] == "三年级1班" and p["course_name"] == "语文"
    )
    assert untouched["weekly_count"] == old["weekly_count"]

    run = client.post("/api/schedule/run", json={})
    assert run.status_code == 200, run.text
    verify_current(client)
    math = [
        e for e in client.get(
            "/api/schedule", params={"class_id": ids["classes"]["三年级1班"]},
        ).json()["entries"]
        if e["course_name"] == "数学"
    ]
    assert len(math) == new_n


def test_reject_timetable_xlsx(client, seeded):
    assert client.post("/api/schedule/run", json={}).status_code == 200
    tt = client.get("/api/export/timetable.xlsx")
    assert tt.status_code == 200
    r = post_import(client, tt.content, dry_run=False)
    assert r.status_code == 400
    msgs = " ".join(e["message"] for e in r.json()["errors"])
    assert "模板" in msgs or "主数据" in msgs
    assert len(client.get("/api/teachers").json()) == len(fixtures.TEACHERS)


def test_reset_requires_confirm(client, seeded):
    r = client.post("/api/meta/reset", json={})
    assert r.status_code == 400
    assert "confirm" in r.json()["detail"]
    assert client.get("/api/teachers").json()

    r = client.post("/api/meta/reset", json={"confirm": True})
    assert r.status_code == 200
    assert client.get("/api/teachers").json() == []
    assert client.get("/api/classes").json() == []
    assert client.get("/api/courses").json() == []
    assert client.get("/api/plans").json() == []
    assert client.get("/api/constraints").json() == []
    assert client.get("/api/schedule/runs").json() == []
    sched = client.get("/api/schedule", params={"class_id": 1})
    assert sched.status_code == 200
    assert sched.json()["entries"] == []
    assert sched.json()["run_id"] is None
    s = client.get("/api/settings").json()
    assert s["days_per_week"] == 5 and s["periods_per_day"] == 8
