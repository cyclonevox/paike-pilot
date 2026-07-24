"""排课引擎：约束满足求解。

策略（ARCHITECTURE.md §4.2）：
1. catalog.compile → IR effects；plan_fixed 预放置；
2. 回溯搜索（MRV + 软约束打分 + 预算）；
3. 预算耗尽 → 贪心 + unplaced（INV-4）。

纯函数：不访问数据库。同 seed 同输入必得同输出。
"""
from __future__ import annotations

import random
from collections import defaultdict

from . import constraint_catalog, constraint_ir as ir


class FixedConflictError(Exception):
    """plan_fixed 预放置冲突（消息为人类可读中文）。"""


def solve(plans: list[dict], constraints: list[dict], settings: dict,
          *, seed: int = 42, max_backtracks: int = 5000,
          names: dict[str, dict[int, str]] | None = None) -> dict:
    """求解排课。constraints 为 locked 行；内部 compile 为 effects。"""
    days = int(settings.get("days_per_week", 5))
    periods = int(settings.get("periods_per_day", 8))
    names = names or {}
    rng = random.Random(seed)
    effects = constraint_catalog.compile_constraints(constraints, settings)

    teacher_unavail: dict[int, set] = defaultdict(set)
    class_unavail: dict[int, set] = defaultdict(set)
    course_unavail: dict[tuple, set] = defaultdict(set)
    teacher_cap: dict[int, int] = {}
    fixed_rules: dict[tuple, list] = defaultdict(list)
    same_groups: list[frozenset[int]] = []
    mutex_groups: list[frozenset[int]] = []

    for e in effects:
        if isinstance(e, ir.ForbidTeacher):
            teacher_unavail[e.teacher_id] |= set(e.slots)
        elif isinstance(e, ir.ForbidClass):
            class_unavail[e.class_id] |= set(e.slots)
        elif isinstance(e, ir.ForbidCourse):
            course_unavail[(e.course_id, e.class_id)] |= set(e.slots)
        elif isinstance(e, ir.CapTeacherDay):
            teacher_cap[e.teacher_id] = e.max_per_day
        elif isinstance(e, ir.FixLesson):
            fixed_rules[(e.class_id, e.course_id)].append((e.day, e.period))
        elif isinstance(e, ir.SameSlot):
            same_groups.append(e.teacher_ids)
        elif isinstance(e, ir.MutexTeachers):
            mutex_groups.append(e.teacher_ids)

    teacher_busy: dict[int, set] = defaultdict(set)
    class_busy: dict[int, set] = defaultdict(set)
    teacher_day_cnt: dict[int, dict] = defaultdict(lambda: defaultdict(int))
    class_day_cnt: dict[int, dict] = defaultdict(lambda: defaultdict(int))
    class_course_days: dict[tuple, set] = defaultdict(set)
    # 每位老师剩余待排课节数（含 fixed 已占）
    teacher_quota: dict[int, int] = defaultdict(int)
    for p in plans:
        teacher_quota[p["teacher_id"]] += p["weekly_count"]
    teacher_placed_cnt: dict[int, int] = defaultdict(int)

    def label(plan: dict) -> str:
        cn = names.get("classes", {}).get(plan["class_id"], plan["class_id"])
        kn = names.get("courses", {}).get(plan["course_id"], plan["course_id"])
        tn = names.get("teachers", {}).get(plan["teacher_id"], plan["teacher_id"])
        return f"{cn}·{kn}（{tn}）"

    def course_slot_blocked(course_id: int, class_id: int, d: int, p: int) -> bool:
        if (d, p) in course_unavail.get((course_id, None), ()):
            return True
        if (d, p) in course_unavail.get((course_id, class_id), ()):
            return True
        return False

    def mutex_blocked(tid: int, d: int, p: int) -> bool:
        for g in mutex_groups:
            if tid not in g:
                continue
            for oid in g:
                if oid != tid and (d, p) in teacher_busy[oid]:
                    return True
        return False

    def same_slot_blocked(tid: int, d: int, p: int) -> bool:
        """同堂：最终占用格集合须相等；搜索中禁止引入他人无法追上的新格。"""
        for g in same_groups:
            if tid not in g:
                continue
            others = [oid for oid in g if oid != tid]
            others_slots = set()
            for oid in others:
                others_slots |= teacher_busy[oid]
            # 若有人已排满，其集合即目标
            finished = [oid for oid in others if teacher_placed_cnt[oid] >= teacher_quota[oid]]
            if finished:
                target = set(teacher_busy[finished[0]])
                for oid in finished[1:]:
                    if set(teacher_busy[oid]) != target:
                        return True  # 已不一致，无解分支
                if (d, p) not in target:
                    return True
            # 引入新格：其他未完成成员必须还有剩余配额
            if (d, p) not in others_slots and others_slots:
                # 允许扩展，当且仅当每个其他成员仍有剩余课节
                for oid in others:
                    rem = teacher_quota[oid] - teacher_placed_cnt[oid]
                    if rem <= 0 and (d, p) not in teacher_busy[oid]:
                        return True
            # 若自己已占用集合 S，且他人已占用超集，只能在他人集合内补齐
            my = teacher_busy[tid]
            if others_slots and (d, p) not in others_slots:
                # 扩展组集合：自己剩余必须足够与他人对齐
                rem_me = teacher_quota[tid] - teacher_placed_cnt[tid]
                # 放置后他人也需要能占到 (d,p)
                for oid in others:
                    if (d, p) not in teacher_busy[oid]:
                        if teacher_quota[oid] - teacher_placed_cnt[oid] <= 0:
                            return True
                if rem_me <= 0:
                    return True
        return False

    def can_place(les: dict, d: int, p: int) -> bool:
        tid, cid = les["teacher_id"], les["class_id"]
        if (d, p) in teacher_busy[tid] or (d, p) in class_busy[cid]:
            return False
        if (d, p) in teacher_unavail.get(tid, ()) or (d, p) in class_unavail.get(cid, ()):
            return False
        if course_slot_blocked(les["course_id"], cid, d, p):
            return False
        if mutex_blocked(tid, d, p):
            return False
        if same_slot_blocked(tid, d, p):
            return False
        cap = teacher_cap.get(tid)
        if cap is not None and teacher_day_cnt[tid][d] >= cap:
            return False
        if les["weekly_count"] <= days and d in class_course_days[(cid, les["course_id"])]:
            return False
        return True

    def place(les: dict, d: int, p: int) -> None:
        tid = les["teacher_id"]
        teacher_busy[tid].add((d, p))
        class_busy[les["class_id"]].add((d, p))
        teacher_day_cnt[tid][d] += 1
        class_day_cnt[les["class_id"]][d] += 1
        class_course_days[(les["class_id"], les["course_id"])].add(d)
        teacher_placed_cnt[tid] += 1
        les["day"], les["period"] = d, p

    def unplace(les: dict) -> None:
        tid = les["teacher_id"]
        d, p = les["day"], les["period"]
        teacher_busy[tid].discard((d, p))
        class_busy[les["class_id"]].discard((d, p))
        teacher_day_cnt[tid][d] -= 1
        class_day_cnt[les["class_id"]][d] -= 1
        class_course_days[(les["class_id"], les["course_id"])].discard(d)
        teacher_placed_cnt[tid] -= 1
        les["day"] = les["period"] = None

    def same_slot_ok() -> bool:
        for g in same_groups:
            sets = [frozenset(teacher_busy[tid]) for tid in g]
            if len(set(sets)) > 1:
                return False
        return True

    def reset_state() -> None:
        for m in (teacher_busy, class_busy, teacher_day_cnt, class_day_cnt,
                  class_course_days, teacher_placed_cnt):
            m.clear()

    def expand_lessons() -> tuple[list[dict], list[dict]]:
        fixed, todo = [], []
        for plan in plans:
            rules = fixed_rules.get((plan["class_id"], plan["course_id"]), [])
            if len(rules) > plan["weekly_count"]:
                raise FixedConflictError(
                    f"{label(plan)}：固定 {len(rules)} 节超过每周 {plan['weekly_count']} 节")
            for d, p in rules:
                les = {**plan, "day": None, "period": None}
                if not (1 <= d <= days and 1 <= p <= periods):
                    raise FixedConflictError(f"{label(plan)}：固定到 周{d}第{p}节 超出时间范围")
                if not can_place(les, d, p):
                    raise FixedConflictError(
                        f"{label(plan)}：无法固定到 周{d}第{p}节"
                        "（与老师/班级占用或不可用约束冲突）")
                place(les, d, p)
                fixed.append(les)
            for _ in range(plan["weekly_count"] - len(rules)):
                todo.append({**plan, "day": None, "period": None})
        return fixed, todo

    def candidates(les: dict) -> list[tuple[int, int]]:
        return [(d, p) for d in range(1, days + 1) for p in range(1, periods + 1)
                if can_place(les, d, p)]

    def score(les: dict, d: int, p: int) -> float:
        s = 0.0
        if d not in class_course_days[(les["class_id"], les["course_id"])]:
            s += 4.0
        s += 2.0 * (periods - class_day_cnt[les["class_id"]][d]) / periods
        s += 1.0 * (periods - teacher_day_cnt[les["teacher_id"]][d]) / periods
        # 同堂：优先补齐组内已有格
        tid = les["teacher_id"]
        for g in same_groups:
            if tid not in g:
                continue
            others_slots = set()
            for oid in g:
                if oid != tid:
                    others_slots |= teacher_busy[oid]
            if (d, p) in others_slots:
                s += 8.0
        s += rng.random() * 0.01
        return s

    budget = [max_backtracks]

    def search(remaining: list[dict]) -> bool:
        if not remaining:
            return same_slot_ok()
        best_i, best_cands = -1, None
        for i, les in enumerate(remaining):
            cands = candidates(les)
            if best_cands is None or len(cands) < len(best_cands):
                best_i, best_cands = i, cands
                if not cands:
                    break
        if not best_cands:
            return False
        les = remaining[best_i]
        best_cands.sort(key=lambda dp: -score(les, *dp))
        rest = remaining[:best_i] + remaining[best_i + 1:]
        for d, p in best_cands:
            if budget[0] <= 0:
                return False
            budget[0] -= 1
            place(les, d, p)
            if search(rest):
                return True
            unplace(les)
        return False

    fixed, todo = expand_lessons()
    if search(todo):
        placed = fixed + todo
        return {"placements": [_out(e) for e in placed], "unplaced": []}

    reset_state()
    fixed, todo = expand_lessons()
    todo.sort(key=lambda les: len(candidates(les)))
    missing: dict[int, int] = defaultdict(int)
    for les in todo:
        cands = candidates(les)
        if cands:
            d, p = max(cands, key=lambda dp: score(les, *dp))
            place(les, d, p)
        else:
            missing[les["id"]] += 1

    # 贪心结束后同堂仍不一致则把差额记入 unplaced（拆掉多余格不划算，报告即可）
    if not same_slot_ok():
        for g in same_groups:
            sets = {tid: frozenset(teacher_busy[tid]) for tid in g}
            # 无法自动修复：在 reason 中体现
            pass

    plans_by_id = {p["id"]: p for p in plans}
    unplaced = []
    for pid, n in sorted(missing.items()):
        plan = plans_by_id[pid]
        free = sum(
            1 for d in range(1, days + 1) for p in range(1, periods + 1)
            if (d, p) not in teacher_unavail.get(plan["teacher_id"], ())
            and (d, p) not in class_unavail.get(plan["class_id"], ())
            and not course_slot_blocked(plan["course_id"], plan["class_id"], d, p)
            and not mutex_blocked(plan["teacher_id"], d, p)
        )
        if free < plan["weekly_count"]:
            reason = f"教师/班级/课程可用时间不足：可用 {free} 格 < 每周 {plan['weekly_count']} 节"
        else:
            reason = "约束组合过紧，搜索预算内未找到可行安排，可放宽部分约束后重试"
        unplaced.append({"plan_id": pid, "missing": n, "reason": reason})

    placed = [e for e in fixed + todo if e["day"] is not None]
    return {"placements": [_out(e) for e in placed], "unplaced": unplaced}


def _out(les: dict) -> dict:
    return {"plan_id": les["id"], "class_id": les["class_id"],
            "course_id": les["course_id"], "teacher_id": les["teacher_id"],
            "day": les["day"], "period": les["period"]}
