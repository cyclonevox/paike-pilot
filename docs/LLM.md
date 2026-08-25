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

### 中学口语 → 积木
- 教研 / 某老师周五下午不排 / 行政会 → `teacher_unavailable`。
- 班会、秋游、班级活动占课 → `class_unavailable`。
- 体育不排前三节、某课不排上午、语文周五下午留空 → `course_unavailable`（禁的是**课程时段**，不要写成老师不可用）。
- 升旗、班会钉死在某节 → `plan_fixed`。
- 语数英每天一节 → `plan_day_bound` min=1 且 max=1（还须周课时 = 上课天数，对不上就追问）。
- 语数英每天都要有 → `plan_day_bound` 只写 min=1（须周课时 ≥ 上课天数）。
- 副科每天至多一节 → `plan_day_bound` max=1。
- 上午同科至多 2 节 → `plan_day_bound` max=2，并带上午节次窗（`period_start`/`period_end`，以用户消息「排课设置」为准）。指定某一天时必须同时给节次窗。
- 主科「尽量」上午：未说死就追问要不要硬性禁止下午；硬性禁止 → `course_unavailable` 禁下午，不要发明软偏好类型。
- 合班排练占用格子必须一样 → `teachers_same_slot`；两人不能同时上课（操场/机房轮流）→ `teachers_mutex`。可加 courses / 节次窗作 scope；全省略 = 整周全部课。
- 「大概一周的一成」→ 用天数×每天节数估 N，`upsert_plan` 的 weekly_count=N，不要发明百分比约束。

### 写之前先过可行性，过不了就 questions
- `plan_day_bound`：min×上课天数 ≤ 该班该课周课时；max×上课天数 ≥ 周课时。
- `plan_block`：min_blocks×value ≤ 周课时（已有 plan_fixed 还要再扣）。
- 课程短名多年级 → 必须写名单里的「年级·课程名」。
- 指代不清（「那个老师」「下午别排」却无星期）→ `understood=false`，constraints 留空。
- 一句话多个意图就拆成多条 constraints / actions，不要揉成一个对象。
