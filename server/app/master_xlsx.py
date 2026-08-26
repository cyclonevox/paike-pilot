"""主数据 Excel：模板 / 导出 / 导入（与课表 xlsx 互不混用）。"""
from __future__ import annotations

import io
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from . import db, entity_catalog

THIN = Border(*[Side(style="thin")] * 4)
HEAD_FILL = PatternFill("solid", fgColor="D9E1F2")
WRAP = Alignment(wrap_text=True, vertical="top")

SHEET_SETTINGS = "排课设置"
SHEET_TEACHERS = "教师名册"
SHEET_CLASSES = "班级"
SHEET_COURSES = "课程"
SHEET_PLANS = "授课计划"
SHEET_HELP = "说明"
REQUIRED_SHEETS = (SHEET_TEACHERS, SHEET_CLASSES, SHEET_COURSES, SHEET_PLANS)

TEACHER_COLS = ("姓名", "备注学科", "日上课上限", "备注")
CLASS_COLS = ("班名", "年级", "备注")
COURSE_COLS = ("课程短名", "年级", "备注")
PLAN_COLS = ("班级", "课程", "任课教师", "周节数", "教师备注")

TEACHER_ALIASES = {
    "姓名": "name", "老师": "name", "教师": "name",
    "备注学科": "subject", "学科": "subject",
    "日上课上限": "max_periods_per_day",
    "备注": "note",
}
CLASS_ALIASES = {
    "班名": "name", "班级": "name", "班级名": "name",
    "年级": "grade",
    "备注": "note",
}
COURSE_ALIASES = {
    "课程短名": "name", "短名": "name", "课程名": "name", "课程": "name",
    "年级": "grade",
    "备注": "note",
}
PLAN_ALIASES = {
    "班级": "class_name", "班名": "class_name",
    "课程": "course",
    "任课教师": "teacher", "老师": "teacher", "教师": "teacher",
    "周节数": "weekly_count",
    "教师备注": "teacher_note",
}
SETTING_KEYS = {
    "每周上课天数": "days_per_week",
    "每天节次数": "periods_per_day",
    "上午节次数": "morning_periods",
}
SETTING_LABELS = {v: k for k, v in SETTING_KEYS.items()}

HELP_TEXT = """本工作簿用于导入学校主数据（老师、班级、课程、授课计划），不是课表。
课表请用「导出课表」下载，不要回传到本接口。

必填工作表：教师名册、班级、课程、授课计划。
「排课设置」可选：缺表则保留系统当前设置。

列说明：
- 教师名册：姓名*、备注学科、日上课上限、备注（同名老师必须用备注区分）
- 班级：班名*、年级、备注
- 课程：课程短名*、年级*、备注（展示名由系统生成为「年级·短名」）
- 授课计划：班级*、课程*、任课教师*、周节数*、教师备注（仅同名老师需要）
  课程可写短名或「七年级·语文」

自然键：班级=班名；课程=(短名,年级)；计划=(班级,课程)；老师默认姓名，同名升级为(姓名,备注)。

导入：POST /api/import/master.xlsx ，dry_run 默认 true（只预览不写库）。
mode=replace（默认）会清空现有老师/班级/课程/计划以及约束和课表后再写入。
mode=merge 按自然键更新或插入，不删 Excel 里没写到的旧行，也不动约束。

清空全部主数据：POST /api/meta/reset  body {"confirm": true}。
"""


@dataclass
class RowError:
    sheet: str | None
    row: int | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"sheet": self.sheet, "row": self.row, "message": self.message}


@dataclass
class ParsedTeacher:
    row: int
    name: str
    subject: str | None
    max_periods_per_day: int | None
    note: str | None


@dataclass
class ParsedClass:
    row: int
    name: str
    grade: str | None
    note: str | None


@dataclass
class ParsedCourse:
    row: int
    name: str
    grade: str
    note: str | None


@dataclass
class ParsedPlan:
    row: int
    class_name: str
    course: str
    teacher: str
    weekly_count: int
    teacher_note: str | None


@dataclass
class ParsedWorkbook:
    settings: dict[str, int] | None = None
    teachers: list[ParsedTeacher] = field(default_factory=list)
    classes: list[ParsedClass] = field(default_factory=list)
    courses: list[ParsedCourse] = field(default_factory=list)
    plans: list[ParsedPlan] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)


