# paike-pilot 验收标准与测试规则

> 本文档定义"什么算完成"。**任何代码改动后必须通过本文档的全部强制项才算完成。**
> 运行方式：`harness/run_acceptance.sh`（一键执行全部强制项）。

---

## 1. 防走偏原则

1. **校验器独立原则**：`harness/verify_timetable.py` 校验课表正确性，但
   **禁止 import `app.scheduler`**。它按本文件 §2 的不变量独立重算，与排课算法互为冗余。
2. **不变量优先原则**：§2 的不变量 INV-* 是产品的对错定义。功能可以砍，不变量不许破。
3. **CI 无外网大模型**：GitHub Actions / `make test` 不依赖真实 API Key，LLM 一律 mock。
   **本地验收必须 live e2e**：非 CI 的 `harness/run_acceptance.sh` 用 OpenCode Go
   `gpt-5.6-luna` 跑「学校数据 + 教务口语 → 原语 → 求解器」。本期无前端冒烟。
4. **使用路径接到排课**：产品流程是「进数 → 约束 → 排课 → 导出」。新增进数/改数路径
   时必须补从该路径到 `schedule/run` + `verify_timetable` 的测试，不得只测导入或 CRUD。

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
- teachers/classes/courses/plans/constraints 的增删改查往返一致（含 `GET /{id}`）。
- plans 的 UNIQUE(class_id,course_id) 冲突 → 4xx。
- 删除老师 → 其 plans/constraints/timetable 级联清理（外键 ON DELETE CASCADE）。
- settings 修改后在 /meta/summary 可见。
- 错误响应形状为 `{"detail": str}`。
- **课表版本**：连续两次 `/schedule/run` 保留两版；`/schedule/revert` 切回后 GET 与旧版一致；超出保留上限（默认 20）裁剪最旧。
- **工具总线**：`/api/tools/plan` 写操作返回 draft；`/api/tools/commit` 落库；与 catalog 同源。
- **主数据 Excel**：下载模板 → 填 fixtures → `dry_run=true` 不写库 → `dry_run=false&mode=replace` 后列表与文件一致。
- **回得**：`realistic_school.seed_via_api`（REST CRUD 灌库）→ 导出 master → reset → 再导入 → 自然键集合与周课时一致（id 可变）。
- 年级不一致、计划引用不存在的老师、同名老师无备注 → 400 + 行号，库不变。
- `mode=merge` 只改一条周课时，其它计划与约束仍在。
- 误传课表 `timetable.xlsx`（无四张名册 sheet）→ 400。
- `POST /meta/reset` 无 `confirm` → 400；有 confirm 后实体与 current 课表皆空。
- 老师/班级 HTTP 空姓名 → 400（与工具总线一致）。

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
1. 重置临时库；经 **REST CRUD** 载入 harness 标准数据集（`POST /teachers|classes|courses|plans`）。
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

**Excel 全流程（`test_excel_flow_to_schedule_and_export`）**：
下载模板 → 填写 fixtures → dry_run 预览不写库 → 导入 → GET 单条 → 加锁定约束 →
`schedule/run` → verify → 导出课表 xlsx。证明 Excel 进数与 CRUD 一样能走到出品。

**merge 后再排（`test_merge_keeps_constraints_and_other_plans`）**：改周课时后
`schedule/run` + verify（INV-4）。

**回得后再排（`test_roundtrip_realistic_school`）**：REST 灌库 → 导出 master → reset →
再导入 → `schedule/run` + verify。

### L4b 现实学校 e2e（`harness/realistic_school.py` + `test_realistic_e2e.py`）

这是产品形态的主路径：**先用 Excel 灌学校主数据**，再把教务口语交给 LLM 拆成原语，最后求解器排课。
（零星增改仍走 REST CRUD / 工具总线；L4 黄金路径覆盖逐条 POST。）

**数据（`realistic_school`）**：江淮实验中学初中部，5 天 × 8 节；
七年级 7 班、八年级 7 班、九年级 6 班共 20 班；约 50 位老师
（含李娜语英、黄蓉道法+七年级历史、何伟信息+劳动）；
课程按年级分条（七年级有地理生物，八年级加物理，九年级物理+化学，无地理生物）；
授课计划含周课时（体育种子 2 节，由口语改成一周的一成）。

