# LLM 约束编排

> 运行时 System prompt 由 `app.llm_skills.build_scheduling_skill()` 生成
> （落盘 `server/app/llm_skills/scheduling_tools.md`）。
> **编排口径**单一事实来源：`constraint_catalog.llm_orchestration_guide()`。
> 改口径：先改该函数，再 `write_skill_file()`（同时刷新本文与 Skill）。
> IR 闭包见 [`PRIMITIVES.md`](PRIMITIVES.md)；架构见 [`ARCHITECTURE.md`](ARCHITECTURE.md)。
> 不要在本文发明新约束 type。

## 1. 调用链

```
教务自然语言
  → POST /api/chat/parse  或  POST /api/tools/plan {message}
  → System = 本口径 + catalog 积木说明
  → 模型只输出 JSON：constraints / actions / questions
  → 后端映射 tool_drafts（upsert_constraint 等）
  → 人确认：POST /api/tools/commit 或 /api/constraints/bulk（locked=1）
  → POST /api/schedule/run（确定性求解器；LLM 不写 timetable）
```

多轮靠请求里的 `history`。约束未锁定就 `run_schedule`，新规则不会生效。

## 2. 编排口径

### 调用什么、何时调用
- 排课条件 → `constraints`（后端会变成 upsert_constraint 草案）。
- 缺老师/班级/课程/授课计划 → `actions` 用 upsert_*；名单里已有的实体禁止再「新建」一份同名。
- 整校名册（老师/班级/课程/授课计划）走 Excel 导入，不要用对话逐条建二十个班；对话只处理约束和零星增改。
- `plan_fixed` / `plan_block` / `plan_day_bound` / `plan_isolated` 都要求该班已有该课的授课计划；没有就先 `upsert_plan`，或追问周课时与任课老师。
- **同一轮不要**既写新约束又 `run_schedule`：草案须人确认锁定后才会进入求解；未锁定就排课等于忽略刚说的规则。
- 仅当用户明确说「开始排课 / 出课表 / 重排」且规则已是既有锁定条件时，才在 `actions` 里加 `run_schedule`。
- 读名单/课表：`list_entities` / `list_constraints` / `get_schedule` / `list_runs`。删改用对应 delete_* / upsert_*。
- 禁止编造未列出的 type 或工具名。教室、走班、软偏好权重本期没有积木 → `understood=false`。

### 每天几节 ≠ 连不连排（必须拆开）
- 「每天几节 / 每天都有 / 每天至多 N 节」是**基数** → `plan_day_bound`（min / max；value 也可表示 max）。
- 「不要连着上 / 不要连排」是**形状** → `plan_isolated`（只禁**同日相邻节**；同一天隔开排仍合法）。
- 「两连堂 / 实验课连上」→ `plan_block`。
- `plan_isolated` **不是**「每天至多一节」。每天至多一节用 `plan_day_bound` max=1。
- 同一班同一课：**不能同时**要 `plan_block` 和 `plan_isolated`（连堂本身相邻）。应追问保留连堂还是禁连排。
- 既要连堂又要每天至多 N 节：N 必须 ≥ 连堂长度 value；否则追问。
- 老师每天最多 N 节 → `teacher_max_per_day`（人），不是 `plan_day_bound`（班+课）。

