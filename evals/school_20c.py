"""Tier A fixture: 20-class stress & former-refusal smoke school.

Pure ``app.domain`` typed objects (no legacy dict structures).
Scale mirrors the v1 golden realistic school: 20 classes (7/7/6 across grades
7-9), 5 days x 8 periods (4 morning), ~57 teachers, ~693 weekly lessons.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from app.domain import (
    AvailabilityRule,
    CardinalityRule,
    ClassGroup,
    ClassId,
    Course,
    CourseId,
    Event,
    EventId,
    EventSelector,
    PinRule,
    ResourceCapacityRule,
    ResourcePool,
    ResourcePoolId,
    Rule,
    RuleId,
    SequenceRule,
    Settings,
    SlotSelector,
    Teacher,
    TeacherId,
)

SETTINGS_20C = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)

GRADES: tuple[str, ...] = ("七年级", "八年级", "九年级")
GRADE_NUMBER: dict[str, int] = {"七年级": 7, "八年级": 8, "九年级": 9}
GRADE_CLASS_COUNTS: dict[str, int] = {"七年级": 7, "八年级": 7, "九年级": 6}

SUBJECT_CODES: dict[str, str] = {
    "语文": "chinese",
    "数学": "math",
    "英语": "english",
    "道德与法治": "politics",
    "历史": "history",
    "地理": "geography",
    "生物": "biology",
    "物理": "physics",
    "化学": "chemistry",
    "体育": "pe",
    "音乐": "music",
    "美术": "art",
    "信息技术": "it",
    "劳动": "labor",
    "班会": "homeroom",
}

COMMON_WEEKLY: dict[str, int] = {
    "语文": 6,
    "数学": 5,
    "英语": 5,
    "道德与法治": 2,
    "历史": 2,
    "体育": 4,
    "音乐": 1,
    "美术": 1,
    "信息技术": 1,
    "劳动": 1,
    "班会": 1,
}

GRADE_EXTRA_WEEKLY: dict[str, dict[str, int]] = {
    "七年级": {"地理": 2, "生物": 2},
    "八年级": {"地理": 2, "生物": 2, "物理": 3},
    "九年级": {"物理": 3, "化学": 3},
}

# (name, subject note) in a stable order; ids are t_01 .. t_57.
TEACHER_SPECS: tuple[tuple[str, str], ...] = (
    ("周文慧", "语文"),
    ("孙丽", "语文"),
    ("钱诗", "语文"),
    ("韩梅", "语文"),
    ("丁丽", "语文"),
    ("冯敏", "语文"),
    ("陈娟", "语文"),
    ("吴倩", "语文"),
    ("郑雪", "语文"),
    ("李娜", "英语/语文"),
    ("王志强", "英语"),
    ("赵雪", "英语"),
    ("曹芳", "英语"),
    ("刘芳", "英语"),
    ("黄敏", "英语"),
    ("林燕", "英语"),
    ("马悦", "英语"),
    ("宋琪", "英语"),
    ("张建国", "数学"),
    ("马强", "数学"),
    ("徐峰", "数学"),
    ("吴刚", "数学"),
    ("赵刚", "数学"),
    ("钱伟", "数学"),
    ("孙浩", "数学"),
    ("周磊", "数学"),
    ("郑凯", "数学"),
    ("黄蓉", "道德与法治/历史"),
    ("周政", "道德与法治"),
    ("卫法", "道德与法治"),
    ("冯法", "道德与法治"),
    ("陈法", "道德与法治"),
    ("吴芳", "历史"),
    ("钱史", "历史"),
    ("刘史", "历史"),
    ("王史", "历史"),
    ("郑洁", "地理"),
    ("冯地", "地理"),
    ("陈地", "地理"),
    ("林海", "生物"),
    ("陈生", "生物"),
    ("王生", "生物"),
    ("钱进", "物理"),
    ("孙物", "物理"),
    ("周物", "物理"),
    ("孙磊", "化学"),
    ("李化", "化学"),
    ("赵敏", "体育"),
    ("高峰", "体育"),
    ("王体", "体育"),
    ("李体", "体育"),
    ("周体", "体育"),
    ("陈静", "音乐"),
    ("刘洋", "美术"),
    ("何伟", "信息技术/劳动"),
    ("钱信", "信息技术"),
    ("周工", "劳动"),
)

TEACHER_ID_BY_NAME: dict[str, str] = {
    name: f"t_{idx:02d}" for idx, (name, _) in enumerate(TEACHER_SPECS, start=1)
}


def teacher_id(name: str) -> TeacherId:
    """Return the stable domain teacher id for a Chinese teacher name."""
    try:
        return TeacherId(TEACHER_ID_BY_NAME[name])
    except KeyError as exc:
        raise KeyError(f"未知教师: {name}") from exc


def class_id(grade: str, number: int) -> ClassId:
    return ClassId(f"cl_{GRADE_NUMBER[grade]}_{number}")


def class_name(grade: str, number: int) -> str:
    return f"{grade}{number}班"


def course_id(grade: str, subject: str) -> CourseId:
    return CourseId(f"co_{GRADE_NUMBER[grade]}_{SUBJECT_CODES[subject]}")


def grade_subjects(grade: str) -> tuple[str, ...]:
    return tuple(COMMON_WEEKLY) + tuple(GRADE_EXTRA_WEEKLY[grade])


def weekly_count(grade: str, subject: str) -> int:
    if subject in GRADE_EXTRA_WEEKLY[grade]:
        return GRADE_EXTRA_WEEKLY[grade][subject]
    return COMMON_WEEKLY[subject]


@dataclass(frozen=True)
class SchoolFixture:
    """Complete, self-contained school dataset in pure ``app.domain`` types."""

    name: str
    settings: Settings
    teachers: tuple[Teacher, ...]
    classes: tuple[ClassGroup, ...]
    courses: tuple[Course, ...]
    resource_pools: tuple[ResourcePool, ...]
    events: tuple[Event, ...]
    rules: tuple[Rule, ...]

    @property
    def event_ids(self) -> frozenset[str]:
        return frozenset(e.id for e in self.events)

    @property
    def class_ids(self) -> frozenset[str]:
        return frozenset(c.id for c in self.classes)

    @property
    def teacher_ids(self) -> frozenset[str]:
        return frozenset(t.id for t in self.teachers)

    @property
    def course_ids(self) -> frozenset[str]:
        return frozenset(c.id for c in self.courses)

    @property
    def pool_ids(self) -> frozenset[str]:
        return frozenset(p.id for p in self.resource_pools)

    def event_by_id(self, event_id: str) -> Event:
        for event in self.events:
            if event.id == event_id:
                return event
        raise KeyError(f"未知事件: {event_id}")

    def events_for(self, *, teacher_id: str | None = None, class_id: str | None = None) -> tuple[Event, ...]:
        out: list[Event] = []
        for event in self.events:
            if teacher_id is not None and teacher_id not in event.teacher_ids:
                continue
            if class_id is not None and class_id not in event.class_ids:
                continue
            out.append(event)
        return tuple(out)

    def total_weekly_lessons(self) -> int:
        return sum(e.weekly_count * len(e.class_ids) for e in self.events)

    def with_rules(self, *new_rules: Rule, name: str | None = None) -> SchoolFixture:
        existing = {r.id for r in self.rules}
        duplicates = [r.id for r in new_rules if r.id in existing]
        if duplicates:
            raise ValueError(f"规则 id 重复: {duplicates}")
        return replace(
            self,
            name=name or self.name,
            rules=(*self.rules, *new_rules),
        )

    def with_events(self, events: Iterable[Event], *, name: str | None = None) -> SchoolFixture:
        return replace(self, name=name or self.name, events=tuple(events))


def _build_teachers() -> tuple[Teacher, ...]:
    return tuple(
        Teacher(id=teacher_id(name), name=name, note=subject)
        for name, subject in TEACHER_SPECS
    )


def _build_classes() -> tuple[ClassGroup, ...]:
    return tuple(
        ClassGroup(
            id=class_id(grade, number),
            name=class_name(grade, number),
            grade=grade,
        )
        for grade in GRADES
        for number in range(1, GRADE_CLASS_COUNTS[grade] + 1)
    )


def _build_courses() -> tuple[Course, ...]:
    return tuple(
        Course(
            id=course_id(grade, subject),
            name=subject,
            grade=grade,
        )
        for grade in GRADES
        for subject in grade_subjects(grade)
    )


def _build_assignment() -> dict[tuple[str, str], str]:
    """Map (class name, subject) -> teacher name, mirroring v1 golden scale."""
    g7 = [class_name("七年级", n) for n in range(1, 8)]
    g8 = [class_name("八年级", n) for n in range(1, 8)]
    g9 = [class_name("九年级", n) for n in range(1, 7)]
    all_classes = g7 + g8 + g9
    assign: dict[tuple[str, str], str] = {}

    def put(cls_list: Iterable[str], subject: str, teacher: str) -> None:
        for cls in cls_list:
            assign[(cls, subject)] = teacher

    def rr(cls_list: Iterable[str], subject: str, teachers: list[str]) -> None:
        for idx, cls in enumerate(cls_list):
            assign[(cls, subject)] = teachers[idx % len(teachers)]

    # Chinese: 李娜 also teaches 9-6 Chinese (dual-subject teacher).
    put([class_name("九年级", 6)], "语文", "李娜")
    rr(
        [c for c in all_classes if c != class_name("九年级", 6)],
        "语文",
        ["周文慧", "孙丽", "钱诗", "韩梅", "丁丽", "冯敏", "陈娟", "吴倩", "郑雪"],
    )

    # English: 李娜 also teaches 8-1 English.
    put([class_name("八年级", 1)], "英语", "李娜")
    put(g7[:3], "英语", "王志强")
    rr(
        [c for c in all_classes if c not in {class_name("八年级", 1), *g7[:3]}],
        "英语",
        ["赵雪", "曹芳", "刘芳", "黄敏", "林燕", "马悦", "宋琪"],
    )

    put(g7[:3], "数学", "张建国")
    rr(
        [c for c in all_classes if c not in set(g7[:3])],
        "数学",
        ["马强", "徐峰", "吴刚", "赵刚", "钱伟", "孙浩", "周磊", "郑凯"],
    )

    put(g7[:3], "道德与法治", "黄蓉")
    rr(
        [c for c in all_classes if c not in set(g7[:3])],
        "道德与法治",
        ["周政", "卫法", "冯法", "陈法"],
    )
    put(g7[:2], "历史", "黄蓉")
    rr(
        [c for c in all_classes if c not in set(g7[:2])],
        "历史",
        ["吴芳", "钱史", "刘史", "王史"],
    )

    geo_bio = g7 + g8
    rr(geo_bio, "地理", ["郑洁", "冯地", "陈地"])
    rr(geo_bio, "生物", ["林海", "陈生", "王生"])
    rr(g8 + g9, "物理", ["钱进", "孙物", "周物"])
    rr(g9, "化学", ["孙磊", "李化"])

    put(g7[:3], "体育", "赵敏")
    put(g7[3:6], "体育", "高峰")
    put([g7[6], *g8[:4]], "体育", "王体")
    put([*g8[4:], *g9[:2]], "体育", "李体")
    put(g9[2:], "体育", "周体")

    put(all_classes, "音乐", "陈静")
    put(all_classes, "美术", "刘洋")

    he_it = g7 + g8[:3]
    he_labor = g8[3:] + g9
    put(he_it, "信息技术", "何伟")
    put([c for c in all_classes if c not in set(he_it)], "信息技术", "钱信")
    put(he_labor, "劳动", "何伟")
    put([c for c in all_classes if c not in set(he_labor)], "劳动", "周工")

    homeroom_teachers = [name for name, _ in TEACHER_SPECS[: len(all_classes)]]
    for cls, teacher_name in zip(all_classes, homeroom_teachers):
        assign[(cls, "班会")] = teacher_name

    grade_by_class = {
        class_name(grade, number): grade
        for grade in GRADES
        for number in range(1, GRADE_CLASS_COUNTS[grade] + 1)
    }
    missing = [
        (cls, subject)
        for cls in all_classes
        for subject in grade_subjects(grade_by_class[cls])
        if (cls, subject) not in assign
    ]
    if missing:
        raise RuntimeError(f"授课安排缺行: {missing[:8]}")
    return assign


def _build_events() -> tuple[Event, ...]:
    assignment = _build_assignment()
    events: list[Event] = []
    for grade in GRADES:
        for number in range(1, GRADE_CLASS_COUNTS[grade] + 1):
            cls_name = class_name(grade, number)
            cls_id = class_id(grade, number)
            for subject in grade_subjects(grade):
                teacher_name = assignment[(cls_name, subject)]
                demands: dict[ResourcePoolId, int] = {}
                tags: tuple[str, ...] = ()
                if subject == "体育":
                    demands = {ResourcePoolId("playground"): 1}
                    tags = ("pe",)
                elif subject == "信息技术":
                    demands = {ResourcePoolId("computer_room"): 1}
                    tags = ("it",)
                events.append(
                    Event(
                        id=EventId(
                            f"ev_{GRADE_NUMBER[grade]}_{number}_{SUBJECT_CODES[subject]}"
                        ),
                        course_id=course_id(grade, subject),
                        course_name=f"{grade}·{subject}",
                        course_short=subject,
                        grade=grade,
                        class_ids=(cls_id,),
                        teacher_ids=(teacher_id(teacher_name),),
                        weekly_count=weekly_count(grade, subject),
                        resource_demands=demands,
                        tags=tags,
                    )
                )
    return tuple(events)


def _build_baseline_rules() -> tuple[Rule, ...]:
    """Tier-1 translations of the v1 20-class golden constraints (no refusals)."""
    tid = teacher_id
    return (
        PinRule(
            id=RuleId("gold_homeroom_monday_p1"),
            selector=EventSelector(course_shorts=("班会",)),
            day=1,
            period=1,
            hard=True,
            source="manual",
            note="各班班会固定周一第1节",
        ),
        CardinalityRule(
            id=RuleId("gold_chinese_daily_min_1"),
            selector=EventSelector(course_shorts=("语文",)),
            group_by="event",
            window="day",
            min_n=1,
            hard=True,
            source="manual",
            note="语文每天至少一节",
        ),
        SequenceRule(
            id=RuleId("gold_chinese_isolated"),
            mode="isolated",
            selector=EventSelector(course_shorts=("语文",)),
            hard=True,
            source="manual",
            note="语文同一天两节不连排",
        ),
        CardinalityRule(
            id=RuleId("gold_math_english_daily_1"),
            selector=EventSelector(course_shorts=("数学", "英语")),
            group_by="event",
            window="day",
            min_n=1,
            max_n=1,
            hard=True,
            source="manual",
            note="数学/英语每天恰好一节",
        ),
        CardinalityRule(
            id=RuleId("gold_side_daily_max_1"),
            selector=EventSelector(
                course_shorts=("道德与法治", "历史", "地理", "生物", "体育", "劳动")
            ),
            group_by="event",
            window="day",
            max_n=1,
            hard=True,
            source="manual",
            note="副科同一门课每天至多一节",
        ),
        AvailabilityRule(
            id=RuleId("gold_unavail_zhang_jianguo_wed_pm"),
            selector=EventSelector(teacher_ids=(tid("张建国"),)),
            slots=SlotSelector(days=(3,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="张建国周三下午教研不排课",
        ),
        AvailabilityRule(
            id=RuleId("gold_unavail_wang_zhiqiang_fri_pm"),
            selector=EventSelector(teacher_ids=(tid("王志强"),)),
            slots=SlotSelector(days=(5,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="王志强周五下午备课不排课",
        ),
        AvailabilityRule(
            id=RuleId("gold_unavail_huang_rong_thu_p8"),
            selector=EventSelector(teacher_ids=(tid("黄蓉"),)),
            slots=SlotSelector(days=(4,), periods=(8,)),
            hard=True,
            source="manual",
            note="黄蓉周四第8节行政会",
        ),
        AvailabilityRule(
            id=RuleId("gold_unavail_class_7_2_thu_am"),
            selector=EventSelector(class_ids=(class_id("七年级", 2),)),
            slots=SlotSelector(days=(4,), periods=(1, 2, 3, 4)),
            hard=True,
            source="manual",
            note="七年级2班周四上午区里比赛",
        ),
        AvailabilityRule(
            id=RuleId("gold_unavail_class_9_6_tue_p78"),
            selector=EventSelector(class_ids=(class_id("九年级", 6),)),
            slots=SlotSelector(days=(2,), periods=(7, 8)),
            hard=True,
            source="manual",
            note="九年级6班周二末两节家长会彩排",
        ),
        CardinalityRule(
            id=RuleId("gold_teacher_cap_zhao_min_5"),
            selector=EventSelector(teacher_ids=(tid("赵敏"),)),
            group_by="teacher",
            window="day",
            max_n=5,
            hard=True,
            source="manual",
            note="体育赵敏每天最多5节",
        ),
        CardinalityRule(
            id=RuleId("gold_teacher_cap_gao_feng_5"),
            selector=EventSelector(teacher_ids=(tid("高峰"),)),
            group_by="teacher",
            window="day",
            max_n=5,
            hard=True,
            source="manual",
            note="体育高峰每天最多5节",
        ),
        CardinalityRule(
            id=RuleId("gold_teacher_cap_li_na_6"),
            selector=EventSelector(teacher_ids=(tid("李娜"),)),
            group_by="teacher",
            window="day",
            max_n=6,
            hard=True,
            source="manual",
            note="语英兼课李娜每天最多6节",
        ),
        CardinalityRule(
            id=RuleId("gold_teacher_cap_huang_rong_6"),
            selector=EventSelector(teacher_ids=(tid("黄蓉"),)),
            group_by="teacher",
            window="day",
            max_n=6,
            hard=True,
            source="manual",
            note="道法历史兼课黄蓉每天最多6节",
        ),
        AvailabilityRule(
            id=RuleId("gold_pe_avoid_first_two_periods"),
            selector=EventSelector(course_shorts=("体育",)),
            slots=SlotSelector(days=None, periods=(1, 2)),
            hard=True,
            source="manual",
            note="体育不排每天第1、2节",
        ),
        AvailabilityRule(
            id=RuleId("gold_it_avoid_fri_pm"),
            selector=EventSelector(course_shorts=("信息技术",)),
            slots=SlotSelector(days=(5,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="信息技术周五下午不排",
        ),
        AvailabilityRule(
            id=RuleId("gold_music_avoid_fri_pm"),
            selector=EventSelector(course_shorts=("音乐",)),
            slots=SlotSelector(days=(5,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="音乐周五下午不排",
        ),
        SequenceRule(
            id=RuleId("gold_music_art_same_slot_g7"),
            mode="same_slot",
            groups=(
                EventSelector(teacher_ids=(tid("陈静"),), grades=("七年级",)),
                EventSelector(teacher_ids=(tid("刘洋"),), grades=("七年级",)),
            ),
            hard=True,
            source="manual",
            note="七年级音乐陈静与美术刘洋同堂锁步",
        ),
        SequenceRule(
            id=RuleId("gold_science_block_2"),
            mode="block",
            selector=EventSelector(course_shorts=("物理", "化学")),
            size=2,
            min_blocks=1,
            hard=True,
            source="manual",
            note="理化每周一次两连堂实验",
        ),
        CardinalityRule(
            id=RuleId("gold_science_daily_max_2"),
            selector=EventSelector(course_shorts=("物理", "化学")),
            group_by="event",
            window="day",
            max_n=2,
            hard=True,
            source="manual",
            note="理化连堂日可两节，每天至多2节",
        ),
        ResourceCapacityRule(
            id=RuleId("gold_computer_room_capacity_1"),
            selector=EventSelector(course_shorts=("信息技术",)),
            capacity=1,
            demand_mode="pool",
            pool_id=ResourcePoolId("computer_room"),
            hard=True,
            source="manual",
            note="机房仅一间，同一时段至多1个班上信息技术",
        ),
    )


def build_school_20c() -> SchoolFixture:
    """Build the Tier A 20-class baseline fixture."""
    return SchoolFixture(
        name="school_20c",
        settings=SETTINGS_20C,
        teachers=_build_teachers(),
        classes=_build_classes(),
        courses=_build_courses(),
        resource_pools=(
            ResourcePool(id=ResourcePoolId("playground"), name="操场", capacity=3, note="同时最多3个班上体育"),
            ResourcePool(id=ResourcePoolId("computer_room"), name="计算机房", capacity=1, note="一间机房"),
            ResourcePool(id=ResourcePoolId("lab"), name="理化实验室", capacity=2, note="理化实验共用"),
        ),
        events=_build_events(),
        rules=_build_baseline_rules(),
    )
