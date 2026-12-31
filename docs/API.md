# API 参考

除 `/healthz` 外，所有端点前缀为 `/api/v2`，请求和响应使用 JSON，Excel 导入导出除外。交互式 OpenAPI 页面在 `/docs`。

## 错误响应

业务错误统一返回：

```json
{"code": "RULE_NOT_FOUND", "detail": "规则不存在：r1", "details": {"id": "r1"}}
```

`details` 始终是对象，没有附加字段时为 `{}`。HTTP 状态码映射：

| 状态码 | 错误码 |
|---|---|
| 400 | `CONFIRM_REQUIRED`，以及未命中下列规则的 `DomainError` |
| 404 | 所有 `*_NOT_FOUND` 错误码，以及 `NO_SCHEDULE` |
| 409 | `CONSTRAINT_VIOLATION`、`VERIFICATION_FAILED`、`PERSIST_FAILED`、`SCHEDULE_INFEASIBLE`、`SOLVER_UNAVAILABLE`、`SOLVER_UNKNOWN`、`SETTINGS_CONFLICT_WITH_PIN`、`CONFLICT`、`DUPLICATE`、`STALE_PROPOSAL` |
| 413 | `FILE_TOO_LARGE` |
| 422 | `PIN_OUT_OF_RANGE`、`CONFLICTING_TARGET_ID`、`SOLVER_MODEL_INVALID`、所有 `INVALID_*`（含 `INVALID_PAYLOAD`、`INVALID_RULE`、`INVALID_RULE_JSON`、`INVALID_ARGUMENTS`、`INVALID_MUTATION`、`INVALID_EXCEL`） |
| 422 | FastAPI 请求校验失败，错误码 `VALIDATION_ERROR`，`details.errors` 含字段级错误 |

### 健康检查

`GET /healthz` 返回：

```json
{"status": "ok", "llm": {"provider": "env", "model": "deepseek-chat", "api_style": "chat"}}
```

`llm.provider` 取 `env`、`opencode-zen`、`opencode-go` 或 `none`。未配置凭据时 `provider` 为 `none`，`model` 和 `api_style` 为 `null`。响应不包含 Key。

## 主数据与设置

### 设置

`GET /settings` 返回当前设置；`PUT /settings` 接收部分字段补丁，在单个 `BEGIN IMMEDIATE` 事务中与当前设置合并后校验。未知字段或非法值返回 `INVALID_PAYLOAD` 422。若已有启用的 `pin` 规则在新时段范围外，返回 `SETTINGS_CONFLICT_WITH_PIN` 409，本次修改不生效。

| 字段 | 类型 | 默认值 | 约束 |
|---|---|---|---|
| `days_per_week` | int | 5 | 1 到 7 |
| `periods_per_day` | int | 8 | 1 到 16 |
| `morning_periods` | int | 4 | 0 到 16，且不大于 `periods_per_day` |

### 主数据端点

资源池路径前缀是 `/resources`，其余为 `/teachers`、`/classes`、`/courses`、`/events`。创建用 `POST`（201），更新用 `PUT /{id}`；`PUT` 以路径 `id` 覆盖请求体中的 `id`。删除返回 `{"ok": true, "id": "<id>"}`。

| 资源 | 列表查询参数 | 请求与响应字段 |
|---|---|---|
| 教师 `/teachers` | `name`（精确匹配） | `id`、`name`（非空）、`note` |
| 班级 `/classes` | `grade` | `id`、`name`、`grade`（均非空）、`note`；`name` 全局唯一 |
| 课程 `/courses` | `grade` | `id`、`name`、`grade`（均非空）、`note`；`(name, grade)` 唯一 |
| 资源池 `/resources` | 无 | `id`、`name`（非空且唯一）、`capacity`（整数，最小 1）、`note` |
| 事件 `/events` | `grade`、`class_id`、`teacher_id`、`course_short` | `id`、`course_id`、`class_ids`、`teacher_ids`、`weekly_count`（最小 1）、`resource_demands`（池 ID 到正整数）、`tags`、`note`；响应附带由课程派生的 `course_name`、`course_short`、`grade` |

所有模型拒绝未知字段，空数组的 `class_ids` 或 `teacher_ids` 校验失败；`class_ids`、`teacher_ids` 自动去重。删除行为：

