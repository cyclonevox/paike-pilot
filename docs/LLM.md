# LLM 与 Agent 调用链

本文说明对话 Agent 如何调用模型、工具和护栏，以及为什么这样拆分。端点、字段和配置项见 [API.md](API.md)；分层约束见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 调用链

1. 用户消息经 `AgentRuntime.handle_message` 进入会话。会话不存在时自动创建，状态为 `idle`。
2. 运行时把系统提示词、会话历史和本轮用户消息发给 LLM transport，模型按 function calling 返回文本或工具调用。
3. 工具由 `ToolExecutor` 执行，结果连同新的 assistant 消息写回历史，进入下一轮，直到模型不再调用工具或到达最大步数（默认 8）。
4. `propose_changes` 生成提案后会话停在 `waiting_approval`。`approve` 在单个事务中应用变更，并按提案设置决定是否自动重排；`reject` 记录理由、清空待审批提案，不写库。

模型异常时运行时返回错误回复并把会话保持为 `idle`；达到最大步数时返回中止说明并结束本轮。`ask_user` 工具用于信息不足时提出澄清问题，返回后结束当前轮。会话处于 `waiting_approval` 时再次发送消息不会启动新的模型调用，直接返回同一个待审批提案。

LLM 只负责理解和编排，不直接访问数据库。所有写操作都要先形成 `Mutation` 列表，经过沙箱试算、护栏检查和人工审批。

## 工具

| 工具 | 作用 |
|---|---|
| `query_roster` | 按需读取教师、班级、课程、事件、资源池和设置 |
| `query_rules` | 读取已配置规则 |
| `query_schedule` | 读取当前版本、历史版本、已排课表和未排项 |
| `dry_run_solve` | 在内存快照上应用候选 mutations，运行求解器、校验器和冲突诊断，返回 `DryRunReport` |
| `propose_changes` | 提交 mutations、摘要、基准版本和 `auto_run_schedule`，生成待审批提案 |
| `ask_user` | 向用户提出澄清问题 |

工具描述和参数 schema 由 `server/app/agent/tools.py` 生成，不把 schema 写进系统提示词。系统提示词控制在 50 行、1600 字符以内，只写工具描述无法表达的流程约定。

## 护栏

护栏都在 `server/app/agent/guardrails.py`，作用是在审批前拦截高风险提案并补充结构化提醒。

### 模糊偏好不得变硬规则

`fuzzy_preference_guardrail` 检查用户是否表达了模糊偏好，同时没有出现未被否定的明确强制词。常见模糊说法包括“尽量”“少排点”“不要太累”“错开”“优先”“最好”“偏好”“倾向”；明确强制说法包括“必须”“绝对”“严禁”“一定要”“硬性”“务必”“强制禁止”“禁止”等。

命中模糊偏好且提案包含 `hard=true` 的规则时，护栏抛出 `GUARDRAIL_FUZZY_HARD_RULE`，候选变更不会进入待审批状态，需要模型改成软规则或向用户确认。对话路径只读取 `guardrail_cursor` 之后的用户消息，避免把历史轮次已确认的强制要求套到新提案上；直接调用 `ToolExecutor` 时没有用户消息，改为逐条检查 mutations 的 `summary` 和 `note`。

### 提案警告

`audit_proposal_warnings` 在提案生成时追加文本警告，不阻止提案：

- 删除、停用、降级或修改已有硬规则；
- `apply_presets` 且 `overwrite_existing=true` 覆盖到已有硬规则；
- 沙箱试算出现 `churn_warning`；
- 试算存在未排项、不可行或未知状态。

警告同时出现在 `Proposal.warnings` 和 Agent 回复中，审批人会在审批前看到。系统不靠提示词承诺“模型不会乱改规则”，而是让改动可见、可拒绝。

### 试算与校验反馈

`propose_changes` 在提交前必须有一次与当前快照和 mutations 指纹一致的 `dry_run_solve` 结果。模型没有先试算时，运行时强制补跑一次沙箱试算。

