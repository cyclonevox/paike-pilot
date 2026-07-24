# paike-pilot 验收标准与测试规则

> 本文档定义"什么算完成"。**任何代码改动后必须通过本文档的全部强制项才算完成。**
> 运行方式：`harness/run_acceptance.sh`（一键执行全部强制项）。

---

## 1. 防走偏三原则

1. **校验器独立原则**：`harness/verify_timetable.py` 校验课表正确性，但
   **禁止 import `app.scheduler`**。它按本文件 §2 的不变量独立重算，与排课算法互为冗余。
2. **不变量优先原则**：§2 的不变量 INV-* 是产品的对错定义。功能可以砍，不变量不许破。
3. **无外部依赖原则**：强制验收不依赖真实 DeepSeek Key、不依赖微信开发者工具、
   不依赖外网（依赖装好以后）。LLM 一律 mock；小程序只验源码形态，运行态用 H5 验证。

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
| INV-8 | 无违反 teacher_max_per_day 硬约束（老师日课时 ≤ value；**多条同老师取 min**） | FAIL |
| INV-9 | 全部排课满足 1≤day≤days_per_week 且 1≤period≤periods_per_day | FAIL |
| INV-10 | 同班同课程同一天 ≤1 节（除非 weekly_count > days_per_week） | FAIL |
| INV-11 | 课表行 / 授课计划中，班级与课程双方 grade 均非空时必须相等 | FAIL |
| INV-12 | 无违反 locked 的 course_unavailable 硬约束的排课（课程禁用时段） | FAIL |
| INV-13 | 无违反 locked 的 teachers_mutex：在约束 **scope 内** 组内任意两人不同格；scope 空=整周全部课 | FAIL |
| INV-14 | 无违反 locked 的 teachers_same_slot：在约束 **scope 内** 组内占用格集合相等；scope 空=整周全部课；同堂周课时按 scope 内 plan 合计须一致 | FAIL |

软约束（hard=0）：**本期关闭入口**（validate 拒绝新写入）；旧行 compile 为空、不参与排课。
历史 WARN 路径保留兼容，不作为产品能力。

---

## 2b. 原语层（Effect）

设计权威：[`docs/PRIMITIVES.md`](PRIMITIVES.md)。机器可读登记：`harness/primitives_registry.py`。

| 规则 | 说明 |
|---|---|
| 独立校验 | `harness/verify_effects.py` 校验 placements 是否满足 IR effects；**禁止 import `app.scheduler`** |
| active | registry 中 `status=active` 的 Effect 必须有金标（satisfiable + violate；SameSlot 另需 unsat），且 `compile→normalize→solve→verify_effects` 全绿 |
| planned | 仅登记 + skip/xfail；**不得**对未实现 Effect 假 PASS |
| 改闭包 | 先改 `PRIMITIVES.md` → registry → 再实现 IR / 校验 / 算法 / INV |
| meta | `registry.active` IR 类名 == `constraint_ir.Effect` 联合类型集合（双向相等） |

强制入口：`python harness/verify_effects.py --self-test` + `pytest harness/test_primitives.py`（已含于一键验收）。

---

## 2c. 落库门禁与 status

`ScheduleService`（`server/app/schedule_service.py`）是唯一写 current 课表的路径。

| status | 含义 | 可否 is_current |
|---|---|---|
| `feasible` | effect+INV 双绿且 unplaced=0 | 是 |
| `partial` | 双绿且 unplaced>0（合法不完整） | 是 |
| `hard_infeasible` | effect 或 INV 失败，或求解器硬关系不可修 | **否**（保留旧 current） |
| `fixed_conflict` | FixLesson 冲突 | 否 |
| `timeout` | 预算耗尽且无双绿结果（可与 hard_infeasible 同等对待） | 否 |

**current 课表必须 effect+INV 双绿。** `POST /api/tools/plan` 的 `run_schedule` 仅 dry_run（不写库）；
落库仅 `POST /api/schedule/run` 或 `tools/commit` 且显式包含 `run_schedule`。

