"""古怪需求 → 原语拆解场景套件（ACCEPTANCE L3）。

不用既有 CHAT_MESSAGE /「周五下午不排」素材。每条场景含：
自然语言、mock 金标 JSON、期望类型集合、排课后语义断言。
语义断言只读课表行，禁止 import app.scheduler。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Callable

from harness.fixtures import CLASSES

SemanticsFn = Callable[[list[dict], list[dict], dict], None]


@dataclass(frozen=True)
class WeirdScenario:
    id: str
    message: str
    mock_llm: dict[str, Any]
    expect_types: frozenset[str]
    assert_semantics: SemanticsFn | None = None  # None = 不排课（追问场景）
    require_full_place: bool = True
    expect_actions: frozenset[str] = frozenset()
    # live：允许模型多拆等价约束；类型须覆盖 expect_types
    vague: bool = False


def _tid(ids: dict, name: str) -> int:
    return ids["teachers"][name]


def _cid(ids: dict, name: str) -> int:
    return ids["classes"][name]


def _kid(ids: dict, name: str) -> int:
    return ids["courses"][name]


def _assert_mutex_plus_cap(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    chen, liu = _tid(ids, "陈静"), _tid(ids, "刘洋")
    busy: dict[int, set] = defaultdict(set)
    day_cnt: Counter = Counter()
    for e in tt:
        busy[e["teacher_id"]].add((e["day"], e["period"]))
        if e["teacher_id"] == chen:
            day_cnt[e["day"]] += 1
    assert not (busy[chen] & busy[liu]), "陈静与刘洋不得同格（互斥）"
    for d, n in day_cnt.items():
        assert n <= 1, f"陈静周{d} 排了 {n} 节，应 ≤1"


def _assert_sport_ends_and_pin(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    sport = _kid(ids, "体育")
    c1 = _cid(ids, "三年级1班")
    for e in tt:
        if e["course_id"] == sport:
            assert e["period"] not in (1, 8), f"体育出现在第{e['period']}节（应禁 1/8）"
    pinned = [
        e for e in tt
        if e["class_id"] == c1 and e["course_id"] == sport
        and e["day"] == 3 and e["period"] == 5
    ]
    assert len(pinned) == 1, "三年级1班体育应钉在周三第5节"


def _assert_outing_and_essay(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    c3 = _cid(ids, "三年级3班")
    yuwen = _kid(ids, "语文")
    for e in tt:
        if e["class_id"] == c3 and e["day"] == 1:
            assert e["period"] > 4, f"3班周一上午仍有课: 第{e['period']}节"
        if e["course_id"] == yuwen and e["day"] == 5:
            assert e["period"] < 5, f"语文周五出现在下午第{e['period']}节"


def _assert_same_slot_with_block(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    chen, liu = _tid(ids, "陈静"), _tid(ids, "刘洋")
    busy = {
        chen: {(e["day"], e["period"]) for e in tt if e["teacher_id"] == chen},
        liu: {(e["day"], e["period"]) for e in tt if e["teacher_id"] == liu},
    }
    assert busy[chen] == busy[liu], f"同堂占用不一致: 陈={busy[chen]} 刘={busy[liu]}"
    for d, p in busy[chen]:
        assert not (d == 2 and 1 <= p <= 4), f"陈静周二上午仍有课: 第{p}节"


def _assert_triple_squeeze(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    wang = _tid(ids, "王志强")
    c2 = _cid(ids, "三年级2班")
    art = _kid(ids, "美术")
    wang_day = Counter(e["day"] for e in tt if e["teacher_id"] == wang)
    for d, n in wang_day.items():
        assert n <= 3, f"王志强周{d} 排了 {n} 节，应 ≤3"
    for e in tt:
        if e["class_id"] == c2 and e["day"] == 2:
            assert e["period"] not in (1, 2), "2班周二第1-2节应为空（班会）"
        if e["course_id"] == art:
            assert e["day"] != 3, "美术不应出现在周三"


def _entries(tt: list[dict], ids: dict, class_name: str, course: str) -> list[dict]:
    cid, kid = _cid(ids, class_name), _kid(ids, course)
    return [e for e in tt if e["class_id"] == cid and e["course_id"] == kid]


def _assert_math_exact_daily(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    for cl in CLASSES:
        rows = _entries(tt, ids, cl["name"], "数学")
        days = {e["day"] for e in rows}
        assert days == {1, 2, 3, 4, 5}, f"{cl['name']} 数学未每天一节: {days}"
        assert all(sum(1 for e in rows if e["day"] == d) == 1 for d in days)


def _assert_pe_max_one(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    for cl in CLASSES:
        rows = _entries(tt, ids, cl["name"], "体育")
        by_day: dict[int, int] = defaultdict(int)
        for e in rows:
            by_day[e["day"]] += 1
        assert all(n <= 1 for n in by_day.values()), f"{cl['name']} 体育同日多节: {by_day}"


def _assert_chinese_isolated(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    for cl in CLASSES:
        rows = _entries(tt, ids, cl["name"], "语文")
        by_day: dict[int, list[int]] = defaultdict(list)
        for e in rows:
            by_day[e["day"]].append(e["period"])
        for d, ps in by_day.items():
            ps.sort()
            for a, b in zip(ps, ps[1:]):
                assert b - a > 1, f"{cl['name']} 语文周{d} 相邻: {ps}"


def _assert_math_block_c1(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    rows = _entries(tt, ids, "三年级1班", "数学")
    by_day: dict[int, list[int]] = defaultdict(list)
    for e in rows:
        by_day[e["day"]].append(e["period"])
    blocked = any(
        any(p + 1 in set(ps) for p in ps) for ps in by_day.values())
    assert blocked, f"1班数学没有两连堂: {dict(by_day)}"


def _assert_core_not_last(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    core = {_kid(ids, n) for n in ("语文", "数学", "英语")}
    for e in tt:
        if e["course_id"] in core:
            assert e["period"] != 8, f"主科出现在第8节: {e}"


def _assert_math_no_afternoon(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    math = _kid(ids, "数学")
    for e in tt:
        if e["course_id"] == math:
            assert e["period"] <= 4, f"数学出现在下午第{e['period']}节"


def _assert_grade_flag(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    for cl in CLASSES:
        cid = _cid(ids, cl["name"])
        assert all(not (e["class_id"] == cid and e["day"] == 3 and e["period"] == 1)
                   for e in tt), f"{cl['name']} 周三第1节仍有课"


def _assert_mutex_morning_only(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    chen, liu = _tid(ids, "陈静"), _tid(ids, "刘洋")
    morning = {(e["day"], e["period"]) for e in tt
               if e["teacher_id"] == chen and e["period"] <= 4}
    other = {(e["day"], e["period"]) for e in tt
             if e["teacher_id"] == liu and e["period"] <= 4}
    assert not (morning & other), f"陈静刘洋上午同格: {morning & other}"


def _assert_late_monday(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    zhang = _tid(ids, "张建国")
    for e in tt:
        if e["teacher_id"] == zhang and e["day"] == 1:
            assert e["period"] != 1, "张建国周一第1节仍有课"


def _assert_pe_block_no_monday(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    pe = _kid(ids, "体育")
    for e in tt:
        if e["course_id"] == pe:
            assert e["day"] != 1, f"体育出现在周一第{e['period']}节"
    rows = _entries(tt, ids, "三年级1班", "体育")
    by_day: dict[int, list[int]] = defaultdict(list)
    for e in rows:
        by_day[e["day"]].append(e["period"])
    blocked = any(any(p + 1 in set(ps) for p in ps) for ps in by_day.values())
    assert blocked, f"1班体育没有两连堂: {dict(by_day)}"


def _assert_exam_no_arts(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    arts = {_kid(ids, n) for n in ("音乐", "美术")}
    for e in tt:
        if e["course_id"] in arts:
            assert e["day"] != 3, "音美出现在周三"


def _assert_listen_isolated(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    rows = _entries(tt, ids, "三年级1班", "语文")
    assert any(e["day"] == 4 and e["period"] == 3 for e in rows), "听课格未钉死"
    by_day: dict[int, list[int]] = defaultdict(list)
    for e in rows:
        by_day[e["day"]].append(e["period"])
    for d, ps in by_day.items():
        ps.sort()
        for a, b in zip(ps, ps[1:]):
            assert b - a > 1, f"1班语文周{d} 相邻: {ps}"


def _assert_math_morning_cap(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    rows = _entries(tt, ids, "三年级1班", "数学")
    by_day: dict[int, int] = defaultdict(int)
    for e in rows:
        if e["period"] <= 4:
            by_day[e["day"]] += 1
    assert all(n <= 2 for n in by_day.values()), f"1班数学上午超过2节: {dict(by_day)}"


def _assert_staff_friday_pm(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    for e in tt:
        assert not (e["day"] == 5 and e["period"] >= 5), f"周五下午仍有课: {e}"


def _assert_pe_not_p5(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    pe = _kid(ids, "体育")
    for e in tt:
        if e["course_id"] == pe:
            assert e["period"] != 5, "体育出现在第5节"


def _assert_fix_then_no_pe(tt: list[dict], constraints: list[dict], ids: dict) -> None:
    del constraints
    yuwen = _entries(tt, ids, "三年级1班", "语文")
    assert any(e["day"] == 1 and e["period"] == 1 for e in yuwen)
    pe = _kid(ids, "体育")
    c1 = _cid(ids, "三年级1班")
    for e in tt:
        if e["class_id"] == c1 and e["course_id"] == pe and e["day"] == 1:
            assert e["period"] != 2, "1班周一第2节仍有体育"


def _assert_pe_weekly_n(n: int) -> SemanticsFn:
    def _check(tt: list[dict], constraints: list[dict], ids: dict) -> None:
        del constraints
        pe = _kid(ids, "体育")
        for cl in CLASSES:
            got = sum(1 for e in tt
                      if e["class_id"] == _cid(ids, cl["name"]) and e["course_id"] == pe)
            assert got == n, f"{cl['name']} 体育应 {n} 节，实际 {got}"
    return _check


def _assert_math_weekly_n(n: int) -> SemanticsFn:
    def _check(tt: list[dict], constraints: list[dict], ids: dict) -> None:
        del constraints
        math = _kid(ids, "数学")
        for cl in CLASSES:
            got = sum(1 for e in tt
                      if e["class_id"] == _cid(ids, cl["name"]) and e["course_id"] == math)
            assert got == n, f"{cl['name']} 数学应 {n} 节，实际 {got}"
    return _check


def _ok(summary: str, constraints: list[dict] | None = None,
        actions: list[dict] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "understood": True,
        "summary": summary,
        "questions": [],
        "constraints": constraints or [],
    }
    if actions:
        body["actions"] = actions
    return body


def _per_class(ctype: str, course: str, **extra: Any) -> list[dict]:
    return [
        {"type": ctype, "class": cl["name"], "course": f"三年级·{course}", **extra}
        for cl in CLASSES
    ]


def _upsert_course_weekly(course: str, teacher: str, n: int) -> list[dict]:
    return [
        {
            "tool": "upsert_plan",
            "args": {
                "class": cl["name"],
                "course": f"三年级·{course}",
                "teacher": teacher,
                "weekly_count": n,
            },
        }
        for cl in CLASSES
    ]


SCENARIOS: list[WeirdScenario] = [
    WeirdScenario(
        id="mutex_plus_cap",
        message=(
            "音乐陈静和美术刘洋永远别排在同一节——专用教室得轮流用。"
            "另外陈静每天顶多上一节，别累着。"
        ),
        mock_llm={
            "understood": True,
            "summary": "陈静与刘洋互斥；陈静每天最多1节",
            "questions": [],
            "constraints": [
                {
                    "type": "teachers_mutex",
                    "teachers": ["陈静", "刘洋"],
                    "note": "专用教室轮流",
                },
                {
                    "type": "teacher_max_per_day",
                    "teacher": "陈静",
                    "value": 1,
                    "note": "每天最多1节",
                },
            ],
        },
        expect_types=frozenset({"teachers_mutex", "teacher_max_per_day"}),
        assert_semantics=_assert_mutex_plus_cap,
    ),
    WeirdScenario(
        id="sport_ends_and_pin",
        message=(
            "全校体育课禁止排在每天第1节和第8节（两头别上体育）。"
            "但是三年级1班的体育必须钉死在周三第5节。"
        ),
        mock_llm={
            "understood": True,
            "summary": "体育禁第1/第8节；三年级1班体育固定周三第5节",
            "questions": [],
            "constraints": [
                {
                    "type": "course_unavailable",
                    "course": "三年级·体育",
                    "day": None,
                    "period_start": 1,
                    "period_end": 1,
                    "note": "禁第1节",
                },
                {
                    "type": "course_unavailable",
                    "course": "三年级·体育",
                    "day": None,
                    "period_start": 8,
                    "period_end": 8,
                    "note": "禁第8节",
                },
                {
                    "type": "plan_fixed",
                    "class": "三年级1班",
                    "course": "三年级·体育",
                    "day": 3,
                    "period_start": 5,
                    "period_end": 5,
                    "note": "钉死周三第5节",
                },
            ],
        },
        expect_types=frozenset({"course_unavailable", "plan_fixed"}),
        assert_semantics=_assert_sport_ends_and_pin,
    ),
    WeirdScenario(
        id="outing_and_essay",
        message=(
            "三年级3班周一上午去秋游，第1到第4节别排任何课。"
            "另外全校语文周五下午都不要排——要给写作文留空。"
        ),
        mock_llm={
            "understood": True,
            "summary": "3班周一上午不可用；语文周五下午不可用",
            "questions": [],
            "constraints": [
                {
                    "type": "class_unavailable",
                    "class": "三年级3班",
                    "day": 1,
                    "period_start": 1,
                    "period_end": 4,
                    "note": "秋游上午",
                },
                {
                    "type": "course_unavailable",
                    "course": "三年级·语文",
                    "day": 5,
                    "period_start": 5,
                    "period_end": 8,
                    "note": "周五下午作文空档",
                },
            ],
        },
        expect_types=frozenset({"class_unavailable", "course_unavailable"}),
        assert_semantics=_assert_outing_and_essay,
    ),
    WeirdScenario(
        id="same_slot_with_block",
        message=(
            "陈静和刘洋必须同堂——美术音乐合班排练，俩人占用的格子得一模一样。"
            "但陈静周二上午（第1到第4节）不能排，她要去教研。"
        ),
        mock_llm={
            "understood": True,
            "summary": "陈静刘洋同堂；陈静周二上午不可用",
            "questions": [],
            "constraints": [
                {
                    "type": "teachers_same_slot",
                    "teachers": ["陈静", "刘洋"],
                    "note": "合班排练",
                },
                {
                    "type": "teacher_unavailable",
                    "teacher": "陈静",
                    "day": 2,
                    "period_start": 1,
                    "period_end": 4,
                    "note": "周二上午教研",
                },
            ],
        },
        expect_types=frozenset({"teachers_same_slot", "teacher_unavailable"}),
        assert_semantics=_assert_same_slot_with_block,
    ),
    WeirdScenario(
        id="triple_squeeze",
        message=(
            "英语王志强每天最多上3节；"
            "三年级2班周二第1到第2节开班会不能排课；"
            "美术课全校周三整天都别排。"
        ),
        mock_llm={
            "understood": True,
            "summary": "王志强日上限3；2班周二1-2班会；美术周三禁用",
            "questions": [],
            "constraints": [
                {
                    "type": "teacher_max_per_day",
                    "teacher": "王志强",
                    "value": 3,
                    "note": "每天最多3节",
                },
                {
                    "type": "class_unavailable",
                    "class": "三年级2班",
                    "day": 2,
                    "period_start": 1,
                    "period_end": 2,
                    "note": "班会",
                },
                {
                    "type": "course_unavailable",
                    "course": "三年级·美术",
                    "day": 3,
                    "period_start": 1,
                    "period_end": 8,
                    "note": "周三禁美术",
                },
            ],
        },
        expect_types=frozenset({
            "teacher_max_per_day", "class_unavailable", "course_unavailable",
        }),
        assert_semantics=_assert_triple_squeeze,
    ),
    WeirdScenario(
        id="math_exact_daily",
        message="每个班的数学必须每天恰好一节。周课时已经对得上，不要改计划。",
        mock_llm=_ok("数学每天恰好一节", _per_class(
            "plan_day_bound", "数学", min=1, max=1, note="每天恰好一节")),
        expect_types=frozenset({"plan_day_bound"}),
        assert_semantics=_assert_math_exact_daily,
    ),
    WeirdScenario(
        id="pe_spread_max1",
        message="每个班体育每天至多一节，别挤在同一天。",
        mock_llm=_ok("体育每天至多一节", _per_class(
            "plan_day_bound", "体育", max=1, note="每天至多一节")),
        expect_types=frozenset({"plan_day_bound"}),
        assert_semantics=_assert_pe_max_one,
    ),
    WeirdScenario(
        id="chinese_isolated",
        message="每个班语文不要连着上，同一天两节得隔开。",
        mock_llm=_ok("语文禁连排", _per_class(
            "plan_isolated", "语文", note="不要连排")),
        expect_types=frozenset({"plan_isolated"}),
        assert_semantics=_assert_chinese_isolated,
    ),
    WeirdScenario(
        id="math_block_c1",
        message="三年级1班数学每周要有一次两连堂实验练习，其余仍排单节。",
        mock_llm=_ok("1班数学两连堂", [{
            "type": "plan_block", "class": "三年级1班", "course": "三年级·数学",
            "value": 2, "min_blocks": 1, "note": "两连堂",
        }]),
        expect_types=frozenset({"plan_block"}),
        assert_semantics=_assert_math_block_c1,
    ),
    WeirdScenario(
        id="core_not_last",
        message="语文、数学、英语都不要排在每天第8节，最后一节留给副科。",
        mock_llm=_ok("主科禁第8节", [
            {
                "type": "course_unavailable", "course": f"三年级·{n}",
                "day": None, "period_start": 8, "period_end": 8, "note": "禁第8节",
            }
            for n in ("语文", "数学", "英语")
        ]),
        expect_types=frozenset({"course_unavailable"}),
        assert_semantics=_assert_core_not_last,
    ),
    WeirdScenario(
        id="math_morning_only",
        message="数学硬性只排上午，下午一节都不要。",
        mock_llm=_ok("数学禁下午", [{
            "type": "course_unavailable", "course": "三年级·数学",
            "day": None, "period_start": 5, "period_end": 8, "note": "禁下午",
        }]),
        expect_types=frozenset({"course_unavailable"}),
        assert_semantics=_assert_math_no_afternoon,
    ),
    WeirdScenario(
        id="grade_flag_slot",
        message="全校周三第1节升旗，三个班那一节都空着，不要另开升旗课。",
        mock_llm=_ok("周三第1节全校空", [
            {
                "type": "class_unavailable", "class": cl["name"],
                "day": 3, "period_start": 1, "period_end": 1, "note": "升旗",
            }
            for cl in CLASSES
        ]),
        expect_types=frozenset({"class_unavailable"}),
        assert_semantics=_assert_grade_flag,
    ),
    WeirdScenario(
        id="mutex_morning_only",
        message="音乐陈静和美术刘洋上午不能同时上课，下午可以叠。",
        mock_llm=_ok("陈静刘洋上午互斥", [{
            "type": "teachers_mutex", "teachers": ["陈静", "刘洋"],
            "day": None, "period_start": 1, "period_end": 4, "note": "上午互斥",
        }]),
        expect_types=frozenset({"teachers_mutex"}),
        assert_semantics=_assert_mutex_morning_only,
    ),
    WeirdScenario(
        id="late_monday",
        message="张建国周一第1节到校晚，那节不排课。",
        mock_llm=_ok("张建国周一第1节不可用", [{
            "type": "teacher_unavailable", "teacher": "张建国",
            "day": 1, "period_start": 1, "period_end": 1, "note": "迟到",
        }]),
        expect_types=frozenset({"teacher_unavailable"}),
        assert_semantics=_assert_late_monday,
    ),
    WeirdScenario(
        id="pe_block_no_monday",
        message=(
            "三年级1班体育这两节改成一次两连堂；"
            "另外全校体育周一都不要排。"
        ),
        mock_llm=_ok("1班体育连堂且周一禁体育", [
            {
                "type": "plan_block", "class": "三年级1班", "course": "三年级·体育",
                "value": 2, "min_blocks": 1, "note": "两连堂",
            },
            {
                "type": "course_unavailable", "course": "三年级·体育",
                "day": 1, "period_start": 1, "period_end": 8, "note": "周一禁体育",
            },
        ]),
        expect_types=frozenset({"plan_block", "course_unavailable"}),
        assert_semantics=_assert_pe_block_no_monday,
    ),
    WeirdScenario(
        id="exam_no_arts",
        message="周三全天考试，音乐美术都不要排。",
        mock_llm=_ok("周三禁音美", [
            {
                "type": "course_unavailable", "course": f"三年级·{n}",
                "day": 3, "period_start": 1, "period_end": 8, "note": "考试周停副科",
            }
            for n in ("音乐", "美术")
        ]),
        expect_types=frozenset({"course_unavailable"}),
        assert_semantics=_assert_exam_no_arts,
    ),
    WeirdScenario(
        id="listen_and_isolate",
        message=(
            "教研员周四第3节来听三年级1班语文，那节钉死；"
            "这班语文还是不要连着上。"
        ),
        mock_llm=_ok("听课钉格且语文禁连排", [
            {
                "type": "plan_fixed", "class": "三年级1班", "course": "三年级·语文",
                "day": 4, "period_start": 3, "period_end": 3, "note": "听课",
            },
            {
                "type": "plan_isolated", "class": "三年级1班", "course": "三年级·语文",
                "note": "不要连排",
            },
        ]),
        expect_types=frozenset({"plan_fixed", "plan_isolated"}),
        assert_semantics=_assert_listen_isolated,
    ),
    WeirdScenario(
        id="math_morning_cap",
        message="三年级1班数学上午至多两节。",
        mock_llm=_ok("1班数学上午至多2节", [{
            "type": "plan_day_bound", "class": "三年级1班", "course": "三年级·数学",
            "max": 2, "period_start": 1, "period_end": 4, "note": "上午至多2",
        }]),
        expect_types=frozenset({"plan_day_bound"}),
        assert_semantics=_assert_math_morning_cap,
    ),
    WeirdScenario(
        id="staff_friday_pm",
        message="周五下午全体教研，三个班第5到第8节都不要排课。",
        mock_llm=_ok("周五下午全校空", [
            {
                "type": "class_unavailable", "class": cl["name"],
                "day": 5, "period_start": 5, "period_end": 8, "note": "全体教研",
            }
            for cl in CLASSES
        ]),
        expect_types=frozenset({"class_unavailable"}),
        assert_semantics=_assert_staff_friday_pm,
    ),
    WeirdScenario(
        id="pe_not_p5",
        message="体育别排每天第5节，刚午休别上体育。",
        mock_llm=_ok("体育禁第5节", [{
            "type": "course_unavailable", "course": "三年级·体育",
            "day": None, "period_start": 5, "period_end": 5, "note": "禁第5节",
        }]),
        expect_types=frozenset({"course_unavailable"}),
        assert_semantics=_assert_pe_not_p5,
    ),
    WeirdScenario(
        id="fix_then_no_pe_next",
        message=(
            "三年级1班周一第1节当班会，把这班语文钉在那一格；"
            "紧接着第2节不要排体育。"
        ),
        mock_llm=_ok("钉语文再禁邻格体育", [
            {
                "type": "plan_fixed", "class": "三年级1班", "course": "三年级·语文",
                "day": 1, "period_start": 1, "period_end": 1, "note": "当班会",
            },
            {
                "type": "course_unavailable", "course": "三年级·体育",
                "class": "三年级1班",
                "day": 1, "period_start": 2, "period_end": 2, "note": "班会后不排体育",
            },
        ]),
        expect_types=frozenset({"plan_fixed", "course_unavailable"}),
        assert_semantics=_assert_fix_then_no_pe,
    ),
    WeirdScenario(
        id="biweekly_pe_quota",
        message="体育按两周6节算，三个班都改成每周3节。本轮只改计划，不要加约束。",
        mock_llm=_ok("体育周课时改为3", actions=_upsert_course_weekly("体育", "赵敏", 3)),
        expect_types=frozenset(),
        expect_actions=frozenset({"upsert_plan"}),
        assert_semantics=_assert_pe_weekly_n(3),
    ),
    WeirdScenario(
        id="math_percent_two_tenths",
        message=(
            "数学至少要占一周总课时的两成。一周总课时用天数乘每天节数，"
            "四舍五入成整数，三个班数学计划都改成这个数。本轮只改计划。"
        ),
        mock_llm=_ok("数学周课时改为两成", actions=_upsert_course_weekly("数学", "张建国", 8)),
        expect_types=frozenset(),
        expect_actions=frozenset({"upsert_plan"}),
        assert_semantics=_assert_math_weekly_n(8),
    ),
    WeirdScenario(
        id="too_vague",
        message="那个老师下午别排",
        mock_llm={
            "understood": False,
            "summary": "无法确定是哪位老师",
            "constraints": [],
            "questions": ["请问是哪位老师？下午具体是周几的下午？"],
        },
        expect_types=frozenset(),
        assert_semantics=None,
        vague=True,
    ),
    WeirdScenario(
        id="idle_gaps_unsupported",
        message="张建国空堂别太多，课表别拉得太散。",
        mock_llm={
            "understood": False,
            "summary": "空堂/跨度没有对应积木",
            "constraints": [],
            "questions": ["本期不能限制空堂数量。请改成具体哪天哪节不排，或每天最多上几节。"],
        },
        expect_types=frozenset(),
        assert_semantics=None,
        vague=True,
    ),
    WeirdScenario(
        id="sequence_unsupported",
        message="体育上完后面那一节别排数学，学生太累。",
        mock_llm={
            "understood": False,
            "summary": "课与课先后没有对应积木",
            "constraints": [],
            "questions": ["不能写「某课之后禁某课」。请改成禁时段，或把某课钉死在指定节。"],
        },
        expect_types=frozenset(),
        assert_semantics=None,
        vague=True,
    ),
    WeirdScenario(
        id="core_sum_unsupported",
        message="每个班上午语文数学英语加起来至多三节。",
        mock_llm={
            "understood": False,
            "summary": "多门课合计上限拼不出来",
            "constraints": [],
            "questions": ["每天节数只能按「一门课」限制。请改成各门自己的上限，或硬性禁止某些课排上午。"],
        },
        expect_types=frozenset(),
        assert_semantics=None,
        vague=True,
    ),
    WeirdScenario(
        id="group_k_unsupported",
        message="机房只能同时开两间，张建国、王志强、赵敏三个人同一节最多两个在上课。",
        mock_llm={
            "understood": False,
            "summary": "一组人同时最多K个没有积木",
            "constraints": [],
            "questions": ["互斥只能做到同一节至多1人。若只有一间机房，请点名哪些老师两两不能同时上课。"],
        },
        expect_types=frozenset(),
        assert_semantics=None,
        vague=True,
    ),
]


def by_id(sid: str) -> WeirdScenario:
    for s in SCENARIOS:
        if s.id == sid:
            return s
    raise KeyError(sid)


def solvable() -> list[WeirdScenario]:
    return [s for s in SCENARIOS if not s.vague]


def vague_ones() -> list[WeirdScenario]:
    return [s for s in SCENARIOS if s.vague]