- 删除教师或班级会删除相关成员关系，并清理因此变成空班集合或空师集合的事件。
- 删除课程会通过外键级联删除该课程下的事件。
- 删除资源池会从所有事件的 `resource_demands` 中移除该池。

`POST /reset` 需要请求体 `{"confirm": true}`；缺少该字段返回 `CONFIRM_REQUIRED` 400。成功后清空主数据、规则、排课版本和 Agent 会话，并把设置重置为默认值。

## 规则

| 端点 | 说明 |
|---|---|
| `GET /rules` | 列表，可按 `enabled`、`source`（`manual`/`agent`/`preset`）、`kind` 过滤 |
| `POST /rules` | 创建或按 `id` 覆盖，201 |
| `GET /rules/{rule_id}` | 单条查询 |
| `PUT /rules/{rule_id}` | 更新，路径 `id` 覆盖请求体 `id` |
| `DELETE /rules/{rule_id}` | 删除，返回 `{"ok": true, "id": "..."}` |
| `POST /rules/{rule_id}/toggle` | 请求体 `{"enabled": true/false}`，严格要求 JSON 布尔 |
| `POST /rules/presets/apply` | 应用 L0 预设；请求体可省略，可选 `{"overwrite_existing": true}`，严格 JSON 布尔；返回 `{"count": N, "applied": [...]}` |

规则公共字段：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `id` | string | 必填 | 非空 |
| `kind` | string | 必填 | `availability`、`pin`、`cardinality`、`resource_capacity`、`sequence`、`custom` |
| `hard` | bool | `true` | 硬规则违反记 hard violation；软规则按权重罚分 |
| `weight` | int | 10 | 不小于 0 |
| `enabled` | bool | `true` | 停用后求解器与校验器跳过该规则 |
| `source` | string | `manual` | `manual`、`agent` 或 `preset` |
| `note` | string | `""` | 备注 |

### 选择器

`EventSelector` 支持 `event_ids`、`teacher_ids`、`class_ids`、`course_ids`、`course_names`、`course_shorts`、`grades`、`tags`，每个字段省略或为 `null` 表示不限制；同一字段给出数组时，要求事件在对应维度命中其一（教师、班级、标签按集合是否有交集判断），多个字段之间取交集。数组不能为空。

`SlotSelector` 支持 `days`（1 到 7）和 `periods`（1 到 16），省略或 `null` 表示全部日期或全部节次；数组不能为空，重复值自动去重排序，超出当前 `settings` 范围的时段在展开时忽略。

### 5 类规则字段

| `kind` | 字段 |
|---|---|
| `availability` | `selector`、`slots`：硬规则禁止匹配事件落入所选时段，软规则按落入节数罚分 |
| `pin` | `selector`（必填）、`day`（1 到 7）、`period`（1 到 16）：把每个匹配事件固定在指定时段 |
| `cardinality` | `selector`、`group_by`（`event`/`teacher`/`class`/`all`）、`window`（`day`/`week`，默认 `day`）、`min_n`/`max_n`（至少一个，均不小于 0 且 `min_n <= max_n`）、`slots` |
| `resource_capacity` | `selector`、`capacity`（不小于 1）、`demand_mode`（`unit`/`class_count`/`pool`，默认 `unit`）、`pool_id`（`demand_mode=pool` 时必填）、`slots` |
| `sequence` | `mode`（`block`/`isolated`/`same_slot`/`no_follow`）、`selector`、`groups`（`same_slot` 至少 2 个，`no_follow` 恰好 2 个）、`size`（2 到 8，默认 2）、`min_blocks`（默认 1）、`slots` |
| `custom` | `engine`（`starlark`/`restricted_python`，默认 `starlark`）、`source_code`（非空）：Tier-2 预留契约，当前没有执行器，求解器和校验器不处理 |

`sequence` 四种模式的语义：

- `block`：匹配事件需要组成至少 `min_blocks` 个长度为 `size` 的连堂块；硬规则下不因 `allow_partial` 放宽。
- `isolated`：同一事件在同一天不能占相邻节次。
- `same_slot`：`groups` 中各组占用完全相同的时段集合。
- `no_follow`：对每个班级，`groups[1]` 不能紧接在 `groups[0]` 之后。