---

## 3. 测试分层

### L1 单元测试（server/tests/test_scheduler.py）
- 空数据排课 → 空结果，不报错。
- 单一 plan 无约束 → 全部排上，满足 INV-1..14。
- teacher_unavailable 全封死 → 该 plan 进 unplaced，其余正常。
- course_unavailable 封死上午 → 该课程不得出现在上午格；与 plan_fixed 冲突 → 抛错。
- teachers_mutex / teachers_same_slot → 满足 INV-13/14；可带 scope（plan/course/class/时段），空 scope=全课表；同堂按 scope 内周课时合计一致。
- 两条 plan_fixed 撞同一格 → run 返回 4xx 且说明冲突，不落库。
- 同 seed 两次求解结果完全一致（确定性）。
- weekly_count > 可排格数 → 超出部分进 unplaced，INV-4 成立。
- SameSlot 不可满足 → 不得产出违反 placements 的 current；Cap 多条同老师取 min。

### L2 API 契约测试（server/tests/test_meta_api.py 等）
- teachers/classes/courses/plans/constraints 的增删改查往返一致。
- plans 的 UNIQUE(class_id,course_id) 冲突 → 4xx。
- 删除老师 → 其 plans/constraints/timetable 级联清理（外键 ON DELETE CASCADE）。
- settings 修改后在 /meta/summary 可见。
- 错误响应形状为 `{"detail": str}`。
- **课表版本**：连续两次 `/schedule/run` 保留两版；`/schedule/revert` 切回后 GET 与旧版一致；超出保留上限（默认 20）裁剪最旧。
- **工具总线**：`/api/tools/plan` 写操作返回 draft；`run_schedule` plan 阶段不写库；`/api/tools/commit` 落库；同批 `upsert_class`+`upsert_plan`（按名）一轮成功。
- 新写入 `hard=0` → 422/错误；day 越界（> days_per_week）→ 拒绝。

### L3 LLM 解析测试（server/tests/test_llm.py，全部 mock transport）
- prompt（Skill，由 catalog 生成）中包含实体清单与 settings（老师名、班级名、days_per_week）。
- Skill 正文与 `constraint_catalog.llm_type_fragments` 无漂移。
- 合法 JSON 草案 → 正确映射出 teacher_id/class_id/course_id 与节次区间；同堂/互斥映射 `payload.teacher_ids`。
- "下午" 依据 morning_periods 映射为正确节次区间（由 LLM 输出，测试断言后端不二次篡改）。
- 实体名无法匹配 → understood=false 且 questions 非空，constraints 为空。
- LLM 返回非 JSON / HTTP 错误 / 超时 → 接口 502/503 + `{"detail": ...}`，不抛栈。
- 未配置 API Key → 503 且提示配置方法。
- **多轮上下文**：`history` 出现在 system 与本轮 user 之间；`POST /api/chat/parse` 接受 `history`（前端「清空对话」即不再带上）。
- 对话页源码须含「清空对话」「处理中」pending 气泡，且 `chatParse` 带 history（`check_frontend.py`）。
- **古怪需求原语拆解**（`harness/weird_scenarios.py` + `test_weird_decompose.py`）：
  不用旧「周五下午不排」素材；mock 金标强制：话术→原语组合→bulk→排课→INV-1..14 + 场景语义断言；
  含糊话术须追问。真模型拆解见 §6 live。
- **主数据工具**（二期）：Skill 含 `upsert_*` / `delete_*`；mock「加班/加课」→ `actions`→`tool_drafts`→commit；
  e2e「对话建计划→确认→排课→verify」。
- **三期表示同源**：对话为默认首页 + 课表摘要面板；数据页写入须 `writeViaTool`/`toolsCommit`
  （`check_frontend.py` 断言）；`GET /api/meta/views` 提供列表列与课表轴。

