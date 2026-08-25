# paike-pilot 验收标准与测试规则

> 本文档定义"什么算完成"。**任何代码改动后必须通过本文档的全部强制项才算完成。**
> 运行方式：`harness/run_acceptance.sh`（一键执行全部强制项）。

---

## 1. 防走偏三原则

1. **校验器独立原则**：`harness/verify_timetable.py` 校验课表正确性，但
   **禁止 import `app.scheduler`**。它按本文件 §2 的不变量独立重算，与排课算法互为冗余。
2. **不变量优先原则**：§2 的不变量 INV-* 是产品的对错定义。功能可以砍，不变量不许破。
3. **无外部依赖原则**：强制验收不依赖真实 DeepSeek Key、不依赖外网（依赖装好以后）。
   LLM 一律 mock。本期无前端冒烟。

---

## 2. 课表不变量（INV）

对任意一次 `POST /api/schedule/run` 产出的、且为 **current** 的课表版本，
`verify_timetable` 必须逐项通过：

| 编号 | 不变量 | 违反即 |
|---|---|---|
| INV-1 | 同一老师同一 (day,period) ≤ 1 节课 | FAIL |
| INV-2 | 同一班级同一 (day,period) ≤ 1 节课 | FAIL |
| INV-3 | 每条排课的 (class,course,teacher) 对应一条真实 plan | FAIL |
| INV-4 | 每条 plan：已排节数 + 未排报告数 == weekly_count（无静默丢失） | FAIL |
| INV-5 | 无违反 locked 的 teacher_unavailable 硬约束的排课 | FAIL |
| INV-6 | 无违反 locked 的 class_unavailable 硬约束的排课 | FAIL |
| INV-7 | 每条 plan_fixed 硬约束：该班该课程在指定 (day,period) 恰有一节 | FAIL |
| INV-8 | 无违反 teacher_max_per_day 硬约束（老师日课时 ≤ value） | FAIL |
| INV-9 | 全部排课满足 1≤day≤days_per_week 且 1≤period≤periods_per_day | FAIL |
| INV-10 | **已废除**。原「同班同课程同一天 ≤1 节」不再是硬规则；均匀仅为启发式 | — |
| INV-11 | 课表行 / 授课计划中，班级与课程双方 grade 均非空时必须相等 | FAIL |
| INV-12 | 无违反 locked 的 course_unavailable 硬约束的排课（课程禁用时段） | FAIL |
| INV-13 | 无违反 locked 的 teachers_mutex：在约束 **scope 内** 组内任意两人不同格（连堂每一格都计）；scope 空=整周全部课 | FAIL |
| INV-14 | 无违反 locked 的 teachers_same_slot：在约束 **scope 内** 组内占用格集合相等；scope 空=整周全部课；同堂周课时按 scope 内 plan 合计须一致 | FAIL |
| INV-15 | 每条 locked 的 plan_block：该班该课至少 min_blocks 次、每次连续 value 格 | FAIL |
| INV-16 | 每条 locked 的 plan_day_bound：scope 内按日统计节数，满足 payload min/max（value 视为 max）；可选节次窗 | FAIL |
| INV-17 | 每条 locked 的 plan_isolated：该班该课同日不得占用相邻节 | FAIL |

软约束（hard=0）不列入 FAIL，但 `verify` 输出违反数作为 WARN 供观察。

落库门禁：新 run 仅在 `verify_effects` 与 `verify_timetable` 双绿时标为 current。
`partial`（unplaced>0 但硬约束满足）允许 current；硬约束失败禁止。

---

## 2b. 原语层（Effect）

设计权威：[`docs/PRIMITIVES.md`](PRIMITIVES.md)。机器可读登记：`harness/primitives_registry.py`。

| 规则 | 说明 |
|---|---|
| 独立校验 | `harness/verify_effects.py` 校验 placements 是否满足 IR effects；**禁止 import `app.scheduler`** |
| active | registry 中 `status=active` 的 Effect 必须有金标，且 `compile→solve→verify_effects` 全绿（无解金标允许 unplaced，但仍须 effect 合法） |
| planned | 仅登记 + skip/xfail；**不得**对未实现 Effect 假 PASS |
| 改闭包 | 先改 `PRIMITIVES.md` → registry → 再实现 IR / 校验 / 算法 / INV |
| meta | `scheduler` / `catalog.compile` 产出的 Effect 类型 ⊆ `registry.active` |