def build_template() -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    _write_settings_sheet(wb.create_sheet(SHEET_SETTINGS), dict(db.DEFAULT_SETTINGS))
    _write_header_sheet(wb.create_sheet(SHEET_TEACHERS), TEACHER_COLS, [16, 14, 14, 20])
    _write_header_sheet(wb.create_sheet(SHEET_CLASSES), CLASS_COLS, [16, 12, 20])
    _write_header_sheet(wb.create_sheet(SHEET_COURSES), COURSE_COLS, [14, 12, 20])
    _write_header_sheet(wb.create_sheet(SHEET_PLANS), PLAN_COLS, [16, 16, 14, 10, 14])
    help_ws = wb.create_sheet(SHEET_HELP)
    help_ws["A1"] = HELP_TEXT
    help_ws["A1"].alignment = WRAP
    help_ws.column_dimensions["A"].width = 80
    help_ws.row_dimensions[1].height = 220
    return _save(wb)


def build_from_records(
    *,
    teachers: list[dict],
    classes: list[dict],
    courses: list[dict],
    plans: list[dict],
    settings: dict | None = None,
) -> bytes:
    """由内存记录生成可导入的主数据工作簿（无「说明」sheet）。"""
    wb = Workbook()
    wb.remove(wb.active)
    _write_settings_sheet(
        wb.create_sheet(SHEET_SETTINGS),
        settings or dict(db.DEFAULT_SETTINGS),
    )
    t_ws = wb.create_sheet(SHEET_TEACHERS)
    _write_header_sheet(t_ws, TEACHER_COLS, [16, 14, 14, 20])
    for t in teachers:
        mpd = t.get("max_periods_per_day")
        _append_row(t_ws, [
            t["name"], t.get("subject") or "",
            mpd if mpd is not None else "",
            t.get("note") or "",
        ])
    c_ws = wb.create_sheet(SHEET_CLASSES)
    _write_header_sheet(c_ws, CLASS_COLS, [16, 12, 20])
    for cl in classes:
        _append_row(c_ws, [cl["name"], cl.get("grade") or "", cl.get("note") or ""])
    k_ws = wb.create_sheet(SHEET_COURSES)
    _write_header_sheet(k_ws, COURSE_COLS, [14, 12, 20])
    for co in courses:
        _append_row(k_ws, [co["name"], co.get("grade") or "", co.get("note") or ""])
    p_ws = wb.create_sheet(SHEET_PLANS)
    _write_header_sheet(p_ws, PLAN_COLS, [16, 16, 14, 10, 14])
    for p in plans:
        course = p.get("course") or p.get("course_label") or p.get("course_short") or ""
        _append_row(p_ws, [
            p.get("class") or p.get("class_name") or "",
            course,
            p.get("teacher") or p.get("teacher_name") or "",
            p["weekly_count"],
            p.get("teacher_note") or "",
        ])
    return _save(wb)


def build_export(conn: sqlite3.Connection) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    _write_settings_sheet(wb.create_sheet(SHEET_SETTINGS), db.get_settings(conn))

    teachers = db.rows(conn, "SELECT * FROM teachers ORDER BY id")
    t_ws = wb.create_sheet(SHEET_TEACHERS)
    _write_header_sheet(t_ws, TEACHER_COLS, [16, 14, 14, 20])
    for t in teachers:
        _append_row(t_ws, [
            t["name"], t.get("subject") or "",
            t.get("max_periods_per_day") if t.get("max_periods_per_day") is not None else "",
            t.get("note") or "",
        ])

    classes = db.rows(conn, "SELECT * FROM classes ORDER BY id")
    c_ws = wb.create_sheet(SHEET_CLASSES)
    _write_header_sheet(c_ws, CLASS_COLS, [16, 12, 20])
    for cl in classes:
        _append_row(c_ws, [cl["name"], cl.get("grade") or "", cl.get("note") or ""])

    courses = db.rows(conn, "SELECT * FROM courses ORDER BY id")
    k_ws = wb.create_sheet(SHEET_COURSES)
    _write_header_sheet(k_ws, COURSE_COLS, [14, 12, 20])
    for co in courses:
        _append_row(k_ws, [co["name"], co.get("grade") or "", co.get("note") or ""])

    name_counts: dict[str, int] = defaultdict(int)
    for t in teachers:
        name_counts[t["name"]] += 1
    plans = db.rows(
        conn,
        f"""
        SELECT cl.name AS class_name, {db.COURSE_LABEL_SQL} AS course_label,
               t.name AS teacher_name, t.note AS teacher_note, p.weekly_count
        FROM plans p
        JOIN classes cl ON cl.id = p.class_id
        JOIN courses co ON co.id = p.course_id
        JOIN teachers t ON t.id = p.teacher_id
        ORDER BY p.id
        """,
    )
    p_ws = wb.create_sheet(SHEET_PLANS)
    _write_header_sheet(p_ws, PLAN_COLS, [16, 16, 14, 10, 14])
    for p in plans:
        note = p.get("teacher_note") or ""
        if name_counts.get(p["teacher_name"], 0) <= 1:
            note = ""
        _append_row(p_ws, [
            p["class_name"], p["course_label"], p["teacher_name"],
            p["weekly_count"], note,
        ])
    return _save(wb)


