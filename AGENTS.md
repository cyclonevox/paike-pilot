# AGENTS.md — 给 AI 代理的开发守则（v2）

## 项目是什么
paike-pilot v2：FastAPI + SQLite + OR-Tools CP-SAT + 独立校验器 + ReAct Agent（HITL 审批）。
双层混合后端：Event-Resource 数据层 + 5 类声明式原语 / L0 常识软约束包 / Tier-2 预留边界。

## 倒三角信任金字塔（Inverse Trust Pyramid）
最宽/最高杠杆在上，最窄在下；能靠下层机器门禁解决的绝不依赖上层文字或人工。
- **Layer 1（最宽）代码库架构 & 非法状态不可表示**：`domain` 语义 ID 品牌类型
  （`TeacherId/ClassId/...`）、Pydantic 状态机不变量（`AgentSessionRecord`/`SolveResult`/
  `VerifyReport`）、`agent/guardrails.py` 代码级防偏护栏。
- **Layer 2（次宽）静态分析 & 确定性机器门禁**：`mypy` + `ruff` +
  `scripts/arch_lint.py`（9 条门禁：架构铁律 + 旧 v1 残留禁令 + Layer-3 篇幅预算 + Tier-1 规则成对完备性）+
  `verifier --self-test` + 三档 Eval（A 20班 / B 18班5轮 / C 防偏对抗）。
- **Layer 3（窄）极薄自然语言 Prompt & AGENTS.md**：只保留机器无法静态替代的准则，
  禁止重复工具 JSON schema；`SYSTEM_PROMPT` ≤50 行且 ≤1600 字符，`AGENTS.md` ≤80 行。
- **Layer 4（最窄）人工审批**：只看业务 Diff 与结构化 warnings/冲突核，不做文字兜底。

## Encode Lessons in Structure
同一问题提醒第二次时，**禁止再加文字规则**；必须下沉为 `scripts/arch_lint.py` /
`mypy` / 强类型不变量 / `guardrails.py` / 单测，然后才更新必要文档。

## 必读文档
1. `docs/ARCHITECTURE.md` — 架构、数据模型、API 契约
2. `docs/ACCEPTANCE.md` — 验收门禁与独立校验红线
3. `docs/LLM.md` — Agent 工具闭环、防偏护栏与凭据口径
4. `docs/DEPLOY.md` — Docker / CI

## 铁律与对应机器门禁
1. **改完必跑验收**：`make acceptance`（全绿才算完成）。
2. **四层门禁**：`make lint` = `ruff check server evals` + `mypy server/app evals` +
   `python scripts/arch_lint.py` + `python scripts/arch_lint.py --self-test`。
3. **不许削弱测试/门禁**：不得删断言、放宽校验器、改评测阈值或绕过预算。
4. **独立校验红线**：`app/verifier` 禁止 import `app.solver`/`ortools`；
   `run_schedule` 落库前必须通过独立校验，失败不得成为 current。
5. **LLM 不排课、不直接写库**：Agent 只能查询、沙箱试算、`propose_changes`；
   必须经人 `approve` 才落库。模糊偏好必为 `hard=False`（代码级拦截硬写），
   严禁静默删除/停用旧硬规则或隐藏 unplaced。
6. **架构边界**：`app.domain` 零框架/IO；`app.solver` 纯求解核；`app.commands/queries`
   协议隔离；`app.agent` 只走端口不碰 infra/sqlite/solver；`app.api` 薄路由壳。
7. **新规则能力**：先扩展 Tier-1 原语与独立校验成对实现（先校验、后求解），
   禁止只在 solver 按 id 打补丁；Tier-2 仅保留 `CustomRuleSpec`/`CustomRuleHook` 边界。
8. **测试与 CI 离线**：任何测试、`make test`、`make eval`、CI 不得依赖真实 LLM Key；
   真模型联测只走 `make eval-live`。
9. **依赖隔离**：Python 依赖只装 `server/.venv/`。
10. **文档同步**：改 API / 数据模型 / 规则原语 / 工具口径 → 同 commit 更新对应文档。

## 常用命令
```bash
make setup
make lint && make test
make eval
make acceptance
make run
```