**用户要求（`realistic_scenarios.TURNS` + `ASK_TURNS`）**：

可解五轮（锁定后金标须全排）：
1. 体育至少占一周总课时的一成 → 改 `weekly_count`（不是新约束）
2. 各班班会钉在周一第 1 节（升旗同节，不开新课）
3. 语文每天都有且不连排；数学、英语每天恰好一节
4. 副科每门每天至多一节（物理化学除外，留给连堂）
5. 教研/比赛/家长会空档、体育禁第 1–2 节、音乐/信息周五下午不排、
   **只锁七年级**陈静/刘洋同堂（须带 class/course scope）、
   机房 K=1（何伟/钱信信息技术互斥；何伟信息技术 vs 刘洋美术，劳动不在 scope）、
   兼课日上限、物理/化学两连堂且每天至多 2 节。
   **禁止**用体育老师互斥冒充操场容量。

拼不出来三轮（须追问，constraints 留空，不落库）：
- 操场同时最多 3 班、五位体育老师（K≥2）
- 赵敏/高峰两个人给七年级 1/2/3 班一起上体育（合班）
- 每个班上午语数英加起来至多三节

**测试（课表语义断言，不看 scheduler）**：
1. **金标可解**（无 LLM）：配额已写成数字，约束直接锁定 → 求解。证明实例可解。
2. **mock 管道**：金标 JSON 假装模型输出 → commit/bulk → 求解。证明管道。
3. **mock 追问**：`ASK_TURNS` + 含糊话术 → understood=false、constraints 空。
4. **live e2e（本地验收强制，CI 跳过）**：Luna 真理解可解口语 → 原语/改计划 → 求解；
   另跑 `ASK_TURNS`（不得用体育老师互斥冒充操场、不得用 SameSlot 充合班）。
   期望原语类型 ⊆ 草案（允许多拆）。无 OpenCode Go 凭据则失败。

含糊话术「课表弄得合理一点」仍须追问。古怪场景 live（`test_weird_decompose`）仍可选，不进本地强制验收。

---

## 4. 验收清单（Definition of Done）

一次改动要合并/交付，必须同时满足：

- [ ] `server/.venv/bin/python -m pytest server/tests harness -q` 全绿（L1-L4 mock）。
- [ ] `harness/verify_timetable.py --self-test` 与 `harness/verify_effects.py --self-test` PASS。
- [ ] **本地**（非 CI）：`pytest -m live -o addopts= server/tests/test_realistic_e2e.py` 全绿（Luna e2e）。
- [ ] 新增约束类型 / 新硬规则 → **先**在本文档 §2 登记 INV 编号并实现校验，再写功能。
- [ ] API 增删改 → 同步更新 ARCHITECTURE.md §6。
- [ ] 新增使用路径（进数/导入/合并等）→ 有从该路径到排课（+ 必要时导出）的测试。
- [ ] 不引入新的运行时外部服务依赖。

## 5. 运行方式

```bash
harness/run_acceptance.sh
# 本机额外：pytest -m live server/tests/test_realistic_e2e.py
# 古怪场景 live（可选）：pytest -m live server/tests/test_weird_decompose.py
```

## 6. live 联测

`pytest -m live`（`pytest.ini` 默认 `not live`，需显式打开）：

1. **现实学校 e2e**（本地 `make acceptance` **强制**）：灌入年级/班级/老师/科目/授课计划，
   再把开学通知交给 OpenCode Go `gpt-5.6-luna`（Responses API + `xhigh`）拆原语，
   锁定后求解。无 Go 凭据：CI skip，**本机 fail**。
2. **古怪场景套件**（可选，不进本地强制验收）：单条怪话术 → 原语组合 → 求解。
3. **旧烟测**：`test_live_deepseek_parse` 仍解析一句简单不可用。

凭据：`DEEPSEEK_API_KEY`，或本机 OpenCode Zen/Go 自动发现。仅有 Go 登录时默认
端点 `https://opencode.ai/zen/go/v1`、模型 `gpt-5.6-luna`。
