# 排课 IR 原语闭包考究

> 设计权威：改闭包先改本文，再改 `harness/primitives_registry.py`，最后才动
> `constraint_ir` / `scheduler` / catalog / INV。
> 不照搬 XHSTT / FET，但必须显式对照。面向**中国普通中学行政班**（非走班、非教室资源）。

---

## 1. 原则

1. **可执行**：每条 Effect 必须能挂到预放置 / `can_place` / 变量形状之一；纯话术不进 IR。
2. **最小正交**：能组合的不新增；成对语义优先（互补或同一原语两端）。
3. **横切一致**：关系类与基数类默认支持同一套 RelScope；空 scope = 全量。
4. **角色对称**：Forbid / Bound 的 teacher|class|course 用同一套形状换 role，避免平行分叉。
5. **active vs planned**：已实现才 `active`；考究结论未落地为 `planned`；明确不做为 `rejected`。

---

## 2. 对照表（含中学口语）

| XHSTT（约） | 中学教务口语 | 现网 type / Effect | 拟议 |
|---|---|---|---|
| AvoidUnavailableTimes | 教研/行政不排、周五下午不排 | `*_unavailable` → Forbid* | **keep** |
| AvoidClashes | 老师/班级不撞课 | 引擎 INV-1/2 | **keep 内建** |
| AssignTime | 班会/升旗钉死 | `plan_fixed` → FixLesson | **keep** |
| PreferTimes | 主科尽量上午、体美尽量下午 | 无（软） | **defer**；硬需求用 ForbidCourse 禁时段 |
| LinkEvents | 合班排练同堂；乐意跟某某同一时间上课 | `teachers_same_slot` → SameSlot | **keep**（乐意本期当硬同堂；无 PreferTimes） |
| Teachers not overlapping | 操场/机房老师别撞 | `teachers_mutex` → MutexTeachers | **keep**（教室本身 rejected） |
| LimitBusyTimes | 老师每天最多 N 节；某课每天至多/至少 N 节 | `teacher_max_per_day` / `plan_day_bound` → **Bound** | **active** |
| SpreadEvents | 语文不要连着上 | `plan_isolated` → **Isolated** | **active**（仅禁相邻） |
| Event Duration > 1 | 体育/实验两连堂 | `plan_block` → Block | **keep** |
| — | 语数英每天都有 / 每天一节 | Bound window=day 的 min/max | **active**（不是 Isolated） |
| LimitIdleTimes | 老师别空堂太多 | 无 | **defer** |
| 教室 / 走班 | 专用教室、新高考走班 | 非目标 | **rejected** |

中学里「每天几节」是**基数**，「连不连排」是**形状**，不要合成一条原语。
覆盖面靠**组合**，不靠给每句教务口语加 type。求解器只实现 §3 的 Effect。

### 2.1 组合覆盖（先拼，不新增 Effect）

| 教务口语（举例） | 组合 |
|---|---|
| 乐意/必须跟某某同一时间；合班排练（各带各班）；实习教师跟听 | SameSlot（可加 course/class/节次窗） |
| 操场/机房/实验室**同时只准 1 班** | MutexTeachers（使用该室的老师，建议 course scope） |
| 机房只有一间、点名的信息技术老师不能同时 | MutexTeachers + 信息技术 courses |
| 场地同时最多 K 班（K≥2）且老师数 > K | **拼不出来**（互斥会收成 K=1） |
| 两师三班 / 一师同时多班合班课 | **拼不出来**（事件模型没有合班） |
| 上午不能撞、下午可以 | Mutex + RelScope.slots |
| 全校升旗/眼保健操/全体教研空出某节 | 各班 ForbidClass，或全体 ForbidTeacher（放置等价） |
| 秋游/运动会/外出半天；走读生周五最后一节不排 | ForbidClass |
| 教研/监考/迟到早退/行政会 | ForbidTeacher |
| 体育不排头尾/不排上午/不排第 5 节；主科不排每天最后一节 | ForbidCourse（禁的是课，不是老师） |
| 主科硬性只排上午 | ForbidCourse 禁下午（「尽量」不是硬约束 → 本期追问） |
| 考试周停音美；某天不排实验 | ForbidCourse 那些天 |
| 班会/公开课/听课钉死 | FixLesson |
| 钉死后再空出邻格（班会后不排体育） | FixLesson + ForbidCourse/ForbidClass |
| 每天都有 / 每天恰好一节 / 副科每天至多一节 | Bound day min/max；周课时对不上先改配额 |
| 某课上午至多 N 节 | Bound + 节次窗 |
| 老师每天最多 N 节；兼课别排太满 | Bound(teacher, day, max) |
| 不要连排 | Isolated |
| 实验/体育两连堂 | Block；余数仍是单节 |
| 占一周 X%；两周 M 节折每周 | 算术 → 改 `weekly_count`（INV-4 排满） |
| 加班加课、改任课老师 | upsert_*，不是约束 |
| 一师多科 | 多条 plan，INV-1 自然错开 |

连堂与禁相邻、Bound.max < Block.size，是组合非法，不是缺 type。

### 2.2 拼不出来（本期追问，禁止编 type）