def import_bytes(
    conn: sqlite3.Connection,
    data: bytes,
    *,
    dry_run: bool = True,
    mode: str = "replace",
) -> dict[str, Any]:
    """解析并（可选）落库。始终返回同一形状；调用方按 ok 决定 HTTP 状态。"""
    warnings: list[str] = []
    empty = {
        "ok": False,
        "dry_run": dry_run,
        "mode": mode,
        "applied": False,
        "counts": {"teachers": 0, "classes": 0, "courses": 0, "plans": 0},
        "errors": [],
        "warnings": warnings,
    }
    if mode not in ("replace", "merge"):
        empty["errors"] = [_err(None, None, "mode 只能是 replace 或 merge")]
        return empty
    parsed = _parse_workbook(data)
    if parsed.errors:
        empty["errors"] = [e.as_dict() for e in parsed.errors]
        empty["counts"] = {
            "teachers": len(parsed.teachers),
            "classes": len(parsed.classes),
            "courses": len(parsed.courses),
            "plans": len(parsed.plans),
        }
        return empty

    errors, warnings = _validate(conn, parsed, mode=mode)
    result = {
        "ok": not errors,
        "dry_run": dry_run,
        "mode": mode,
        "applied": False,
        "counts": {
            "teachers": len(parsed.teachers),
            "classes": len(parsed.classes),
            "courses": len(parsed.courses),
            "plans": len(parsed.plans),
        },
        "errors": [e.as_dict() for e in errors],
        "warnings": warnings,
    }
    if errors or dry_run:
        return result
    try:
        _apply(conn, parsed, mode=mode)
    except (ValueError, sqlite3.IntegrityError) as e:
        conn.rollback()
        result["ok"] = False
        result["errors"] = [_err(None, None, str(e))]
        return result
    result["applied"] = True
    return result


# ---------- 写表 ----------

