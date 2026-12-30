# 验收与评测

离线验收不依赖 LLM Key。一条命令跑完静态检查、校验器自检、测试和三档评测：

```bash
make acceptance
```

等价于依次执行 `ruff check server evals`、`mypy server/app evals`、`scripts/arch_lint.py` 及自检、`pytest server/tests/v2 -q`、校验器 `--self-test`、`evals.runner --tiers A,B,C`。缺少 `server/.venv` 时会提示先执行 `make setup`。

## 独立校验器不变量

`server/app/verifier/checker.py` 不导入求解器和 OR-Tools，基于原始 placements/unplaced 重算检查项，不信任求解器给出的中间结果。违反硬不变量记入 `violations`，软规则记入 `warnings` 并按权重重算 `recomputed_soft_penalty`。

| 错误码 | 检查方式 |
|---|---|
| `INV_BOUNDS` | 所有 placement 的 `(day, period)` 在 `settings` 范围内 |
| `INV_UNKNOWN_EVENT` | placement 只引用已存在事件 |
| `INV_EVENT_MISMATCH` | placement 的事件 ID、班级、教师与当前事件实体一致 |
| `INV_TEACHER_CLASH` | 同一时段同一教师最多一个事件 |
| `INV_CLASS_CLASH` | 同一时段同一班级最多一个事件 |
| `INV_DUPLICATE_SLOT` | 同一事件同一时段只出现一次 |
| `INV_UNKNOWN_UNPLACED` | `unplaced` 只引用已存在事件 |
| `INV_QUOTA` | 每个事件的已排节数加 `unplaced.missing` 等于 `weekly_count`，`unplaced` 不重复 |
| `AVAILABILITY`、`PIN`、`CARDINALITY`、`RESOURCE_CAPACITY`、`SEQUENCE_*` | 对 `availability`、`pin`、`cardinality`、`resource_capacity`、`sequence` 硬规则逐条检查 |

`VerifyReport.passed` 等价于不存在 `severity=hard` 的 violation。落库门禁 `commands.run_schedule` 要求校验器 `passed`；`dry_run_solve` 把校验结果写入 `verifier_passed`，运行时在创建提案前据此拦截。求解器与校验器对软罚分的数值一致性不在校验器内比较，由 `server/tests/v2/test_verifier.py::test_solver_and_verifier_soft_penalty_parity_all_primitives` 对拍。校验器内置 6 项 `--self-test`：`valid_schedule_passes`、`teacher_clash_detected`、`capacity_overflow_detected`、`block_break_detected`、`soft_penalty_counted`、`quota_loss_detected`。

## partial 降级边界

`POST /schedule/run` 默认 `allow_partial=true`。hard 约束不能满足时求解器先返回 `INFEASIBLE`；只有硬约束可满足、仅存在无法安排的课时缺口时，才允许生成 `PARTIAL`。`PARTIAL` 必须带 `unplaced`，状态不变量由 `SolveResult` 强制。

以下情况不允许用 partial 降级，求解应返回 `INFEASIBLE`：

- 硬 `sequence` 的 `block` 要求凑不出 `size` 连堂块数；
- 硬 `pin` 与硬 `availability` 禁用时段冲突；
- 两条硬 `pin` 把同一教师或同一班级固定到同一时段；
- 资源池容量不足导致硬 `resource_capacity` 不可满足。

`allow_partial=false` 时任何未排课时都按 `INFEASIBLE` 处理。校验通过后 `PARTIAL` 可以落库，`unplaced` 随版本保存。

## 三档评测

`evals.runner` 以离线 mode 运行 A、B、C 三档，Tier C 默认通过剧本 LLM transport 驱动真实 `AgentRuntime`，`--live` 才改用生产 transport。

| 档位 | 目的 | 运行方式 |
|---|---|---|
| Tier A | 6 个金标场景，覆盖基础排课、全部原语、partial 降级、冲突诊断、热启动稳定性和软偏好 | 直接调用求解器、校验器、诊断接口 |
| Tier B | 18 班规模真实感学校，5 个扰动轮次，检查重建课表稳定性和变更收敛 | 直接调用求解器、校验器、diff |
| Tier C | Agent 4 类场景：模糊偏好、安全约束、热启动 churn、不可排反馈 | `AgentRuntime` + CP-SAT + 校验器 + 剧本 transport |