`resource_capacity` 的需求计算：`unit` 每节固定占 1，`class_count` 按事件班数占用量，`pool` 按所匹配事件的 `resource_demands[pool_id]` 之和。

### L0 预设

`POST /rules/presets/apply` 按当前设置生成以下软规则（`hard=false`、`source=preset`），默认设置（每天 8 节、上午 4 节）下共 6 条：

| 规则 ID | 原语 | 默认权重 | 效果与生成条件 |
|---|---|---|---|
| `preset_even_daily_spread` | `cardinality` | 8 | 按事件、按天，`max_n=1` |
| `preset_core_prefer_morning` | `availability` | 10 | 课程简称属于语文、数学、英语的事件尽量不排下午；存在下午节次时生成 |
| `preset_no_core_after_pe` | `sequence` | 6 | `no_follow`，体育课后尽量不紧接语文、数学、英语 |
| `preset_teacher_daily_load` | `cardinality` | 12 | 按教师、按天，`max_n=5` |
| `preset_teacher_morning_saturation` | `cardinality` | 5 | 按教师、按天、限定上午时段，`max_n=上午节数-1`；上午不少于 4 节时生成 |
| `preset_teacher_afternoon_saturation` | `cardinality` | 5 | 按教师、按天、限定下午时段，`max_n=下午节数-1`；下午不少于 4 节时生成 |

`overwrite_existing=false`（默认）跳过已存在同 ID 的规则；为 `true` 时用预设覆盖同 ID 规则，包括原本为硬规则的手工规则。

## 排课

### 求解与版本

`POST /schedule/run` 请求体可省略：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `base_run_id` | string 或 null | `null` | 基准版本；不存在返回 `RUN_NOT_FOUND` 404；提供后启用热启动扰动成本与 diff |
| `allow_partial` | bool | `true` | 允许为不可排课时生成 `PARTIAL` |
| `perturbation_weight` | int | 50 | 相对基准版本的扰动权重，不小于 0 |
| `seed` | int | 42 | CP-SAT 随机种子 |
| `note` | string 或 null | `null` | 版本备注 |

成功返回 `{"run": ScheduleRunRecord, "result": SolveResult}`，并切换 `is_current`。求解状态与落库行为：

| 状态 | 含义 | HTTP 行为 |
|---|---|---|
| `OPTIMAL` / `FEASIBLE` | 硬约束满足且全部事件已排 | 落库 |
| `PARTIAL` | 硬约束满足、存在未排课时 | 落库，`unplaced` 记录缺口和原因 |
| `INFEASIBLE` | 硬约束不可满足 | `SCHEDULE_INFEASIBLE` 409，不落库 |
| `UNKNOWN` | 求解超时或未判定 | `SOLVER_UNKNOWN` 409，不落库 |
| `MODEL_INVALID` | 模型构建无效 | `SOLVER_MODEL_INVALID` 422，不落库 |

校验器返回 hard violation 时返回 `VERIFICATION_FAILED` 409，不落库；落库事务失败返回 `PERSIST_FAILED` 409。求解器不可用返回 `SOLVER_UNAVAILABLE` 409。

`GET /schedule/runs` 返回 `{"runs": [...], "current_run_id": ...}`，按插入顺序倒序（最新在前），最多保留 20 条；超出时删除更早的记录。`POST /schedule/revert` 请求体 `{"run_id": "..."}`，把指定历史版本切回 `is_current`，返回 `{"run": ScheduleRunRecord}`；版本不存在返回 `RUN_NOT_FOUND`。

`GET /schedule/current` 接受 `run_id`、`class_id`、`teacher_id`。不传 `run_id` 时返回当前版本，没有当前版本则 `run` 为 `null`；传入不存在的 `run_id` 返回 `RUN_NOT_FOUND` 404。响应 `{"run": ScheduleRunRecord|null, "placements": [...], "unplaced": [...]}`；按 `class_id` 或 `teacher_id` 过滤时，`placements` 和 `unplaced` 都只保留涉及该班级或教师的事件。历史版本的课程名、简称、年级、事件班级/教师及其显示名来自 `events_snapshot_json`；旧快照缺失班级/教师显示名时回退当前主数据，已删除实体退化为 ID。`events_snapshot_json` 缺少被该版本 `timetable` 或 `unplaced` 引用的事件时返回 `CORRUPT_EVENTS_SNAPSHOT`，不静默丢行；快照为 `NULL` 的旧行仍回退当前事件表。

