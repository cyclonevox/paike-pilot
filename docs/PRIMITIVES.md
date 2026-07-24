# 排课 IR 原语闭包考究

> 设计权威：改闭包先改本文，再改 `harness/primitives_registry.py`，最后才动
> `constraint_ir` / `scheduler` / catalog / INV。
> 不照搬 XHSTT / FET，但必须显式对照。

---

## 1. 原则

1. **可执行**：每条 Effect 必须能挂到预放置 / `can_place` / 变量形状之一；纯话术不进 IR。
2. **最小正交**：能组合的不新增；成对语义优先（互补或同一原语两端）。
3. **横切一致**：关系类与基数类默认支持同一套 RelScope；空 scope = 全量。
4. **角色对称**：Forbid / Bound 的 teacher|class|course 用同一套形状换 role，避免平行分叉。
5. **active vs planned**：已实现才 `active`；考究结论未落地为 `planned`；明确不做为 `rejected`。
6. **落库门禁高于求解器礼貌**：current 课表必须 `verify_effects` + INV 双绿；
   `partial`≠违反硬约束；`hard_infeasible` 不得标 current。
7. **正规化在 compile 之后、search 之前**：多约束合并语义确定（上限取 min 等），
   求解器与校验器共用 `normalize_effects`。

---

## 1b. normalize 规则（active）

| 规则 | 行为 |
|------|------|
| 多条 `CapTeacherDay` 同 teacher | `max_per_day = min(...)` |
| 未来 Bound 多上限同 key | min；多下限同 key | max |
| 相同 `FixLesson` | 去重 |
| Forbid 同实体 slot 集 | 并集 |
| Mutex/SameSlot `teacher_ids` | 去重后 `<2` → 错误 |
| 未知 Effect 类型 | **fail closed** |

---

## 2. 对照表

| XHSTT（约） | FET 口语（约） | 现网业务 type / Effect | 拟议 |
|---|---|---|---|
| AvoidUnavailableTimes | Not available | `*_unavailable` → Forbid* | **keep**（已角色对称） |
| AvoidClashes | — | 引擎 INV-1/2（无独立 Effect） | **keep 内建**（不另造 Clash Effect） |
| AssignTime | Activity preferred/locked time | `plan_fixed` → FixLesson | **keep** |
| PreferTimes | Preferred times | 无（软） | **defer**（Preference/Weight；本期关闭 soft） |
| LinkEvents | Two activities same time / teachers | `teachers_same_slot` → SameSlot | **keep**；远期 Align |
| （无直接「永不撞」老师对） | Teachers not overlapping | `teachers_mutex` → MutexTeachers | **keep**；远期 NoOverlap |
| LimitBusyTimes (min–max) | Max days / hours | `teacher_max_per_day` → CapTeacherDay | **merge → Count/Bound**（planned） |
| SpreadEvents / Split 相关 | Min days between / not consecutive | INV-10 硬编码「一天一节」 | **→ Count/MinGap**（planned）；INV-10 上收 |
| Event Duration > 1 | Double lessons | 无 | **planned → Block** |
| LimitIdleTimes / ClusterBusyTimes | Gaps / max span | 无 | **defer** |
| PreferResources / 教室 | Room constraints | 非目标（ARCHITECTURE 非目标） | **rejected** |
| AssignResource / 走班 | Students set | 非目标 | **rejected** |
| OrderEvents | Order | 无刚需 | **defer** |
| LimitWorkload | Workload | 近似 Bound(week) | **defer** 或并入 Bound.window=week |

---

## 3. 目标闭包草案（按族）

### 3.1 域（Domain）— active

| Effect | 算法挂钩 | 说明 |
|---|---|---|
| ForbidTeacher / ForbidClass / ForbidCourse | `can_place` 域剪枝 | 禁格；Course 可带可选 class |
| FixLesson | 预放置 | 钉单节 |

### 3.2 关系（Relation）— active

| Effect | 算法挂钩 | RelScope |
|---|---|---|
| MutexTeachers | `can_place` + scoped busy | 必支持；空=全课表 |
| SameSlot | `can_place` + scoped busy + 配额对齐 | 必支持；空=全课表 |

成对：**Mutex ↔ SameSlot**（别撞车 ↔ 锁成同一套格）。

### 3.3 基数（Cardinality）

| 状态 | 形态 | 算法挂钩 |
|---|---|---|
| **active** | `CapTeacherDay(teacher, max)` | 日计数上限 |
| **planned** | `Bound(role, id, window, min?, max?, scope?)` | 按 window 聚合 scope 内节数，夹在 [min,max] |

