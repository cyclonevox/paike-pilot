# paike-pilot v2 架构

## 1. 定位与原则

- 形态：HTTP JSON API + SQLite，无内置 UI（`/docs` 为 OpenAPI 调用面）。
- **LLM 不排课**：LLM 只做只读查询、自然语言 → 变更草案、沙箱试算与人工审批编排。
- **双层混合后端**：
  - 数据层：**Event-Resource** 关系模型（事件 = 课程 × 班集合 × 师集合 × 周课时 × 资源需求），原生支持合班、多师、资源池容量；
  - 规则层：**5 类 Tier-1 声明式原语**（availability / pin / cardinality / resource_capacity / sequence）+
    **L0 常识软约束包**（可查询/调权/停用）+ **Tier-2 预留边界**（`CustomRuleSpec`/`CustomRuleHook`，v2.0 无脚本执行器）。
- **独立校验红线**：`app.solver` 求解，`app.verifier` 独立重算硬约束/软罚分；verifier 禁止 import solver。
  任何课表落库前必须校验通过。

## 1b. 倒三角信任金字塔（Inverse Trust Pyramid）

防跑偏不靠堆 Prompt，而靠最宽的高杠杆层用确定性代码兜底：

| 层 | 职责 | 落地 |
|---|---|---|
| Layer 1（最宽） | 代码库架构 & 非法状态不可表示 | `domain` 语义 ID 品牌类型；`AgentSessionRecord`/`SolveResult`/`VerifyReport` 状态机不变量；`agent/guardrails.py` 确定性防偏护栏 |
| Layer 2（次宽） | 静态分析 & 确定性机器门禁 | `mypy` + `ruff` + `scripts/arch_lint.py` 9 条门禁（含旧 v1 残留禁令）+ 独立校验 + 三档 Eval |
| Layer 3（窄） | 极薄自然语言 Prompt & 宪法 | `SYSTEM_PROMPT` ≤50 行且 ≤1600 字符、`AGENTS.md` ≤80 行 |
| Layer 4（最窄） | 人工审批 | 只看业务 Diff、结构化 warnings 与冲突核 |

**Encode Lessons in Structure**：同一问题提醒第二次，禁止再加文字规则；必须下沉为
`scripts/arch_lint.py` / `mypy` / 强类型不变量 / `guardrails.py` / 单测。

架构铁律（`scripts/arch_lint.py` 9 条门禁静态强制，违规即 `make lint`/CI 失败）：
1. `app.domain` 零框架/IO/求解器依赖；2. `app.verifier` 禁 `app.solver`/`ortools`；
3. `app.solver` 纯求解核隔离；4. `app.commands/queries` 协议隔离，不耦合 solver/verifier 实现；
5. `app.agent` 只经端口访问，禁 `app.infra`/`sqlite3`/`fastapi`/`app.solver`/`app.verifier`；
6. `app.api` 薄路由壳，禁 `sqlite3`/`ortools`；7. Layer-3 篇幅预算；8. Tier-1 规则枚举在 solver/verifier 成对完备；
9. 禁止导入已清退旧 v1 模块（`app.scheduler`/`app.constraint_ir`/`app.v2_proto`/`harness`）。

## 2. 分层结构

```
server/app/
├── domain/     # Pydantic v2 值对象、DomainError、5 类规则、L0 预设、端口 Protocol/DTO
├── infra/      # SQLite schema、连接/事务、序列化读写
├── solver/     # CPSATSolver：OR-Tools CP-SAT 字典序求解、冲突核诊断、扰动 diff
├── verifier/   # ScheduleVerifier：独立不变量 + 规则校验 + 软罚分重算（--self-test）
├── commands/   # CQRS 写侧：SQLiteCommandService（原子 mutation 批、落库门禁、回滚）
├── queries/    # CQRS 读侧：SQLiteQueryService
├── io/         # 精简 Excel master.xlsx / timetable.xlsx 导入导出
├── agent/      # ReAct AgentRuntime、6 工具、HITL、guardrails.py、LLM transport
└── api/        # 薄 FastAPI 路由：deps 装配、DomainError 异常映射、5 组 /api/v2 路由
scripts/arch_lint.py  # 架构边界 AST Lint + 倒三角预算门禁（含 --self-test）
```

依赖方向：`api → commands/queries/agent/io → domain/infra/solver/verifier`；
`verifier` 与 `solver` 互不依赖。

## 3. 数据模型（SQLite v2）

- `settings(key, value_json)`：`days_per_week` / `periods_per_day` / `morning_periods`。
- 主数据：`teachers`、`classes`、`courses`、`resource_pools(id,name,capacity M>=1)`。
- `events` + `event_classes` + `event_teachers`：事件周课时 `weekly_count`、`resource_demands`、`tags`；
  删除班级/教师会级联清理悬空事件。
