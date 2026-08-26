"""表示层 view 描述：列表列、课表轴；与 entity/constraint catalog 并列。

预留 slot 扩展点注释；本期不做 week_parity / 单双周。
"""
from __future__ import annotations

from typing import Any

# 课表格子坐标轴。未来若扩展 week_parity 等，在此追加 key，仍由 solver 解释。
TIMETABLE_AXES: list[dict[str, Any]] = [
    {"key": "day", "label": "星期", "from_settings": "days_per_week"},
    {"key": "period", "label": "节次", "from_settings": "periods_per_day"},
    # 预留：{"key": "week_parity", "label": "单双周"} — 本期不实现存储与求解
]


ENTITY_LIST_VIEWS: dict[str, dict[str, Any]] = {
    "teacher": {
        "entity": "teacher",
        "label": "老师",
        "columns": [
            {"key": "name", "label": "姓名"},
            {"key": "subject", "label": "备注学科"},
            {"key": "max_periods_per_day", "label": "日上课上限"},
            {"key": "note", "label": "备注"},
        ],
    },
    "class": {
        "entity": "class",
        "label": "班级",
        "columns": [
            {"key": "name", "label": "班名"},
            {"key": "grade", "label": "年级"},
        ],
    },
    "course": {
        "entity": "course",
        "label": "课程",
        "columns": [
            {"key": "label", "label": "课程"},
            {"key": "grade", "label": "年级"},
            {"key": "name", "label": "短名"},
        ],
    },
    "plan": {
        "entity": "plan",
        "label": "授课计划",
        "columns": [
            {"key": "class_name", "label": "班级"},
            {"key": "course_label", "label": "课程"},
            {"key": "teacher_name", "label": "老师"},
            {"key": "weekly_count", "label": "周节数"},
        ],
    },
    "constraint": {
        "entity": "constraint",
        "label": "约束",
        "columns": [
            {"key": "type", "label": "类型"},
            {"key": "note", "label": "说明"},
            {"key": "locked", "label": "已锁定"},
        ],
    },
}


def ui_schema() -> dict[str, Any]:
    return {
        "timetable": {
            "axes": list(TIMETABLE_AXES),
            "note": "格子坐标仅为 (day, period)；week_parity 等扩展见 axes 注释，本期不做",
        },
        "lists": list(ENTITY_LIST_VIEWS.values()),
    }