`ScheduleRunRecord` 字段：`run_id`、`base_run_id`、`status`（`OPTIMAL`/`FEASIBLE`/`PARTIAL`）、`placed`、`unplaced_count`、`soft_penalty`、`diff`、`seed`、`note`、`is_current`、`created_at`。

`SolveResult` 字段：`status`、`placements`、`unplaced`、`soft_penalties`、`total_soft_penalty`、`stats`、`conflict_rule_ids`、`diff`。状态不变量由模型强制：`INFEASIBLE`、`UNKNOWN`、`MODEL_INVALID` 不得带 `placements`；`OPTIMAL`、`FEASIBLE` 不得带 `unplaced`；`PARTIAL` 必须有 `unplaced`。`SolveStats` 含 `status`、`wall_time_sec`、`num_variables`、`num_constraints`、`num_branches`、`num_conflicts`、`objective_value`。

`ScheduleDiff` 字段：`moved_count`、`total_count`、`moved_ratio`、`affected_class_ids`、`affected_teacher_ids`、`soft_penalty_delta`、`churn_warning`、`changes`（每项含 `event_id`、`course_name`、`class_ids`、`teacher_ids`、`removed_slots`、`added_slots`）。`moved_ratio > 0.10` 或 `moved_count > 20` 时 `churn_warning=true`。

### 沙箱试算

`POST /schedule/dry-run` 请求体可省略：

| 字段 | 类型 | 默认值 |
|---|---|---|
| `candidate_mutations` | `Mutation` 数组 | `[]` |
| `base_run_id` | string 或 null | `null` |
| `allow_partial` | bool | `true` |

返回 `{"base_run_id": ..., "mutation_count": N, "report": DryRunReport}`。试算只改内存快照，不写库。`DryRunReport` 字段：`feasible`、`status`、`placed_count`、`unplaced`、`conflict_rule_ids`、`conflict_notes`、`soft_penalties`、`total_soft_penalty`、`soft_penalty_delta`、`diff`、`churn_warning`、`verifier_passed`、`verifier_violations`、`wall_time_sec`。只有状态为 `OPTIMAL` 或 `FEASIBLE` 且没有 `unplaced` 时 `feasible=true`。

`Mutation` 字段：`op`、`payload`、`summary`。`op` 取值：`update_settings`、`upsert_teacher`、`delete_teacher`、`upsert_class`、`delete_class`、`upsert_course`、`delete_course`、`upsert_resource_pool`、`delete_resource_pool`、`upsert_event`、`delete_event`、`upsert_rule`、`toggle_rule`、`delete_rule`、`apply_presets`。`payload` 可以直接放实体字段，也可以只含一个包装键（`settings`、`teacher`、`class`、`course`、`resource_pool`、`event`、`rule`）。

### 冲突诊断

`POST /schedule/diagnose` 请求体可省略，字段 `candidate_mutations`（默认 `[]`）和 `time_limit_sec`（默认 15.0）。返回：

```json
{
  "status": "infeasible",
  "feasible": false,
  "reason": "rule_conflict",
  "message": "存在硬规则冲突",
  "conflict_rule_ids": ["rule_a"],
  "facts": {"event_count": 10, "rule_count": 4},
  "stats": {"status": "INFEASIBLE", "wall_time_sec": 0.12}
}
```

`status` 取 `feasible`、`infeasible`、`unknown`、`model_invalid`；`reason` 取 `null`、`rule_conflict`、`physical_overload`、`solver_unknown`、`model_invalid`。不可行且返回了冲突规则 ID 时 `reason=rule_conflict`，没有冲突规则 ID 时为 `physical_overload`，表示容量或课时总量超载。

## Agent

所有端点前缀 `/api/v2/agent`。

| 端点 | 请求 | 响应 |
|---|---|---|
| `GET /sessions/{session_id}` | 无 | `AgentSessionRecord`；不存在返回 `SESSION_NOT_FOUND` 404 |
| `POST /sessions/{session_id}/message` | `{"message": "..."}` | `AgentTurnResponse`；空白消息返回 `INVALID_PAYLOAD` |
| `POST /sessions/{session_id}/approve` | 无请求体 | `ApprovalResult` |
| `POST /sessions/{session_id}/reject` | 可选 `{"reason": "..."}` | `AgentTurnResponse` |