### L4 黄金路径 e2e（server/tests/test_e2e.py）
**剧本（模拟教务处老师真实操作，顺序执行）：**
1. 重置临时库；经 API 载入 harness 标准数据集（fixtures.SEED）。
2. 手工加约束：李老师周三全天不排（locked=1, source=manual）。
3. mock LLM 注入"王老师周五下午不排课"草案 → /chat/parse → /constraints/bulk 锁定。
4. 锁定 plan_fixed：三年级2班体育固定周二第5节。
5. POST /schedule/run → 200，统计正确（追加为 current 版本）。
6. **verify_timetable 全量校验 INV-1..14 必须 PASS**（仅校验 current）。
7. GET /schedule?class_id=… 课表形状正确（覆盖计划内全部课程）。
8. GET /export/timetable.xlsx → 200；用 openpyxl 重新打开校验：
   每班一张 sheet、三年级2班周二第5节=体育、单元格内容与 DB 一致。
9. 解锁并删除步骤 3 的约束 → 重排 → verify 仍 PASS 且课表有变化。
10. 清空 plans → 重排 → 空课表，不报错。

**二期增补（`test_entity_tools.py`）**：mock LLM 产出 `upsert_class`/`upsert_course` →
`tools/commit` → 再 `upsert_plan` → `schedule/run` → verify PASS。

### L5 前端冒烟（harness/check_frontend.sh + harness/test_frontend_lan.py）
- `npm run build:h5` 成功退出码 0。
- pages.json 注册的页面文件全部存在。
- `api/client.js` 中 API 路径清单与后端路由清单一致（脚本比对，防前后端漂移）。
- **H5 局域网契约（防手机连不上后端）**：
  - H5 `DEFAULT_BASE` 必须为同源空串，禁止默认 `localhost:8000`。
  - `resolveBase` 必须在「页面 host 非 loopback + 基址为 localhost/127.0.0.1」时强制改走同源 `''`，并清除有毒 localStorage。
  - `vite.config.js`：`server.host` 为 `0.0.0.0`（或 `true`），且 `/api` 反代本机 `:8000`。
  - `docker/h5/nginx.conf`：`location /api` 反代后端（Docker 手机访问同口径）。
  - 决议用例见 `harness/check_frontend.py` 的 `LAN_BASE_CASES`（pytest 覆盖）。

---

## 4. 验收清单（Definition of Done）

一次改动要合并/交付，必须同时满足：

- [ ] `server/.venv/bin/python -m pytest server/tests harness -q` 全绿（L1-L4）。
- [ ] `harness/verify_timetable.py` 对 e2e 产物输出 `PASS`。
- [ ] 前端冒烟 L5 通过（前端有改动时强制；纯后端改动可跳过）。
- [ ] 新增约束类型 / 新硬规则 → **先**在本文档 §2 登记 INV 编号并实现校验，再写功能。
- [ ] API 增删改 → 同步更新 ARCHITECTURE.md §6 与 L5 的路径清单。
- [ ] 不引入新的运行时外部服务依赖。

## 5. 运行方式

```bash
harness/run_acceptance.sh          # 全部强制项
harness/run_acceptance.sh --no-frontend   # 只跑后端
server/.venv/bin/python -m pytest -m live server/tests   # 可选：真实 DeepSeek 联测（需 .env Key）
```

## 6. live 联测（可选，默认跳过）
`pytest -m live`：

1. **古怪场景套件**（`server/tests/test_weird_decompose.py`）：对 `harness/weird_scenarios.py`
   中可解话术真实调模型 → 期望原语类型 ⊆ 草案 → bulk → 排课 → verify + 语义断言；
   含糊话术须 `understood=false` 或 `questions` 非空。
2. **旧烟测**：`test_live_deepseek_parse` 仍解析一句简单不可用（容忍模型波动）。

凭据任一即可：`DEEPSEEK_API_KEY`，或本机 OpenCode Zen/Go 自动发现（config.py 解析，默认 Zen `deepseek-v4-flash-free`）。