校验器发现 hard violation 时，工具返回 `VERIFIER_FAILED` 反馈，模型看到违规摘要后可以在同一轮修正 mutations；修正后的提案仍要重新试算并经过护栏。`dry_run_solve` 在不可行或存在未排项时自动调用冲突诊断，把 `conflict_rule_ids` 和冲突原因放进 `DryRunReport`。`propose_changes` 无缓存试算时强制补跑，避免绕过校验。

## 规则与 mutation

规则通过统一 schema 校验，5 类原语字段见 [API.md](API.md#规则)。提示词要求模型明确给出 soft 规则的 `hard` 和 `weight`，但规则解析在省略时使用默认值（`hard=true`、`weight=10`）；护栏仍会拦截模糊偏好对应的硬规则。

`Mutation` 支持 15 种操作，覆盖设置、主数据、规则和预设。写操作通过 `unwrap_mutation_payload` 统一解包，允许直接传字段或传单键包装对象。提案的 `base_run_id` 记录生成时的课表版本；审批时若当前版本已变化，返回 `STALE_PROPOSAL` 409，避免在过期课表上落变更。

审批成功后的行为：

- 变更在单个 SQLite 事务中应用；应用失败时事务回滚，提案保持待审批状态。
- `auto_run_schedule=true` 时调用 `run_schedule(base_run_id=提案基准)` 生成新版本。自动重排失败不会回滚已应用的变更，当前课表保持不变，`ApprovalResult.schedule_error` 和 `summary` 说明错误，供人工诊断或回滚。
- `guardrail_cursor` 推进到本轮历史末尾。
- `reject` 不修改主数据或规则，把拒绝理由记入会话历史，提案清空，状态回到 `idle`。

## LLM 凭据与协议

`server/app/agent/llm_client.py` 提供统一的 `LLMTransport` 接口，生产实现是 `OpenAICompatibleTransport`，按配置调用 Chat Completions 或 Responses API；评测使用 `ScriptedLLMTransport`。

凭据发现顺序、环境变量和默认模型见 [API.md](API.md#配置)。关键行为：

- 有显式 API Key 时 `provider=env`。设置 `PAIKE_LLM_API_KEY` 或 `DEEPSEEK_API_KEY` 时默认走 DeepSeek 地址和 `deepseek-chat`；只设置 `OPENAI_API_KEY` 时默认走 OpenAI 地址和 `gpt-4o-mini`。
- 没有显式 Key 时读取本机 OpenCode `auth.json`，先 Zen 后 Go。Zen 默认模型 `deepseek-v4-flash-free`，Go 默认模型 `gpt-5.6-luna`（Responses API）。
- 模型名命中 Responses 列表、以 `gpt-5`/`grok-` 开头，或 Base URL 以 `/responses` 结尾时走 Responses API；其余走 Chat Completions。
- Responses API 默认 `LLM_REASONING_EFFORT=xhigh` 和 240 秒超时，其他情况默认 60 秒；显式 `LLM_TIMEOUT_SECONDS` 优先，非法值回退默认。
- `/healthz` 返回脱敏后的 `provider`、`model`、`api_style`，不返回 Key。

部署在容器里时，Compose 默认只读挂载 `~/.local/share/opencode` 到容器的 `/root/.local/share/opencode`，因此 OpenCode 自动发现也能在容器内使用；也可以通过环境变量显式注入凭据。

## 评测如何观察 Agent

Tier C 用剧本 transport 驱动真实 `AgentRuntime`，不依赖在线模型。四个场景分别观察：

- 模糊偏好是否被转成显式软规则；
- 受保护硬规则是否未被删除或停用；
- 热启动产生 churn 时警告是否进入提案和试算报告；
- 不可排情况下是否带出未排项和冲突信息。

剧本 transport 只替换模型输出，工具执行、护栏、沙箱试算、审批和求解校验全部使用生产代码。`make eval-live` 可切换到真实模型重跑 Tier C，结果受模型和网络影响，不纳入 CI 门禁。评测细节见 [ACCEPTANCE.md](ACCEPTANCE.md)。
