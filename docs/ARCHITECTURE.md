# paike-pilot v2 架构

本文说明代码为什么这样分层、哪些约束靠代码保证、排课与 Agent 的关键取舍。HTTP 端点、表结构和配置项属于参考内容，放在 [API.md](API.md)。

## 定位

paike-pilot 是 HTTP JSON API 加单个 SQLite 文件，不内置 UI，`/docs` 提供 OpenAPI 页面。

排课结果由确定性代码产出。LLM 只做只读查询、把教务口语转成变更提案、调用沙箱试算和编排人工审批；求解器和校验器不调用 LLM。

数据层采用 Event-Resource 模型：事件是课程、班级集合、教师集合、周课时和资源需求的组合。班级集合与教师集合把合班、多师放进同一模型，资源池容量作为共享约束参与求解，合班和多师场景不需要单独写求解分支。

## 信任模型

Agent 的职责边界由分层约束保证：越宽的层拦截越多，提示词只保留代码无法表达的少量规则。`server/tests/v2/test_inverse_pyramid.py` 和 `scripts/arch_lint.py` 把这套结构称为 Inverse Trust Pyramid。

| 层 | 作用 | 实现 |
|---|---|---|
| Layer 1（最宽） | 非法状态不可表示，代码级拦截 | `domain` 的语义 ID 品牌类型；`SolveResult`、`VerifyReport`、`AgentSessionRecord` 的状态不变量；`agent/guardrails.py` |
| Layer 2 | 静态检查和确定性门禁 | `mypy`、`ruff`、`scripts/arch_lint.py` 的 9 条规则、独立校验器、`evals/` 三档评测 |
| Layer 3 | 短提示词和仓库规则 | `SYSTEM_PROMPT` 不超过 50 行且不超过 1600 字符，`AGENTS.md` 不超过 80 行，不重复工具 schema |
| Layer 4（最窄） | 人工审批 | 审批人看业务 diff、结构化 warnings 和冲突规则 ID |

同一个问题被提醒第二次时，修法是增加或收紧 `scripts/arch_lint.py`、`mypy`、类型不变量、`guardrails.py` 或单测中的一项，不再追加提示词。

### 架构门禁

`scripts/arch_lint.py` 用纯 AST 检查 `server/app/**/*.py`、`evals/**/*.py` 和 `AGENTS.md`，在 `make lint` 和 CI 中执行；`--self-test` 会逐条验证反例。9 条规则：

1. `app.domain` 不依赖 fastapi、starlette、sqlite3、ortools、httpx、openpyxl，也不依赖内层包。
2. `app.verifier` 不依赖 ortools 和 `app.solver`。
3. `app.solver` 不依赖 sqlite3、fastapi、`app.infra`、`app.agent`、`app.api`。
4. `app.commands` 和 `app.queries` 不依赖 fastapi，也不依赖 `app.solver`、`app.verifier`。
5. `app.agent` 不依赖 sqlite3、fastapi、`app.infra`、`app.solver`、`app.verifier`，只能通过端口访问系统。
6. `app.api` 不依赖 sqlite3 和 ortools。
7. 提示词预算：`SYSTEM_PROMPT` 不超过 50 行且不超过 1600 字符，`AGENTS.md` 不超过 80 行。
8. 5 类 Tier-1 规则在 `solver/cpsat.py` 和 `verifier/checker.py` 中都有显式分支。
9. 不导入已删除的 v1 模块：`app.scheduler`、`app.constraint_ir`、`app.v2_proto`、`harness`。

## 领域模型

### 主数据与事件

教师、班级、课程和资源池是主数据，通过事件关联。事件记录 `weekly_count`、`resource_demands`、`tags` 和备注，`class_ids` 与 `teacher_ids` 至少各有一个，`resource_demands` 是资源池到需求量的映射。删除班级或教师时，服务会清理变成悬空的事件；删除课程会级联删除其事件；删除资源池会从所有事件的 `resource_demands` 中移除该池。

### 规则

5 类 Tier-1 原语约束排课结果：

- `availability`：禁止或不鼓励匹配事件占用指定时段。硬规则禁排，软规则按权重罚分。
- `pin`：把匹配事件固定在指定日期的指定节次。
- `cardinality`：按事件、教师、班级或全部对象，在日或周窗口及可选时段窗内限制节数上下界。
- `resource_capacity`：限制共享场地或设备的容量，需求可按单位、班级数或池占用计算。
- `sequence`：约束连堂、禁相邻、同堂或前后忌排。

