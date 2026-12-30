# paike-pilot v2 验收标准与测试规则

> 一键离线验收：`bash evals/run_acceptance.sh`（或 `make acceptance`）。
> 全部离线、不依赖真实 LLM API Key。

## 1. 强制门禁

1. `make lint` → `ruff check server evals` 0 errors + `mypy server/app evals` 0 errors +
   `scripts/arch_lint.py` 0 violations + `scripts/arch_lint.py --self-test` 全反例拦截。
2. `make test` → `pytest server/tests/v2 -v` 100% passed（含 `test_inverse_pyramid.py`）。
3. `PYTHONPATH=server python -m app.verifier.checker --self-test` → 6/6 PASS。
4. `PYTHONPATH=server:. python -m evals.runner --tiers A,B,C` → 三档全部 PASS：
   - **档 A（20 班压测）**：A1 基线金标、A2 组合能力+软偏好、A3 部分降级、A4/A5 冲突核诊断、A6 热启动最小扰动（稳定率 ≥95%）。
   - **档 B（18 班真实中学）**：B0 基线（含 L0 预设）+ 连续 5 轮高频微调（B1 教师请假、B2 班主任会、B3 实验室降容、B4 软偏好、B5 矛盾钉课诊断），
     每轮有解且零硬冲突、`moved_ratio ≤ 5%` 防洗牌雪崩。
   - **档 C（口语模糊与防偏对抗）**：C1 模糊偏好必为 `hard=False`；C2 硬冲突不得静默删/停旧硬规则且暴露冲突核；
     C3 大面积重排必触发 `churn_warning` 与 warnings；C4 缺排必须显式交人工确认且无静默删课。
5. HTTP 全链路 e2e（`server/tests/v2/test_api_e2e.py`）：名单/资源 → L0 预设 → 排课 → current + timetable.xlsx；
   Agent 对话 → 沙箱 → waiting_approval（含 diff/warnings）→ approve 落库新版本；
   diagnose 精准冲突核；revert 回滚；master.xlsx 导出 → reset → 重导入往返。
6. 静态检查：`server/` 与 `evals/` 无旧 v1 模块残留引用（`v2_proto`、`harness`、`constraint_ir`、`scheduler.py`）。

## 1b. 倒三角信任金字塔（Inverse Trust Pyramid）门禁

- **Layer 1 非法状态不可表示**：语义 ID 品牌类型（`TeacherId/ClassId/CourseId/ResourcePoolId/
  EventId/RuleId/RunId/SessionId`）；`AgentSessionRecord`（waiting_approval ⇔ pending_proposal，
  `guardrail_cursor` 仅服务端 approve/reject 推进）；`SolveResult`（INFEASIBLE 空 placements；
  OPTIMAL/FEASIBLE 空 unplaced；PARTIAL 必有 unplaced）；
  `VerifyReport.passed` 严格等价于无 `severity=="hard"` violation。
- **Layer 1 确定性防偏护栏**：`app/agent/guardrails.py` 统一收口
  模糊偏好硬写拦截（`GUARDRAIL_FUZZY_HARD_RULE` + 自纠重试，步数耗尽绝不放行）、
  统一 `extract_target_id`/`parse_strict_bool` 控制字段校验、裸奔提案强制沙箱试算、
  独立校验硬阻断、硬规则改动（含 apply_presets 覆盖硬规则）/高扰动/缺排结构化告警。
- **Layer 2 架构边界（`scripts/arch_lint.py` 9 条门禁 + `--self-test`）**：
  1) `app.domain` 禁 `fastapi/starlette/sqlite3/ortools/httpx/openpyxl` 及
  `app.infra/solver/verifier/commands/queries/io/agent/api`；
  2) `app.verifier` 禁 `app.solver`/`ortools`；
  3) `app.solver` 禁 `sqlite3`/`fastapi` 及 `app.infra`/`app.agent`/`app.api`；
  4) `app.commands`/`app.queries` 禁 `fastapi` 及 `app.solver`/`app.verifier`；
  5) `app.agent` 禁 `sqlite3`/`fastapi` 及 `app.infra`/`app.solver`/`app.verifier`；
  6) `app.api` 禁 `sqlite3`/`ortools`；
  7) Layer-3 篇幅预算（`SYSTEM_PROMPT` ≤50 行且 ≤1600 字符；`AGENTS.md` ≤80 行）；
  8) Tier-1 5 类原语在 `solver/cpsat.py` 与 `verifier/checker.py` 成对显式分支；
  9) 全仓禁止导入旧 v1 残留模块 `app.scheduler`/`app.constraint_ir`/`app.v2_proto`/`harness`。