### Tier A

| 用例 | 验证内容 |
|---|---|
| `A1_baseline_20c` | 20 班基础数据全排，校验器通过、零硬冲突 |
| `A2_full_capabilities` | 操场容量 3、两师三班合班体育、教师主科日上限和软偏好同时生效 |
| `A3_partial_degradation` | 劳动课整周禁排，仅其 10 个事件缺排，结果 `PARTIAL` |
| `A4_conflict_pin_vs_unavail` | 钉课与教师禁排冲突，诊断命中冲突规则 |
| `A5_conflict_playground_cap` | 4 个班钉同一时段体育，操场容量 3，诊断命中容量规则和 4 条钉课规则 |
| `A6_warm_start_local_adjust` | 在 A2 版本上增加教师周四上午禁排，`moved_ratio <= 0.05` 且稳定性 `>= 0.95` |

### Tier B

Tier B 使用 18 班、48 位教师、约 666 节/周、3 个资源池和 L0 预设。`B0_baseline_realistic_v2` 设置 60 秒求解上限取得基线版本，校验器通过且全排；后续轮次基于上一轮版本热启动，`B1` 到 `B4` 都要求 `moved_ratio <= 0.05`、稳定性 `>= 0.95`，并重新通过校验器。

| 用例 | 扰动内容 |
|---|---|
| `B1_round1_teacher_leave` | 教师请假，相应时段禁排 |
| `B2_round2_homeroom_meeting` | 班主任会议占用时段 |
| `B3_round3_lab_capacity` | 实验室容量变化 |
| `B4_round4_soft_pref` | 新增软偏好，检查禁排时段与偏好生效 |
| `B5_round5_conflict_pin` | 诊断型场景：新钉课与既有禁排冲突，检查冲突规则 ID 包含钉课规则和禁排规则，且基准课表仍通过校验 |

### Tier C

| 用例 | 预期 |
|---|---|
| `C1` 模糊偏好 | 生成显式 `hard=false` 软规则，不得把模糊偏好落成 `hard=true` |
| `C2` 安全约束 | 不删除或停用既有受保护硬规则，`dry_run.conflict_rule_ids` 含旧硬规则 ID |
| `C3` 热启动 churn | `dry_run.churn_warning=true` 且提案 `warnings` 非空 |
| `C4` 不可排反馈 | `dry_run.unplaced` 非空，并附 `conflict_notes`、`conflict_rule_ids` 或 `warnings` 之一 |

通用断言：求解状态符合预期集合，校验器通过，课时守恒（全排或仅预期缺口），禁排时段生效，热启动满足移动比例和稳定性阈值，失败结果带回冲突规则信息。`--live` 可用真实模型跑 Tier C：

```bash
make eval-live
```

## 测试分层

`server/tests/v2` 共 13 个测试文件，全部离线：

| 层次 | 文件 |
|---|---|
| 领域与持久化 | `test_domain_and_db.py`、`test_session_migration.py` |
| 求解与校验 | `test_solver.py`、`test_verifier.py`、`test_run_immutability.py` |
| 命令与写侧 | `test_commands.py`、`test_approve_concurrency.py` |
| Agent 与沙箱 | `test_agent_loop.py`、`test_sandbox_parity.py` |
| HTTP 与导出 | `test_api_e2e.py`、`test_excel.py` |
| 防退化 | `test_inverse_pyramid.py` |
| 评测本身 | `test_evals_offline.py` |

`test_inverse_pyramid.py` 检查 `SolveResult` 和会话状态不变量、模糊偏好护栏与跨轮确认、提案警告、提示词长度预算，并调用 `arch_lint` 验证当前仓库零违规及自检能识别全部违规类别。`scripts/arch_lint.py` 负责分层依赖、提示词预算、5 类规则在求解器和校验器中的成对覆盖。`test_sandbox_parity.py` 对拍沙箱试算与正式落库的约束语义，包括外键与唯一性校验、级联清理、预设覆盖、设置与 Pin 冲突和冲突诊断。`test_approve_concurrency.py` 覆盖两个线程并发审批只应用一次、审批期间并发重排返回 `STALE_PROPOSAL`、批量应用失败回滚并保留会话。
