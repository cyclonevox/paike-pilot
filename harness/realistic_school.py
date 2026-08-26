"""江淮实验中学：接近真实规模的初中部数据集。

规模对齐 ARCHITECTURE §1.1（~20 班、~50 师、每班 ≤40 节）：
- 七年级 7 班、八年级 7 班、九年级 6 班，共 20 班
- 5 天 × 8 节（上午 1-4，下午 5-8）
- **百分比课时不是原语**：体育种子周课时偏低，由教务口语「一周的一成」
  经 ``weekly_from_percent`` 改成 ``weekly_count`` 后再求排满
- **一师多科**：李娜（英语+语文）、黄蓉（道法+七年级历史）、何伟（信息技术+劳动）
- **乐意同堂**：音乐陈静与美术刘洋只锁**七年级**（class/course scope）；全校 20 班锁步会把搜索拖死，且也测不到 RelScope
- **机房 K=1**（能拼）：何伟/钱信上信息技术 ``teachers_mutex`` + 信息技术 courses；何伟信息技术 vs 刘洋美术同样 mutex + courses
- **操场 K=3**（拼不出来）：五位体育老师、同时最多三班 → 不进金标，走 ASK 追问

授课计划是排课真相；约束由 realistic_scenarios 以教务口语注入。
"""
from __future__ import annotations

from typing import Any

from app.constraint_catalog import weekly_from_percent

GRADES = ("七年级", "八年级", "九年级")
GRADE_COUNTS = {"七年级": 7, "八年级": 7, "九年级": 6}

TEACHERS = [
    {"name": "周文慧", "subject": "语文"},
    {"name": "孙丽", "subject": "语文"},
    {"name": "钱诗", "subject": "语文"},
    {"name": "韩梅", "subject": "语文"},
    {"name": "丁丽", "subject": "语文"},
    {"name": "冯敏", "subject": "语文"},
    {"name": "陈娟", "subject": "语文"},
    {"name": "吴倩", "subject": "语文"},
    {"name": "郑雪", "subject": "语文"},
    {"name": "李娜", "subject": "英语/语文"},
    {"name": "王志强", "subject": "英语"},
    {"name": "赵雪", "subject": "英语"},
    {"name": "曹芳", "subject": "英语"},
    {"name": "刘芳", "subject": "英语"},
    {"name": "黄敏", "subject": "英语"},
    {"name": "林燕", "subject": "英语"},
    {"name": "马悦", "subject": "英语"},
    {"name": "宋琪", "subject": "英语"},
    {"name": "张建国", "subject": "数学"},
    {"name": "马强", "subject": "数学"},
    {"name": "徐峰", "subject": "数学"},
    {"name": "吴刚", "subject": "数学"},
    {"name": "赵刚", "subject": "数学"},
    {"name": "钱伟", "subject": "数学"},
    {"name": "孙浩", "subject": "数学"},
    {"name": "周磊", "subject": "数学"},
    {"name": "郑凯", "subject": "数学"},
    {"name": "黄蓉", "subject": "道德与法治/历史"},
    {"name": "周政", "subject": "道德与法治"},
    {"name": "卫法", "subject": "道德与法治"},
    {"name": "冯法", "subject": "道德与法治"},
    {"name": "陈法", "subject": "道德与法治"},
    {"name": "吴芳", "subject": "历史"},
    {"name": "钱史", "subject": "历史"},
    {"name": "刘史", "subject": "历史"},
    {"name": "王史", "subject": "历史"},
    {"name": "郑洁", "subject": "地理"},
    {"name": "冯地", "subject": "地理"},
    {"name": "陈地", "subject": "地理"},
    {"name": "林海", "subject": "生物"},
    {"name": "陈生", "subject": "生物"},
    {"name": "王生", "subject": "生物"},
    {"name": "钱进", "subject": "物理"},
    {"name": "孙物", "subject": "物理"},
    {"name": "周物", "subject": "物理"},
    {"name": "孙磊", "subject": "化学"},
    {"name": "李化", "subject": "化学"},
    {"name": "赵敏", "subject": "体育"},
    {"name": "高峰", "subject": "体育"},
    {"name": "王体", "subject": "体育"},
    {"name": "李体", "subject": "体育"},
    {"name": "周体", "subject": "体育"},
    {"name": "陈静", "subject": "音乐"},
    {"name": "刘洋", "subject": "美术"},
    {"name": "何伟", "subject": "信息技术/劳动"},
    {"name": "钱信", "subject": "信息技术"},
    {"name": "周工", "subject": "劳动"},
]


def class_name(grade: str, n: int) -> str:
    return f"{grade}{n}班"


