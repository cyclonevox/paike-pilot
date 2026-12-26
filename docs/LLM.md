# Agent 与 LLM 编排口径

## 1. 调用链

```
教务自然语言
  → POST /api/v2/agent/sessions/{id}/message
  → AgentRuntime（ReAct，工具闭环）
      query_roster / query_rules / query_schedule（只读）
      dry_run_solve（纯内存快照：mutations → CP-SAT → 独立校验 → 冲突诊断/diff）
      propose_changes（进入 waiting_approval，必须人工审批）
      ask_user（真歧义追问并结束本轮）
  → POST .../approve → 原子落库 + 可选自动重排生成新版本
  → POST .../reject  → 记录理由，不写库
```

LLM 永远不直接生成 timetable 或直接写库；写操作只有 `approve` 后经 `CommandPort` 生效。

## 2. 防偏护栏（代码级确定性）

- **模糊偏好强制软约束**：prompt 与工具契约要求「尽量/少排/别太累」等映射为 `hard=False` + weight，
  并在答复中说明；Tier C C1 专门对抗该红线。
- **硬规则保护**：`audit_proposal_warnings` 检测 proposals 对既有 `hard=True` 规则的删除/停用/降级，
  注入醒目 warnings；Tier C C2 验证冲突如实暴露、不静默删旧规则。
- **高扰动预警**：沙箱 `dry_run` 相对于 current 版本生成 `ScheduleDiff`，`moved_ratio > 10%`
  或 `moved_count > 20` 触发 `churn_warning`，自动附加 warning；Tier C C3 验证。
- **缺排透明**：INFEASIBLE/PARTIAL 必走 `diagnose_conflicts` 返回 `conflict_rule_ids/conflict_notes` 与
  `unplaced`，禁止静默删事件；Tier C C4 验证。
- **独立校验门禁**：沙箱校验未通过拦截提案；落库前 `run_schedule` 再次独立校验。

## 3. 工具与规则约定

- 5 类原语：`availability` / `pin` / `cardinality` / `resource_capacity` / `sequence`；
  Tier-2 `custom` 仅预留契约。
- `Mutation` 原子操作：`update_settings`、各实体 `upsert_*`/`delete_*`、
  `upsert_rule`/`toggle_rule`/`delete_rule`、`apply_presets`。
- 新增/调整规则默认 `source="agent"`；不覆盖 preset 来源。
- 变更以完整 Rule JSON 表示（含 id/kind/hard/weight/enabled/source/note 及规则字段）。

## 4. LLM 凭据与 transport

`server/app/config.py` 统一解析：

1. 显式环境变量（`server/.env`）：`PAIKE_LLM_API_KEY`（兼容 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY`），
   `PAIKE_LLM_BASE_URL` / `PAIKE_LLM_MODEL` / `PAIKE_LLM_API_STYLE`；
2. 未配置时自动发现本机 `~/.local/share/opencode/auth.json`：
   Zen（`https://opencode.ai/zen/v1`，默认 `deepseek-v4-flash-free`）优先，
   其次 Go（`https://opencode.ai/zen/go/v1`，默认 `gpt-5.6-luna`）。

`OpenAICompatibleTransport` 支持 Chat Completions 与 Responses API 的 tool calling；
`ScriptedLLMTransport` 提供离线剧本，用于单测与 Tier C 离线评测。
`/healthz` 只返回脱敏 provider/model，不返回任何 Key。

## 5. 评测与观测

- 离线：`make eval`（A/B/C 三档，Tier C 走 `app.agent.eval_adapter` 挂真实 AgentRuntime +
  CP-SAT + 校验器 + 剧本 transport）。
- 真模型：`make eval-live`（`--tiers C --live`，factory 使用生产 transport）。
- 每次 Agent 回合返回 `tool_trace` 与 `proposal.warnings`，供审计与前端还原决策链路。
