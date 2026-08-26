"""主数据灌库：Excel 导入与读回 id 映射（测试 / harness 共用）。"""
from __future__ import annotations

import io
import sqlite3
from typing import Any

from openpyxl import load_workbook

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def post_import(client, data: bytes, *, dry_run: bool = True, mode: str = "replace"):
    return client.post(
        "/api/import/master.xlsx",
        params={"dry_run": dry_run, "mode": mode},
        files={"file": ("master.xlsx", data, XLSX_MIME)},
    )


def fill_template(
    template_bytes: bytes,
    *,
    teachers: list[dict],
    classes: list[dict],
    courses: list[dict],
    plans: list[dict],
) -> bytes:
    """往空模板的业务表追加行（保留「说明」sheet）。"""
    from app import master_xlsx

    wb = load_workbook(io.BytesIO(template_bytes))
    for t in teachers:
        mpd = t.get("max_periods_per_day")
        wb[master_xlsx.SHEET_TEACHERS].append([
            t["name"], t.get("subject") or "",
            mpd if mpd is not None else "",
            t.get("note") or "",
        ])
    for cl in classes:
        wb[master_xlsx.SHEET_CLASSES].append(
            [cl["name"], cl.get("grade") or "", cl.get("note") or ""]
        )
    for co in courses:
        wb[master_xlsx.SHEET_COURSES].append(
            [co["name"], co["grade"], co.get("note") or ""]
        )
    for p in plans:
        course = p.get("course") or p.get("course_label") or p.get("course_short") or ""
        wb[master_xlsx.SHEET_PLANS].append([
            p.get("class") or p.get("class_name") or "",
            course,
            p.get("teacher") or p.get("teacher_name") or "",
            p["weekly_count"],
            p.get("teacher_note") or "",
        ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def collect_ids(client, *, course_short: bool = False) -> dict[str, dict[str, int]]:
    """从当前库读回 {teachers/classes/courses: {name_or_label: id}}。"""
    ids: dict[str, dict[str, int]] = {
        "teachers": {}, "classes": {}, "courses": {},
    }
    for t in client.get("/api/teachers").json():
        ids["teachers"][t["name"]] = t["id"]
    for cl in client.get("/api/classes").json():
        ids["classes"][cl["name"]] = cl["id"]
    courses = client.get("/api/courses").json()
    for co in courses:
        ids["courses"][co["label"]] = co["id"]
    if course_short:
        by_name: dict[str, list] = {}
        for co in courses:
            by_name.setdefault(co["name"], []).append(co)
        for name, rows in by_name.items():
            if len(rows) == 1:
                ids["courses"][name] = rows[0]["id"]
    return ids


def import_records(
    client,
    *,
    teachers: list[dict],
    classes: list[dict],
    courses: list[dict],
    plans: list[dict],
    settings: dict[str, Any] | None = None,
    course_short: bool = False,
) -> dict[str, dict[str, int]]:
    """把内存名册写成 xlsx，经导入接口落库，返回 id 映射。"""
    from app import master_xlsx

    data = master_xlsx.build_from_records(
        teachers=teachers,
        classes=classes,
        courses=courses,
        plans=plans,
        settings=settings,
    )
    r = post_import(client, data, dry_run=False, mode="replace")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") and body.get("applied"), body
    return collect_ids(client, course_short=course_short)


def verify_current(client) -> None:
    from harness import verify_timetable

    rep = verify_timetable.verify(sqlite3.connect(client.db_path))
    assert rep.passed, str(rep)