- `rules`：`id, kind, spec_json, hard, weight, enabled, source(manual|agent|preset), note`。
- `schedule_runs`：`run_id, base_run_id, status(OPTIMAL|FEASIBLE|PARTIAL), placed, unplaced_count,
  soft_penalty, diff_json, events_snapshot_json, seed, note, is_current, created_at`（最多保留 20 版）。
  `events_snapshot_json` 保存求解输入事件的快照，读取课表时按快照还原事件元数据，旧数据为 `NULL` 时回退当前 `events`。
- `timetable` / `unplaced`：按 `run_id` 落已排格与缺排报告，只随 run 级联删除。`event_id` 不再对 `events` 建外键，修改或删除事件不影响历史课表版本。
- `agent_sessions`：会话状态、消息历史、待审批 `Proposal` 与服务端专控 `guardrail_cursor`
  （仅 `approve`/`reject` 推进，用于截取跨轮护栏上下文）。

## 4. 5 类原语 + 预设 + 预留

| kind | 语义 |
|---|---|
| `availability` | 禁止/不鼓励匹配事件占用指定 (day, period) 集合（硬=禁排，软=罚分） |
| `pin` | 将匹配事件钉在指定 (day, period) |
| `cardinality` | 按 event/teacher/class/all 在日/周窗口与时段窗内限制 min_n/max_n 节数 |
| `resource_capacity` | 共享场地/设备容量 K≥1（unit/class_count/pool），支持时段窗 |
| `sequence` | block 连堂 / isolated 禁相邻 / same_slot 同堂 / no_follow 前后忌排 |
| `custom` | Tier-2 预留边界，仅契约，无执行器 |

L0 常识包 `build_default_school_presets()` 全为 `source=preset, hard=False` 软规则：
同班同科每日均匀、主科偏上午、体育后不紧接主科、教师日/半日负荷上限。

## 5. 求解与校验

- **求解（CPSATSolver）**：字典序多阶段 CP-SAT：
  严格可行优化软罚分 → 不可行时允许 `allow_partial` 最小化缺排 → 固定最小缺排数再优化软罚分与扰动；
  `allow_partial` 仅放宽课时缺口，硬 `sequence` 连堂块数不降级，无可行块时仍返回 `INFEASIBLE`
  （口径见 `docs/ACCEPTANCE.md` INV-9 边界说明）；
  支持热启动基准课表 `base_placements` 与 `perturbation_weight` 最小扰动；
  输出结构化 `ScheduleDiff`（moved_ratio > 10% 或 moved_count > 20 触发 `churn_warning`）。
- **冲突诊断（diagnose_conflicts）**：纯可行性 CP-SAT + 规则假设字面量 → `SufficientAssumptionsForInfeasibility` 得冲突核规则 ID。
- **独立校验（ScheduleVerifier）**：从原始 placements/unplaced 独立重算
  教师/班级冲突、时段边界、配额守恒（placed+unplaced==weekly_count）、连堂完整性、
  5 类规则硬违例与软告警，并重算软罚分；输出 `VerifyReport(passed, violations, warnings)`。
- **落库门禁**：`SQLiteCommandService.run_schedule` 先求解 → 独立校验 → 仅通过后单事务写入并切换 current；
  硬不可行抛 `SCHEDULE_INFEASIBLE`，校验失败抛 `VERIFICATION_FAILED`，均不落库。

## 6. Agent（ReAct + HITL 防偏护栏）

- `AgentRuntime` 状态机：`idle → waiting_approval → idle`。
- 6 工具：`query_roster` / `query_rules` / `query_schedule` / `dry_run_solve` /
  `propose_changes` / `ask_user`。
- 防偏护栏（集中在 `agent/guardrails.py`，代码级确定性，不靠 prompt）：
  - 模糊偏好（尽量/少排/别太累/错开/优先/最好/别太多）且无明确强制词时，
    对 `hard=True` 提案直接以 `GUARDRAIL_FUZZY_HARD_RULE` 拦截并返回结构化自纠反馈；
  - 修改/删除/降级已有硬规则注入醒目 warning；
  - 大面积扰动（`churn_warning`）与缺排/冲突强制附加 warnings；
  - 缓存/强制沙箱试算，独立校验未通过拦截提案；
  - 无解或 PARTIAL 时调用冲突诊断暴露 `conflict_rule_ids/conflict_notes`，严禁静默删课；
  - `approve` 才原子落库（可选自动重排生成新版本），`reject` 记录理由不写库；
    生成提案时的 `base_run_id` 与当前版本不一致时返回 `STALE_PROPOSAL`（409）且不落库；
    自动重排失败时变更已落库但当前课表不更新，`ApprovalResult.schedule_error` 与 `summary`
    显式标记失败并提示人工诊断/回滚。

