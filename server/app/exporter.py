"""Excel 课表导出（openpyxl）：每班一张 sheet + 教师总表 + 未排报告。"""
from __future__ import annotations

import io
import sqlite3

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .db import get_current_run_id, get_settings, rows


THIN = Border(*[Side(style="thin")] * 4)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
HEAD_FILL = PatternFill("solid", fgColor="D9E1F2")
WEEK_CN = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _grid_sheet(ws, title: str, days: int, periods: int, cell, empty: str = "") -> None:
    """通用课表格：首行标题，首列节次，首行星期，cell(d, p) 给内容。"""
    ws.title = title[:31]  # sheet 名上限 31 字符
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=days + 1)
    c = ws.cell(1, 1, title)
    c.font = Font(bold=True, size=14)
    c.alignment = CENTER
    ws.cell(2, 1, "节次").fill = HEAD_FILL
    for d in range(1, days + 1):
        h = ws.cell(2, d + 1, WEEK_CN[d] if d < len(WEEK_CN) else f"第{d}天")
        h.fill = HEAD_FILL
        h.alignment = CENTER
        h.border = THIN
    ws.cell(2, 1).alignment = CENTER
    ws.cell(2, 1).border = THIN
    for p in range(1, periods + 1):
        h = ws.cell(p + 2, 1, f"第{p}节")
        h.fill = HEAD_FILL
        h.alignment = CENTER
        h.border = THIN
        for d in range(1, days + 1):
            c = ws.cell(p + 2, d + 1, cell(d, p) or empty)
            c.alignment = CENTER
            c.border = THIN
    ws.column_dimensions["A"].width = 8
    for d in range(1, days + 1):
        ws.column_dimensions[get_column_letter(d + 1)].width = 16
    for p in range(1, periods + 1):
        ws.row_dimensions[p + 2].height = 34


def build_workbook(conn: sqlite3.Connection) -> bytes:
    """生成 xlsx 字节流。课表取当前 schedule_runs.is_current 对应 run。"""
    s = get_settings(conn)
    days, periods = int(s["days_per_week"]), int(s["periods_per_day"])
    run_id = get_current_run_id(conn)
    if run_id:
        tt = rows(conn, "SELECT * FROM timetable WHERE run_id = ?", (run_id,))
        unplaced = rows(conn, "SELECT * FROM unplaced WHERE run_id = ?", (run_id,))
    else:
        tt, unplaced = [], []
    teachers = {t["id"]: t["name"] for t in rows(conn, "SELECT id, name FROM teachers")}
    classes = rows(conn, "SELECT * FROM classes ORDER BY name")
    courses = {
        c["id"]: c["name"]
        for c in rows(conn, "SELECT id, name, grade FROM courses")
    }

    wb = Workbook()
    wb.remove(wb.active)

    # ---- 每班一张 sheet ----
    for cl in classes:
        mine = [e for e in tt if e["class_id"] == cl["id"]]
        grid = {(e["day"], e["period"]): e for e in mine}

        def cell(d, p, grid=grid):
            e = grid.get((d, p))
            return f"{courses.get(e['course_id'], '')}\n{teachers.get(e['teacher_id'], '')}" if e else ""

        _grid_sheet(wb.create_sheet(), cl["name"], days, periods, cell)

    # ---- 教师总表 ----
    ws = wb.create_sheet("教师总表")
    by_teacher: dict[int, list] = {}
    for e in tt:
        by_teacher.setdefault(e["teacher_id"], []).append(e)
    class_names = {c["id"]: c["name"] for c in classes}
    header = ["老师", "星期", "节次", "班级", "课程"]
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = HEAD_FILL
        c.border = THIN
    for tid in sorted(by_teacher, key=lambda t: teachers.get(t, "")):
        for e in sorted(by_teacher[tid], key=lambda e: (e["day"], e["period"])):
            ws.append([teachers.get(tid, ""), WEEK_CN[e["day"]], f"第{e['period']}节",
                       class_names.get(e["class_id"], ""), courses.get(e["course_id"], "")])
            for c in ws[ws.max_row]:
                c.border = THIN
                c.alignment = CENTER
    for i, w in enumerate([12, 8, 8, 14, 10], 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # ---- 未排报告（若有）----
    if unplaced:
        ws = wb.create_sheet("未排课时")
        ws.append(["班级", "课程", "缺少节数", "原因"])
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = HEAD_FILL
        plans = {p["id"]: p for p in rows(conn, "SELECT * FROM plans")}
        for u in unplaced:
            p = plans.get(u["plan_id"], {})
            ws.append([class_names.get(p.get("class_id"), "?"),
                       courses.get(p.get("course_id"), "?"),
                       u["missing"], u["reason"] or ""])
        for i, w in enumerate([14, 10, 10, 60], 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    if not wb.sheetnames:  # 一个班都没有时给出空表提示
        ws = wb.create_sheet("说明")
        ws.append(["暂无数据：请先录入班级并执行排课"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
