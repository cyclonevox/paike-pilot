#!/usr/bin/env python3
"""独立 Effect 校验器：placements 是否满足 IR effects。

铁律：禁止 import app.scheduler（与 verify_timetable 同级冗余）。
只覆盖 primitives_registry 中 status=active 的 Effect；planned 不在此断言 PASS。

用法：
    python harness/verify_effects.py --self-test
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "server"))

from app import constraint_ir as ir  # noqa: E402

# 禁止：from app import scheduler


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
    """校验 placements 满足 effects。placement 需含 teacher_id/class_id/course_id/day/period，
    以及 plan 身份（id 或 plan_id）以便 RelScope。"""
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
        elif isinstance(fx, ir.Bound):
            if fx.window == "week":
                n = sum(
                    1 for e in placements
                    if fx.counts_cell(e, int(e["day"]), int(e["period"]))
                )
                if fx.max_n is not None and n > fx.max_n:
                    rep.violations.append(
                        f"Bound: {fx.role}{fx.entity_id} 周合计 {n} 节 > max {fx.max_n}")
                if fx.min_n is not None and n < fx.min_n:
                    rep.violations.append(
                        f"Bound: {fx.role}{fx.entity_id} 周合计 {n} 节 < min {fx.min_n}")
            else:
                cnt: dict[int, int] = defaultdict(int)
                for e in placements:
                    if fx.counts_cell(e, int(e["day"]), int(e["period"])):
                        cnt[int(e["day"])] += 1
                if fx.scope.slots is None:
                    day_list = range(1, days + 1)
                else:
                    day_list = sorted({d for d, _p in fx.scope.slots})
                for d in day_list:
                    n = cnt[d]
                    if fx.max_n is not None and n > fx.max_n:
                        rep.violations.append(
                            f"Bound: {fx.role}{fx.entity_id} 周{d} 排了 {n} 节 "
                            f"> max {fx.max_n}")
                    if fx.min_n is not None and n < fx.min_n:
                        rep.violations.append(
                            f"Bound: {fx.role}{fx.entity_id} 周{d} 排了 {n} 节 "
                            f"< min {fx.min_n}")
        elif isinstance(fx, ir.Isolated):
            by_day: dict[int, set[int]] = defaultdict(set)
            for e in placements:
                if e.get("class_id") == fx.class_id and e.get("course_id") == fx.course_id:
                    by_day[int(e["day"])].add(int(e["period"]))
            for d, ps in by_day.items():
                for p in ps:
                    if (p + 1) in ps:
                        rep.violations.append(
                            f"Isolated: 班{fx.class_id}课{fx.course_id} "
                            f"周{d}第{p}与第{p + 1}节相邻")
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
        elif isinstance(fx, ir.Block):
            cells = [
                (int(e["day"]), int(e["period"]))
                for e in placements
                if e.get("class_id") == fx.class_id
                and e.get("course_id") == fx.course_id
            ]
            by_day: dict[int, set[int]] = defaultdict(set)
            for d, p in cells:
                by_day[d].add(p)
            found = 0
            for _d, ps in by_day.items():
                used: set[int] = set()
                for p in sorted(ps):
                    if p in used:
                        continue
                    run = list(range(p, p + fx.size))
                    if all(x in ps and x not in used for x in run):
                        used.update(run)
                        found += 1
            if found < fx.min_blocks:
                rep.violations.append(
                    f"Block: 班{fx.class_id}课{fx.course_id} 连堂×{fx.size} "
                    f"需要 {fx.min_blocks} 次，实际 {found}")
        else:
            # planned / 未知：不假装校验通过，也不在此 FAIL（由 registry meta 管）
            pass

    return rep


def self_test() -> bool:
    """元测试：合法 placements PASS；故意违反 FAIL。"""
    ok = True
    settings = {"days_per_week": 5, "periods_per_day": 8}

    # ForbidTeacher violate
    fx = ir.ForbidTeacher(1, frozenset({(1, 1)}))
    bad = [{"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1}]
    if verify_effects(bad, [fx], settings=settings).passed:
        print("SELF-TEST FAIL: ForbidTeacher 应检出违反", file=sys.stderr)
        ok = False
    good = [{"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 2}]
    if not verify_effects(good, [fx], settings=settings).passed:
        print("SELF-TEST FAIL: ForbidTeacher 合法应 PASS", file=sys.stderr)
        ok = False

    # Bound (原 CapTeacherDay)
    cap = ir.Bound(role="teacher", entity_id=1, window="day", min_n=None, max_n=1)
    over = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 2},
    ]
    if verify_effects(over, [cap], settings=settings).passed:
        print("SELF-TEST FAIL: Bound max 应检出违反", file=sys.stderr)
        ok = False
    under = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
    ]
    day_min = ir.Bound(role="course", entity_id=1, window="day", min_n=1, max_n=None,
                       scope=ir.TeacherRelScope(class_ids=frozenset({1})))
    if verify_effects(under, [day_min], settings=settings).passed:
        print("SELF-TEST FAIL: Bound min 缺日应检出违反", file=sys.stderr)
        ok = False

    iso = ir.Isolated(1, 1)
    adj = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 2},
    ]
    if verify_effects(adj, [iso], settings=settings).passed:
        print("SELF-TEST FAIL: Isolated 相邻应检出违反", file=sys.stderr)
        ok = False
    spread = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 3},
    ]
    if not verify_effects(spread, [iso], settings=settings).passed:
        print("SELF-TEST FAIL: Isolated 不相邻应 PASS", file=sys.stderr)
        ok = False

    # FixLesson
    fix = ir.FixLesson(1, 1, 2, 3)
    if verify_effects([], [fix], settings=settings).passed:
        print("SELF-TEST FAIL: FixLesson 缺席应 FAIL", file=sys.stderr)
        ok = False
    hit = [{"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 2, "period": 3}]
    if not verify_effects(hit, [fix], settings=settings).passed:
        print("SELF-TEST FAIL: FixLesson 命中应 PASS", file=sys.stderr)
        ok = False

    # Mutex scoped
    mutex = ir.MutexTeachers(
        frozenset({1, 2}),
        ir.TeacherRelScope(course_ids=frozenset({9})),
    )
    # same slot on course 9 → fail
    clash = [
        {"teacher_id": 1, "class_id": 1, "course_id": 9, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 2, "class_id": 2, "course_id": 9, "id": 2, "day": 1, "period": 1},
    ]
    if verify_effects(clash, [mutex], settings=settings).passed:
        print("SELF-TEST FAIL: Mutex scope 同格应 FAIL", file=sys.stderr)
        ok = False
    # same slot on other course → ok
    other = [
        {"teacher_id": 1, "class_id": 1, "course_id": 8, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 2, "class_id": 2, "course_id": 8, "id": 2, "day": 1, "period": 1},
    ]
    if not verify_effects(other, [mutex], settings=settings).passed:
        print("SELF-TEST FAIL: Mutex 窗外同格应 PASS", file=sys.stderr)
        ok = False

    blk = ir.Block(1, 1, 2, 1)
    split = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 2, "period": 1},
    ]
    if verify_effects(split, [blk], settings=settings).passed:
        print("SELF-TEST FAIL: Block 不相邻应 FAIL", file=sys.stderr)
        ok = False
    pair = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 2},
    ]
    if not verify_effects(pair, [blk], settings=settings).passed:
        print("SELF-TEST FAIL: Block 两连堂应 PASS", file=sys.stderr)
        ok = False

    # 禁止 import scheduler（AST，避免注释误伤）
    import ast
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "scheduler" in alias.name:
                    print("SELF-TEST FAIL: verify_effects 禁止 import scheduler", file=sys.stderr)
                    ok = False
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "scheduler" in mod or any(a.name == "scheduler" for a in node.names):
                print("SELF-TEST FAIL: verify_effects 禁止 import scheduler", file=sys.stderr)
                ok = False

    print("SELF-TEST " + ("PASS" if ok else "FAIL"))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="paike-pilot Effect 独立校验器")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return 0 if self_test() else 1
    print("请使用 --self-test，或从 pytest 调用 verify_effects()", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
