"""江淮实验中学：接近真实条件的完全中学初中部数据集。

规模对齐 ARCHITECTURE §1.1（~10 班、~30 师、每班 ≤40 节），并保证组合约束可在秒级解完：
- 七/八/九年级各 2 个行政班（6 班），22 位老师
- 5 天 × 8 节（上午 1-4，下午 5-8）
- **百分比课时不是原语**：体育种子周课时偏低，由教务口语「一周的一成」
  经 ``weekly_from_percent`` 改成 ``weekly_count`` 后再求排满
- **一师多科**：李娜（英语+语文）、黄蓉（道法+七年级历史）、何伟（信息技术+劳动）
- **乐意同堂**：音乐陈静与美术刘洋周课时相同，用 ``teachers_same_slot`` 组合，不新增 Effect

授课计划是排课真相；约束由 realistic_scenarios 以教务口语注入。
"""
from __future__ import annotations

from typing import Any

from app.constraint_catalog import weekly_from_percent

GRADES = ("七年级", "八年级", "九年级")

TEACHERS = [
    {"name": "周文慧", "subject": "语文"},
    {"name": "孙丽", "subject": "语文"},
    {"name": "钱诗", "subject": "语文"},
    {"name": "韩梅", "subject": "语文"},
    {"name": "李娜", "subject": "英语/语文"},  # 一师多科
    {"name": "王志强", "subject": "英语"},
    {"name": "赵雪", "subject": "英语"},
    {"name": "张建国", "subject": "数学"},
    {"name": "马强", "subject": "数学"},
    {"name": "吴刚", "subject": "数学"},
    {"name": "黄蓉", "subject": "道德与法治/历史"},  # 一师多科
    {"name": "周政", "subject": "道德与法治"},
    {"name": "吴芳", "subject": "历史"},
    {"name": "郑洁", "subject": "地理"},
    {"name": "林海", "subject": "生物"},
    {"name": "钱进", "subject": "物理"},
    {"name": "孙磊", "subject": "化学"},
    {"name": "赵敏", "subject": "体育"},
    {"name": "高峰", "subject": "体育"},
    {"name": "陈静", "subject": "音乐"},
    {"name": "刘洋", "subject": "美术"},
    {"name": "何伟", "subject": "信息技术/劳动"},  # 一师多科
]


def class_name(grade: str, n: int) -> str:
    return f"{grade}{n}班"


CLASSES = [
    {"name": class_name(grade, n), "grade": grade}
    for grade in GRADES
    for n in (1, 2)
]

COMMON_COURSES = [
    "语文", "数学", "英语", "道德与法治", "历史",
    "体育", "音乐", "美术", "信息技术", "劳动", "班会",
]

GRADE_EXTRA = {
    "七年级": ("地理", "生物"),
    "八年级": ("地理", "生物", "物理"),
    "九年级": ("物理", "化学"),
}

WEEKLY = {
    "语文": 6, "数学": 5, "英语": 5,
    "道德与法治": 2, "历史": 2, "地理": 2, "生物": 2,
    "物理": 3, "化学": 3,
    "音乐": 1, "美术": 1, "信息技术": 1, "劳动": 1, "班会": 1,
}

# 种子故意低于「一成」；百分比轮用 weekly_from_percent 改配额
SEED_SPORT_WEEKLY = 2
PE_PERCENT = 10

SIDE_MAX_ONE = ("道德与法治", "历史", "地理", "生物", "体育", "劳动")
BLOCK_COURSES = ("物理", "化学")  # 实验连堂，不能再套每天至多 1 节

DUAL_SUBJECT_TEACHERS = {
    "李娜": frozenset({"英语", "语文"}),
    "黄蓉": frozenset({"道德与法治", "历史"}),
    "何伟": frozenset({"信息技术", "劳动"}),
}

PE_TEACHERS = ("赵敏", "高峰")
SAME_SLOT_TEACHERS = ("陈静", "刘洋")


def course_label(name: str, grade: str) -> str:
    return f"{grade}·{name}"


def grade_courses(grade: str) -> tuple[str, ...]:
    return tuple(COMMON_COURSES) + GRADE_EXTRA[grade]


COURSES = [
    {"name": n, "grade": g}
    for g in GRADES
    for n in grade_courses(g)
]

HOMEROOM = {
    class_name("七年级", 1): "周文慧",
    class_name("七年级", 2): "张建国",
    class_name("八年级", 1): "孙丽",
    class_name("八年级", 2): "马强",
    class_name("九年级", 1): "韩梅",
    class_name("九年级", 2): "吴刚",
}

ASSIGN: dict[tuple[str, str], str] = {}


def _put(classes: list[str], course: str, teacher: str) -> None:
    for c in classes:
        ASSIGN[(c, course)] = teacher


def _grade_classes(grade: str) -> list[str]:
    return [class_name(grade, n) for n in (1, 2)]


