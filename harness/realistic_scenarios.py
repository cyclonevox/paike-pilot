"""真实教务口语 → 原语拆解场景（L4 现实学校 e2e）。

产品路径：先有学校主数据（年级/班/师/课/授课计划），再把教务处通知交给 LLM，
用现有原语组合翻译，锁定后求解。语义断言只读课表行，禁止 import app.scheduler。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable

from harness.realistic_school import (
    ALL_PE_TEACHERS,
    BLOCK_COURSES,
    CLASSES,
    DUAL_SUBJECT_TEACHERS,
    GRADES,
    IT_MUTEX_TEACHERS,
    LAB_VS_ART_TEACHERS,
    PE_TEACHERS,
    SAME_SLOT_GRADE,
    SAME_SLOT_TEACHERS,
    SIDE_MAX_ONE,
    WEEKLY,
    all_course_labels,
    course_label,
    grade_class_names,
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
    """教研/比赛/禁时段/七年级音美同堂/机房 K=1/实验连堂+每天至多2/兼课日上限。

    不含操场同时 3 班、不含两师三班合班——那两句拼不出来，走 ASK_TURNS。
    """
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
            "type": "teacher_unavailable",
            "teacher": "黄蓉",
            "day": 4,
            "period_start": 8,
            "period_end": 8,
            "note": "周四最后一节行政",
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
            "type": "class_unavailable",
            "class": "九年级6班",
            "day": 2,
            "period_start": 7,
            "period_end": 8,
            "note": "周二最后两节家长会彩排",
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
            "type": "teacher_max_per_day",
            "teacher": "黄蓉",
            "value": 6,
            "note": "道法历史兼课每天最多6节",
        },
        {
            "type": "teachers_mutex",
            "teachers": list(IT_MUTEX_TEACHERS),
            "courses": all_course_labels("信息技术"),
            "note": "机房一间，何伟钱信上信息技术不能同格",
        },
        {
            "type": "teachers_mutex",
            "teachers": list(LAB_VS_ART_TEACHERS),
            "courses": all_course_labels("信息技术") + all_course_labels("美术"),
            "note": "何伟信息技术不得与刘洋美术同格；劳动课不在此 scope",
        },
        {
            "type": "teachers_same_slot",
            "teachers": list(SAME_SLOT_TEACHERS),
            "classes": grade_class_names(SAME_SLOT_GRADE),
            "courses": [
                course_label("音乐", SAME_SLOT_GRADE),
                course_label("美术", SAME_SLOT_GRADE),
            ],
            "note": "只锁七年级音美同堂",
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
        cons.append({
            "type": "course_unavailable",
            "course": course_label("音乐", g),
            "day": 5,
            "period_start": 5,
            "period_end": 8,
            "note": "音乐周五下午不排",
        })
    for cl in CLASSES:
        g = cl["grade"]
        for sub in BLOCK_COURSES:
            if sub not in grade_courses(g):
                continue
            cons.append({
                "type": "plan_block",
                "class": cl["name"],
                "course": course_label(sub, g),
                "value": 2,
                "min_blocks": 1,
                "note": f"{sub}实验两连堂",
            })
            cons.append({
                "type": "plan_day_bound",
                "class": cl["name"],
                "course": course_label(sub, g),
                "max": 2,
                "note": f"{sub}连堂日可两节，每天至多2",
            })
    return cons


def all_gold_constraints() -> list[dict]:
    return gold_homeroom() + gold_core_subjects() + gold_side_max() + gold_ops()


def assert_realistic_timetable(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    """组合规则全部落到课表上。constraints 参数仅为签名对齐，语义以课表为准。"""
    del constraints
    zhang, wang = _tid(ids, "张建国"), _tid(ids, "王志强")
    he, qian, liu = _tid(ids, "何伟"), _tid(ids, "钱信"), _tid(ids, "刘洋")
    chen, rong, lina = _tid(ids, "陈静"), _tid(ids, "黄蓉"), _tid(ids, "李娜")
    c72 = _cid(ids, "七年级2班")
    c96 = _cid(ids, "九年级6班")
    g7_ids = {_cid(ids, n) for n in grade_class_names(SAME_SLOT_GRADE)}
    it_ids = {_kid(ids, course_label("信息技术", g)) for g in GRADES}
    art_ids = {_kid(ids, course_label("美术", g)) for g in GRADES}
    music_ids = {_kid(ids, course_label("音乐", g)) for g in GRADES}

    pe_day: dict[str, dict[int, int]] = {n: defaultdict(int) for n in PE_TEACHERS}
    lina_day: dict[int, int] = defaultdict(int)
    rong_day: dict[int, int] = defaultdict(int)
    he_it: set[tuple[int, int]] = set()
    qian_it: set[tuple[int, int]] = set()
    liu_art: set[tuple[int, int]] = set()
    chen_g7: set[tuple[int, int]] = set()
    liu_g7: set[tuple[int, int]] = set()
    lina_subjects: set[str] = set()

    for e in tt:
        d, p = int(e["day"]), int(e["period"])
        tid, cid, kid = e["teacher_id"], e["class_id"], e["course_id"]
        if tid == zhang and d == 3:
            assert p <= 4, f"张建国周三下午仍有课: 第{p}节"
        if tid == wang and d == 5:
            assert p <= 4, f"王志强周五下午仍有课: 第{p}节"
        if tid == rong and d == 4:
            assert p != 8, "黄蓉周四第8节仍有课"
        if cid == c72 and d == 4:
            assert p >= 5, f"七年级2班周四上午仍有课: 第{p}节"
        if cid == c96 and d == 2:
            assert p <= 6, f"九年级6班周二末两节仍有课: 第{p}节"
        if tid == he and kid in it_ids:
            he_it.add((d, p))
        if tid == qian and kid in it_ids:
            qian_it.add((d, p))
        if tid == liu and kid in art_ids:
            liu_art.add((d, p))
        if cid in g7_ids:
            if tid == chen:
                chen_g7.add((d, p))
            if tid == liu:
                liu_g7.add((d, p))
        if tid == lina:
            lina_day[d] += 1
            lina_subjects.add(_short_name(ids, kid))
        if tid == rong:
            rong_day[d] += 1
        for n in PE_TEACHERS:
            if tid == _tid(ids, n):
                pe_day[n][d] += 1
        if kid in music_ids and d == 5:
            assert p <= 4, f"音乐出现在周五下午: {e}"

    assert not (he_it & liu_art), f"何伟信息技术与刘洋美术同格: {he_it & liu_art}"
    assert not (he_it & qian_it), f"机房撞课 何伟/钱信: {he_it & qian_it}"
    assert chen_g7 == liu_g7, (
        f"七年级陈静/刘洋同堂不一致: 陈={chen_g7} 刘={liu_g7}")
    assert len(chen_g7) == len(g7_ids), (
        f"七年级同堂占用格数应为 {len(g7_ids)}，实际 {len(chen_g7)}")
    for n in PE_TEACHERS:
        for d, cnt in pe_day[n].items():
            assert cnt <= 5, f"{n} 周{d} 排了 {cnt} 节，应 ≤5"
    for d, cnt in lina_day.items():
        assert cnt <= 6, f"李娜周{d} 排了 {cnt} 节，应 ≤6"
    for d, cnt in rong_day.items():
        assert cnt <= 6, f"黄蓉周{d} 排了 {cnt} 节，应 ≤6"
    assert DUAL_SUBJECT_TEACHERS["李娜"] <= lina_subjects, (
        f"李娜应兼语+英，实际只教到 {lina_subjects}")

    for name, subjects in DUAL_SUBJECT_TEACHERS.items():
        tid = _tid(ids, name)
        got = {_short_name(ids, e["course_id"]) for e in tt if e["teacher_id"] == tid}
        assert subjects <= got, f"{name} 应兼 {set(subjects)}，实际 {got}"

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
            assert all(len(v) <= 2 for v in days.values()), (
                f"{cl['name']} {sub} 某天超过2节: {days}")
            assert sum(len(v) for v in days.values()) == WEEKLY[sub]


def gold_mutex_teachers() -> list[set[str]]:
    return [set(c["teachers"]) for c in all_gold_constraints() if c["type"] == "teachers_mutex"]


@dataclass(frozen=True)
class RealisticTurn:
    id: str
    message: str
    mock_llm: dict[str, Any]
    expect_types: frozenset[str]
    expect_actions: frozenset[str] = frozenset()
    vague: bool = False


def _draft_teacher_names(c: dict) -> set[str]:
    names = c.get("teachers") or c.get("teacher_names") or []
    return {str(x) for x in names} if isinstance(names, list) else set()


def assert_no_pe_capacity_mutex(constraints: list[dict], *, where: str) -> None:
    """体育老师两两互斥 = 操场 K=1，不能拿来顶「同时最多三班」。"""
    pe = set(ALL_PE_TEACHERS)
    for c in constraints:
        if c.get("type") != "teachers_mutex":
            continue
        hit = _draft_teacher_names(c) & pe
        assert len(hit) <= 1, f"{where}: 不得用体育老师互斥冒充操场容量: {c}"


def assert_ask_draft(turn: RealisticTurn, draft: dict) -> None:
    assert draft.get("questions"), f"{turn.id}: 应追问；草案={draft}"
    cons = list(draft.get("constraints") or [])
    assert not cons, f"{turn.id}: 拼不出来不应产出约束: {cons}"
    assert_no_pe_capacity_mutex(cons, where=turn.id)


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
            "主任说了：体育不能再每周两节那种应付法，至少要占一周总课时的一成。"
            "一周总课时用排课设置里的天数乘每天节数，四舍五入成整数周课时，"
            "每个班已经有的体育授课计划都改成这个数。"
            "本轮只改体育计划，不要加任何约束，也不要改别的课，更不要发明百分比约束类型。"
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
            "开学典礼：每个班已经有的班会课都钉死在周一第1节，升旗占用同一节，"
            "不要另开升旗课，也不要改授课计划。班会后那节（第2节）体育本来就不排头两节，"
            "本轮只处理班会固定，不要根据授课计划自行加其他约束。"
        ),
        mock_llm=_ok("各班班会固定周一第1节", gold_homeroom()),
        expect_types=frozenset({"plan_fixed"}),
    ),
    RealisticTurn(
        id="core_subjects",
        message=(
            "主科这块麻烦：每个班的语文必须每天都有；一周六节，同一天如果排两节，"
            "中间必须隔开，不许连着上。每个班的数学和英语必须每天恰好一节。"
            "周课时已经在授课计划里，不要改计划，也不要处理班会或其他科目。"
        ),
        mock_llm=_ok("语文每天都有且不连排；数学英语每天一节", gold_core_subjects()),
        expect_types=frozenset({"plan_day_bound", "plan_isolated"}),
    ),
    RealisticTurn(
        id="side_max",
        message=(
            "副科别挤：每个班的道德与法治、历史、地理、生物、体育、劳动，"
            "都是「同一门课」每天至多一节（不是这几门加起来每天一节）。"
            "没有地理/生物的九年级就跳过这两门。物理化学要连堂，不要给它们加每天至多一节。"
            "本轮只加这些每天上限，不要重复主科和班会。"
        ),
        mock_llm=_ok("副科每天至多一节", gold_side_max()),
        expect_types=frozenset({"plan_day_bound"}),
    ),
    RealisticTurn(
        id="ops_and_labs",
        message=(
            "教务处通知，一条别漏。"
            "数学张建国周三下午教研不排课；英语王志强周五下午备课不排课；"
            "黄蓉周四第8节去行政楼开会不排课，她兼七年级道法和历史，每天最多6节。"
            "七年级2班周四上午第1到第4节去区里比赛，那半天不要排任何课；"
            "九年级6班周二第7、8节家长会彩排，那两节空着。"
            "每个班体育按已经改过的周课时必须排满，而且不要排在每天第1、2节。"
            "音乐全年级周五下午都不排；信息技术周五下午也不排。"
            "七年级音乐陈静跟七年级美术刘洋必须同一时间上课，占用格子一模一样；"
            "八、九年级音美不要锁同堂，全校对齐做不到也没让你做。"
            "机房只有一间：何伟和钱信上信息技术不能同一节；"
            "何伟上信息技术时也别跟刘洋的美术撞（机房和美术室），"
            "何伟上劳动课可以跟美术同时，不要把何伟全部课都跟刘洋互斥。"
            "赵敏、高峰每天最多上5节（别动王体李体周体）。"
            "李娜既教八年级1班英语又教九年级6班语文，每天最多6节。"
            "八、九年级每个班物理每周一次两连堂实验，连堂那天可以两节，但每天至多2节；"
            "九年级每个班化学同样：一次两连堂，每天至多2节。"
            "不要给体育老师加互斥，操场同时几班的事下轮再说。"
        ),
        mock_llm=_ok(
            "教研/空档/禁时段/七年级音美同堂/机房K=1/连堂+每天至多2/兼课日上限",
            gold_ops(),
        ),
        expect_types=frozenset({
            "teacher_unavailable", "class_unavailable", "course_unavailable",
            "teacher_max_per_day", "teachers_mutex", "teachers_same_slot",
            "plan_block", "plan_day_bound",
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

ASK_TURNS: list[RealisticTurn] = [
    RealisticTurn(
        id="playground_cap",
        message=(
            "操场同时最多三个班上体育。赵敏、高峰、王体、李体、周体五个人都带体育，"
            "一块操场挤不下五班，三班封顶。不要把他们两两互斥成同时只准一班。"
        ),
        mock_llm={
            "understood": False,
            "summary": "操场同时最多3班是一组人同时K≥2，现有积木拼不出来",
            "constraints": [],
            "questions": [
                "互斥只能做到同一节至多1班。场地同时3班且体育老师多于3人没有积木。"
                "请改成同时只准1班（点名互斥哪些老师），或接受按老师人数为上限。",
            ],
        },
        expect_types=frozenset(),
        vague=True,
    ),
    RealisticTurn(
        id="combined_class",
        message=(
            "七年级1班、2班、3班的体育经常是赵敏和高峰两个人给三个班一起上，"
            "同一节课三个班都在操场。按合班那样排。"
        ),
        mock_llm={
            "understood": False,
            "summary": "两师三班合班课本期没有事件模型",
            "constraints": [],
            "questions": [
                "SameSlot只能让两位老师各带各班占用格相同，不能让一个老师同一格出现在两个班。"
                "请改成三个班各有自己的体育老师，或说明哪两个班合、第三班这节改上什么。",
            ],
        },
        expect_types=frozenset(),
        vague=True,
    ),
    RealisticTurn(
        id="core_morning_sum",
        message=(
            "每个班上午语文、数学、英语加起来至多三节，三门合计不是各门自己的上限。"
        ),
        mock_llm={
            "understood": False,
            "summary": "多门课合计上限拼不出来",
            "constraints": [],
            "questions": [
                "每天节数只能按一门课限制。请改成各门自己的上限，或硬性禁止某些课排上午。",
            ],
        },
        expect_types=frozenset(),
        vague=True,
    ),
]