CLASSES = [
    {"name": class_name(grade, n), "grade": grade}
    for grade, k in GRADE_COUNTS.items()
    for n in range(1, k + 1)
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

SEED_SPORT_WEEKLY = 2
PE_PERCENT = 10

SIDE_MAX_ONE = ("道德与法治", "历史", "地理", "生物", "体育", "劳动")
BLOCK_COURSES = ("物理", "化学")

DUAL_SUBJECT_TEACHERS = {
    "李娜": frozenset({"英语", "语文"}),
    "黄蓉": frozenset({"道德与法治", "历史"}),
    "何伟": frozenset({"信息技术", "劳动"}),
}

PE_TEACHERS = ("赵敏", "高峰")  # 日上限点名的两位；不是全部体育老师
ALL_PE_TEACHERS = ("赵敏", "高峰", "王体", "李体", "周体")
SAME_SLOT_TEACHERS = ("陈静", "刘洋")
SAME_SLOT_GRADE = "七年级"
IT_MUTEX_TEACHERS = ("何伟", "钱信")
LAB_VS_ART_TEACHERS = ("何伟", "刘洋")


def course_label(name: str, grade: str) -> str:
    return f"{grade}·{name}"


def grade_courses(grade: str) -> tuple[str, ...]:
    return tuple(COMMON_COURSES) + GRADE_EXTRA[grade]


def all_course_labels(short: str) -> list[str]:
    return [course_label(short, g) for g in GRADES if short in grade_courses(g)]


def grade_class_names(grade: str) -> list[str]:
    return [class_name(grade, n) for n in range(1, GRADE_COUNTS[grade] + 1)]


COURSES = [
    {"name": n, "grade": g}
    for g in GRADES
    for n in grade_courses(g)
]

ASSIGN: dict[tuple[str, str], str] = {}


def _put(classes: list[str], course: str, teacher: str) -> None:
    for c in classes:
        ASSIGN[(c, course)] = teacher


def _rr(classes: list[str], course: str, teachers: list[str]) -> None:
    for i, c in enumerate(classes):
        ASSIGN[(c, course)] = teachers[i % len(teachers)]


def _grade_classes(grade: str) -> list[str]:
    return [class_name(grade, n) for n in range(1, GRADE_COUNTS[grade] + 1)]


def _build_assign() -> None:
    ASSIGN.clear()
    g7, g8, g9 = (_grade_classes(g) for g in GRADES)
    all_c = g7 + g8 + g9

    _put([class_name("九年级", 6)], "语文", "李娜")
    _rr(
        [c for c in all_c if c != class_name("九年级", 6)],
        "语文",
        ["周文慧", "孙丽", "钱诗", "韩梅", "丁丽", "冯敏", "陈娟", "吴倩", "郑雪"],
    )

    _put([class_name("八年级", 1)], "英语", "李娜")
    _put(g7[:3], "英语", "王志强")
    _rr(
        [c for c in all_c if c not in {class_name("八年级", 1), *g7[:3]}],
        "英语",
        ["赵雪", "曹芳", "刘芳", "黄敏", "林燕", "马悦", "宋琪"],
    )

    _put(g7[:3], "数学", "张建国")
    _rr(
        [c for c in all_c if c not in set(g7[:3])],
        "数学",
        ["马强", "徐峰", "吴刚", "赵刚", "钱伟", "孙浩", "周磊", "郑凯"],
    )

    _put(g7[:3], "道德与法治", "黄蓉")
    _rr(
        [c for c in all_c if c not in set(g7[:3])],
        "道德与法治",
        ["周政", "卫法", "冯法", "陈法"],
    )
    _put(g7[:2], "历史", "黄蓉")
    _rr(
        [c for c in all_c if c not in set(g7[:2])],
        "历史",
        ["吴芳", "钱史", "刘史", "王史"],
    )

    geo_bio = g7 + g8
    _rr(geo_bio, "地理", ["郑洁", "冯地", "陈地"])
    _rr(geo_bio, "生物", ["林海", "陈生", "王生"])
    _rr(g8 + g9, "物理", ["钱进", "孙物", "周物"])
    _rr(g9, "化学", ["孙磊", "李化"])

    _put(g7[:3], "体育", "赵敏")
    _put(g7[3:6], "体育", "高峰")
    _put([g7[6], *g8[:4]], "体育", "王体")
    _put([*g8[4:], *g9[:2]], "体育", "李体")
    _put(g9[2:], "体育", "周体")

    _put(all_c, "音乐", "陈静")
    _put(all_c, "美术", "刘洋")

    he_it = g7 + g8[:3]
    he_labor = g8[3:] + g9
    _put(he_it, "信息技术", "何伟")
    _put([c for c in all_c if c not in set(he_it)], "信息技术", "钱信")
    _put(he_labor, "劳动", "何伟")
    _put([c for c in all_c if c not in set(he_labor)], "劳动", "周工")

    for cl, teacher in zip(CLASSES, [t["name"] for t in TEACHERS[: len(CLASSES)]]):
        ASSIGN[(cl["name"], "班会")] = teacher

    missing = [
        (cl["name"], course)
        for cl in CLASSES
        for course in grade_courses(cl["grade"])
        if (cl["name"], course) not in ASSIGN
    ]
    if missing:
        raise RuntimeError(f"授课安排缺行: {missing[:8]}")


_build_assign()

SETTINGS = {
    "days_per_week": 5,
    "periods_per_day": 8,
    "morning_periods": 4,
}

SCHEDULE_SEED = 42
SCHEDULE_MAX_BACKTRACKS = 400_000


def pe_weekly() -> int:
    return weekly_from_percent(PE_PERCENT, SETTINGS)


def teacher_for(class_name_: str, course: str) -> str:
    try:
        return ASSIGN[(class_name_, course)]
    except KeyError as e:
        raise KeyError(f"无授课安排: {class_name_} {course}") from e


def seed_plans(*, sport_weekly: int | None = None) -> list[dict]:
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
    """逐条 REST CRUD 灌库（测单条增改与求解器共用同一张表）。"""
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


def seed_via_xlsx(client, *, sport_weekly: int | None = None) -> dict:
    """整校名册经 Excel 导入落库（与求解器同一 SQLite）。"""
    from harness.master_io import import_records

    return import_records(
        client,
        teachers=TEACHERS,
        classes=CLASSES,
        courses=COURSES,
        plans=seed_plans(sport_weekly=sport_weekly),
        settings=SETTINGS,
    )


def to_constraint_in(c: dict, ids: dict) -> dict[str, Any]:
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
        payload: dict[str, Any] = {
            "teacher_ids": [ids["teachers"][n] for n in c["teachers"]],
        }
        if c.get("courses"):
            payload["course_ids"] = [ids["courses"][n] for n in c["courses"]]
        if c.get("classes"):
            payload["class_ids"] = [ids["classes"][n] for n in c["classes"]]
        body["payload"] = payload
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