强制入口：`python harness/verify_effects.py --self-test` + `pytest harness/test_primitives.py`（已含于一键验收）。

---

## 3. 测试分层

### L1 单元测试（server/tests/test_scheduler.py 等）
- 空数据排课 → 空结果，不报错。
- 单一 plan 无约束 → 全部排上。
- teacher_unavailable 全封死 → 该 plan 进 unplaced，其余正常。
- course_unavailable 封死上午 → 该课程不得出现在上午格；与 plan_fixed 冲突 → 抛错。
- teachers_mutex / teachers_same_slot → 满足 INV-13/14；可带 scope；同堂按同等 duration 活动锁步。
- 两条 plan_fixed 撞同一格 → run 返回 4xx 且说明冲突，不落库。
- 同 seed 两次求解结果完全一致（确定性）。
- weekly_count > 可排格数 → 超出部分进 unplaced，INV-4 成立。
- plan_block：至少 K 次连续 size 格；`K×size` 超过剩余周课时 → 422 / BlockInfeasibleError，不降级。
- plan_day_bound：某班某课每天至少/至多 N 节（语数英每天一节 / 副科每天至多一节）；节次窗可选（如仅上午）。
- plan_isolated：某班某课同日禁相邻（主科不要连排）；与 plan_block 互斥。
- 互斥对连堂的每一格生效；同堂无解（可用时段无交集）不得留下占用不一致的 current。
- 落库门禁：伪造违反 INV/Effect 的 placements 不得切换 current。

### L2 API 契约测试（server/tests/test_meta_api.py 等）
- teachers/classes/courses/plans/constraints 的增删改查往返一致。
- plans 的 UNIQUE(class_id,course_id) 冲突 → 4xx。
- 删除老师 → 其 plans/constraints/timetable 级联清理（外键 ON DELETE CASCADE）。
- settings 修改后在 /meta/summary 可见。
- 错误响应形状为 `{"detail": str}`。
- **课表版本**：连续两次 `/schedule/run` 保留两版；`/schedule/revert` 切回后 GET 与旧版一致；超出保留上限（默认 20）裁剪最旧。
- **工具总线**：`/api/tools/plan` 写操作返回 draft；`/api/tools/commit` 落库；与 catalog 同源。

### L3 LLM 解析测试（server/tests/test_llm.py，全部 mock transport）
- prompt（Skill，由 catalog 生成）中包含实体清单与 settings。
- Skill 正文与 `constraint_catalog.llm_type_fragments`、
  `llm_orchestration_guide` 无漂移；`docs/LLM.md` 与 `build_llm_doc()` 一致。
- 合法 JSON 草案 → 正确映射出 teacher_id/class_id/course_id 与节次区间；同堂/互斥映射 `payload.teacher_ids`；连堂映射 `plan_block` / `min_blocks`；每天节数映射 `plan_day_bound`；禁连排映射 `plan_isolated`。
- "下午" 依据 morning_periods 映射为正确节次区间（由 LLM 输出，测试断言后端不二次篡改）。
- 实体名无法匹配 → understood=false 且 questions 非空，constraints 为空。
- LLM 返回非 JSON / HTTP 错误 / 超时 → 接口 502/503 + `{"detail": ...}`，不抛栈。
- 未配置 API Key → 503 且提示配置方法。
- **多轮上下文**：`history` 出现在 system 与本轮 user 之间；`POST /api/chat/parse` 接受 `history`。
- **古怪需求原语拆解**（`harness/weird_scenarios.py` + `test_weird_decompose.py`）：
  mock 金标强制：话术→原语**组合**→bulk/commit→排课→INV + 场景语义断言；
  含糊话术与「现有积木拼不出来」须追问。覆盖升旗空节、主科禁尾节、连堂、每天节数、
  节次窗互斥、两周折每周、百分比改配额等；不是为每句口语加 type。
- **主数据工具**：Skill 含 `upsert_*` / `delete_*`；mock「加班/加课」→ `actions`→`tool_drafts`→commit。
- `GET /api/meta/views` 提供列表列与课表轴。