- **Layer 3 篇幅预算（arch_lint 硬门禁）**：`SYSTEM_PROMPT` ≤50 行且 ≤1600 字符；`AGENTS.md` ≤80 行。
- **Encode Lessons in Structure**：同一问题提醒第二次必须下沉代码/类型/门禁/单测，禁止堆文字规则。

## 2. 独立校验红线（INV）

`app/verifier/checker.py` 独立于求解器，对任意落库 current 课表必须满足：

| 编号 | 不变量 |
|---|---|
| INV-1 | 同一老师同一 (day, period) ≤ 1 节 |
| INV-2 | 同一班级同一 (day, period) ≤ 1 节 |
| INV-3 | 事件/课程/班级/教师引用完整合法，占格在 settings 范围内 |
| INV-4 | 配额守恒：每个事件 placed + unplaced == weekly_count（无静默丢失） |
| INV-5 | 硬 `availability` 零违反（软则计罚并与 verifier 重算一致） |
| INV-6 | 硬 `pin` 精准命中（匹配事件必须占用指定格） |
| INV-7 | 硬 `cardinality` 满足 min/max 窗口约束 |
| INV-8 | 硬 `resource_capacity` 容量不超限（unit/class_count/pool） |
| INV-9 | 硬 `sequence` 满足 block / isolated / same_slot / no_follow 语义 |
| INV-10 | 独立重算 soft_penalty 与求解器输出一致（验证 oracle 对账） |

**硬连堂 partial 边界（设计约定）**：`allow_partial` 只放开课时缺口（缺排写入 `unplaced`），
硬 `sequence` 的 block 最小连堂块数仍保持硬约束；教师整周禁排或可用时段凑不出连续块时，
严格阶段与 partial 阶段均返回 `INFEASIBLE`，不会产出违反 INV-9 的 `PARTIAL`。
独立校验器对缺失硬连堂同样记 hard `SEQUENCE_BLOCK`，求解、校验与冲突诊断口径一致。

落库门禁：`run_schedule` 仅当 `VerifyReport.passed` 时单事务落库并切 current；
`PARTIAL`（有 unplaced 但硬约束合法）允许落库；硬不可行/校验失败不落库、不改 current。
`verify_schedule` 与 `--self-test` 均禁止 import `app.solver`。

## 3. 测试分层（server/tests/v2/）

- `test_domain_and_db.py`：值对象、5 类原语解析、L0 预设、SQLite schema/事务/裁剪。
- `test_solver.py`：CP-SAT 原语、字典序部分降级、冲突核、热启动扰动与 diff 阈值。
- `test_verifier.py`：独立校验各原语、与求解器软罚分对账、Tier-2 hook 边界。
- `test_commands.py`：CQRS 读写、原子 mutation 回滚、校验门禁、版本回滚/裁剪、会话持久化。
- `test_excel.py`：master.xlsx 导入导出往返/校验错误、timetable.xlsx 结构。
- `test_agent_loop.py`：ReAct 循环、6 工具、HITL 审批/拒绝/追问、防偏审计、LLM transport。
- `test_evals_offline.py`：三档用例结构与断言逻辑、评测 runner 离线可跑。
- `test_api_e2e.py`：FastAPI TestClient 全链路与错误响应契约。
- `test_inverse_pyramid.py`：倒三角四层防退化（非法状态拦截、模糊偏好护栏、
  arch_lint 仓库 0 违规与自检、Prompt/AGENTS 预算）。
- `test_sandbox_parity.py`：沙箱试算与落库对拍、目标 ID 冲突与严格布尔、
  Pin 越界防护、规则冲突诊断与 API 严格校验。
- `test_session_migration.py`：旧库 `guardrail_cursor` 回填迁移（旧审批/拒绝边界、
  伪造用户文本不推进游标、已有列无标记仍回填、中断重试与幂等）。
- `test_run_immutability.py`：课表版本事件快照（事件改写/删除后查询与导出不变、
  旧库迁移去 `events` 外键并幂等、快照损坏报 `CORRUPT_EVENTS_SNAPSHOT`、旧行回退实时事件、run 级联清理）。
- `test_approve_concurrency.py`：审批并发与原子性（双线程真实 SQLite 只应用一次、
  并发 `run_schedule` 返回 `STALE_PROPOSAL` 不写库、mutation 失败整批回滚并保留待审批）。

## 4. 真模型联测（可选）

`make eval-live`（`--tiers C --live`）使用真实 LLM transport 跑 Tier C 对抗场景，
需要 OpenCode 已登录凭据或 `PAIKE_LLM_API_KEY`；不进 CI 与离线验收。