- `role` ∈ teacher | class | course  
- `window` ∈ day | week（先 day）  
- min/max 至少一端；同一原语两端，不拆 CapMax/CapMin  
- 现网 CapTeacherDay = Bound(teacher, id, day, max=N) 的特例  

### 3.4 形状（Shape）— planned

| Effect | 算法挂钩 | 说明 |
|---|---|---|
| Block(sel, size) | **变量形状**：一次占连续 size 格 | 连堂 |
| MinGap(sel, gap) | `can_place` 最小间隔 | 与 Block **非假互补**；替代笼统 Isolated |
| Count(sel, window, min?, max?) | 终态/剪枝计数 | Bound 泛化；INV-10 → 默认 `Count(class×course, day, max=1)` |

`Block(1)` 不是 MinGap；MinGap = 强制间隔。Isolated 名称 **rejected**（语义含糊）。

### 3.5 目标 IR 收口（ActivitySelector）— planned

下一阶段系统原语（兼容层映射，不抢在门禁前大改 Skill）：

```text
RelScope / ActivitySelector: plan_ids × teacher_ids × class_ids × course_ids × slots
Forbid(selector, slots)           # 合并现 Forbid* 为带 role 或纯 selector
Fix(plan_id, slot)                # 绑定 plan_id，弱化 (class,course) 唯一假设
NoOverlap(sel_a, sel_b)           # 泛化 MutexTeachers（兼容：compile 现仍产 MutexTeachers）
Align(sel_a, sel_b)               # 泛化 SameSlot
Count(sel, window, min?, max?)    # Bound
Block(sel, size)                  # 连堂
MinGap(sel, gap)                  # 间隔
```

迁移：旧 `MutexTeachers` / `SameSlot` 保留为 active 直至 NoOverlap/Align 金标齐备；
`server/app/activity_compat.py` 记录双向映射。INV-10 上收为 Count 前仍为引擎内建。

### 3.6 其它 — rejected / defer

见 §2 与 §5。Preference / Weight **deferred**（软偏好打分未产品化；本期关闭 soft 入口）。

---

## 4. 横切：RelScope

字段（与现 `TeacherRelScope` 同构，日后可改名 `RelScope`）：

- `plan_ids` / `course_ids` / `class_ids` / `slots`  
- 某维 `None` = 不限制；全 `None` = 全量  

| 族 | RelScope |
|---|---|
| Forbid / Fix | 自身已是槽位/钉格；不强制再套一层 |
| Mutex / SameSlot | **默认支持**（active） |
| Bound | **planned：默认支持** |
| Block / Isolated | **planned：可选**（如只对某课连堂） |

---

## 5. 明确不收录（本期）

| 项 | 理由 |
|---|---|
| 教室 / 资源分配 | ARCHITECTURE §1.2 非目标 |
| 走班 / 学生集合 | 非目标 |
| PreferTimes 等软偏好打分体系 | 现有 soft 通路未产品化；defer |
| LimitIdleTimes / 跨天跨度美学 | 非 MVP；defer |
| 百分比课时 | LLM + `weekly_count`，不进 IR |

---

## 6. 成对原则小结

| 对 | 类型 |
|---|---|
| Mutex ↔ SameSlot | 真互补（active；远期 NoOverlap ↔ Align） |
| Bound/Count.min ↔ max | 同一原语两端（planned） |
| Block ↔ MinGap | 真互补（planned；非假 Isolated） |
| Forbid ↔ Fix | 半对（禁域 vs 钉格） |

---

## 7. 待确认（开放问题）

1. Bound/Count.window=week 与「至少 N 节」在搜索中是硬剪枝还是仅终态校验？  
2. MinGap 与 Count(day,max=1) 是否同时需要，还是 INV-10 只映射其一？  
3. Block 与 weekly_count：块数 × size 是否必须整除？余数单节如何处理？  
4. RelScope 是否升到 Forbid 可选「只禁某 plan」？（当前靠 ForbidCourse+class）  
5. Align 是否扩展到「事件组」非老师（XHSTT LinkEvents 更广）？本期倾向 **否**。  
6. **ActivitySelector** 收口节奏：先兼容层映射，再替换 Mutex/SameSlot/INV-10（见 §3.5）。

---

## 8. 与 harness 的关系

- `harness/primitives_registry.py`：本文的机器可读摘要（active / planned / rejected）。  
- `harness/verify_effects.py`：只对 **active** Effect 做独立校验（禁 import scheduler）。  
- planned 金标可 xfail/skip，**不得**对未实现 Effect 假 PASS。  
- 改闭包：先改本文 → 改 registry → 实现 IR/校验/算法/INV。
