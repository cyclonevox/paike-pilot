"""古怪需求 → 原语拆解场景套件（ACCEPTANCE L3）。

不用既有 CHAT_MESSAGE /「周五下午不排」素材。每条场景含：
自然语言、mock 金标 JSON、期望类型集合、排课后语义断言。
语义断言只读课表行，禁止 import app.scheduler。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Callable


SemanticsFn = Callable[[list[dict], list[dict], dict], None]


@dataclass(frozen=True)
class WeirdScenario:
    id: str
    message: str
    mock_llm: dict[str, Any]
    expect_types: frozenset[str]
    assert_semantics: SemanticsFn | None = None  # None = 不排课（追问场景）
    require_full_place: bool = True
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