空堂过多、连续上课不超过 N、课与课先后（体育后不排数学）、多门课合计上限（上午主科一共至多 3）、一组人同时最多 K 个（K≥2，含操场同时三班）、合班课（两师三班、一师同时多班）、教室库存、走班、软偏好权重。

---

## 3. 闭包（按族）

### 3.1 域（Domain）— active

| Effect | 算法挂钩 | 说明 |
|---|---|---|
| ForbidTeacher / ForbidClass / ForbidCourse | `can_place` 域剪枝 | 禁格；Course 可带可选 class |
| FixLesson | 预放置 | 钉单节 |

### 3.2 关系（Relation）— active

| Effect | 算法挂钩 | RelScope |
|---|---|---|
| MutexTeachers | `can_place` + scoped busy（每格） | 必支持；空=全课表 |
| SameSlot | 同等 duration 活动锁步同一起点 | 必支持；空=全课表 |

成对：**Mutex ↔ SameSlot**。

### 3.3 基数（Cardinality）— active

| Effect | 形态 | 算法挂钩 |
|---|---|---|
| **Bound** | `Bound(role, id, window, min?, max?, scope?)` | max：`can_place` 硬剪枝；min：搜索终态（`remaining=[]`）校验 |

- `role` ∈ teacher | class | course  
- `window` ∈ day | week  
- min/max 至少一端；同一原语两端，不拆 CapMax/CapMin  
- 现网 `teacher_max_per_day` = Bound(teacher, id, day, max=N)  
- 现网 `plan_day_bound` = Bound(course, id, day, min?, max?, scope=该班 [+ 可选节次窗])  

**已决**：week 的 min 与 day 的 min 都不在搜索中途假装「已经不够」；max 一律剪枝。day 的 min 在完整指派上逐日检查（scope.slots 非空则只检查窗内出现的星期）。

`CapTeacherDay` **不再**作为独立 Effect（已并入 Bound）。

### 3.4 形状（Shape）— active

| Effect | 算法挂钩 | 说明 |
|---|---|---|
| Block | 变量形状：一次占连续 size 格 | `plan_block`；INV-15 |
| Isolated | `can_place` 禁**同日相邻节** | `plan_isolated`；INV-17 |

`Block(1)` 不是 Isolated。Isolated **只**表示禁相邻，不表示「每天至多 1」——后者用 Bound max=1。

同一 (class, course) 不得同时 `plan_block` 与 `plan_isolated`（连堂自身相邻）。Bound max < Block.size 同样非法。

`weekly_count` 是格配额。至少 K 次 size 连堂 → K 个 Block + 余数单节。`K×size` 超过剩余周课时 → 硬失败。

---

## 4. RelScope

字段（`TeacherRelScope`）：`plan_ids` / `course_ids` / `class_ids` / `slots`；某维 `None` = 不限制。

| 族 | RelScope |
|---|---|
| Forbid / Fix | 自身已是槽位/钉格 |
| Mutex / SameSlot | **默认支持** |
| Bound | **默认支持**（`plan_day_bound` 用 class + 可选上午/下午窗） |
| Block / Isolated | 身份是 (class, course)，不另套 RelScope |

---

## 5. 明确不收录（本期）

| 项 | 理由 |
|---|---|
| 教室 / 资源分配 | ARCHITECTURE 非目标；专用教室用老师 Mutex 近似 |
| 走班 / 学生集合 | 非目标 |
| PreferTimes 软偏好 | 未产品化；硬「体育不排前三节」用 ForbidCourse |
| LimitIdleTimes / 跨天跨度 | 非 MVP |
| 百分比课时 | LLM 算术：`N = round(天数×每天节数×p/100)`，再 `upsert_plan` 改 `weekly_count`；排满靠 INV-4 | **rejected as Effect** |
| Isolated.max_per_day | 与 Bound 重复，不做 |

---

## 6. 成对原则

| 对 | 类型 |
|---|---|
| Mutex ↔ SameSlot | 真互补 |
| Bound.min ↔ Bound.max | 同一原语两端 |
| Block ↔ Isolated | 真互补（连堂 ↔ 禁相邻） |
| Forbid ↔ Fix | 半对 |

---

## 7. 开放问题

1. **已决**：Bound min 终态校验；max 硬剪枝。  
2. **已决**：Isolated = 禁相邻；每天至多/至少 N 节走 Bound。  
3. **已决**：Block 与 weekly_count — 见 §3.4。  
4. RelScope 升到 Forbid「只禁某 plan」？当前靠 ForbidCourse+class。  
5. SameSlot 扩到非老师事件组？本期否。

---

## 8. 与 harness / LLM 的关系

- `harness/primitives_registry.py`：本文的机器可读摘要。  
- `harness/verify_effects.py`：只对 **active** Effect 独立校验（禁 import scheduler）。  
- 改闭包：先改本文 → 改 registry → 实现 IR/校验/算法/INV。
- LLM 选型（「每天几节」vs「不要连排」等）不得另写一套：见
  [`docs/LLM.md`](LLM.md) / `constraint_catalog.llm_orchestration_guide`。