def _save(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _style_header(ws: Worksheet, ncols: int) -> None:
    for c in ws[1][:ncols]:
        c.font = Font(bold=True)
        c.fill = HEAD_FILL
        c.border = THIN


def _write_header_sheet(ws: Worksheet, headers: tuple[str, ...], widths: list[int]) -> None:
    ws.append(list(headers))
    _style_header(ws, len(headers))
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _append_row(ws: Worksheet, values: list[Any]) -> None:
    ws.append(values)
    for c in ws[ws.max_row]:
        c.border = THIN


def _write_settings_sheet(ws: Worksheet, settings: dict) -> None:
    ws.append(["字段", "值"])
    _style_header(ws, 2)
    for key in ("days_per_week", "periods_per_day", "morning_periods"):
        ws.append([SETTING_LABELS[key], settings.get(key, db.DEFAULT_SETTINGS[key])])
        for c in ws[ws.max_row]:
            c.border = THIN
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 10


# ---------- 解析 ----------

def _err(sheet: str | None, row: int | None, message: str) -> dict[str, Any]:
    return {"sheet": sheet, "row": row, "message": message}


def _as_int(v: Any, label: str) -> int:
    if v is None or _cell_str(v) == "":
        raise ValueError(f"「{label}」必须填写")
    if isinstance(v, bool):
        raise ValueError(f"「{label}」必须是整数")
    if isinstance(v, float):
        if not v.is_integer():
            raise ValueError(f"「{label}」必须是整数")
        return int(v)
    if isinstance(v, int):
        return v
    try:
        return int(str(v).strip())
    except ValueError:
        raise ValueError(f"「{label}」必须是整数") from None


def _cell_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _parse_workbook(data: bytes) -> ParsedWorkbook:
    out = ParsedWorkbook()
    if not data:
        out.errors.append(RowError(None, None, "请上传 Excel 文件"))
        return out
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception:
        out.errors.append(RowError(
            None, None, "无法读取 Excel，请上传 .xlsx（可先下载主数据模板）",
        ))
        return out

    missing = [name for name in REQUIRED_SHEETS if name not in wb.sheetnames]
    if missing:
        out.errors.append(RowError(
            None, None,
            "不是主数据工作簿：缺少「" + "、".join(missing) + "」。"
            "请下载 /api/export/master-template.xlsx，不要上传课表 xlsx。",
        ))
        return out

    if SHEET_SETTINGS in wb.sheetnames:
        out.settings = _parse_settings(wb[SHEET_SETTINGS], out.errors)

    _parse_teachers(wb[SHEET_TEACHERS], out)
    _parse_classes(wb[SHEET_CLASSES], out)
    _parse_courses(wb[SHEET_COURSES], out)
    _parse_plans(wb[SHEET_PLANS], out)
    return out


def _header_map(ws: Worksheet, aliases: dict[str, str], sheet: str,
                errors: list[RowError], required: tuple[str, ...]) -> dict[str, int] | None:
    raw = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if not raw:
        errors.append(RowError(sheet, 1, "缺少表头"))
        return None
    mapping: dict[str, int] = {}
    for i, cell in enumerate(raw):
        key = aliases.get(_cell_str(cell))
        if key and key not in mapping:
            mapping[key] = i
    miss = [f for f in required if f not in mapping]
    if miss:
        errors.append(RowError(sheet, 1, "缺少列：" + "、".join(miss)))
        return None
    return mapping


def _data_rows(ws: Worksheet):
    for idx, raw in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if raw is None or all(v is None or _cell_str(v) == "" for v in raw):
            continue
        yield idx, raw


def _parse_settings(ws: Worksheet, errors: list[RowError]) -> dict[str, int] | None:
    found: dict[str, int] = {}
    for idx, raw in enumerate(ws.iter_rows(values_only=True), start=1):
        if not raw:
            continue
        label, value = _cell_str(raw[0] if len(raw) > 0 else None), raw[1] if len(raw) > 1 else None
        if not label or label == "字段":
            continue
        key = SETTING_KEYS.get(label)
        if not key:
            errors.append(RowError(SHEET_SETTINGS, idx, f"未知设置项「{label}」"))
            continue
        try:
            n = _as_int(value, label)
        except ValueError as e:
            errors.append(RowError(SHEET_SETTINGS, idx, str(e)))
            continue
        found[key] = n
    if not found:
        return None
    return found


def _parse_teachers(ws: Worksheet, out: ParsedWorkbook) -> None:
    mapping = _header_map(
        ws, TEACHER_ALIASES, SHEET_TEACHERS, out.errors, ("name",),
    )
    if mapping is None:
        return
    for idx, raw in _data_rows(ws):
        name = _cell_str(_at(raw, mapping["name"]))
        if not name:
            out.errors.append(RowError(SHEET_TEACHERS, idx, "老师姓名不能为空"))
            continue
        subject = _cell_str(_at(raw, mapping.get("subject"))) or None
        note = _cell_str(_at(raw, mapping.get("note"))) or None
        mpd_raw = _at(raw, mapping.get("max_periods_per_day"))
        try:
            mpd = entity_catalog.coerce_opt_pos_int(mpd_raw, "日上课上限")
        except ValueError as e:
            out.errors.append(RowError(SHEET_TEACHERS, idx, str(e)))
            continue
        out.teachers.append(ParsedTeacher(
            row=idx, name=name, subject=subject,
            max_periods_per_day=mpd, note=note,
        ))


def _parse_classes(ws: Worksheet, out: ParsedWorkbook) -> None:
    mapping = _header_map(ws, CLASS_ALIASES, SHEET_CLASSES, out.errors, ("name",))
    if mapping is None:
        return
    for idx, raw in _data_rows(ws):
        name = _cell_str(_at(raw, mapping["name"]))
        if not name:
            out.errors.append(RowError(SHEET_CLASSES, idx, "班级名不能为空"))
            continue
        out.classes.append(ParsedClass(
            row=idx, name=name,
            grade=_cell_str(_at(raw, mapping.get("grade"))) or None,
            note=_cell_str(_at(raw, mapping.get("note"))) or None,
        ))


def _parse_courses(ws: Worksheet, out: ParsedWorkbook) -> None:
    mapping = _header_map(
        ws, COURSE_ALIASES, SHEET_COURSES, out.errors, ("name", "grade"),
    )
    if mapping is None:
        return
    for idx, raw in _data_rows(ws):
        name = _cell_str(_at(raw, mapping["name"]))
        grade = _cell_str(_at(raw, mapping["grade"]))
        if not name:
            out.errors.append(RowError(SHEET_COURSES, idx, "课程名不能为空"))
            continue
        if not grade:
            out.errors.append(RowError(SHEET_COURSES, idx, "课程必须填写年级"))
            continue
        out.courses.append(ParsedCourse(
            row=idx, name=name, grade=grade,
            note=_cell_str(_at(raw, mapping.get("note"))) or None,
        ))


def _parse_plans(ws: Worksheet, out: ParsedWorkbook) -> None:
    mapping = _header_map(
        ws, PLAN_ALIASES, SHEET_PLANS, out.errors,
        ("class_name", "course", "teacher", "weekly_count"),
    )
    if mapping is None:
        return
    for idx, raw in _data_rows(ws):
        class_name = _cell_str(_at(raw, mapping["class_name"]))
        course = _cell_str(_at(raw, mapping["course"]))
        teacher = _cell_str(_at(raw, mapping["teacher"]))
        if not class_name or not course or not teacher:
            out.errors.append(RowError(SHEET_PLANS, idx, "班级、课程、任课教师均不能为空"))
            continue
        try:
            wc = entity_catalog.coerce_opt_pos_int(
                _at(raw, mapping["weekly_count"]), "周节数",
            )
        except ValueError as e:
            out.errors.append(RowError(SHEET_PLANS, idx, str(e)))
            continue
        if wc is None:
            out.errors.append(RowError(SHEET_PLANS, idx, "周节数必须是正整数"))
            continue
        out.plans.append(ParsedPlan(
            row=idx, class_name=class_name, course=course, teacher=teacher,
            weekly_count=wc,
            teacher_note=_cell_str(_at(raw, mapping.get("teacher_note"))) or None,
        ))


def _at(raw: tuple, idx: int | None) -> Any:
    if idx is None or idx >= len(raw):
        return None
    return raw[idx]


# ---------- 校验 / 落库 ----------

def _validate(
    conn: sqlite3.Connection, parsed: ParsedWorkbook, *, mode: str,
) -> tuple[list[RowError], list[str]]:
    errors: list[RowError] = []
    warnings: list[str] = []
    _, t_err = _index_teachers(parsed.teachers)
    errors.extend(t_err)
    _, c_err = _index_unique(
        [(cl.name, cl) for cl in parsed.classes], SHEET_CLASSES, "班名",
    )
    errors.extend(c_err)
    _, k_err = _index_unique(
        [((co.name, co.grade), co) for co in parsed.courses],
        SHEET_COURSES, "课程(短名,年级)",
    )
    errors.extend(k_err)
    if parsed.settings:
        overlay = dict(db.get_settings(conn))
        overlay.update(parsed.settings)
        if overlay["morning_periods"] > overlay["periods_per_day"]:
            errors.append(RowError(SHEET_SETTINGS, None, "上午节数不能大于每天节数"))
        if not (1 <= overlay["days_per_week"] <= 7):
            errors.append(RowError(SHEET_SETTINGS, None, "每周上课天数须在 1–7"))
        if not (1 <= overlay["periods_per_day"] <= 16):
            errors.append(RowError(SHEET_SETTINGS, None, "每天节次数须在 1–16"))
        if overlay["morning_periods"] < 0 or overlay["morning_periods"] > 16:
            errors.append(RowError(SHEET_SETTINGS, None, "上午节次数须在 0–16"))
    if errors:
        return errors, warnings

    db_teachers = db.rows(conn, "SELECT * FROM teachers") if mode == "merge" else []
    db_classes = db.rows(conn, "SELECT * FROM classes") if mode == "merge" else []
    db_courses = db.rows(conn, "SELECT * FROM courses") if mode == "merge" else []

    for t in parsed.teachers:
        try:
            row = entity_catalog.prepare_row("teacher", {
                "name": t.name, "subject": t.subject,
                "max_periods_per_day": t.max_periods_per_day, "note": t.note,
            })
            entity_catalog.validate_entity(conn, "teacher", row)
        except ValueError as e:
            errors.append(RowError(SHEET_TEACHERS, t.row, str(e)))
        if mode == "merge":
            try:
                _, warn = _match_teacher_db(db_teachers, t.name, t.note)
            except ValueError as e:
                errors.append(RowError(SHEET_TEACHERS, t.row, str(e)))
                continue
            if warn:
                warnings.append(warn)

    for cl in parsed.classes:
        try:
            row = entity_catalog.prepare_row("class", {
                "name": cl.name, "grade": cl.grade, "note": cl.note,
            })
            entity_catalog.validate_entity(conn, "class", row)
        except ValueError as e:
            errors.append(RowError(SHEET_CLASSES, cl.row, str(e)))
        if mode == "merge":
            hits = [r for r in db_classes if r["name"] == cl.name]
            if len(hits) > 1:
                errors.append(RowError(
                    SHEET_CLASSES, cl.row,
                    f"班级「{cl.name}」库中有重名，无法唯一匹配",
                ))

    for co in parsed.courses:
        try:
            row = entity_catalog.prepare_row("course", {
                "name": co.name, "grade": co.grade, "note": co.note,
            })
            entity_catalog.validate_entity(conn, "course", row)
        except ValueError as e:
            errors.append(RowError(SHEET_COURSES, co.row, str(e)))

    if errors:
        return errors, warnings

    file_teachers = list(parsed.teachers)
    file_classes = list(parsed.classes)
    file_courses = list(parsed.courses)
    plan_keys: dict[tuple[str, str, str], ParsedPlan] = {}

    for p in parsed.plans:
        cl = _lookup_class(file_classes, db_classes if mode == "merge" else [], p.class_name)
        if cl is None:
            errors.append(RowError(SHEET_PLANS, p.row, f"班级「{p.class_name}」不存在"))
            continue
        class_grade = _grade_of(cl)
        try:
            course = _lookup_course(
                file_courses, db_courses if mode == "merge" else [],
                p.course, class_grade,
            )
        except ValueError as e:
            errors.append(RowError(SHEET_PLANS, p.row, str(e)))
            continue
        if course is None:
            errors.append(RowError(SHEET_PLANS, p.row, f"课程「{p.course}」不存在"))
            continue
        try:
            teacher = _lookup_teacher(
                file_teachers, db_teachers if mode == "merge" else [],
                p.teacher, p.teacher_note,
            )
        except ValueError as e:
            errors.append(RowError(SHEET_PLANS, p.row, str(e)))
            continue
        if teacher is None:
            errors.append(RowError(SHEET_PLANS, p.row, f"老师「{p.teacher}」不存在"))
            continue
        cg = class_grade
        kg = _grade_of(course)
        if cg and kg and cg != kg:
            errors.append(RowError(
                SHEET_PLANS, p.row,
                f"班级「{p.class_name}」年级为「{cg}」，与课程「{_course_label(course)}」不一致",
            ))
            continue
        key = (p.class_name, _course_name(course), _grade_of(course) or "")
        if key in plan_keys:
            errors.append(RowError(
                SHEET_PLANS, p.row, "该班级此课程已有授课计划（文件内重复）",
            ))
            continue
        plan_keys[key] = p

    if mode == "merge" and not errors:
        errors.extend(_merge_grade_break_errors(conn, parsed))
    return errors, warnings


def _apply(conn: sqlite3.Connection, parsed: ParsedWorkbook, *, mode: str) -> None:
    if mode == "replace":
        db.wipe_master_data(conn, reset_settings=False)
        tmap: dict[tuple[str, str], int] = {}
        for t in parsed.teachers:
            row = entity_catalog.prepare_row("teacher", {
                "name": t.name, "subject": t.subject,
                "max_periods_per_day": t.max_periods_per_day, "note": t.note,
            })
            item = db.insert(conn, "teachers", row)
            tmap[_tkey(t.name, t.note)] = item["id"]
        cmap = {}
        for cl in parsed.classes:
            row = entity_catalog.prepare_row("class", {
                "name": cl.name, "grade": cl.grade, "note": cl.note,
            })
            cmap[cl.name] = db.insert(conn, "classes", row)["id"]
        kmap = {}
        for co in parsed.courses:
            row = entity_catalog.prepare_row("course", {
                "name": co.name, "grade": co.grade, "note": co.note,
            })
            kmap[(co.name, co.grade)] = db.insert(conn, "courses", row)["id"]
        for p in parsed.plans:
            cl = _lookup_class(parsed.classes, [], p.class_name)
            course = _lookup_course(parsed.courses, [], p.course, _grade_of(cl))
            teacher = _lookup_teacher(parsed.teachers, [], p.teacher, p.teacher_note)
            if cl is None or course is None or teacher is None:
                raise ValueError("导入校验通过但落库时无法解析授课计划")
            plan_row = entity_catalog.prepare_row("plan", {
                "class_id": cmap[cl.name],
                "course_id": kmap[(course.name, course.grade)],
                "teacher_id": tmap[_tkey(teacher.name, getattr(teacher, "note", None))],
                "weekly_count": p.weekly_count,
            })
            entity_catalog.validate_entity(conn, "plan", plan_row)
            db.insert(conn, "plans", plan_row)
        if parsed.settings is not None:
            db.set_settings(conn, parsed.settings)
        return

    # merge
    db_teachers = db.rows(conn, "SELECT * FROM teachers")
    db_classes = db.rows(conn, "SELECT * FROM classes")
    db_courses = db.rows(conn, "SELECT * FROM courses")
    for t in parsed.teachers:
        row = entity_catalog.prepare_row("teacher", {
            "name": t.name, "subject": t.subject,
            "max_periods_per_day": t.max_periods_per_day, "note": t.note,
        })
        hit, _ = _match_teacher_db(db_teachers, t.name, t.note)
        if hit:
            db.update(conn, "teachers", hit["id"], row)
        else:
            db.insert(conn, "teachers", row)
    for cl in parsed.classes:
        row = entity_catalog.prepare_row("class", {
            "name": cl.name, "grade": cl.grade, "note": cl.note,
        })
        hits = [r for r in db_classes if r["name"] == cl.name]
        if hits:
            db.update(conn, "classes", hits[0]["id"], row)
        else:
            db.insert(conn, "classes", row)
    for co in parsed.courses:
        row = entity_catalog.prepare_row("course", {
            "name": co.name, "grade": co.grade, "note": co.note,
        })
        hits = [
            r for r in db_courses
            if r["name"] == co.name and r["grade"] == co.grade
        ]
        if hits:
            db.update(conn, "courses", hits[0]["id"], row)
        else:
            db.insert(conn, "courses", row)

    db_teachers = db.rows(conn, "SELECT * FROM teachers")
    db_classes = db.rows(conn, "SELECT * FROM classes")
    db_courses = db.rows(conn, "SELECT * FROM courses")
    for p in parsed.plans:
        cl = _lookup_class(parsed.classes, db_classes, p.class_name)
        course = _lookup_course(parsed.courses, db_courses, p.course, _grade_of(cl))
        teacher = _lookup_teacher(parsed.teachers, db_teachers, p.teacher, p.teacher_note)
        class_id = _id_of(cl, db_classes, "name")
        course_id = _course_id_of(course, db_courses)
        teacher_id = _teacher_id_of(teacher, db_teachers)
        plan_row = entity_catalog.prepare_row("plan", {
            "class_id": class_id, "course_id": course_id,
            "teacher_id": teacher_id, "weekly_count": p.weekly_count,
        })
        entity_catalog.validate_entity(conn, "plan", plan_row)
        existing = db.row(
            conn,
            "SELECT id FROM plans WHERE class_id = ? AND course_id = ?",
            (class_id, course_id),
        )
        if existing:
            db.update(conn, "plans", existing["id"], plan_row)
        else:
            db.insert(conn, "plans", plan_row)
    if parsed.settings is not None:
        db.set_settings(conn, parsed.settings)


def _merge_grade_break_errors(
    conn: sqlite3.Connection,
    parsed: ParsedWorkbook,
) -> list[RowError]:
    """班级年级被 merge 改掉后，库里未出现在文件中的计划可能年级不一致。"""
    errors: list[RowError] = []
    new_grade = {cl.name: cl.grade for cl in parsed.classes}
    existing = db.rows(
        conn,
        """
        SELECT cl.name AS class_name, cl.grade AS class_grade,
               co.name AS course_name, co.grade AS course_grade
        FROM plans p
        JOIN classes cl ON cl.id = p.class_id
        JOIN courses co ON co.id = p.course_id
        """,
    )
    file_plan_keys = set()
    for p in parsed.plans:
        cl = next((x for x in parsed.classes if x.name == p.class_name), None)
        if cl is None:
            continue
        try:
            course = _lookup_course(parsed.courses, [], p.course, cl.grade)
        except ValueError:
            continue
        if course:
            file_plan_keys.add((p.class_name, course.name, course.grade))
    for row in existing:
        key = (row["class_name"], row["course_name"], row["course_grade"])
        if key in file_plan_keys:
            continue
        cg = new_grade.get(row["class_name"], row["class_grade"])
        kg = row["course_grade"]
        if cg and kg and _cell_str(cg) != _cell_str(kg):
            errors.append(RowError(
                SHEET_CLASSES, None,
                f"班级「{row['class_name']}」年级改为「{cg}」后，"
                f"已有授课计划与课程年级「{kg}」不一致",
            ))
    return errors


def _index_teachers(
    teachers: list[ParsedTeacher],
) -> tuple[dict[tuple[str, str], ParsedTeacher], list[RowError]]:
    errors: list[RowError] = []
    by_name: dict[str, list[ParsedTeacher]] = defaultdict(list)
    for t in teachers:
        by_name[t.name].append(t)
    keyed: dict[tuple[str, str], ParsedTeacher] = {}
    for name, group in by_name.items():
        if len(group) == 1:
            t = group[0]
            keyed[_tkey(t.name, t.note)] = t
            continue
        notes = [(_cell_str(t.note), t) for t in group]
        if any(n == "" for n, _ in notes):
            for t in group:
                errors.append(RowError(
                    SHEET_TEACHERS, t.row,
                    f"教师「{name}」在文件中有同名，必须在备注列填写不同说明以便区分",
                ))
            continue
        seen: dict[str, ParsedTeacher] = {}
        for note, t in notes:
            if note in seen:
                errors.append(RowError(
                    SHEET_TEACHERS, t.row,
                    f"教师「{name}」备注「{note}」重复",
                ))
            else:
                seen[note] = t
                keyed[_tkey(name, note)] = t
    return keyed, errors


def _index_unique(pairs: list[tuple[Any, Any]], sheet: str, label: str):
    out = {}
    errors: list[RowError] = []
    for key, item in pairs:
        if key in out:
            errors.append(RowError(sheet, item.row, f"{label}「{key}」在文件中重复"))
        else:
            out[key] = item
    return out, errors


def _tkey(name: str, note: str | None) -> tuple[str, str]:
    return (name, note or "")


def _grade_of(obj: Any) -> str:
    if obj is None:
        return ""
    if isinstance(obj, dict):
        return _cell_str(obj.get("grade"))
    return _cell_str(getattr(obj, "grade", None))


def _course_name(obj: Any) -> str:
    if isinstance(obj, dict):
        return obj["name"]
    return obj.name


def _course_label(obj: Any) -> str:
    if isinstance(obj, dict):
        return db.course_label(obj)
    return db.course_label({"name": obj.name, "grade": obj.grade})


def _lookup_class(
    file_classes: list[ParsedClass], db_classes: list[dict], name: str,
) -> ParsedClass | dict | None:
    for cl in file_classes:
        if cl.name == name:
            return cl
    hits = [r for r in db_classes if r["name"] == name]
    if len(hits) == 1:
        return hits[0]
    return None


def _lookup_course(
    file_courses: list[ParsedCourse],
    db_courses: list[dict],
    spec: str,
    class_grade: str,
) -> ParsedCourse | dict | None:
    spec = spec.strip()
    pool: list[Any] = [*file_courses, *db_courses]

    def same(item: Any, name: str, grade: str) -> bool:
        if isinstance(item, dict):
            return item["name"] == name and item["grade"] == grade
        return item.name == name and item.grade == grade

    if "·" in spec:
        grade, name = spec.split("·", 1)
        grade, name = grade.strip(), name.strip()
        matches = [x for x in pool if same(x, name, grade)]
        if len(matches) > 1:
            # 文件覆盖库：优先文件行
            file_hits = [x for x in matches if isinstance(x, ParsedCourse)]
            if len(file_hits) == 1:
                return file_hits[0]
            raise ValueError(f"课程「{spec}」匹配到多条")
        if len(matches) == 1:
            return matches[0]
        return None

    name = spec
    if class_grade:
        matches = [x for x in pool if same(x, name, class_grade)]
        file_hits = [x for x in matches if isinstance(x, ParsedCourse)]
        if len(file_hits) == 1:
            return file_hits[0]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            return None
        raise ValueError(f"课程「{class_grade}·{name}」匹配到多条")
    matches = [x for x in pool if _course_name(x) == name]
    file_hits = [x for x in matches if isinstance(x, ParsedCourse)]
    uniq_keys = {(_course_name(x), _grade_of(x)) for x in matches}
    if len(uniq_keys) == 1:
        return file_hits[0] if file_hits else matches[0]
    if len(uniq_keys) > 1:
        raise ValueError(f"课程短名「{name}」对应多个年级，请写成「年级·课程名」")
    return None


def _lookup_teacher(
    file_teachers: list[ParsedTeacher],
    db_teachers: list[dict],
    name: str,
    note: str | None,
) -> ParsedTeacher | dict | None:
    note = note or ""
    file_hits = [
        t for t in file_teachers
        if t.name == name and (not note or (t.note or "") == note)
    ]
    if not note:
        file_named = [t for t in file_teachers if t.name == name]
        if len(file_named) == 1:
            return file_named[0]
        if len(file_named) > 1:
            raise ValueError(
                f"教师「{name}」有同名，请在授课计划「教师备注」列填写备注"
            )
    elif len(file_hits) == 1:
        return file_hits[0]
    elif len(file_hits) > 1:
        raise ValueError(f"教师「{name}」备注「{note}」匹配到多人")

    if not db_teachers:
        return None
    hit, _ = _match_teacher_db(db_teachers, name, note or None)
    return hit


def _match_teacher_db(
    db_teachers: list[dict], name: str, note: str | None,
) -> tuple[dict | None, str | None]:
    named = [r for r in db_teachers if r["name"] == name]
    note_s = note or ""
    if note_s:
        matched = [r for r in named if (r.get("note") or "") == note_s]
        if len(matched) > 1:
            raise ValueError(f"教师「{name}」备注「{note_s}」在库中不唯一")
        return (matched[0] if matched else None), None
    if len(named) == 0:
        return None, None
    if len(named) == 1:
        return named[0], f"教师「{name}」备注为空且库中仅一人，已按姓名匹配"
    raise ValueError(f"教师「{name}」库中有同名多人且未填备注，无法唯一匹配")


def _id_of(obj: Any, db_rows: list[dict], key: str) -> int:
    if isinstance(obj, dict):
        return int(obj["id"])
    name = obj.name
    hits = [r for r in db_rows if r["name"] == name]
    if len(hits) != 1:
        raise ValueError(f"无法定位{key}")
    return int(hits[0]["id"])


def _course_id_of(obj: Any, db_rows: list[dict]) -> int:
    if isinstance(obj, dict):
        return int(obj["id"])
    hits = [
        r for r in db_rows
        if r["name"] == obj.name and r["grade"] == obj.grade
    ]
    if len(hits) != 1:
        raise ValueError("无法定位课程")
    return int(hits[0]["id"])


def _teacher_id_of(obj: Any, db_rows: list[dict]) -> int:
    if isinstance(obj, dict):
        return int(obj["id"])
    hit, _ = _match_teacher_db(db_rows, obj.name, obj.note)
    if not hit:
        raise ValueError(f"无法定位老师「{obj.name}」")
    return int(hit["id"])
