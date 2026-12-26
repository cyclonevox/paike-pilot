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

## 2. 防偏护栏（代码级确定性，集中于 `server/app/agent/guardrails.py`）

- **模糊偏好强制软约束**：当用户输入含「尽量/少排点/不要太累/错开/优先/最好/别太多」等模糊信号
  且无「必须/绝对/严禁/一定要/死活/硬性」等未被否定的明确强制词时，代码层直接拦截任何 `hard=True`
  规则提案，返回 `GUARDRAIL_FUZZY_HARD_RULE` 结构化反馈并允许模型自纠重试；耗尽步数也绝不放行。
  对话路径仅依据服务端 `guardrail_cursor` 之后的用户消息判定（不扫描模型生成的 summary/rule.note）；
  无用户消息的直接 ToolExecutor 调用则逐条审计 summary 与 rule.note。Prompt 仅保留高信噪比红线
  （受 ≤50 行/1600 字符硬预算约束），不重复工具 schema。
- **硬规则保护**：`audit_proposal_warnings` 检测 proposals 对既有 `hard=True` 规则的删除/停用/
  降级/内容修改，以及 `apply_presets` 且 `overwrite_existing=true` 覆盖既有硬规则时注入醒目
  warnings；Tier C C2 验证冲突如实暴露、不静默删旧规则。
- **控制字段严格校验**：mutation 目标 ID 统一 `extract_target_id`（`id` 与 typed key 冲突抛
  `CONFLICTING_TARGET_ID`）；`toggle_rule.enabled` 与 `apply_presets.overwrite_existing`
  统一 `parse_strict_bool` 仅接受 JSON 布尔值。
- **裸奔提案兜底**：`propose_changes` 未携带同指纹沙箱结果时，运行时强制补跑 `dry_run_solve`。
- **独立校验硬阻断**：`verifier_passed=False` 直接拦截，结构化违例返还模型自纠。
- **高扰动预警**：沙箱 `dry_run` 相对于 current 版本生成 `ScheduleDiff`，`moved_ratio > 10%`
  或 `moved_count > 20` 触发 `churn_warning`，自动附加 warning；Tier C C3 验证。
- **缺排透明**：INFEASIBLE/PARTIAL 必走 `diagnose_conflicts` 返回 `conflict_rule_ids/conflict_notes` 与
  `unplaced`，禁止静默删事件；Tier C C4 验证。
- **落库门禁**：`run_schedule` 再次独立校验，通过后才事务落库并切换 current。

## 3. 工具与规则约定

- 5 类原语：`availability` / `pin` / `cardinality` / `resource_capacity` / `sequence`；
  Tier-2 `custom` 仅预留契约。
- `Mutation` 原子操作：`update_settings`、各实体 `upsert_*`/`delete_*`、
  `upsert_rule`/`toggle_rule`/`delete_rule`、`apply_presets`。
  mutation `payload` 支持直接字段或单键包装（`settings`/`teacher`/`class`/`course`/
  `resource_pool`/`event`/`rule`），沙箱 dry-run 与 approve 落库保持同一解包语义；
  同时携带专用字段（如 `teacher_id`/`rule_id`）与通用 `id` 且值不一致时直接拒绝并抛
  `CONFLICTING_TARGET_ID`；值一致或仅提供一个时由 `domain.semantics.prepare_upsert_payload`
  统一归一化为 `id`（空白/非字符串视为 `INVALID_PAYLOAD`）；
  `update_settings` 支持只传部分字段，在单写事务内与当前/已存 `Settings` 原子合并而不是回退默认值，
  并发部分更新不会互相覆盖。
- `source` 规则来源口径：`manual`/`agent`/`preset`。API/人工 CRUD 与 Rule 模型缺省 `source="manual"`；
  Agent 侧 prompt 约定新增/调整规则显式写 `source="agent"`；L0 常识包由预设接口写入
  `source="preset"` 且全为 `hard=False` 软约束，默认 `overwrite_existing=false` 保留已有规则，
  显式覆盖既有 `hard=True` 规则会触发硬约束变更告警；Agent 不得主动改写 preset 规则 ID。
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
transport 未显式传入的 `api_key` / `base_url` / `model` / `timeout_sec` 从
`resolve_llm_config()` 解析默认值；`reasoning_effort` 默认按实际生效的 `api_style`
（Responses API 为 `xhigh`，并尊重 `LLM_REASONING_EFFORT`），显式传入
`reasoning_effort=""` 则关闭 effort 透传。
Responses API 模型默认 `reasoning_effort=xhigh`，按协议透传为请求体
`reasoning: {"effort": ...}`；未显式设置 `LLM_TIMEOUT_SECONDS` 时 Responses API
默认超时 240s，Chat Completions 默认 60s。
`/healthz` 只返回脱敏 provider/model，不返回任何 Key。

## 5. 评测与观测

- 离线：`make eval`（A/B/C 三档，Tier C 走 `evals/agent_adapter.py` 挂真实 AgentRuntime +
  CP-SAT + 校验器 + 剧本 transport）。
- 真模型：`make eval-live`（`--tiers C --live`，factory 使用生产 transport）。
- 每次 Agent 回合返回 `tool_trace` 与 `proposal.warnings`，供审计与前端还原决策链路。