def _build_assign() -> None:
    ASSIGN.clear()
    g7, g8, g9 = (_grade_classes(g) for g in GRADES)

    _put(g7, "语文", "周文慧")
    _put([class_name("八年级", 1)], "语文", "孙丽")
    _put([class_name("八年级", 2)], "语文", "钱诗")
    _put([class_name("九年级", 1)], "语文", "韩梅")
    _put([class_name("九年级", 2)], "语文", "李娜")

    _put(g7, "英语", "王志强")
    _put([class_name("八年级", 1)], "英语", "李娜")
    _put([class_name("八年级", 2)] + g9, "英语", "赵雪")

    _put(g7, "数学", "张建国")
    _put(g8, "数学", "马强")
    _put(g9, "数学", "吴刚")

    _put(g7 + g8, "道德与法治", "黄蓉")
    _put(g9, "道德与法治", "周政")
    _put(g7, "历史", "黄蓉")
    _put(g8 + g9, "历史", "吴芳")
    _put(g7 + g8, "地理", "郑洁")
    _put(g7 + g8, "生物", "林海")
    _put(g8 + g9, "物理", "钱进")
    _put(g9, "化学", "孙磊")

    _put(g7 + [class_name("八年级", 1)], "体育", "赵敏")
    _put([class_name("八年级", 2)] + g9, "体育", "高峰")

    all_c = g7 + g8 + g9
    _put(all_c, "音乐", "陈静")
    _put(all_c, "美术", "刘洋")
    _put(all_c, "信息技术", "何伟")
    _put(all_c, "劳动", "何伟")
    for cl, teacher in HOMEROOM.items():
        ASSIGN[(cl, "班会")] = teacher


_build_assign()

SETTINGS = {
    "days_per_week": 5,
    "periods_per_day": 8,
    "morning_periods": 4,
}

SCHEDULE_SEED = 42
SCHEDULE_MAX_BACKTRACKS = 200_000


def pe_weekly() -> int:
    return weekly_from_percent(PE_PERCENT, SETTINGS)


def teacher_for(class_name_: str, course: str) -> str:
    try:
        return ASSIGN[(class_name_, course)]
    except KeyError as e:
        raise KeyError(f"无授课安排: {class_name_} {course}") from e


def seed_plans(*, sport_weekly: int | None = None) -> list[dict]:
    """展开授课计划（名字引用，由调用方经 API 落成 id）。"""
    pe = SEED_SPORT_WEEKLY if sport_weekly is None else sport_weekly
    out = []
    for cl in CLASSES:
        for course in grade_courses(cl["grade"]):
            out.append({
                "class": cl["name"],
                "grade": cl["grade"],
                "course": course_label(course, cl["grade"]),
                "course_short": course,
                "teacher": teacher_for(cl["name"], course),
                "weekly_count": pe if course == "体育" else WEEKLY[course],
            })
    return out


def class_weekly_total(name: str, *, sport_weekly: int | None = None) -> int:
    return sum(
        p["weekly_count"] for p in seed_plans(sport_weekly=sport_weekly)
        if p["class"] == name
    )


def total_lessons(*, sport_weekly: int | None = None) -> int:
    return sum(p["weekly_count"] for p in seed_plans(sport_weekly=sport_weekly))


def seed_via_api(client, *, sport_weekly: int | None = None) -> dict:
    """经 API 灌入本数据集，返回 {teachers/classes/courses: {key: id}}。

    courses 只用「年级·短名」索引（短名跨年级不唯一）。
    """
    ids: dict[str, dict[str, int]] = {
        "teachers": {}, "classes": {}, "courses": {},
    }
    r = client.put("/api/settings", json=SETTINGS)
    assert r.status_code == 200, r.text
    for t in TEACHERS:
        r = client.post("/api/teachers", json=t)
        assert r.status_code == 201, r.text
        ids["teachers"][t["name"]] = r.json()["id"]
    for cl in CLASSES:
        r = client.post("/api/classes", json=cl)
        assert r.status_code == 201, r.text
        ids["classes"][cl["name"]] = r.json()["id"]
    for co in COURSES:
        r = client.post("/api/courses", json=co)
        assert r.status_code == 201, r.text
        body = r.json()
        label = body.get("label") or course_label(co["name"], co["grade"])
        ids["courses"][label] = body["id"]
    for p in seed_plans(sport_weekly=sport_weekly):
        body = {
            "class_id": ids["classes"][p["class"]],
            "course_id": ids["courses"][p["course"]],
            "teacher_id": ids["teachers"][p["teacher"]],
            "weekly_count": p["weekly_count"],
        }
        r = client.post("/api/plans", json=body)
        assert r.status_code == 201, r.text
    return ids


def to_constraint_in(c: dict, ids: dict) -> dict[str, Any]:
    """把名字型约束转成 /constraints/bulk 可接受的 id 行。"""
    body: dict[str, Any] = {
        "type": c["type"],
        "hard": True,
        "locked": True,
        "source": c.get("source") or "manual",
        "note": c.get("note") or "",
        "payload": {},
    }
    if c.get("day") is not None:
        body["day"] = c["day"]
    if c.get("period_start") is not None:
        body["period_start"] = c["period_start"]
        body["period_end"] = c.get("period_end", c["period_start"])
    if c.get("value") is not None:
        body["value"] = c["value"]
    if c.get("teacher"):
        body["teacher_id"] = ids["teachers"][c["teacher"]]
    if c.get("class"):
        body["class_id"] = ids["classes"][c["class"]]
    if c.get("course"):
        body["course_id"] = ids["courses"][c["course"]]
    ctype = c["type"]
    if ctype in ("teachers_same_slot", "teachers_mutex"):
        body["payload"] = {
            "teacher_ids": [ids["teachers"][n] for n in c["teachers"]],
        }
    elif ctype == "plan_block":
        body["payload"] = {"min_blocks": int(c.get("min_blocks") or 1)}
    elif ctype == "plan_day_bound":
        payload: dict[str, Any] = {}
        if c.get("min") is not None:
            payload["min"] = int(c["min"])
        if c.get("max") is not None:
            payload["max"] = int(c["max"])
        body["payload"] = payload
    return body
