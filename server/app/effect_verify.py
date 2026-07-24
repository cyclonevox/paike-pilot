"""Effect 校验（服务端权威实现）。harness/verify_effects 为薄包装。

禁止 import app.scheduler。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from . import constraint_ir as ir
from .rel_scope import oracle_matches_entity


@dataclass
class Report:
    violations: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.violations

    def __str__(self) -> str:
        lines = [f"[FAIL] {v}" for v in self.violations]
        lines.append("PASS" if self.passed else "FAIL")
        return "\n".join(lines)


def _in_scope(les: dict, scope: ir.TeacherRelScope, d: int, p: int) -> bool:
    return scope.matches(les, d, p)


def verify_effects(
    placements: list[dict],
    effects: list,
    *,
    settings: dict | None = None,
) -> Report:
    rep = Report()
    settings = settings or {"days_per_week": 5, "periods_per_day": 8}
    days = int(settings.get("days_per_week", 5))
    periods = int(settings.get("periods_per_day", 8))

    for e in placements:
        d, p = e.get("day"), e.get("period")
        if d is None or p is None:
            continue
        if not (1 <= int(d) <= days and 1 <= int(p) <= periods):
            rep.violations.append(
                f"格越界: teacher={e.get('teacher_id')} 周{d}第{p}节")

    for fx in effects:
        if isinstance(fx, ir.ForbidTeacher):
            for e in placements:
                if e.get("teacher_id") == fx.teacher_id and (e["day"], e["period"]) in fx.slots:
                    rep.violations.append(
                        f"ForbidTeacher: 老师{fx.teacher_id} 占用禁格 周{e['day']}第{e['period']}节")
        elif isinstance(fx, ir.ForbidClass):
            for e in placements:
                if e.get("class_id") == fx.class_id and (e["day"], e["period"]) in fx.slots:
                    rep.violations.append(
                        f"ForbidClass: 班{fx.class_id} 占用禁格 周{e['day']}第{e['period']}节")
        elif isinstance(fx, ir.ForbidCourse):
            for e in placements:
                if e.get("course_id") != fx.course_id:
                    continue
                if fx.class_id is not None and e.get("class_id") != fx.class_id:
                    continue
                if (e["day"], e["period"]) in fx.slots:
                    rep.violations.append(
                        f"ForbidCourse: 课{fx.course_id} 占用禁格 周{e['day']}第{e['period']}节")
        elif isinstance(fx, ir.FixLesson):
            hits = [
                e for e in placements
                if e.get("class_id") == fx.class_id
                and e.get("course_id") == fx.course_id
                and e.get("day") == fx.day
                and e.get("period") == fx.period
            ]
            if len(hits) != 1:
                rep.violations.append(
                    f"FixLesson: 班{fx.class_id}课{fx.course_id} "
                    f"周{fx.day}第{fx.period}节 应恰 1 节，实际 {len(hits)}")
        elif isinstance(fx, ir.CapTeacherDay):
            cnt: dict[int, int] = defaultdict(int)
            for e in placements:
                if e.get("teacher_id") == fx.teacher_id:
                    cnt[int(e["day"])] += 1
            for d, n in cnt.items():
                if n > fx.max_per_day:
                    rep.violations.append(
                        f"CapTeacherDay: 老师{fx.teacher_id} 周{d} 排了 {n} 节 "
                        f"> max {fx.max_per_day}")
        elif isinstance(fx, ir.MutexTeachers):
            scoped: dict[int, set] = defaultdict(set)
            for e in placements:
                tid = e.get("teacher_id")
                if tid not in fx.teacher_ids:
                    continue
                if _in_scope(e, fx.scope, int(e["day"]), int(e["period"])):
                    scoped[tid].add((e["day"], e["period"]))
            ids = list(fx.teacher_ids)
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    for d, p in sorted(scoped[a] & scoped[b]):
                        rep.violations.append(
                            f"MutexTeachers: 老师{a}与{b} scope 内同格 周{d}第{p}节")
        elif isinstance(fx, ir.SameSlot):
            scoped = {tid: set() for tid in fx.teacher_ids}
            for e in placements:
                tid = e.get("teacher_id")
                if tid not in fx.teacher_ids:
                    continue
                if _in_scope(e, fx.scope, int(e["day"]), int(e["period"])):
                    scoped[tid].add((e["day"], e["period"]))
            sets = {tid: frozenset(scoped[tid]) for tid in fx.teacher_ids}
            if len(set(sets.values())) > 1:
                detail = ", ".join(f"{t}={sorted(s)}" for t, s in sets.items())
                rep.violations.append(f"SameSlot: scope 内占用不一致 {detail}")
        else:
            rep.violations.append(f"未知 Effect（fail-closed）: {type(fx).__name__}")

    return rep


def scope_oracle_selfcheck() -> list[str]:
    """硬编码 oracle 与 TeacherRelScope 对齐；返回错误列表。"""
    errs: list[str] = []
    les = {"id": 1, "plan_id": 1, "course_id": 9, "class_id": 2, "teacher_id": 3}
    scope = ir.TeacherRelScope(course_ids=frozenset({9}))
    if not scope.matches_entity(les):
        errs.append("scope 应命中 course 9")
    if not oracle_matches_entity(les, course_ids=frozenset({9})):
        errs.append("oracle 应命中 course 9")
    if scope.matches_entity({**les, "course_id": 8}):
        errs.append("scope 不应命中 course 8")
    if oracle_matches_entity({**les, "course_id": 8}, course_ids=frozenset({9})):
        errs.append("oracle 不应命中 course 8")
    return errs
