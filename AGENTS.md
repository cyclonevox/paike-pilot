# AGENTS.md — 给 AI 代理的开发守则（v2）

## 项目是什么
paike-pilot v2：FastAPI + SQLite + OR-Tools CP-SAT + 独立校验器 + ReAct Agent（HITL 审批）。
双层混合后端：主数据用 Event-Resource 关系模型，规则用 **5 类声明式原语**
（availability / pin / cardinality / resource_capacity / sequence）+ **L0 常识软约束包** +
**Tier-2 自定义规则预留边界**；CLI/HTTP 间统一走 `app.domain` 契约。

## 必读文档
1. `docs/ARCHITECTURE.md` — 架构、数据模型、API 契约
2. `docs/ACCEPTANCE.md` — 验收门禁与独立校验红线
3. `docs/LLM.md` — Agent 工具闭环、防偏护栏与凭据口径
4. `docs/DEPLOY.md` — Docker / CI

## 铁律
1. **改完必跑验收**：`bash evals/run_acceptance.sh` 全绿才算完成
   （ruff + pytest v2 + verifier 自检 + 三档离线评测 A/B/C）。
2. **不许削弱测试**：不得为通过而删断言、放宽校验器或改评测阈值；发现测试有误先确认。
3. **独立校验红线**：`server/app/verifier/` 禁止 import `app.solver` 或任何排课实现；
   `run_schedule` 落库前必须通过独立校验，失败不得成为 current。
4. **LLM 不排课、不直接写库**：Agent 只能查询、沙箱试算、`propose_changes`；
   必须经人 `approve` 才落库。模糊偏好必为 `hard=False` 软约束；不得静默删除/停用旧硬规则或隐藏 unplaced。
5. **新规则能力**：先扩展 Tier-1 原语与独立校验成对实现（先校验、后求解），
   禁止只在 solver 里按 id 打补丁；Tier-2 仅保留 `CustomRuleSpec`/`CustomRuleHook` 边界。
6. **测试与 CI 离线**：任何测试、`make test`、`make eval`、CI 不得依赖真实 LLM Key；
   真模型联测只走 `make eval-live`。
7. **依赖隔离**：Python 依赖只装 `server/.venv/`。
8. **文档同步**：改 API / 数据模型 / 规则原语 / 工具口径 → 同 commit 更新对应文档。

## 常用命令
```bash
make setup
make lint && make test
make eval
make acceptance
make run
```
