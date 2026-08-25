"""真实教务口语 → 原语拆解场景（L4 现实学校 e2e）。

与 weird_scenarios 互补：这里是「一所初中开学排课通知」多轮注入，
约束同时生效后再排课。语义断言只读课表行，禁止 import app.scheduler。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable

from harness.realistic_school import (
    BLOCK_COURSES,
    CLASSES,
    DUAL_SUBJECT_TEACHERS,
    GRADES,
    PE_TEACHERS,
    SAME_SLOT_TEACHERS,
    SIDE_MAX_ONE,
    WEEKLY,
    course_label,
    grade_courses,
    pe_weekly,
    teacher_for,
)

SemanticsFn = Callable[[list[dict], list[dict], dict], None]


def _tid(ids: dict, name: str) -> int:
    return ids["teachers"][name]


def _cid(ids: dict, name: str) -> int:
    return ids["classes"][name]


def _kid(ids: dict, label: str) -> int:
    return ids["courses"][label]


def _by_class_course(tt: list[dict], class_id: int, course_id: int) -> list[dict]:
    return [e for e in tt if e["class_id"] == class_id and e["course_id"] == course_id]


def _day_periods(entries: list[dict]) -> dict[int, list[int]]:
    by_day: dict[int, list[int]] = defaultdict(list)
    for e in entries:
        by_day[int(e["day"])].append(int(e["period"]))
    for d in by_day:
        by_day[d].sort()
    return by_day


def _short_name(ids: dict, course_id: int) -> str:
    for label, cid in ids["courses"].items():
        if cid == course_id and "·" in label:
            return label.split("·", 1)[1]
    raise KeyError(course_id)


def gold_homeroom() -> list[dict]:
    """各班班会钉在周一第 1 节。"""
    return [
        {
            "type": "plan_fixed",
            "class": cl["name"],
            "course": course_label("班会", cl["grade"]),
            "day": 1,
            "period_start": 1,
            "period_end": 1,
            "note": "周一第1节班会/升旗",
        }
        for cl in CLASSES
    ]


def gold_core_subjects() -> list[dict]:
    """语文每天都有且不连排；数学/英语每天恰好一节。"""
    cons: list[dict] = []
    for cl in CLASSES:
        g, name = cl["grade"], cl["name"]
        cons.append({
            "type": "plan_day_bound",
            "class": name,
            "course": course_label("语文", g),
            "min": 1,
            "note": "语文每天都有",
        })
        cons.append({
            "type": "plan_isolated",
            "class": name,
            "course": course_label("语文", g),
            "note": "语文不要连排",
        })
        for sub in ("数学", "英语"):
            cons.append({
                "type": "plan_day_bound",
                "class": name,
                "course": course_label(sub, g),
                "min": 1,
                "max": 1,
                "note": f"{sub}每天恰好一节",
            })
    return cons


def gold_side_max() -> list[dict]:
    """副科每天至多一节（连堂实验课除外）。"""
    cons: list[dict] = []
    for cl in CLASSES:
        offered = set(grade_courses(cl["grade"]))
        for sub in SIDE_MAX_ONE:
            if sub not in offered or sub in BLOCK_COURSES:
                continue
            cons.append({
                "type": "plan_day_bound",
                "class": cl["name"],
                "course": course_label(sub, cl["grade"]),
                "max": 1,
                "note": f"{sub}每天至多一节",
            })
    return cons


def gold_pe_percent_actions() -> list[dict]:
    """「一周的一成」→ N = round(days×periods×0.1)，改已有体育计划。不是新约束。"""
    n = pe_weekly()
    return [
        {
            "tool": "upsert_plan",
            "args": {
                "class": cl["name"],
                "course": course_label("体育", cl["grade"]),
                "teacher": teacher_for(cl["name"], "体育"),
                "weekly_count": n,
            },
        }
        for cl in CLASSES
    ]


def gold_ops() -> list[dict]:
    """教研/比赛/体育禁头两节+操场互斥/乐意同堂/机房互斥/实验连堂/兼课日上限。"""
    cons: list[dict] = [
        {
            "type": "teacher_unavailable",
            "teacher": "张建国",
            "day": 3,
            "period_start": 5,
            "period_end": 8,
            "note": "周三下午教研",
        },
        {
            "type": "teacher_unavailable",
            "teacher": "王志强",
            "day": 5,
            "period_start": 5,
            "period_end": 8,
            "note": "周五下午备课",
        },
        {
            "type": "class_unavailable",
            "class": "七年级2班",
            "day": 4,
            "period_start": 1,
            "period_end": 4,
            "note": "周四上午区里比赛",
        },
        {
            "type": "teacher_max_per_day",
            "teacher": "赵敏",
            "value": 5,
            "note": "体育老师每天最多5节",
        },
        {
            "type": "teacher_max_per_day",
            "teacher": "高峰",
            "value": 5,
            "note": "体育老师每天最多5节",
        },
        {
            "type": "teacher_max_per_day",
            "teacher": "李娜",
            "value": 6,
            "note": "语英兼课每天最多6节",
        },
        {
            "type": "teachers_mutex",
            "teachers": ["赵敏", "高峰"],
            "note": "操场只有一块",
        },
        {
            "type": "teachers_mutex",
            "teachers": ["何伟", "刘洋"],
            "note": "机房与美术教室错开",
        },
        {
            "type": "teachers_same_slot",
            "teachers": list(SAME_SLOT_TEACHERS),
            "note": "乐意同一时间上课",
        },
    ]
    for g in GRADES:
        cons.append({
            "type": "course_unavailable",
            "course": course_label("体育", g),
            "day": None,
            "period_start": 1,
            "period_end": 2,
            "note": "体育不排每天第1、2节",
        })
        cons.append({
            "type": "course_unavailable",
            "course": course_label("信息技术", g),
            "day": 5,
            "period_start": 5,
            "period_end": 8,
            "note": "信息技术周五下午不排",
        })
    for cl in CLASSES:
        g = cl["grade"]
        if "物理" in grade_courses(g):
            cons.append({
                "type": "plan_block",
                "class": cl["name"],
                "course": course_label("物理", g),
                "value": 2,
                "min_blocks": 1,
                "note": "物理实验两连堂",
            })
        if "化学" in grade_courses(g):
            cons.append({
                "type": "plan_block",
                "class": cl["name"],
                "course": course_label("化学", g),
                "value": 2,
                "min_blocks": 1,
                "note": "化学实验两连堂",
            })
    return cons


def all_gold_constraints() -> list[dict]:
    return gold_homeroom() + gold_core_subjects() + gold_side_max() + gold_ops()


def assert_realistic_timetable(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    """组合规则全部落到课表上。constraints 参数仅为签名对齐，语义以课表为准。"""
    del constraints
    zhang, wang = _tid(ids, "张建国"), _tid(ids, "王志强")
    he, liu = _tid(ids, "何伟"), _tid(ids, "刘洋")
    chen = _tid(ids, "陈静")
    c72 = _cid(ids, "七年级2班")
    lina = _tid(ids, "李娜")

    pe_slots: dict[str, set[tuple[int, int]]] = {n: set() for n in PE_TEACHERS}
    pe_day: dict[str, dict[int, int]] = {n: defaultdict(int) for n in PE_TEACHERS}
    lina_day: dict[int, int] = defaultdict(int)
    he_slots: set[tuple[int, int]] = set()
    liu_slots: set[tuple[int, int]] = set()
    chen_slots: set[tuple[int, int]] = set()
    lina_subjects: set[str] = set()

    for e in tt:
        d, p = int(e["day"]), int(e["period"])
        tid, cid = e["teacher_id"], e["class_id"]
        if tid == zhang and d == 3:
            assert p <= 4, f"张建国周三下午仍有课: 第{p}节"
        if tid == wang and d == 5:
            assert p <= 4, f"王志强周五下午仍有课: 第{p}节"
        if cid == c72 and d == 4:
            assert p >= 5, f"七年级2班周四上午仍有课: 第{p}节"
        if tid == he:
            he_slots.add((d, p))
        if tid == liu:
            liu_slots.add((d, p))
        if tid == chen:
            chen_slots.add((d, p))
        if tid == lina:
            lina_day[d] += 1
            lina_subjects.add(_short_name(ids, e["course_id"]))
        for n in PE_TEACHERS:
            if tid == _tid(ids, n):
                pe_slots[n].add((d, p))
                pe_day[n][d] += 1

    assert not (he_slots & liu_slots), f"何伟与刘洋同格: {he_slots & liu_slots}"
    assert chen_slots == liu_slots, (
        f"陈静/刘洋同堂占用不一致: 陈={chen_slots} 刘={liu_slots}")
    assert len(chen_slots) == len(CLASSES), (
        f"同堂占用格数应为 {len(CLASSES)}，实际 {len(chen_slots)}")
    zhao, gao = PE_TEACHERS
    assert not (pe_slots[zhao] & pe_slots[gao]), "两名体育老师操场撞课"
    for n in PE_TEACHERS:
        for d, cnt in pe_day[n].items():
            assert cnt <= 5, f"{n} 周{d} 排了 {cnt} 节，应 ≤5"
    for d, cnt in lina_day.items():
        assert cnt <= 6, f"李娜周{d} 排了 {cnt} 节，应 ≤6"
    assert DUAL_SUBJECT_TEACHERS["李娜"] <= lina_subjects, (
        f"李娜应兼语+英，实际只教到 {lina_subjects}")

    for name, subjects in DUAL_SUBJECT_TEACHERS.items():
        tid = _tid(ids, name)
        got = {_short_name(ids, e["course_id"]) for e in tt if e["teacher_id"] == tid}
        assert subjects <= got, f"{name} 应兼 {set(subjects)}，实际 {got}"

    it_ids = {_kid(ids, course_label("信息技术", g)) for g in GRADES}
    for e in tt:
        if e["course_id"] in it_ids and int(e["day"]) == 5:
            assert int(e["period"]) <= 4, "信息技术出现在周五下午"

    sport_n = pe_weekly()
    for cl in CLASSES:
        cid = _cid(ids, cl["name"])
        g = cl["grade"]
        meeting = _by_class_course(tt, cid, _kid(ids, course_label("班会", g)))
        assert len(meeting) == 1, f"{cl['name']} 班会应恰好 1 节"
        assert meeting[0]["day"] == 1 and meeting[0]["period"] == 1, (
            f"{cl['name']} 班会不在周一第1节: {meeting[0]}")

        yuwen = _by_class_course(tt, cid, _kid(ids, course_label("语文", g)))
        yw_days = _day_periods(yuwen)
        assert set(yw_days) == {1, 2, 3, 4, 5}, f"{cl['name']} 语文未覆盖每一天: {set(yw_days)}"
        assert sum(len(v) for v in yw_days.values()) == WEEKLY["语文"]
        for d, ps in yw_days.items():
            for a, b in zip(ps, ps[1:]):
                assert b - a > 1, f"{cl['name']} 语文周{d} 相邻: {ps}"

        for sub in ("数学", "英语"):
            rows = _by_class_course(tt, cid, _kid(ids, course_label(sub, g)))
            days = _day_periods(rows)
            assert set(days) == {1, 2, 3, 4, 5}, f"{cl['name']} {sub} 未每天一节: {days}"
            assert all(len(v) == 1 for v in days.values()), f"{cl['name']} {sub} 某天超过1节"

        offered = set(grade_courses(g))
        for sub in SIDE_MAX_ONE:
            if sub not in offered:
                continue
            rows = _by_class_course(tt, cid, _kid(ids, course_label(sub, g)))
            days = _day_periods(rows)
            assert all(len(v) <= 1 for v in days.values()), (
                f"{cl['name']} {sub} 某天超过1节: {days}")

        sport = _by_class_course(tt, cid, _kid(ids, course_label("体育", g)))
        assert len(sport) == sport_n, f"{cl['name']} 体育应排满 {sport_n} 节，实际 {len(sport)}"
        assert all(int(e["period"]) >= 3 for e in sport), (
            f"{cl['name']} 体育出现在第1/2节: {sport}")

        for sub in BLOCK_COURSES:
            if sub not in offered:
                continue
            rows = _by_class_course(tt, cid, _kid(ids, course_label(sub, g)))
            days = _day_periods(rows)
            blocked = any(any(p + 1 in set(ps) for p in ps) for ps in days.values())
            assert blocked, f"{cl['name']} {sub} 没有两连堂: {days}"
            assert sum(len(v) for v in days.values()) == WEEKLY[sub]


@dataclass(frozen=True)
class RealisticTurn:
    id: str
    message: str
    mock_llm: dict[str, Any]
    expect_types: frozenset[str]
    expect_actions: frozenset[str] = frozenset()
    vague: bool = False


def _ok(
    summary: str,
    constraints: list[dict] | None = None,
    actions: list[dict] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "understood": True,
        "summary": summary,
        "questions": [],
        "constraints": constraints or [],
    }
    if actions:
        body["actions"] = actions
    return body


TURNS: list[RealisticTurn] = [
    RealisticTurn(
        id="pe_percent",
        message=(
            "体育课至少要占一周总课时的一成。一周总课时用排课设置里的天数乘每天节数，"
            "四舍五入成整数周课时，每个班已经有的体育授课计划都改成这个数。"
            "本轮只改体育计划，不要加任何约束，也不要改别的课。"
        ),
        mock_llm=_ok(
            "体育周课时改为一成对应的整数",
            actions=gold_pe_percent_actions(),
        ),
        expect_types=frozenset(),
        expect_actions=frozenset({"upsert_plan"}),
    ),
    RealisticTurn(
        id="homeroom_flag",
        message=(
            "开学了，班会课这样排：每个班已经有的班会课都钉死在周一第1节。"
            "升旗占用同一节，不要另开升旗课，也不要改授课计划。"
            "本轮只处理班会固定，不要根据授课计划自行加其他约束。"
        ),
        mock_llm=_ok("各班班会固定周一第1节", gold_homeroom()),
        expect_types=frozenset({"plan_fixed"}),
    ),
    RealisticTurn(
        id="core_subjects",
        message=(
            "主科：每个班的语文必须每天都有，同一天如果排两节不要连着上（中间隔开）。"
            "每个班的数学和英语必须每天恰好一节。"
            "周课时已经在授课计划里，不要改计划，也不要处理班会或其他科目。"
        ),
        mock_llm=_ok("语文每天都有且不连排；数学英语每天一节", gold_core_subjects()),
        expect_types=frozenset({"plan_day_bound", "plan_isolated"}),
    ),
    RealisticTurn(
        id="side_max",
        message=(
            "副科：每个班的道德与法治、历史、地理、生物、体育、劳动，"
            "都是「同一门课」每天至多一节（不是几门加起来每天一节）。"
            "没有地理/生物的九年级就跳过这两门。物理化学要连堂，不要给它们加每天至多一节。"
            "本轮只加这些每天上限，不要重复主科和班会。"
        ),
        mock_llm=_ok("副科每天至多一节", gold_side_max()),
        expect_types=frozenset({"plan_day_bound"}),
    ),
    RealisticTurn(
        id="ops_and_labs",
        message=(
            "还有几条硬规定："
            "数学张建国周三下午教研，不排课；"
            "英语王志强周五下午备课，不排课；"
            "七年级2班周四上午第1到第4节去区里比赛，那半天不要排任何课；"
            "每个班体育按已经改过的周课时必须排满，而且不要排在每天第1、2节；"
            "操场只有一块，体育赵敏和高峰不能同一节上课；"
            "音乐陈静乐意跟美术刘洋都在同一时间上课，俩人占用的格子必须一模一样；"
            "信息技术周五下午不要排；"
            "赵敏、高峰每天最多上5节；"
            "李娜既教八年级1班英语又教九年级2班语文，每天最多6节；"
            "何伟兼信息技术和劳动，跟美术刘洋永远别排在同一节，机房和美术教室得错开；"
            "八年级、九年级每个班的物理每周要有一次两连堂实验课；"
            "九年级每个班的化学也要一次两连堂实验。"
        ),
        mock_llm=_ok(
            "教研/比赛/体育禁头两节/乐意同堂/操场互斥/连堂/兼课日上限",
            gold_ops(),
        ),
        expect_types=frozenset({
            "teacher_unavailable", "class_unavailable", "course_unavailable",
            "teacher_max_per_day", "teachers_mutex", "teachers_same_slot",
            "plan_block",
        }),
    ),
]

VAGUE = RealisticTurn(
    id="too_vague",
    message="课表弄得合理一点就行",
    mock_llm={
        "understood": False,
        "summary": "要求过于含糊，没有可执行的排课条件",
        "constraints": [],
        "questions": ["请具体说明哪门课、哪位老师、哪天哪节要限制？"],
    },
    expect_types=frozenset(),
    vague=True,
)