尚未存在的 `session_id` 在收到首条消息时自动创建。会话状态为 `waiting_approval` 时，新消息不会启动推理，直接返回当前 `pending_proposal`。`GET /sessions/{session_id}` 返回包含 `session_id`、`status`、`messages`、`pending_proposal`、`guardrail_cursor`、`updated_at` 的记录。

`AgentTurnResponse` 字段：`session_id`、`status`（`idle`/`waiting_approval`/`completed`）、`reply`、`proposal`、`questions`、`tool_trace`。`Proposal` 字段：`proposal_id`、`summary`、`mutations`、`base_run_id`、`dry_run`、`auto_run_schedule`、`warnings`。

`ApprovalResult` 字段：`session_id`、`approved`、`applied_count`、`run_id`、`status`、`summary`、`diff`、`schedule_error`。审批时若提案基准已不是当前版本，返回 `STALE_PROPOSAL` 409。自动重排失败时 `approved=true`、`schedule_error` 非空，已应用的变更不回滚。

## Excel 导入导出

端点前缀 `/api/v2/io`。

| 端点 | 说明 |
|---|---|
| `GET /master.xlsx` | 导出主数据工作簿 |
| `POST /master.xlsx?replace_existing=false` | 上传 `multipart/form-data` 的 `file` 字段导入主数据；`replace_existing=true` 时在单个事务内清空并导入，任一失败整单回滚 |
| `GET /timetable.xlsx?run_id=...` | 导出课表；不传 `run_id` 时使用当前版本，没有当前版本返回 `NO_SCHEDULE` 404，指定版本不存在返回 `RUN_NOT_FOUND` 404 |

上传上限：文件本体 10 MB；multipart 请求总大小上限为 10 MB + 64 KB。超过上限在解析前或读取流时即返回 `FILE_TOO_LARGE` 413。

### master.xlsx

包含 6 张工作表：

| 工作表 | 列 |
|---|---|
| `Settings` | `key`、`value` |
| `Teachers` | `id`、`name`、`note` |
| `Classes` | `id`、`name`、`grade`、`note` |
| `Courses` | `id`、`name`、`grade`、`note` |
| `ResourcePools` | `id`、`name`、`capacity`、`note` |
| `Events` | `id`、`course_id`、`class_ids`、`teacher_ids`、`weekly_count`、`resource_demands`、`tags`、`note` |

`class_ids`、`teacher_ids`、`tags` 用逗号分隔；`resource_demands` 用逗号分隔的 `池ID:数量` 表示。导入时 `Settings` 表可以省略，省略则沿用当前设置；出现未知设置键、重复主数据、引用不存在的外键或字段校验失败都返回 `INVALID_EXCEL` 422。响应为 `{"ok": true, "settings": N, "teachers": N, "classes": N, "courses": N, "resource_pools": N, "events": N}`，数值是本次处理的记录数。

`replace_existing=true` 的清空与写入在同一个事务中完成；写入阶段失败会整体回滚，原有主数据、规则和课表历史保持不变。

### timetable.xlsx

包含以下工作表：

- `总表`：标题行给出版本、状态、已排数和未排数，表头为星期、节次、班级、课程、教师、合班。
- `班级·<班级名>`：该班级的星期节次网格。
- `教师·<教师名>`：该教师的星期节次网格。
- `未排课表`：事件 ID、课程、班级、教师、缺排节数、原因。

导出指定 `run_id` 时，总表、未排课表与班级/教师页签全部按该版本快照还原，不受之后事件、班级或教师删除/改名影响（旧快照缺失名称时按当前主数据或 ID 回退）。

工作表名会替换 Excel 非法字符并截断到 31 个字符，重名时追加序号。

## 配置