## 7. API 契约（/api/v2 前缀 + /healthz）

错误统一包裹：`{"code": "...", "detail": "...", "details": {...}}`；
状态映射：`INVALID_*`/`PIN_OUT_OF_RANGE`/`CONFLICTING_TARGET_ID`/请求校验错 422、
`*_NOT_FOUND`/`NO_SCHEDULE` 404、
`CONSTRAINT_VIOLATION`/`VERIFICATION_FAILED`/`SCHEDULE_INFEASIBLE`/`STALE_PROPOSAL`/
`SETTINGS_CONFLICT_WITH_PIN`/`SOLVER_UNKNOWN` 409、`SOLVER_MODEL_INVALID` 422、
`FILE_TOO_LARGE` 413、`CONFIRM_REQUIRED` 等 400。
`POST /schedule/dry-run` 的 `DryRunReport.status` 与 `SolveResult` 同步透传
`OPTIMAL|FEASIBLE|PARTIAL|INFEASIBLE|UNKNOWN|MODEL_INVALID`（仅 `OPTIMAL`/`FEASIBLE` 且无 unplaced 时
`feasible=true`）；`POST /schedule/run` 对 `UNKNOWN`/`MODEL_INVALID` 分别返回
`SOLVER_UNKNOWN`/`SOLVER_MODEL_INVALID` 且不落库。
`POST /schedule/diagnose` 返回 `status`（`feasible|infeasible|unknown|model_invalid`）、
`feasible`（仅 `stats.status in (OPTIMAL, FEASIBLE)` 为 true）、`reason`、`message`、
`conflict_rule_ids`、`facts` 与 `stats`；`INFEASIBLE` 且无冲突规则时 `reason=physical_overload`
说明为物理容量/课时超载，`UNKNOWN`（超时/未判定）与 `MODEL_INVALID` 分别独立标识。

| 分组 | 端点 |
|---|---|
| 主数据 `/api/v2` | `GET/PUT /settings`；`teachers|classes|courses|resources|events` 列表/新建/单条查改删；`POST /reset` |
| 规则 | `GET/POST /rules`、`GET/PUT/DELETE /rules/{id}`、`POST /rules/{id}/toggle`、`POST /rules/presets/apply` |
| 排课 | `POST /schedule/run`、`/schedule/dry-run`、`/schedule/diagnose`、`/schedule/revert`；`GET /schedule/runs`、`/schedule/current` |
| Agent | `GET /agent/sessions/{sid}`；`POST /agent/sessions/{sid}/message|approve|reject` |
| I/O | `GET/POST /io/master.xlsx`；`GET /io/timetable.xlsx` |
| 健康 | `GET /healthz`（脱敏 LLM provider/model） |

`POST /io/master.xlsx`：multipart `file` + query `replace_existing`（默认 false）；
上传文件上限 10MB；工作簿 sheet：Settings / Teachers / Classes / Courses / ResourcePools / Events。
请求携带 `Content-Length` 且超过「10MB + 64KB multipart 开销上限」时，路由层在解析前直接
返回 413 `FILE_TOO_LARGE`；其余请求经 `limited_receive` 在流式解析中累计入站字节，超限即
返回 413（已接收分块可能已被 multipart 解析器 spool 到临时文件，但不会落库或触发导入）。
解析完成后仍按文件本体 10MB 精确判定并返回 413 `FILE_TOO_LARGE`。

`PUT /settings`：请求体为部分字段补丁，在单个 `BEGIN IMMEDIATE` 写事务内读取-合并-校验-写入；
并发部分更新按事务串行化，不会因跨连接先读后写而互相覆盖。

## 8. 配置与凭据

`server/app/config.py` 统一管理：`PAIKE_DATA_DIR`（默认 `server/data`，DB `paike_v2.db`）、
`PAIKE_CORS_ORIGINS`、LLM 配置与 OpenCode 凭据发现。显式环境变量 `PAIKE_LLM_*`
（兼容 `DEEPSEEK_*` / `OPENAI_*`）优先；否则读取 `~/.local/share/opencode/auth.json`
（Zen 优先，其次 Go）。Responses API 默认 `LLM_REASONING_EFFORT=xhigh` 且超时 240s
（显式 `LLM_TIMEOUT_SECONDS` 优先），其他模型默认 60s。Key 不出后端，`/healthz` 不返回 Key。

## 9. 目录与演进

评测：`evals/` 三档（A 20 班压测 / B 18 班真实中学 5 轮微调 / C 口误模糊与防偏对抗）；
`server/tests/v2/test_inverse_pyramid.py` 锁定倒三角四层防退化行为。
后续可扩展：Tier-2 沙箱规则执行器、教室维度、异步任务化；均在现有 domain 端口内演进。
