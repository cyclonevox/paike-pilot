"""Compact standard Excel I/O for v2 master data and timetable workbooks."""
from __future__ import annotations

import io
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import ValidationError

from ..domain.models import (
    ClassGroup,
    Course,
    DomainError,
    Event,
    ResourcePool,
    RunId,
    Settings,
    Teacher,
    sanitize_validation_errors,
)
from ..domain.ports import CommandPort, Mutation, MutationOp, QueryPort

SHEET_SETTINGS, SHEET_TEACHERS, SHEET_CLASSES = "Settings", "Teachers", "Classes"
SHEET_COURSES, SHEET_POOLS, SHEET_EVENTS = "Courses", "ResourcePools", "Events"
SHEET_SUMMARY, SHEET_UNPLACED = "总表", "未排课表"
HEADER_FILL = PatternFill("solid", fgColor="D9E1F2")
HEADER_FONT = Font(bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")
DAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
SETTING_KEYS = ("days_per_week", "periods_per_day", "morning_periods")
MAX_MASTER_WORKBOOK_BYTES = 10 * 1024 * 1024


def file_too_large_error() -> DomainError:
    return DomainError(
        "FILE_TOO_LARGE",
        f"Excel 文件超过大小上限（{MAX_MASTER_WORKBOOK_BYTES // (1024 * 1024)}MB）",
        {"max_bytes": MAX_MASTER_WORKBOOK_BYTES},
    )


# ---- shared workbook helpers ----


def _save(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _excel_error(msg: str, sheet: str, rownum: int | None = None, **extra: Any) -> DomainError:
    details: dict[str, Any] = {"sheet": sheet, **extra}
    if rownum is None:
        return DomainError("INVALID_EXCEL", f"工作表 {sheet}：{msg}", details)
    details["row"] = rownum
    return DomainError("INVALID_EXCEL", f"工作表 {sheet} 第 {rownum} 行：{msg}", details)


def _master_sheet(wb, title, headers, rows, widths) -> None:
    ws = wb.create_sheet(title)
    ws.append(list(headers))
    for row in rows:
        ws.append(list(row))
    for cell in ws[1]:
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _cell(row: tuple, idx: int | None) -> Any:
    return None if idx is None or idx >= len(row) else row[idx]


def _sheet_rows(wb, sheet, required, optional=()) -> list[tuple[int, dict[str, Any]]]:
    if sheet not in wb.sheetnames:
        raise DomainError("INVALID_EXCEL", f"缺少工作表：{sheet}", {"sheet": sheet})
    rows = list(wb[sheet].iter_rows(values_only=True))
    if not rows:
        raise _excel_error("工作表为空，缺少表头", sheet)
    index = {h: i for i, h in enumerate(_text(c) for c in rows[0]) if h}
    missing = [c for c in required if c not in index]
    if missing:
        raise _excel_error(f"表头缺少必填列：{', '.join(missing)}", sheet, 1, missing_columns=missing)
    out = []
    for rownum, row in enumerate(rows[1:], start=2):
        if any(_text(v) for v in row):
            out.append((rownum, {c: _cell(row, index.get(c)) for c in (*required, *optional)}))
    return out


def _validate(model, data, sheet, rownum):
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = sanitize_validation_errors(exc.errors(include_context=False))
        msg = errors[0]["msg"] if errors else "参数校验失败"
        raise _excel_error(msg, sheet, rownum, errors=errors) from exc


def _to_int(value, sheet, rownum, field) -> int:
    text = _text(value)
    try:
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise ValueError
        return int(value) if isinstance(value, (int, float)) else int(text)
    except (TypeError, ValueError):
        raise _excel_error(f"{field} 必须是整数，收到 {text!r}", sheet, rownum, field=field) from None


def _parse_list(value, sheet, rownum, field) -> tuple[str, ...]:
    text = _text(value)
    if not text:
        return ()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise _excel_error(f"{field} JSON 无效", sheet, rownum, field=field) from exc
        if not isinstance(parsed, list):
            raise _excel_error(f"{field} 应为列表", sheet, rownum, field=field)
        return tuple(str(x).strip() for x in parsed if str(x).strip())
    return tuple(x.strip() for x in re.split(r"[,，]", text) if x.strip())


def _parse_demands(value, sheet, rownum) -> dict[str, int]:
    text = _text(value)
    if not text:
        return {}
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise _excel_error("resource_demands JSON 无效", sheet, rownum) from exc
        if not isinstance(parsed, dict):
            raise _excel_error("resource_demands 应为对象", sheet, rownum)
        pairs = [(str(k).strip(), v) for k, v in parsed.items()]
    else:
        pairs = []
        for part in (p.strip() for p in re.split(r"[,，]", text) if p.strip()):
            pieces = re.split(r"[:：]", part, maxsplit=1)
            if len(pieces) != 2 or not pieces[0].strip():
                raise _excel_error(f"resource_demands 格式应为 pool:数量，收到 {part!r}", sheet, rownum)
            pairs.append((pieces[0].strip(), pieces[1].strip()))
    if any(not key for key, _ in pairs):
        raise _excel_error("资源池 ID 不能为空", sheet, rownum)
    return {key: _to_int(val, sheet, rownum, f"resource_demands[{key}]") for key, val in pairs}


def _check_unique(items, sheet, key_fn) -> None:
    seen: set[Any] = set()
    for rownum, obj in items:
        key = key_fn(obj)
        if key in seen:
            raise _excel_error(f"重复条目 {key}", sheet, rownum)
        seen.add(key)


def _fk_error(sheet, rownum, field, label, rid) -> DomainError:
    return _excel_error(f"{field} 引用的{label}不存在：{rid}", sheet, rownum, field=field, id=rid)


# ---- master workbook export / import ----


def export_master_workbook(query: QueryPort) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    settings = query.get_settings()
    _master_sheet(
        wb, SHEET_SETTINGS, ("key", "value"),
        [(k, getattr(settings, k)) for k in SETTING_KEYS], (24, 14),
    )
    simple_sheets = (
        (SHEET_TEACHERS, ("id", "name", "note"),
         [(t.id, t.name, t.note or "") for t in query.list_teachers()], (20, 16, 24)),
        (SHEET_CLASSES, ("id", "name", "grade", "note"),
         [(c.id, c.name, c.grade, c.note or "") for c in query.list_classes()], (20, 16, 12, 24)),
        (SHEET_COURSES, ("id", "name", "grade", "note"),
         [(c.id, c.name, c.grade, c.note or "") for c in query.list_courses()], (20, 14, 12, 24)),
        (SHEET_POOLS, ("id", "name", "capacity", "note"),
         [(p.id, p.name, p.capacity, p.note or "") for p in query.list_resource_pools()],
         (20, 16, 10, 24)),
    )
    for sheet, headers, rows, widths in simple_sheets:
        _master_sheet(wb, sheet, headers, rows, widths)
    _master_sheet(
        wb, SHEET_EVENTS,
        ("id", "course_id", "class_ids", "teacher_ids",
         "weekly_count", "resource_demands", "tags", "note"),
        [
            (
                e.id, e.course_id, ",".join(e.class_ids), ",".join(e.teacher_ids),
                e.weekly_count, ",".join(f"{k}:{v}" for k, v in sorted(e.resource_demands.items())),
                ",".join(e.tags), e.note or "",
            )
            for e in query.list_events()
        ],
        (18, 16, 22, 22, 12, 20, 18, 24),
    )
    return _save(wb)


def _parse_settings(wb, command) -> Settings | None:
    if SHEET_SETTINGS not in wb.sheetnames:
        return None
    values = {}
    for rownum, row in _sheet_rows(wb, SHEET_SETTINGS, ("key", "value")):
        key = _text(row["key"])
        if not key:
            continue
        if key not in SETTING_KEYS:
            raise _excel_error(f"未知设置项 {key}", SHEET_SETTINGS, rownum)
        values[key] = _to_int(row["value"], SHEET_SETTINGS, rownum, key)
    base = Settings()
    query = getattr(command, "query", None)
    if query is not None and hasattr(query, "get_settings"):
        base = query.get_settings()
    try:
        return Settings(**{**base.model_dump(), **values})
    except ValidationError as exc:
        errors = sanitize_validation_errors(exc.errors(include_context=False))
        msg = errors[0]["msg"] if errors else "参数校验失败"
        raise _excel_error(f"设置无效：{msg}", SHEET_SETTINGS, errors=errors) from exc


def _parse_simple(wb, sheet, cls, fields, int_fields=()) -> list[tuple[int, Any]]:
    out = []
    for rownum, row in _sheet_rows(wb, sheet, fields, ("note",)):
        data: dict[str, Any] = {
            f: _to_int(row[f], sheet, rownum, f) if f in int_fields else _text(row[f])
            for f in fields
        }
        data["note"] = _text(row["note"]) or None
        out.append((rownum, _validate(cls, data, sheet, rownum)))
    return out


def _parse_entities(wb) -> dict[str, list[tuple[int, Any]]]:
    teachers = _parse_simple(wb, SHEET_TEACHERS, Teacher, ("id", "name"))
    _check_unique(teachers, SHEET_TEACHERS, lambda x: x.id)
    classes = _parse_simple(wb, SHEET_CLASSES, ClassGroup, ("id", "name", "grade"))
    _check_unique(classes, SHEET_CLASSES, lambda x: x.id)
    _check_unique(classes, SHEET_CLASSES, lambda x: x.name)
    courses = _parse_simple(wb, SHEET_COURSES, Course, ("id", "name", "grade"))
    _check_unique(courses, SHEET_COURSES, lambda x: x.id)
    _check_unique(courses, SHEET_COURSES, lambda x: (x.name, x.grade))
    pools = _parse_simple(
        wb, SHEET_POOLS, ResourcePool, ("id", "name", "capacity"), int_fields=("capacity",),
    )
    _check_unique(pools, SHEET_POOLS, lambda x: x.id)
    _check_unique(pools, SHEET_POOLS, lambda x: x.name)
    events = []
    rows = _sheet_rows(
        wb, SHEET_EVENTS,
        ("id", "course_id", "class_ids", "teacher_ids", "weekly_count"),
        ("resource_demands", "tags", "note"),
    )
    for rn, r in rows:
        data = {
            "id": _text(r["id"]), "course_id": _text(r["course_id"]),
            "class_ids": _parse_list(r["class_ids"], SHEET_EVENTS, rn, "class_ids"),
            "teacher_ids": _parse_list(r["teacher_ids"], SHEET_EVENTS, rn, "teacher_ids"),
            "weekly_count": _to_int(r["weekly_count"], SHEET_EVENTS, rn, "weekly_count"),
            "resource_demands": _parse_demands(r["resource_demands"], SHEET_EVENTS, rn),
            "tags": _parse_list(r["tags"], SHEET_EVENTS, rn, "tags"),
            "note": _text(r["note"]) or None,
        }
        events.append((rn, _validate(Event, data, SHEET_EVENTS, rn)))
    _check_unique(events, SHEET_EVENTS, lambda x: x.id)
    return {
        "teachers": teachers, "classes": classes, "courses": courses,
        "pools": pools, "events": events,
    }


def _existing_ids(command, replace_existing) -> dict[str, set[str]]:
    empty: dict[str, set[str]] = {
        "teachers": set(), "classes": set(), "courses": set(), "pools": set(),
    }
    if replace_existing:
        return empty
    query = getattr(command, "query", None)
    if query is None or not hasattr(query, "list_teachers"):
        return empty
    return {
        "teachers": {t.id for t in query.list_teachers()},
        "classes": {c.id for c in query.list_classes()},
        "courses": {c.id for c in query.list_courses()},
        "pools": {p.id for p in query.list_resource_pools()},
    }


def import_master_workbook(
    data: bytes, command: CommandPort, *, replace_existing: bool = False,
) -> dict[str, int]:
    if len(data) > MAX_MASTER_WORKBOOK_BYTES:
        raise file_too_large_error()
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:
        raise DomainError("INVALID_EXCEL", f"无法读取 Excel 文件：{exc}") from exc
    settings = _parse_settings(wb, command)
    entities = _parse_entities(wb)
    known = _existing_ids(command, replace_existing)
    known_sets = {
        "courses": known["courses"] | {x.id for _, x in entities["courses"]},
        "classes": known["classes"] | {x.id for _, x in entities["classes"]},
        "teachers": known["teachers"] | {x.id for _, x in entities["teachers"]},
        "resource_demands": known["pools"] | {x.id for _, x in entities["pools"]},
    }
    for rn, ev in entities["events"]:
        if ev.course_id not in known_sets["courses"]:
            raise _fk_error(SHEET_EVENTS, rn, "course_id", "课程", ev.course_id)
        for field, label, ids, group in (
            ("class_ids", "班级", ev.class_ids, "classes"),
            ("teacher_ids", "教师", ev.teacher_ids, "teachers"),
            ("resource_demands", "资源池", tuple(ev.resource_demands), "resource_demands"),
        ):
            for rid in ids:
                if rid not in known_sets[group]:
                    raise _fk_error(SHEET_EVENTS, rn, field, label, rid)
    mutations: list[Mutation] = []
    if settings is not None:
        mutations.append(
            Mutation(op="update_settings", payload=settings.model_dump(), summary="导入排课设置"),
        )
    entity_ops: tuple[tuple[MutationOp, str], ...] = (
        ("upsert_teacher", "teachers"), ("upsert_class", "classes"),
        ("upsert_course", "courses"), ("upsert_resource_pool", "pools"),
        ("upsert_event", "events"),
    )
    for op, key in entity_ops:
        mutations.extend(
            Mutation(op=op, payload=obj.model_dump(mode="json"), summary=f"导入 {key} {obj.id}")
            for _, obj in entities[key]
        )
    if replace_existing:
        command.apply_mutations(mutations, replace_existing=True)
    elif mutations:
        command.apply_mutations(mutations)
    return {
        "settings": int(settings is not None), "teachers": len(entities["teachers"]),
        "classes": len(entities["classes"]), "courses": len(entities["courses"]),
        "resource_pools": len(entities["pools"]), "events": len(entities["events"]),
    }


# ---- timetable workbook export ----


def _safe_title(raw: str, used: set[str]) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", "_", raw).strip()[:31] or "Sheet"
    title, n = cleaned, 2
    while title in used:
        suffix = f"_{n}"
        title = f"{cleaned[:31 - len(suffix)]}{suffix}"
        n += 1
    used.add(title)
    return title


def _names(ids: Iterable[Any], mapping: Mapping[Any, str]) -> str:
    return "、".join(str(mapping.get(x, x)) for x in ids)


def _day_name(day: int) -> str:
    return DAY_NAMES[day - 1] if 1 <= day <= 7 else f"第{day}天"


def _course_short(p) -> str:
    return p.course_short or (p.course_name.split("·")[-1] if p.course_name else "") or p.course_id


def _grid_sheet(wb, title, heading, settings, entries, used) -> None:
    ws = wb.create_sheet(_safe_title(title, used))
    ws["A1"], ws["A1"].font = heading, Font(bold=True, size=12)
    ws["A2"] = "节次"
    for d in settings.all_days:
        ws.cell(row=2, column=1 + d, value=_day_name(d))
    for p in settings.all_periods:
        ws.cell(row=2 + p, column=1, value=f"第{p}节")
    for day, period, text in entries:
        cell = ws.cell(row=2 + period, column=1 + day)
        cell.value = f"{cell.value}\n{text}" if cell.value else text
    for r in range(2, 3 + settings.periods_per_day):
        for c in range(1, 2 + settings.days_per_week):
            cell = ws.cell(row=r, column=c)
            cell.alignment = WRAP
            if r == 2:
                cell.font, cell.fill = HEADER_FONT, HEADER_FILL
    ws.freeze_panes = "B3"
    ws.column_dimensions["A"].width = 8
    for d in settings.all_days:
        ws.column_dimensions[get_column_letter(1 + d)].width = 22


def export_timetable_workbook(query: QueryPort, *, run_id: RunId | None = None) -> bytes:
    snapshot = query.get_schedule_snapshot(run_id=run_id)
    if snapshot is None:
        if run_id is not None:
            raise DomainError("RUN_NOT_FOUND", f"课表版本不存在：{run_id}", {"run_id": run_id})
        raise DomainError("NO_SCHEDULE", "当前没有可导出的课表")
    record = snapshot.record
    placements = snapshot.placements
    unplaced = snapshot.unplaced
    settings = snapshot.settings or query.get_settings()
    events_by_id = {e.id: e for e in snapshot.events}
    class_names = snapshot.class_names
    teacher_names = snapshot.teacher_names
    ordered = sorted(
        placements,
        key=lambda p: (
            p.day, p.period, _names(p.class_ids, class_names), p.event_id, p.meeting_index,
        ),
    )

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_SUMMARY
    ws["A1"] = (
        f"课表总表 · 版本 {record.run_id} · 状态 {record.status} · "
        f"已排 {record.placed} 节 · 未排 {record.unplaced_count} 节"
    )
    ws["A1"].font = Font(bold=True, size=12)
    ws.append(["星期", "节次", "班级", "课程", "教师", "合班"])
    for cell in ws[2]:
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
    for p in ordered:
        class_str = _names(p.class_ids, class_names)
        combined = f"是（{class_str}）" if len(p.class_ids) > 1 else ""
        ws.append([
            _day_name(p.day), f"第{p.period}节", class_str,
            p.course_name or _course_short(p), _names(p.teacher_ids, teacher_names), combined,
        ])
    for idx, width in enumerate((8, 9, 18, 18, 18, 24), start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A3"

    used_titles = {SHEET_SUMMARY}
    for cls_id, cls_name in class_names.items():
        entries = []
        for p in ordered:
            if cls_id in p.class_ids:
                text = f"{_course_short(p)}\n{_names(p.teacher_ids, teacher_names)}"
                if len(p.class_ids) > 1:
                    text += f"\n合班：{_names(p.class_ids, class_names)}"
                entries.append((p.day, p.period, text))
        _grid_sheet(
            wb, f"班级·{cls_name}", f"{cls_name} 课表（版本 {record.run_id}）",
            settings, entries, used_titles,
        )
    for teacher_id, teacher_name in teacher_names.items():
        entries = []
        for p in ordered:
            if teacher_id in p.teacher_ids:
                text = f"{_course_short(p)}\n{_names(p.class_ids, class_names)}"
                if len(p.class_ids) > 1:
                    text += "\n[合班]"
                entries.append((p.day, p.period, text))
        _grid_sheet(
            wb, f"教师·{teacher_name}", f"{teacher_name} 课表（版本 {record.run_id}）",
            settings, entries, used_titles,
        )

    ws = wb.create_sheet(SHEET_UNPLACED)
    ws.append(["事件ID", "课程", "班级", "教师", "缺排节数", "原因"])
    for cell in ws[1]:
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
    for item in unplaced:
        ev = events_by_id.get(item.event_id)
        if ev is None:
            raise DomainError(
                "CORRUPT_EVENTS_SNAPSHOT",
                f"课表版本 {record.run_id} 的事件快照缺少事件：{item.event_id}",
                {"run_id": record.run_id},
            )
        ws.append([
            item.event_id, ev.course_name,
            _names(ev.class_ids, class_names),
            _names(ev.teacher_ids, teacher_names),
            item.missing, item.reason,
        ])
    if not unplaced:
        ws.append(["—", "本版本无未排课程", "", "", 0, ""])
    for idx, width in enumerate((20, 18, 20, 20, 10, 24), start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"
    return _save(wb)
