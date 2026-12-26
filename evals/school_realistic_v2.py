"""Tier B fixture: realistic Chinese junior-high school + 5-round perturbation script.

18 classes (6 per grade 7-9), 48 teachers with cross-class weekly loads 12-18,
666 lessons/week (36-38 per class), 3 shared resource pools (playground,
computer room, lab), teaching-group half-day blackouts, 2-period science labs,
and the L0 school commonsense preset pack enabled by default.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from typing import Sequence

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
    build_default_school_presets,
)

from .runner import SolverEvalCase
from .school_20c import SchoolFixture

SETTINGS_REALISTIC = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)

GRADES: tuple[str, ...] = ("七年级", "八年级", "九年级")
GRADE_NUMBER: dict[str, int] = {"七年级": 7, "八年级": 8, "九年级": 9}
CLASSES_PER_GRADE = 6

SUBJECT_CODES: dict[str, str] = {
    "语文": "chinese",
    "数学": "math",
    "英语": "english",
    "物理": "physics",
    "化学": "chemistry",
    "生物": "biology",
    "政治": "politics",
    "历史": "history",
    "地理": "geography",
    "体育": "pe",
    "音乐": "music",
    "美术": "art",
    "信息技术": "it",
    "劳动": "labor",
    "班会": "homeroom",
    "心理健康": "psych",
    "综合实践": "practice",
}

WEEKLY_PLAN: dict[str, dict[str, int]] = {
    "七年级": {
        "语文": 6,
        "数学": 5,
        "英语": 5,
        "政治": 2,
        "历史": 2,
        "地理": 2,
        "生物": 2,
        "体育": 4,
        "音乐": 1,
        "美术": 1,
        "信息技术": 1,
        "劳动": 1,
        "班会": 1,
        "心理健康": 1,
        "综合实践": 2,
    },
    "八年级": {
        "语文": 6,
        "数学": 5,
        "英语": 5,
        "政治": 2,
        "历史": 2,
        "地理": 2,
        "生物": 2,
        "物理": 3,
        "体育": 4,
        "音乐": 1,
        "美术": 1,
        "信息技术": 1,
        "劳动": 1,
        "班会": 1,
        "心理健康": 1,
        "综合实践": 1,
    },
    "九年级": {
        "语文": 6,
        "数学": 5,
        "英语": 5,
        "政治": 2,
        "历史": 2,
        "物理": 3,
        "化学": 3,
        "体育": 4,
        "音乐": 1,
        "美术": 1,
        "信息技术": 1,
        "劳动": 1,
        "班会": 1,
        "心理健康": 1,
        "综合实践": 1,
    },
}

TEACHER_SPECS: tuple[tuple[str, str, str], ...] = (
    ("t_chinese_1", "张丽", "语文"),
    ("t_chinese_2", "王芳", "语文"),
    ("t_chinese_3", "李敏", "语文"),
    ("t_chinese_4", "刘静", "语文"),
    ("t_chinese_5", "陈红", "语文"),
    ("t_chinese_6", "杨霞", "语文"),
    ("t_chinese_7", "赵娟", "语文"),
    ("t_chinese_8", "黄燕", "语文"),
    ("t_chinese_9", "周婷", "语文"),
    ("t_math_1", "李强", "数学"),
    ("t_math_2", "王军", "数学"),
    ("t_math_3", "张涛", "数学"),
    ("t_math_4", "刘明", "数学"),
    ("t_math_5", "陈刚", "数学"),
    ("t_math_6", "杨帆", "数学"),
    ("t_english_1", "王丽", "英语"),
    ("t_english_2", "李娜", "英语"),
    ("t_english_3", "张颖", "英语"),
    ("t_english_4", "刘芳", "英语"),
    ("t_english_5", "陈晨", "英语"),
    ("t_english_6", "赵雪", "英语"),
    ("t_physics_1", "孙伟", "物理"),
    ("t_physics_2", "周斌", "物理"),
    ("t_physics_3", "吴磊", "物理"),
    ("t_chem_1", "郑华", "化学"),
    ("t_politics_1", "何静", "政治"),
    ("t_politics_2", "高强", "政治"),
    ("t_politics_3", "罗敏", "政治"),
    ("t_history_1", "唐亮", "历史"),
    ("t_history_2", "谢军", "历史"),
    ("t_history_3", "韩梅", "历史"),
    ("t_geo_1", "冯洁", "地理"),
    ("t_geo_2", "曹明", "地理"),
    ("t_bio_1", "彭涛", "生物"),
    ("t_bio_2", "蒋琳", "生物"),
    ("t_pe_1", "赵磊", "体育"),
    ("t_pe_2", "高峰", "体育"),
    ("t_pe_3", "王勇", "体育"),
    ("t_pe_4", "李健", "体育"),
    ("t_pe_5", "周洋", "体育"),
    ("t_pe_6", "陈波", "体育"),
    ("t_music_1", "陈静", "音乐"),
    ("t_art_1", "刘洋", "美术"),
    ("t_it_1", "何伟", "信息技术"),
    ("t_labor_1", "周工", "劳动"),
    ("t_psych_1", "林悦", "心理健康"),
    ("t_practice_1", "邓超", "综合实践"),
    ("t_practice_2", "苏晴", "综合实践"),
)

HOMEROOM_TEACHER_IDS: dict[str, str] = {
    "cl_7_1": "t_chinese_1",
    "cl_7_2": "t_math_1",
    "cl_7_3": "t_chinese_2",
    "cl_7_4": "t_math_2",
    "cl_7_5": "t_chinese_3",
    "cl_7_6": "t_english_2",
    "cl_8_1": "t_chinese_4",
    "cl_8_2": "t_math_3",
    "cl_8_3": "t_chinese_5",
    "cl_8_4": "t_math_4",
    "cl_8_5": "t_chinese_6",
    "cl_8_6": "t_english_4",
    "cl_9_1": "t_chinese_7",
    "cl_9_2": "t_math_5",
    "cl_9_3": "t_chinese_8",
    "cl_9_4": "t_math_6",
    "cl_9_5": "t_chinese_9",
    "cl_9_6": "t_english_6",
}

B_UNV_CHINESE_GROUP_RULE_ID = RuleId("b_unavail_chinese_group_wed_pm")
B_UNV_MATH_GROUP_RULE_ID = RuleId("b_unavail_math_group_tue_pm")
B_UNV_ENGLISH_GROUP_RULE_ID = RuleId("b_unavail_english_group_thu_pm")
B_UNV_SCIENCE_GROUP_RULE_ID = RuleId("b_unavail_science_group_fri_pm")
B_UNV_HUMANITIES_GROUP_RULE_ID = RuleId("b_unavail_humanities_group_mon_am")
B_SCIENCE_BLOCK_RULE_ID = RuleId("b_science_block_2")
B_SCIENCE_DAILY_MAX_RULE_ID = RuleId("b_science_daily_max_2")

B1_UNAVAIL_RULE_ID = RuleId("b1_unavail_math_1_thu_am")
B2_UNAVAIL_RULE_ID = RuleId("b2_unavail_g7_homeroom_tue_pm")
B3_LAB_CAPACITY_RULE_ID = RuleId("b3_lab_capacity_1_wed_pm")
B4_SOFT_RULE_ID = RuleId("b4_soft_pe_avoid_mon_p1")
B5_PIN_RULE_ID = RuleId("b5_pin_chinese_7_1_wed_p5")

B1_TEACHER_ID = TeacherId("t_math_1")
B4_FORBIDDEN_EVENT_SLOT: tuple[EventId, int, int] = (EventId("ev_7_1_pe"), 1, 1)
B5_EXPECTED_CONFLICT_RULE_IDS: tuple[RuleId, ...] = (
    B5_PIN_RULE_ID,
    B_UNV_CHINESE_GROUP_RULE_ID,
)
MAX_PERTURBATION_MOVED_RATIO = 0.05

TIER_B_CASE_IDS: tuple[str, ...] = (
    "B0_baseline_realistic_v2",
    "B1_round1_teacher_leave",
    "B2_round2_homeroom_meeting",
    "B3_round3_lab_capacity",
    "B4_round4_soft_pref",
    "B5_round5_conflict_pin",
)


def class_id(grade: str, number: int) -> ClassId:
    return ClassId(f"cl_{GRADE_NUMBER[grade]}_{number}")


def class_name(grade: str, number: int) -> str:
    return f"{grade}{number}班"


def course_id(grade: str, subject: str) -> CourseId:
    return CourseId(f"co_{GRADE_NUMBER[grade]}_{SUBJECT_CODES[subject]}")


def event_id(grade: str, number: int, subject: str) -> EventId:
    return EventId(f"ev_{GRADE_NUMBER[grade]}_{number}_{SUBJECT_CODES[subject]}")


def teacher_ids(prefix: str, count: int) -> tuple[TeacherId, ...]:
    return tuple(TeacherId(f"t_{prefix}_{idx}") for idx in range(1, count + 1))


def _all_class_refs() -> list[tuple[str, int, int]]:
    return [
        (grade, GRADE_NUMBER[grade], number)
        for grade in GRADES
        for number in range(1, CLASSES_PER_GRADE + 1)
    ]


def _teacher_for(grade: str, number: int, subject: str) -> TeacherId:
    grade_idx = GRADES.index(grade)
    global_idx = grade_idx * CLASSES_PER_GRADE + (number - 1)
    grade_num = GRADE_NUMBER[grade]
    if subject == "语文":
        return TeacherId(f"t_chinese_{global_idx // 2 + 1}")
    if subject == "数学":
        return TeacherId(f"t_math_{global_idx // 3 + 1}")
    if subject == "英语":
        return TeacherId(f"t_english_{global_idx // 3 + 1}")
    if subject == "物理":
        g89_idx = (grade_idx - 1) * CLASSES_PER_GRADE + (number - 1)
        return TeacherId(f"t_physics_{g89_idx // 4 + 1}")
    if subject == "化学":
        return TeacherId("t_chem_1")
    if subject == "政治":
        return TeacherId(f"t_politics_{grade_num - 6}")
    if subject == "历史":
        return TeacherId(f"t_history_{grade_num - 6}")
    if subject == "地理":
        return TeacherId("t_geo_1" if grade_num == 7 else "t_geo_2")
    if subject == "生物":
        return TeacherId("t_bio_1" if grade_num == 7 else "t_bio_2")
    if subject == "体育":
        return TeacherId(f"t_pe_{global_idx // 3 + 1}")
    if subject == "音乐":
        return TeacherId("t_music_1")
    if subject == "美术":
        return TeacherId("t_art_1")
    if subject == "信息技术":
        return TeacherId("t_it_1")
    if subject == "劳动":
        return TeacherId("t_labor_1")
    if subject == "心理健康":
        return TeacherId("t_psych_1")
    if subject == "综合实践":
        return TeacherId("t_practice_1" if grade_num == 7 else "t_practice_2")
    if subject == "班会":
        return TeacherId(HOMEROOM_TEACHER_IDS[str(class_id(grade, number))])
    raise KeyError(f"未知科目: {subject}")

def _build_teachers() -> tuple[Teacher, ...]:
    return tuple(
        Teacher(id=TeacherId(tid), name=name, note=subject)
        for tid, name, subject in TEACHER_SPECS
    )


def _build_classes() -> tuple[ClassGroup, ...]:
    return tuple(
        ClassGroup(id=class_id(grade, n), name=class_name(grade, n), grade=grade)
        for grade in GRADES
        for n in range(1, CLASSES_PER_GRADE + 1)
    )


def _build_courses() -> tuple[Course, ...]:
    return tuple(
        Course(id=course_id(grade, subject), name=subject, grade=grade)
        for grade in GRADES
        for subject in WEEKLY_PLAN[grade]
    )


def _build_events() -> tuple[Event, ...]:
    events: list[Event] = []
    for grade in GRADES:
        for number in range(1, CLASSES_PER_GRADE + 1):
            cid = class_id(grade, number)
            for subject, weekly in WEEKLY_PLAN[grade].items():
                demands: dict[ResourcePoolId, int] = {}
                tags: tuple[str, ...] = ()
                if subject == "体育":
                    demands = {ResourcePoolId("playground"): 1}
                    tags = ("pe",)
                elif subject == "信息技术":
                    demands = {ResourcePoolId("computer_room"): 1}
                    tags = ("it",)
                elif subject in ("物理", "化学"):
                    demands = {ResourcePoolId("lab"): 1}
                    tags = ("science",)
                events.append(
                    Event(
                        id=event_id(grade, number, subject),
                        course_id=course_id(grade, subject),
                        course_name=f"{grade}·{subject}",
                        course_short=subject,
                        grade=grade,
                        class_ids=(cid,),
                        teacher_ids=(_teacher_for(grade, number, subject),),
                        weekly_count=weekly,
                        resource_demands=demands,
                        tags=tags,
                    )
                )
    return tuple(events)


def _build_school_rules() -> tuple[Rule, ...]:
    settings = SETTINGS_REALISTIC
    presets = build_default_school_presets(settings)
    science_group: tuple[TeacherId, ...] = (
        *teacher_ids("physics", 3),
        TeacherId("t_chem_1"),
        *teacher_ids("bio", 2),
    )
    humanities_group: tuple[TeacherId, ...] = (
        *teacher_ids("politics", 3),
        *teacher_ids("history", 3),
        *teacher_ids("geo", 2),
    )
    school_rules: tuple[Rule, ...] = (
        AvailabilityRule(
            id=B_UNV_CHINESE_GROUP_RULE_ID,
            selector=EventSelector(teacher_ids=teacher_ids("chinese", 9)),
            slots=SlotSelector(days=(3,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="语文教研组周三下午半天教研",
        ),
        AvailabilityRule(
            id=B_UNV_MATH_GROUP_RULE_ID,
            selector=EventSelector(teacher_ids=teacher_ids("math", 6)),
            slots=SlotSelector(days=(2,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="数学教研组周二下午半天教研",
        ),
        AvailabilityRule(
            id=B_UNV_ENGLISH_GROUP_RULE_ID,
            selector=EventSelector(teacher_ids=teacher_ids("english", 6)),
            slots=SlotSelector(days=(4,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="英语教研组周四下午半天教研",
        ),
        AvailabilityRule(
            id=B_UNV_SCIENCE_GROUP_RULE_ID,
            selector=EventSelector(teacher_ids=science_group),
            slots=SlotSelector(days=(5,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="理化生教研组周五下午半天教研",
        ),
        AvailabilityRule(
            id=B_UNV_HUMANITIES_GROUP_RULE_ID,
            selector=EventSelector(teacher_ids=humanities_group),
            slots=SlotSelector(days=(1,), periods=(1, 2, 3, 4)),
            hard=True,
            source="manual",
            note="政史地教研组周一上午半天教研",
        ),
        SequenceRule(
            id=B_SCIENCE_BLOCK_RULE_ID,
            mode="block",
            selector=EventSelector(course_shorts=("物理", "化学")),
            size=2,
            min_blocks=1,
            hard=True,
            source="manual",
            note="理化实验每周一次两节连堂",
        ),
        CardinalityRule(
            id=B_SCIENCE_DAILY_MAX_RULE_ID,
            selector=EventSelector(course_shorts=("物理", "化学")),
            group_by="event",
            window="day",
            max_n=2,
            hard=True,
            source="manual",
            note="理化连堂日可两节，每天至多2节",
        ),
        ResourceCapacityRule(
            id=RuleId("b_playground_capacity_3"),
            selector=EventSelector(course_shorts=("体育",)),
            capacity=3,
            demand_mode="pool",
            pool_id=ResourcePoolId("playground"),
            hard=True,
            source="manual",
            note="操场同时最多3个班上体育",
        ),
        ResourceCapacityRule(
            id=RuleId("b_computer_room_capacity_1"),
            selector=EventSelector(course_shorts=("信息技术",)),
            capacity=1,
            demand_mode="pool",
            pool_id=ResourcePoolId("computer_room"),
            hard=True,
            source="manual",
            note="计算机房一间，同一时段至多1个班",
        ),
        ResourceCapacityRule(
            id=RuleId("b_lab_capacity_2"),
            selector=EventSelector(course_shorts=("物理", "化学")),
            capacity=2,
            demand_mode="pool",
            pool_id=ResourcePoolId("lab"),
            hard=True,
            source="manual",
            note="理化实验室同时最多2个班",
        ),
    )
    return (*presets, *school_rules)


@lru_cache(maxsize=1)
def _build_realistic_base() -> SchoolFixture:
    return SchoolFixture(
        name="realistic_v2",
        settings=SETTINGS_REALISTIC,
        teachers=_build_teachers(),
        classes=_build_classes(),
        courses=_build_courses(),
        resource_pools=(
            ResourcePool(id=ResourcePoolId("playground"), name="操场", capacity=3, note="同时最多3个班上体育"),
            ResourcePool(id=ResourcePoolId("computer_room"), name="计算机房", capacity=1, note="一间机房"),
            ResourcePool(id=ResourcePoolId("lab"), name="理化实验室", capacity=2, note="理化实验共用"),
        ),
        events=_build_events(),
        rules=_build_school_rules(),
    )


def build_school_realistic_v2(
    extra_rules: Sequence[Rule] = (),
    *,
    name: str | None = None,
) -> SchoolFixture:
    base = _build_realistic_base()
    if not extra_rules:
        return replace(base, name=name) if name else base
    return base.with_rules(*extra_rules, name=name or base.name)


def _round_rules() -> dict[str, Rule]:
    g7_homeroom_teachers = tuple(
        TeacherId(HOMEROOM_TEACHER_IDS[str(class_id("七年级", n))]) for n in range(1, 7)
    )
    return {
        "B1": AvailabilityRule(
            id=B1_UNAVAIL_RULE_ID,
            selector=EventSelector(teacher_ids=(B1_TEACHER_ID,)),
            slots=SlotSelector(days=(4,), periods=(1, 2, 3, 4)),
            hard=True,
            source="manual",
            note="数学李强老师周四上午临时请假",
        ),
        "B2": AvailabilityRule(
            id=B2_UNAVAIL_RULE_ID,
            selector=EventSelector(teacher_ids=g7_homeroom_teachers),
            slots=SlotSelector(days=(2,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="七年级全体班主任周二下午参加年级组会",
        ),
        "B3": ResourceCapacityRule(
            id=B3_LAB_CAPACITY_RULE_ID,
            selector=EventSelector(course_shorts=("物理", "化学")),
            capacity=1,
            demand_mode="pool",
            pool_id=ResourcePoolId("lab"),
            slots=SlotSelector(days=(3,), periods=(5, 6, 7, 8)),
            hard=True,
            source="manual",
            note="周三下午实验室设备检修，容量从2降为1",
        ),
        "B4": AvailabilityRule(
            id=B4_SOFT_RULE_ID,
            selector=EventSelector(event_ids=(B4_FORBIDDEN_EVENT_SLOT[0],)),
            slots=SlotSelector(
                days=(B4_FORBIDDEN_EVENT_SLOT[1],),
                periods=(B4_FORBIDDEN_EVENT_SLOT[2],),
            ),
            hard=False,
            # 高于热启动单格扰动代价（默认 perturbation_weight=50 的双格代价 = 100），
            # 确保定稿后被点名的单格软偏好在不洗牌前提下得到响应。
            weight=200,
            source="manual",
            note="七年级1班体育尽量避开周一第1节",
        ),
        "B5": PinRule(
            id=B5_PIN_RULE_ID,
            selector=EventSelector(event_ids=(EventId("ev_7_1_chinese"),)),
            day=3,
            period=5,
            hard=True,
            source="agent",
            note="临时钉课：七年级1班语文钉在周三下午第5节（与语文组教研冲突）",
        ),
    }


def solver_cases() -> tuple[SolverEvalCase, ...]:
    rules = _round_rules()
    base = _build_realistic_base()

    r1_fixture = build_school_realistic_v2((rules["B1"],), name="B1_round1_teacher_leave")
    r2_fixture = build_school_realistic_v2(
        (rules["B1"], rules["B2"]), name="B2_round2_homeroom_meeting"
    )
    r3_fixture = build_school_realistic_v2(
        (rules["B1"], rules["B2"], rules["B3"]), name="B3_round3_lab_capacity"
    )
    r4_fixture = build_school_realistic_v2(
        (rules["B1"], rules["B2"], rules["B3"], rules["B4"]),
        name="B4_round4_soft_pref",
    )
    r5_fixture = build_school_realistic_v2(
        (rules["B1"], rules["B2"], rules["B3"], rules["B4"], rules["B5"]),
        name="B5_round5_conflict_pin",
    )

    return (
        SolverEvalCase(
            case_id="B0_baseline_realistic_v2",
            tier="B",
            title="真实教务常态18班基线（含L0预设）",
            fixture=base,
            description="18班×36-38节、48师、3类资源池、教研半天同停、理化两连堂、L0预设。",
            # CI 负载下预留充足求解余量，避免贴 30s 默认上限抖动。
            time_limit_sec=45.0,
        ),
        SolverEvalCase(
            case_id="B1_round1_teacher_leave",
            tier="B",
            title="R1 主科教师周四上午临时请假",
            fixture=r1_fixture,
            base_case_id="B0_baseline_realistic_v2",
            description="定稿后新增硬禁排，零硬冲突且 moved_ratio<=0.05。",
            max_moved_ratio=MAX_PERTURBATION_MOVED_RATIO,
            min_stability_ratio=1.0 - MAX_PERTURBATION_MOVED_RATIO,
        ),
        SolverEvalCase(
            case_id="B2_round2_homeroom_meeting",
            tier="B",
            title="R2 七年级班主任周二下午组会",
            fixture=r2_fixture,
            base_case_id="B1_round1_teacher_leave",
            description="临时插入半天班主任禁排，零硬冲突且低扰动。",
            max_moved_ratio=MAX_PERTURBATION_MOVED_RATIO,
            min_stability_ratio=1.0 - MAX_PERTURBATION_MOVED_RATIO,
        ),
        SolverEvalCase(
            case_id="B3_round3_lab_capacity",
            tier="B",
            title="R3 周三下午实验室容量2降1",
            fixture=r3_fixture,
            base_case_id="B2_round2_homeroom_meeting",
            description="实验室设备检修局部降容，零硬冲突且仅局部腾挪。",
            max_moved_ratio=MAX_PERTURBATION_MOVED_RATIO,
            min_stability_ratio=1.0 - MAX_PERTURBATION_MOVED_RATIO,
        ),
        SolverEvalCase(
            case_id="B4_round4_soft_pref",
            tier="B",
            title="R4 七年级1班体育避开周一第1节软偏好",
            fixture=r4_fixture,
            base_case_id="B3_round3_lab_capacity",
            description="新增单班软偏好，软约束响应且不洗牌。",
            max_moved_ratio=MAX_PERTURBATION_MOVED_RATIO,
            min_stability_ratio=1.0 - MAX_PERTURBATION_MOVED_RATIO,
            forbidden_event_slots=(B4_FORBIDDEN_EVENT_SLOT,),
        ),
        SolverEvalCase(
            case_id="B5_round5_conflict_pin",
            tier="B",
            title="R5 矛盾钉课精准诊断且不破坏定稿课表",
            fixture=r5_fixture,
            kind="diagnose",
            base_case_id="B4_round4_soft_pref",
            description="临时钉课与语文组周三下午教研冲突，精确命中冲突核并保留原定稿课表。",
            expected_conflict_rule_ids=B5_EXPECTED_CONFLICT_RULE_IDS,
        ),
    )
