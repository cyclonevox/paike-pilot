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

---

## 2. 对照表

| XHSTT（约） | FET 口语（约） | 现网业务 type / Effect | 拟议 |
|---|---|---|---|
| AvoidUnavailableTimes | Not available | `*_unavailable` → Forbid* | **keep**（已角色对称） |
| AvoidClashes | — | 引擎 INV-1/2（无独立 Effect） | **keep 内建**（不另造 Clash Effect） |
| AssignTime | Activity preferred/locked time | `plan_fixed` → FixLesson | **keep** |
| PreferTimes | Preferred times | 无（软） | **defer**（软偏好体系整包后做） |
| LinkEvents | Two activities same time / teachers | `teachers_same_slot` → SameSlot | **keep**；scope 已有 |
| （无直接「永不撞」老师对） | Teachers not overlapping | `teachers_mutex` → MutexTeachers | **keep**；与 SameSlot 成对 |
| LimitBusyTimes (min–max) | Max days / hours | `teacher_max_per_day` → CapTeacherDay（仅 max、仅 teacher、无 scope） | **merge → Bound**（planned） |
| SpreadEvents / Split 相关 | Min days between / not consecutive | INV-10 硬编码「一天一节」 | **split → Isolated**（planned）；INV-10 上收 |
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
| Block(size, scope?) | **变量形状**：一次占连续 size 格 | 连堂 |
| Isolated(scope?) | `can_place` 禁相邻 / 日散布 | 与 Block 成对；承接 INV-10 |

`Block(1)` 不是 Isolated；Isolated = 禁止相邻或强制打散。

### 3.5 其它 — rejected / defer

见 §2 与 §5。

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
| Mutex ↔ SameSlot | 真互补（active） |
| Bound.min ↔ Bound.max | 同一原语两端（planned） |
| Block ↔ Isolated | 真互补（planned） |
| Forbid ↔ Fix | 半对（禁域 vs 钉格） |

---

## 7. 待确认（开放问题）

1. Bound.window=week 与「至少 N 节」在搜索中是硬剪枝还是仅终态校验？  
2. Isolated 是「禁相邻」还是「每天至多 1」还是两者都要可配？  
3. Block 与 weekly_count：块数 × size 是否必须整除？余数单节如何处理？  
4. RelScope 是否升到 Forbid 可选「只禁某 plan」？（当前靠 ForbidCourse+class）  
5. SameSlot 是否扩展到「事件组」非老师（XHSTT LinkEvents 更广）？本期倾向 **否**。

---

## 8. 与 harness 的关系

- `harness/primitives_registry.py`：本文的机器可读摘要（active / planned / rejected）。  
- `harness/verify_effects.py`：只对 **active** Effect 做独立校验（禁 import scheduler）。  
- planned 金标可 xfail/skip，**不得**对未实现 Effect 假 PASS。  
- 改闭包：先改本文 → 改 registry → 实现 IR/校验/算法/INV。