服务启动时读取环境变量和 `server/.env`（相对 `server/app/config.py` 的上级目录），不会自动读取仓库根 `.env`；Docker Compose 会自动读取仓库根 `.env` 做变量插值，见 [DEPLOY.md](DEPLOY.md)。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PAIKE_DATA_DIR` | `server/data` | 数据目录，不存在会创建 |
| `PAIKE_CORS_ORIGINS` | `*` | 逗号分隔的允许来源 |
| `PAIKE_LLM_API_KEY` | 无 | API Key；也接受 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY` |
| `PAIKE_LLM_BASE_URL` | 按凭据来源决定 | 也接受 `DEEPSEEK_BASE_URL`、`OPENAI_BASE_URL` |
| `PAIKE_LLM_MODEL` | 按凭据来源决定 | 也接受 `DEEPSEEK_MODEL`、`OPENAI_MODEL` |
| `PAIKE_LLM_API_STYLE` | 自动推断 | `chat` 或 `responses`；也接受 `LLM_API_STYLE` |
| `LLM_TIMEOUT_SECONDS` | Responses 240，其他 60 | 正浮点数；非法或非正数回退默认值 |
| `LLM_REASONING_EFFORT` | Responses 为 `xhigh`，其他为空 | 仅 Responses API 使用 |

数据库文件固定为 `$PAIKE_DATA_DIR/paike_v2.db`。凭据解析顺序：

1. 显式环境变量。`PAIKE_LLM_API_KEY` 或 `DEEPSEEK_API_KEY` 存在时默认 Base URL 为 `https://api.deepseek.com`、模型 `deepseek-chat`；只有 `OPENAI_API_KEY` 时默认 `https://api.openai.com/v1` 和 `gpt-4o-mini`。
2. 未配置环境变量时读取 `~/.local/share/opencode/auth.json`：先取 `opencode`（Zen，`https://opencode.ai/zen/v1`，默认模型 `deepseek-v4-flash-free`），再取 `opencode-go`（Go，`https://opencode.ai/zen/go/v1`，默认模型 `gpt-5.6-luna`）。
3. 都没有时 `provider=none`，Agent 对话不可用；只读数据 API、排课和评测仍可用。

API 风格推断：模型在 `RESPONSES_API_MODELS` 中、以 `gpt-5` 或 `grok-` 开头，或 Base URL 以 `/responses` 结尾时用 Responses API，否则用 Chat Completions API。

## SQLite 数据模型

数据库只有一个文件，启动时自动建表。

| 表 | 主要列与约束 |
|---|---|
| `settings` | `key` 主键、`value_json` 非空 |
| `teachers` | `id` 主键、`name` 非空、`note` |
| `classes` | `id` 主键、`name` 非空唯一、`grade` 非空、`note` |
| `courses` | `id` 主键、`name`、`grade` 非空、`note`、`UNIQUE(name, grade)` |
| `resource_pools` | `id` 主键、`name` 非空唯一、`capacity >= 1`、`note` |
| `events` | `id` 主键、`course_id` 外键指向 `courses` 并级联删除、`weekly_count > 0`、`resource_demands_json`、`tags_json`、`note` |
| `event_classes` | `(event_id, class_id)` 联合主键，两端外键均级联删除 |
| `event_teachers` | `(event_id, teacher_id)` 联合主键，两端外键均级联删除 |
| `rules` | `id` 主键、`kind`、`spec_json`、`hard`、`weight >= 0`、`enabled`、`source` 限定 `manual`/`agent`/`preset`、`note`、`created_at` |
| `schedule_runs` | `run_id` 主键、`base_run_id`、`status`、`placed`、`unplaced_count`、`soft_penalty`、`diff_json`、`events_snapshot_json`、`seed`、`note`、`is_current`、`created_at` |
| `timetable` | 自增 `id`、`run_id` 外键级联删除、`event_id`（不设外键）、`day`、`period`、`meeting_index`、`duration`；`run_id` 和 `event_id` 有索引 |
| `unplaced` | 自增 `id`、`run_id` 外键级联删除、`event_id`、`missing > 0`、`reason`；`run_id` 有索引 |
| `agent_sessions` | `session_id` 主键、`status` 限定 `idle`/`waiting_approval`/`completed`、`messages_json`、`pending_proposal_json`、`guardrail_cursor`、`updated_at` |
| `schema_migrations` | `name` 主键、`applied_at`，记录已执行的数据迁移 |

`settings` 表以键值对保存设置；`rules` 表保存 `spec_json` 完整规则体和便于查询的冗余列；`classes.name` 和 `resource_pools.name` 唯一，`courses` 按 `(name, grade)` 唯一。`schedule_runs` 最多保留 20 条，当前版本由 `is_current=1` 标记。
