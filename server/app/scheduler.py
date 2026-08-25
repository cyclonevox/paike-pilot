"""排课引擎：活动型约束满足求解。

每条 plan 展开为若干活动（duration=1 单节，或 duration≥2 同日连堂）。
一次 place 原子占连续格。LLM 不进入本模块。

纯函数：不访问数据库。同 seed 同输入必得同输出。
"""
from __future__ import annotations

import random
from collections import defaultdict

from . import constraint_catalog
from . import constraint_ir as ir


class FixedConflictError(Exception):
    """plan_fixed 预放置冲突（消息为人类可读中文）。"""


class BlockInfeasibleError(Exception):
    """连堂额度不足：K×size 超过剩余周课时。"""


def _slots(day: int, period: int, duration: int) -> list[tuple[int, int]]:
    return [(day, period + i) for i in range(duration)]


def solve(plans: list[dict], constraints: list[dict], settings: dict,
          *, seed: int = 42, max_backtracks: int = 5000,
          names: dict[str, dict[int, str]] | None = None) -> dict:
    """求解排课。constraints 为 locked 行。"""
    days = int(settings.get("days_per_week", 5))
    periods = int(settings.get("periods_per_day", 8))
    names = names or {}
    rng = random.Random(seed)
    effects = constraint_catalog.compile_constraints(constraints, settings)

    teacher_unavail: dict[int, set] = defaultdict(set)
    class_unavail: dict[int, set] = defaultdict(set)
    course_unavail: dict[tuple, set] = defaultdict(set)
    bounds: list[ir.Bound] = []
    isolateds: list[ir.Isolated] = []
    fixed_rules: dict[tuple, list] = defaultdict(list)
    same_groups: list[tuple[frozenset[int], ir.TeacherRelScope]] = []
    mutex_groups: list[tuple[frozenset[int], ir.TeacherRelScope]] = []
    blocks: dict[tuple[int, int], tuple[int, int]] = {}  # (class,course)->(size,K)

    for e in effects:
        if isinstance(e, ir.ForbidTeacher):
            teacher_unavail[e.teacher_id] |= set(e.slots)
        elif isinstance(e, ir.ForbidClass):
            class_unavail[e.class_id] |= set(e.slots)
        elif isinstance(e, ir.ForbidCourse):
            course_unavail[(e.course_id, e.class_id)] |= set(e.slots)
        elif isinstance(e, ir.Bound):
            bounds.append(e)
        elif isinstance(e, ir.Isolated):
            isolateds.append(e)
        elif isinstance(e, ir.FixLesson):
            fixed_rules[(e.class_id, e.course_id)].append((e.day, e.period))
        elif isinstance(e, ir.SameSlot):
            same_groups.append((e.teacher_ids, e.scope))
        elif isinstance(e, ir.MutexTeachers):
            mutex_groups.append((e.teacher_ids, e.scope))
        elif isinstance(e, ir.Block):
            key = (e.class_id, e.course_id)
            prev = blocks.get(key)
            if prev and prev[0] != e.size:
                raise BlockInfeasibleError(
                    f"同一课程存在冲突的连堂长度 {prev[0]} 与 {e.size}")
            k = e.min_blocks if prev is None else max(prev[1], e.min_blocks)
            blocks[key] = (e.size, k)

    teacher_busy: dict[int, set] = defaultdict(set)
    class_busy: dict[int, set] = defaultdict(set)
    teacher_day_cnt: dict[int, dict] = defaultdict(lambda: defaultdict(int))
    class_day_cnt: dict[int, dict] = defaultdict(lambda: defaultdict(int))
    bound_day_cnt: list[dict] = [defaultdict(int) for _ in bounds]
    bound_week_cnt: list[int] = [0] * len(bounds)
    isolated_periods: dict[tuple[int, int, int], set] = defaultdict(set)
    same_busy: list[dict[int, set]] = [defaultdict(set) for _ in same_groups]
    mutex_busy: list[dict[int, set]] = [defaultdict(set) for _ in mutex_groups]
    same_quota: list[dict[int, int]] = []
    for tids, scope in same_groups:
        q = {tid: 0 for tid in tids}
        for p in plans:
            if p["teacher_id"] in tids and scope.matches_entity(p):
                q[p["teacher_id"]] += int(p["weekly_count"])
        same_quota.append(q)
    same_placed: list[dict[int, int]] = [defaultdict(int) for _ in same_groups]

    bound_index: dict[tuple, list[int]] = defaultdict(list)
    for i, b in enumerate(bounds):
        bound_index[(b.role, b.entity_id)].append(i)
    isolated_at: dict[tuple[int, int], ir.Isolated] = {
        (iso.class_id, iso.course_id): iso for iso in isolateds
    }
    mutex_at: dict[int, list[int]] = defaultdict(list)
    for i, (tids, _scope) in enumerate(mutex_groups):
        for tid in tids:
            mutex_at[tid].append(i)

    def bounds_for(les: dict) -> list[tuple[int, ir.Bound]]:
        out: list[tuple[int, ir.Bound]] = []
        seen: set[int] = set()
        for key in (
            ("teacher", les["teacher_id"]),
            ("class", les["class_id"]),
            ("course", les["course_id"]),
        ):
            for i in bound_index.get(key, ()):
                if i not in seen:
                    seen.add(i)
                    out.append((i, bounds[i]))
        return out

    def course_slot_blocked(course_id: int, class_id: int, d: int, p: int) -> bool:
        if (d, p) in course_unavail.get((course_id, None), ()):
            return True
        if (d, p) in course_unavail.get((course_id, class_id), ()):
            return True
        return False

    def mutex_cell_blocked(les: dict, d: int, p: int) -> bool:
        tid = les["teacher_id"]
        for i in mutex_at.get(tid, ()):
            tids, scope = mutex_groups[i]
            if not scope.matches(les, d, p):
                continue
            for oid in tids:
                if oid != tid and (d, p) in mutex_busy[i][oid]:
                    return True
        return False

    def cell_ok(les: dict, d: int, p: int) -> bool:
        tid, cid = les["teacher_id"], les["class_id"]
        if not (1 <= d <= days and 1 <= p <= periods):
            return False
        if (d, p) in teacher_busy[tid] or (d, p) in class_busy[cid]:
            return False
        if (d, p) in teacher_unavail.get(tid, ()) or (d, p) in class_unavail.get(cid, ()):
            return False
        if course_slot_blocked(les["course_id"], cid, d, p):
            return False
        if mutex_cell_blocked(les, d, p):
            return False
        return True

    def activity_cells_ok(les: dict, d: int, p: int) -> bool:
        dur = les["duration"]
        if p + dur - 1 > periods:
            return False
        slots = _slots(d, p, dur)
        if not all(cell_ok(les, dd, pp) for dd, pp in slots):
            return False
        iso = isolated_at.get((les["class_id"], les["course_id"]))
        if iso is not None:
            if dur >= 2:
                return False
            occ = isolated_periods[(iso.class_id, iso.course_id, d)]
            for _dd, pp in slots:
                if (pp - 1) in occ or (pp + 1) in occ:
                    return False
        for i, b in bounds_for(les):
            if b.max_n is None:
                continue
            add_day: dict[int, int] = defaultdict(int)
            add_week = 0
            for dd, pp in slots:
                if not b.counts_cell(les, dd, pp):
                    continue
                if b.window == "day":
                    add_day[dd] += 1
                else:
                    add_week += 1
            if b.window == "day":
                for dd, n in add_day.items():
                    if bound_day_cnt[i][dd] + n > b.max_n:
                        return False
            elif bound_week_cnt[i] + add_week > b.max_n:
                return False
        return True

    def _rel_touch(les: dict, d: int, p: int, *, add: bool) -> None:
        tid = les["teacher_id"]
        for i, (tids, scope) in enumerate(mutex_groups):
            if tid in tids and scope.matches(les, d, p):
                if add:
                    mutex_busy[i][tid].add((d, p))
                else:
                    mutex_busy[i][tid].discard((d, p))
        for i, (tids, scope) in enumerate(same_groups):
            if tid in tids and scope.matches(les, d, p):
                if add:
                    same_busy[i][tid].add((d, p))
                    same_placed[i][tid] += 1
                else:
                    same_busy[i][tid].discard((d, p))
                    same_placed[i][tid] -= 1

    def occupy(les: dict, d: int, p: int) -> None:
        tid = les["teacher_id"]
        slots = _slots(d, p, les["duration"])
        for dd, pp in slots:
            teacher_busy[tid].add((dd, pp))
            class_busy[les["class_id"]].add((dd, pp))
            _rel_touch(les, dd, pp, add=True)
            isolated_periods[(les["class_id"], les["course_id"], dd)].add(pp)
            for i, b in bounds_for(les):
                if not b.counts_cell(les, dd, pp):
                    continue
                if b.window == "day":
                    bound_day_cnt[i][dd] += 1
                else:
                    bound_week_cnt[i] += 1
        teacher_day_cnt[tid][d] += les["duration"]
        class_day_cnt[les["class_id"]][d] += les["duration"]
        les["day"], les["period"] = d, p

    def vacate(les: dict) -> None:
        tid = les["teacher_id"]
        d, p = les["day"], les["period"]
        slots = _slots(d, p, les["duration"])
        for dd, pp in slots:
            _rel_touch(les, dd, pp, add=False)
            teacher_busy[tid].discard((dd, pp))
            class_busy[les["class_id"]].discard((dd, pp))
            isolated_periods[(les["class_id"], les["course_id"], dd)].discard(pp)
            for i, b in bounds_for(les):
                if not b.counts_cell(les, dd, pp):
                    continue
                if b.window == "day":
                    bound_day_cnt[i][dd] -= 1
                else:
                    bound_week_cnt[i] -= 1
        teacher_day_cnt[tid][d] -= les["duration"]
        class_day_cnt[les["class_id"]][d] -= les["duration"]
        les["day"] = les["period"] = None

    def same_slot_ok() -> bool:
        for i, (tids, _scope) in enumerate(same_groups):
            sets = [frozenset(same_busy[i][tid]) for tid in tids]
            if len(set(sets)) > 1:
                return False
        return True

    def bounds_min_ok() -> bool:
        for i, b in enumerate(bounds):
            if b.min_n is None:
                continue
            if b.window == "week":
                if bound_week_cnt[i] < b.min_n:
                    return False
                continue
            if b.scope.slots is None:
                day_list = range(1, days + 1)
            else:
                day_list = sorted({dd for dd, _pp in b.scope.slots})
            for dd in day_list:
                if bound_day_cnt[i][dd] < b.min_n:
                    return False
        return True

    def _partner_class_key(act: dict, other: dict) -> tuple[int, int]:
        ac, oc = act["class_id"], other["class_id"]
        return (0 if oc > ac else 1, oc)

    def lockstep_options(act: dict, d: int, p: int,
                         unplaced: list[dict]) -> list[list[dict]] | None:
        """同堂：同一起点可配对的伙伴束。None=此处不可放；[[]]=无需伙伴。"""
        options: list[list[dict]] = [[]]
        for i, (tids, scope) in enumerate(same_groups):
            if act["teacher_id"] not in tids or not scope.matches_entity(act):
                continue
            for dd, pp in _slots(d, p, act["duration"]):
                if not scope.matches_slot(dd, pp):
                    return None
            for oid in tids:
                if oid == act["teacher_id"]:
                    continue
                rem = same_quota[i].get(oid, 0) - same_placed[i][oid]
                nxt: list[list[dict]] = []
                for extras in options:
                    used = {id(x) for x in extras}
                    busy_classes = {act["class_id"]} | {x["class_id"] for x in extras}
                    cands = [
                        a for a in unplaced
                        if id(a) not in used and a is not act
                        and a["teacher_id"] == oid
                        and a["duration"] == act["duration"]
                        and a["class_id"] not in busy_classes
                        and scope.matches_entity(a)
                        and activity_cells_ok(a, d, p)
                    ]
                    cands.sort(key=lambda a: _partner_class_key(act, a))
                    if not cands:
                        if rem <= 0:
                            nxt.append(extras)
                        elif all(
                            (dd, pp) in same_busy[i][oid]
                            for dd, pp in _slots(d, p, act["duration"])
                        ):
                            nxt.append(extras)
                        continue
                    if rem < act["duration"]:
                        continue
                    for cand in cands:
                        nxt.append(extras + [cand])
                options = nxt
                if not options:
                    return None
        return options

    def can_place(act: dict, d: int, p: int, unplaced: list[dict]) -> bool:
        if not activity_cells_ok(act, d, p):
            return False
        return lockstep_options(act, d, p, unplaced) is not None

    def place_bundle(act: dict, d: int, p: int, partners: list[dict]) -> None:
        occupy(act, d, p)
        for other in partners:
            occupy(other, d, p)

    def unplace_bundle(act: dict, partners: list[dict]) -> None:
        for other in reversed(partners):
            vacate(other)
        vacate(act)

    def candidates(act: dict, unplaced: list[dict]) -> list[tuple[int, int]]:
        out = []
        for d in range(1, days + 1):
            for p in range(1, periods + 1):
                if can_place(act, d, p, unplaced):
                    out.append((d, p))
        return out

    def score(act: dict, d: int, p: int) -> float:
        s = 0.0
        # 启发式均匀：优先尚未占用的星期（非硬约束）
        if class_day_cnt[act["class_id"]][d] == 0:
            s += 2.0
        s += 1.0 * (periods - class_day_cnt[act["class_id"]][d]) / periods
        s += 1.0 * (periods - teacher_day_cnt[act["teacher_id"]][d]) / periods
        tid = act["teacher_id"]
        for i, (tids, scope) in enumerate(same_groups):
            if tid not in tids or not scope.matches_entity(act):
                continue
            others: set = set()
            for oid in tids:
                if oid != tid:
                    others |= same_busy[i][oid]
            if (d, p) in others:
                s += 8.0
        for i, b in enumerate(bounds):
            if b.min_n is None or b.window != "day":
                continue
            if b.counts_cell(act, d, p) and bound_day_cnt[i][d] < b.min_n:
                s += 6.0
        s += rng.random() * 0.01
        return s

    def expand_activities() -> tuple[list[dict], list[dict]]:
        """预放置 Fix；其余按 Block 切成活动。"""
        placed: list[dict] = []
        todo: list[dict] = []
        for plan in plans:
            key = (plan["class_id"], plan["course_id"])
            pins = list(fixed_rules.get(key, []))
            seen: set[tuple[int, int]] = set()
            uniq = []
            for dp in pins:
                if dp not in seen:
                    seen.add(dp)
                    uniq.append(dp)
            n_fixed = len(uniq)
            rest = int(plan["weekly_count"]) - n_fixed
            if rest < 0:
                raise FixedConflictError(
                    f"{plan['class_id']}/{plan['course_id']} 固定课多于周课时")
            size, k = blocks.get(key, (1, 0))
            if k and size >= 2 and k * size > rest:
                raise BlockInfeasibleError(
                    f"连堂需要 {k}×{size} 节，该课剩余仅 {rest} 节")
            for d, p in uniq:
                act = {**plan, "duration": 1, "day": None, "period": None}
                if not activity_cells_ok(act, d, p):
                    raise FixedConflictError(
                        f"固定课冲突：班级{plan['class_id']} 课程{plan['course_id']} "
                        f"周{d}第{p}节")
                occupy(act, d, p)
                placed.append(act)
            n_block = k if size >= 2 else 0
            for _ in range(n_block):
                todo.append({**plan, "duration": size, "day": None, "period": None})
            for _ in range(rest - n_block * (size if size >= 2 else 0)):
                todo.append({**plan, "duration": 1, "day": None, "period": None})
        return placed, todo

    def reset_state() -> None:
        for m in (teacher_busy, class_busy, teacher_day_cnt, class_day_cnt):
            m.clear()
        for b in same_busy:
            b.clear()
        for b in mutex_busy:
            b.clear()
        for sp in same_placed:
            sp.clear()
        for m in bound_day_cnt:
            m.clear()
        for i in range(len(bound_week_cnt)):
            bound_week_cnt[i] = 0
        isolated_periods.clear()

    def _out_cells(activities: list[dict]) -> list[dict]:
        rows = []
        for les in activities:
            if les.get("day") is None:
                continue
            for dd, pp in _slots(les["day"], les["period"], les["duration"]):
                rows.append({
                    "plan_id": les["id"], "class_id": les["class_id"],
                    "course_id": les["course_id"], "teacher_id": les["teacher_id"],
                    "day": dd, "period": pp,
                })
        return rows

    budget = [max_backtracks]

    def search(remaining: list[dict]) -> bool:
        if not remaining:
            return same_slot_ok() and bounds_min_ok()
        window = remaining if len(remaining) <= 40 else remaining[:12]
        best_i, best_cands = -1, None
        for i, les in enumerate(window):
            cands = candidates(les, remaining)
            if best_cands is None or len(cands) < len(best_cands):
                best_i, best_cands = i, cands
                if not cands:
                    break
        if not best_cands:
            return False
        les = remaining[best_i]
        best_cands.sort(key=lambda dp: -score(les, *dp))
        rest0 = remaining[:best_i] + remaining[best_i + 1:]
        for d, p in best_cands:
            opts = lockstep_options(les, d, p, rest0)
            if not opts:
                continue
            for partners in opts:
                if budget[0] <= 0:
                    return False
                budget[0] -= 1
                place_bundle(les, d, p, partners)
                rest = [a for a in rest0 if a not in partners]
                if search(rest):
                    return True
                unplace_bundle(les, partners)
        return False

    lockstep_tids = {tid for tids, _scope in same_groups for tid in tids}
    fixed, todo = expand_activities()
    todo.sort(key=lambda les: (
        -int(les["duration"]),
        0 if (les["class_id"], les["course_id"]) in isolated_at else 1,
        0 if les["teacher_id"] in lockstep_tids else 1,
        int(les["id"]),
    ))
    if search(todo):
        return {"placements": _out_cells(fixed + todo), "unplaced": []}

    reset_state()
    fixed, todo = expand_activities()
    todo.sort(key=lambda les: (les["duration"] * -1, len(candidates(les, todo))))
    missing: dict[int, int] = defaultdict(int)
    still = list(todo)
    for les in list(todo):
        if les.get("day") is not None:
            continue
        cands = candidates(les, still)
        if cands:
            placed = False
            for d, p in sorted(cands, key=lambda dp: -score(les, *dp)):
                opts = lockstep_options(les, d, p, still)
                if not opts:
                    continue
                partners = opts[0]
                place_bundle(les, d, p, partners)
                for a in [les, *partners]:
                    if a in still:
                        still.remove(a)
                placed = True
                break
            if not placed:
                missing[les["id"]] += les["duration"]
                if les in still:
                    still.remove(les)
        else:
            missing[les["id"]] += les["duration"]
            if les in still:
                still.remove(les)

    # 同堂不一致：整组 scope 内已放活动撤回为 unplaced
    if not same_slot_ok():
        for i, (tids, scope) in enumerate(same_groups):
            sets = [frozenset(same_busy[i][tid]) for tid in tids]
            if len(set(sets)) <= 1:
                continue
            for les in fixed + todo:
                if les.get("day") is None:
                    continue
                if les["teacher_id"] not in tids or not scope.matches_entity(les):
                    continue
                missing[les["id"]] += les["duration"]
                vacate(les)

    if not bounds_min_ok():
        for les in todo:
            if les.get("day") is None:
                continue
            missing[les["id"]] += les["duration"]
            vacate(les)

    def _reason(plan: dict) -> str:
        probe = {**plan, "duration": 1, "day": None, "period": None}
        any_ok = any(
            activity_cells_ok(probe, d, p)
            for d in range(1, days + 1)
            for p in range(1, periods + 1)
        )
        if not any_ok:
            return "可用时间不足"
        return "约束组合过紧或同堂无法对齐，搜索预算内未找到可行安排"

    plans_by_id = {p["id"]: p for p in plans}
    unplaced = []
    for pid, n in sorted(missing.items()):
        if n <= 0:
            continue
        plan = plans_by_id[pid]
        unplaced.append({
            "plan_id": pid, "missing": n,
            "reason": _reason(plan),
        })

    return {
        "placements": _out_cells(fixed + todo),
        "unplaced": unplaced,
    }