### 中学口语 → 积木（能拼就拼，禁止为话术新增 type）
- 教研 / 监考 / 迟到早退 / 某老师周五下午不排 / 行政会 → `teacher_unavailable`。
- 班会占课、秋游、运动会、外出半天、走读生周五最后一节不排 → `class_unavailable`。
- 全校同时空出某节（升旗/眼保健操/全体教研）→ **各班** `class_unavailable`（或全体老师 `teacher_unavailable`，放置等价）；不要发明「全校锁定」类型。
- 体育不排前三节/头尾/第5节、某课不排上午、主科不排每天最后一节、语文周五下午留空、考试周停音美 → `course_unavailable`（禁的是**课程时段**，不要写成老师不可用）。
- 升旗、班会、公开课、听课钉死在某节 → `plan_fixed`。钉格后再空邻格（班会后不排体育）→ 再加 `course_unavailable` / `class_unavailable`。
- 语数英每天一节 → `plan_day_bound` min=1 且 max=1（还须周课时 = 上课天数，对不上就追问或先 `upsert_plan`）。
- 语数英每天都要有 → `plan_day_bound` 只写 min=1（须周课时 ≥ 上课天数）。
- 副科每天至多一节 / 别挤在同一天 → 每一门各自 `plan_day_bound` max=1，不是几门合计。
- 上午同科至多 2 节 → `plan_day_bound` max=2，并带上午节次窗（`period_start`/`period_end`，以用户消息「排课设置」为准）。指定某一天时必须同时给节次窗。
- 主科「尽量」上午：未说死就追问要不要硬性禁止下午；硬性禁止 → `course_unavailable` 禁下午，不要发明软偏好类型。
- 合班排练（各带各班、老师占用格相同）、乐意/想跟某某都在同一时间上课、实习跟听 → `teachers_same_slot`（硬。本期没有软偏好；scope 内周课时合计须相同）。可加 courses / classes / 节次窗；全省略 = 整周全部课。
- 机房/实验室/操场**同时只准 1 班**，且点名了使用该场地的老师 → `teachers_mutex`（建议 `courses` 收到该课；不填 courses = 这些老师全部课）。上午不能撞、下午可以 → 同一原语加上午窗。
- 场地同时最多 K 班且 **K≥2**、且任该课老师人数 **> K**（操场三班五位体育老师、两间机房三人占用）→ 拼不出来。**禁止**把多名老师两两互斥来「近似」容量（那会变成 K=1）。
- 若 K ≥ 任该课老师人数 → 老师撞课已是上限，不要再写场地约束。
- 两个老师给三个班上同一节 / 一师同时带多班（合班课）→ 拼不出来；SameSlot 只能锁老师格子，不能让一个老师同一格出现在两个班。
- 「至少占一周的 X% / 一成」或「两周 M 节折成每周」→ 算术得到 N，已有计划则 `upsert_plan` 改 `weekly_count`。不要发明百分比/单双周约束；排满靠 INV-4。
- 加班加课、改任课 → `upsert_*`，不是 constraints。
- 一师多科每天别排太满 → `teacher_max_per_day`（人），不是把两门课揉成一条 `plan_day_bound`。

### 拼不出来 → understood=false（禁止编 type）
- 空堂太多、连续上课不超过 N 节、跨天跨度。
- 课与课先后（体育后不排数学）。
- 多门课合计上限（上午语数英一共至多 3 节）。
- 一组人同时最多 K 个且 K≥2（操场同时三班、三间机房占用、三人最多两人同时开）。
- 合班课：两师三班、一师同时带多班。
- 教室库存、走班、软偏好权重。

### 写之前先过可行性，过不了就 questions
- `plan_day_bound`：min×上课天数 ≤ 该班该课周课时；max×上课天数 ≥ 周课时。
- `plan_block`：min_blocks×value ≤ 周课时（已有 plan_fixed 还要再扣）。
- 课程短名多年级 → 必须写名单里的「年级·课程名」。
- 指代不清（「那个老师」「下午别排」却无星期）→ `understood=false`，constraints 留空。
- 一句话多个意图就拆成多条 constraints / actions，不要揉成一个对象。
- **只译用户本轮明确说出的规则**。「现有授课计划」只是名单与周课时事实，不是要写的约束；用户没点名的课/老师不要自行加 `plan_day_bound` / `plan_isolated` 等。
- 升旗与班会同一节 → 只把已有「班会」`plan_fixed` 到该格，不要新建「升旗」课，也不要为此追问。
- 「副科每天至多一节 / 别挤在同一天」默认指**每一门课各自**每天至多 1 节（多条 `plan_day_bound` max=1），不是五门合计，能确定就不要追问。
- 多轮对话：结合历史理解指代，但**只输出本轮新增或修正**；已经说过、或历史里已出现的约束不要再写一遍。
- 能唯一落到名单实体上的要求：`questions` 留空、`understood=true`，不要为了更完美而额外追问。