### L4 黄金路径 e2e（server/tests/test_e2e.py）
**剧本（模拟教务处老师真实操作，顺序执行）：**
1. 重置临时库；经 API 载入 harness 标准数据集（fixtures.SEED）。
2. 手工加约束：李老师周三全天不排（locked=1, source=manual）。
3. mock LLM 注入"王老师周五下午不排课"草案 → /chat/parse → /constraints/bulk 锁定。
4. 锁定 plan_fixed：三年级2班体育固定周二第5节。
5. POST /schedule/run → 200，统计正确（追加为 current 版本）。
6. **verify_timetable 全量校验必须 PASS**（仅校验 current）。
7. GET /schedule?class_id=… 课表形状正确（覆盖计划内全部课程）。
8. GET /export/timetable.xlsx → 200；用 openpyxl 重新打开校验：
   每班一张 sheet、三年级2班周二第5节=体育、单元格内容与 DB 一致。
9. 解锁并删除步骤 3 的约束 → 重排 → verify 仍 PASS 且课表有变化。
10. 清空 plans → 重排 → 空课表，不报错。

**二期增补（`test_entity_tools.py`）**：mock LLM 产出 `upsert_class`/`upsert_course` →
`tools/commit` → 再 `upsert_plan` → `schedule/run` → verify PASS。

### L4b 现实学校 e2e（`harness/realistic_school.py` + `test_realistic_e2e.py`）
模拟一所初中开学排课（七/八/九各 2 班共 6 班、22 位老师，含一师多科）。
种子体育周课时偏低；「一周的一成」用 `weekly_from_percent` 改 `weekly_count`，
不是新约束类型。乐意同一时间上课用已有 `teachers_same_slot`。

1. **金标可解**：不经 LLM，体育配额已按一成写成数字，把教务规则编译成 locked 约束
   → `schedule/run` 全排 → `verify_timetable` PASS → 语义断言（班会钉格、语数英每天、
   语文不连排、体育禁第1–2节且排满一成、陈静/刘洋同堂、教研/比赛空档、
   操场/机房互斥、物理两连堂、一师多科等）。
2. **mock 多轮口语**：五轮教务通知（先改体育计划，再约束）→ `/chat/parse`
   （金标 JSON）→ `tools/commit` 改计划 / bulk 锁定 → 同一套排课 + INV + 语义；
   含糊话术须追问。
3. **live（可选）**：真模型（OpenCode Go `gpt-5.6-luna`，思考强度 `xhigh`）
   走同一管道；类型须覆盖期望原语，允许多拆。强制验收不跑 live。

---

## 4. 验收清单（Definition of Done）

一次改动要合并/交付，必须同时满足：

- [ ] `server/.venv/bin/python -m pytest server/tests harness -q` 全绿（L1-L4）。
- [ ] `harness/verify_timetable.py --self-test` 与 `harness/verify_effects.py --self-test` PASS。
- [ ] 新增约束类型 / 新硬规则 → **先**在本文档 §2 登记 INV 编号并实现校验，再写功能。
- [ ] API 增删改 → 同步更新 ARCHITECTURE.md §6。
- [ ] 不引入新的运行时外部服务依赖。

## 5. 运行方式

```bash
harness/run_acceptance.sh
server/.venv/bin/python -m pytest -m live server/tests   # 可选：真实 DeepSeek 联测（需 .env Key）
```

## 6. live 联测（可选，默认跳过）
`pytest -m live`：

1. **古怪场景套件**（`server/tests/test_weird_decompose.py`）：对 `harness/weird_scenarios.py`
   中可解话术真实调模型 → 期望原语类型 ⊆ 草案 → bulk → 排课 → verify + 语义断言；
   含糊话术须 `understood=false` 或 `questions` 非空。
2. **现实学校套件**（`server/tests/test_realistic_e2e.py`）：强制 OpenCode Go
   `gpt-5.6-luna`（Responses API + `reasoning.effort=xhigh`）理解开学排课通知
   → bulk → 排课 → INV + 语义。无 Go 凭据则 skip。
3. **旧烟测**：`test_live_deepseek_parse` 仍解析一句简单不可用（容忍模型波动）。

凭据：`DEEPSEEK_API_KEY`，或本机 OpenCode Zen/Go 自动发现。仅有 Go 登录时默认
端点 `https://opencode.ai/zen/go/v1`、模型 `gpt-5.6-luna`。