具体字段和枚举值见 [API.md](API.md#规则)。规则统一带 `id`、`kind`、`hard`、`weight`、`enabled`、`source` 和 `note`；硬规则违反记 hard violation，软规则按 `weight` 计入总罚分。`source` 区分 `manual`、`agent` 和 `preset`。

L0 常识包由 `build_default_school_presets()` 生成，默认设置下包含 6 条 `hard=False`、`source=preset` 的软规则：同科每日均匀、主科尽量排上午、体育后不紧接主科、教师每日节数上限、教师上午与下午饱和上限。后两类半日规则只在对应半日不少于 4 节时生成，主科上午偏好只在存在下午节次时生成。应用预设默认 `overwrite_existing=false`，已有同 ID 规则不会被覆盖。

`custom` 是 Tier-2 预留类型，仓库中只有 `CustomRuleSpec` / `CustomRuleHook` 契约，没有脚本执行器。

### SQLite 持久化

数据库是单个 SQLite 文件，表结构和约束见 [API.md](API.md#sqlite-数据模型)。几项设计决策：

- `schedule_runs.events_snapshot_json` 保存求解输入事件快照及班级/教师显示名，历史版本查询与 Excel 导出按快照还原事件元数据、未排课表和班级/教师页签，不受后续主数据删除或改名影响；旧行快照为 NULL 时回退读取当前事件表。快照缺少被该版本 `timetable`/`unplaced` 引用的事件时报 `CORRUPT_EVENTS_SNAPSHOT`，不静默丢行。
- `timetable` 和 `unplaced` 按 `run_id` 级联删除，`timetable.event_id` 不设外键，后续修改或删除事件不会影响历史课表版本。
- `schedule_runs` 用 `is_current` 标记当前版本，最多保留 20 条记录。
- `agent_sessions.guardrail_cursor` 只由服务端在 `approve` 或 `reject` 后推进，用于确定跨轮护栏需要检查的用户消息范围。

## 求解与独立校验

### 求解

`CPSATSolver` 使用 OR-Tools CP-SAT，按字典序分阶段求解：

1. 硬约束全部满足，优化软规则罚分与扰动成本。
2. 阶段 1 不可行且请求允许 `allow_partial` 时，先最小化未排课时数，单位权重。
3. 固定最小未排数后，再优化软规则罚分与扰动成本。

`allow_partial` 只放宽课时缺口，不降低硬 `sequence` 连堂要求的块数；凑不出硬连堂时即使允许 partial 也返回 `INFEASIBLE`。默认时间上限 30 秒、8 个 worker、`seed=42`、`perturbation_weight=50`；运行请求可以覆盖 `seed` 和 `perturbation_weight`。

冲突诊断 `diagnose_conflicts` 只检查可行性，用规则启用与否作为假设字面量，通过 `SufficientAssumptionsForInfeasibility` 取得冲突规则 ID。

热启动对比由 `compute_diff` 生成 `ScheduleDiff`：`moved_count` 是每个事件移出与移入格数较大值之和，`moved_ratio` 以基准课表格数为分母（有基准时用基准，否则用新课表）。`moved_ratio > 0.10` 或 `moved_count > 20` 时触发 `churn_warning`；阈值定义在 `domain/models.py` 的 `DEFAULT_CHURN_RATIO_THRESHOLD` 和 `DEFAULT_CHURN_COUNT_THRESHOLD`。

### 独立校验

`ScheduleVerifier` 不导入 `app.solver` 和 ortools，只接收 domain 对象与 placements/unplaced 原始结果，独立检查时段边界、引用完整性、教师和班级冲突、配额守恒、5 类规则硬约束，并重算软罚分。`VerifyReport.passed` 等价于没有 hard violation。

校验器不读取求解器给出的总罚分做比较；两者软罚分一致由 `server/tests/v2/test_verifier.py` 的 `test_solver_and_verifier_soft_penalty_parity_all_primitives` 对拍。

落库门禁在 `SQLiteCommandService.run_schedule`：先求解，再调用校验器。校验通过后在一个事务内写入 `schedule_runs`、`timetable`、`unplaced` 并切换 current。求解状态 `UNKNOWN`、`MODEL_INVALID`、`INFEASIBLE` 和校验失败都抛错且不写库，错误码见 [API.md](API.md#错误响应)。`PARTIAL` 在硬约束全部通过时允许落库。

## Agent 与人工审批

`AgentRuntime` 驱动 ReAct 循环，默认最多 8 步。模型可用 6 个工具：`query_roster`、`query_rules`、`query_schedule` 只读查询；`dry_run_solve` 在内存快照上应用候选 mutations 并运行求解器、校验器和冲突诊断；`propose_changes` 生成待审批提案并进入 `waiting_approval`；`ask_user` 返回澄清问题并结束本轮。

模型不能直接写库。写操作以 `Mutation` 列表提交，`approve` 时在单个事务中应用；如果提案的 `base_run_id` 已不是当前版本，返回 `STALE_PROPOSAL` 且不写库。应用成功后，提案 `auto_run_schedule=true`（默认）时会自动调用 `run_schedule(base_run_id=提案基准)` 生成新版本，为 `false` 时只落变更；自动重排失败时变更已落库，当前课表保持不变，`ApprovalResult.schedule_error` 和 `summary` 会说明失败，供人工诊断或回滚。`reject` 记录理由但不写库。

会话处于 `waiting_approval` 时再次发送消息不会启动新一轮推理，直接返回同一个待审批提案。护栏和工具约定详见 [LLM.md](LLM.md)。

## 当前边界

服务没有内置 UI，也没有后台任务队列；数据存放在单个 SQLite 文件。冲突诊断返回冲突规则 ID、原因和求解统计，不自动修改规则。Tier-2 自定义规则执行器未实现。
