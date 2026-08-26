# paike-pilot 架构规划

> AI 辅助排课**工具**：录入老师/班级/课程 → 声明排课要求（自然语言或 API）→ 自动排课 → 导出课表。
> 本期无内置 UI；调用面是 HTTP JSON API（`/docs`）。
> 本文档是架构层面的**唯一权威来源**，任何代码改动与本文档冲突时，先更新文档再改代码。
> IR 原语闭包另见 [`docs/PRIMITIVES.md`](PRIMITIVES.md)（改 Effect 先改该文）。

---

## 1. 目标与非目标

### 1.1 目标（本期）
- 教务处老师单人使用，小规模学校（~20 个班、~50 位老师、每班每周 ≤40 课时）。
- 基础数据管理：老师、班级、课程、授课计划（某班某课程每周 N 节、由谁教）；
  Excel 模板导入 / 主数据导出（可回得）/ 一键清空。
- 对话式约束：用自然语言声明要求（"张老师周五下午不排课"），大模型解析成结构化约束，**人确认后锁定**。
- 自动排课：约束求解算法保证硬约束零违反；排不下的课时必须明确报告，不得静默丢弃。
- 课表查询（按班级/按老师）与导出 Excel。
- 产品形态：**工具**（FastAPI + SQLite + 求解器），不是带 UI 的完整应用。

### 1.2 非目标（本期不做）
- 第一方 uni-app / 小程序 / H5 / APK。UI 可日后另做，只消费本 API。
- 多用户、权限、多人协作编辑。
- 教室资源管理、走班制、合班课。
- 实时协商（调课申请→审批流）。仅预留导出后人工分享的路径。
- 云端部署与多学校 SaaS 化。

---

## 2. 总体架构

```
┌──────────────────────────────────────────┐
│ 调用方（curl / OpenAPI / 日后 UI）         │
└──────────────────┬───────────────────────┘
                   │ HTTP/JSON (REST)
┌──────────────────▼───────────────────────┐
│ FastAPI 后端（server/）                   │
│                                          │
│  routers/                                │
│   ├─ meta.py        老师/班级/课程/计划 CRUD│
│   ├─ constraints.py 约束 CRUD + 锁定       │
│   ├─ schedule.py    触发排课 / 查询课表     │
│   ├─ chat.py        自然语言 → 约束草案     │
│   ├─ tools.py       工具总线 plan/commit    │
│   ├─ export.py      课表 / 主数据 xlsx      │
│   └─ import_xlsx.py 主数据 Excel 导入       │
│                                          │
│  核心模块                                 │
│   ├─ scheduler.py   活动型排课引擎          │
│   ├─ schedule_persist.py  落库双校验门禁    │
│   ├─ llm.py         DeepSeek 约束解析      │
│   ├─ exporter.py    课表 Excel（openpyxl）  │
│   ├─ master_xlsx.py 主数据模板/导出/导入    │
│   └─ db.py          SQLite 访问层          │
└───────┬──────────────────────┬───────────┘
        │                      │ HTTPS
┌───────▼───────┐    ┌─────────▼──────────┐
│ SQLite 文件库  │    │ DeepSeek API        │
│ server/data/  │    │ (JSON Output 模式)  │
└───────────────┘    └────────────────────┘
```

### 2.1 第一架构原则：LLM 不排课
大模型**只做**"自然语言 → 结构化约束 / 工具草案"的翻译；课表的可行性由确定性算法保证。
原因：课表是硬约束满足问题，LLM 直接生成大课表必然出现冲突/漏排且无法校验。

### 2.2 第二架构原则：约束必须经人确认才生效
LLM 解析结果是**草案（draft）**。调用方确认后才写入 `constraints` 并置 `locked=1`
（`POST /constraints/bulk` 或 `tools/commit`）。排课只消费 `locked=1` 的约束。

### 2.3 第三架构原则：落库双校验
`POST /schedule/run` 与 `run_schedule` 在把新 run 标为 `is_current` 之前必须
`verify_effects` + `verify_timetable` 双绿。失败不得切换 current。
有 unplaced 但硬约束满足 → `partial`，允许 current；硬约束不满足 → 不落 current。

---

## 3. 数据模型（SQLite）

约定：`day` 从 1 开始（1=周一），`period` 从 1 开始（1=当天第 1 节）。

### 3.1 实体表
| 表 | 字段 | 说明 |
|---|---|---|
| teachers | id, name, subject?, max_periods_per_day?, note | 老师；`subject` 仅可选备注，任教真相来自 plans |
| classes | id, name, grade, note | 班级 |
| courses | id, name, grade, note；UNIQUE(name, grade) | 课程按年级分条（如「八年级·数学」「七年级·自然」） |
| plans | id, class_id, course_id, teacher_id, weekly_count | 授课计划；UNIQUE(class_id, course_id)；建改时要求班级与课程年级一致 |

展示约定：课程 label = `{grade}·{name}`。同一老师可挂多条 plan（一师多科）。
`plans.weekly_count` 是**格配额**（该班该课一周占几格）。求解时展开为活动：
默认 `duration=1` 的单节；`plan_block` 要求至少 K 次 `size` 连堂时，切成
`K` 个 `duration=size` 活动 + 余数单节。`K×size` 超过剩余周课时（扣固定课后）
→ 硬不可行，禁止静默降级成单节。
「占一周的 X%」不是约束类型：调用方/LLM 用 `weekly_from_percent` 得到 N，再
`upsert_plan` 更新该班该课的 `weekly_count`。`upsert_plan` 按 `(class_id, course_id)`
插入或更新。
删除 plan 会级联删除指向该 (class_id, course_id) 的 `plan_fixed` 约束。

### 3.2 constraints（约束表）
统一约束模型；业务类型登记在 `constraint_catalog`（validate/compile/LLM 同源）：

| type | 含义 | 使用的字段 |
|---|---|---|
| teacher_unavailable | 老师不可用时段 | teacher_id, day?, period_start, period_end |
| class_unavailable | 班级不可用时段（如班级活动） | class_id, day?, period_start, period_end |
| course_unavailable | 课程禁用时段（某课不排在某时段；可限班） | course_id, class_id?, day?, period_start, period_end |
| plan_fixed | 把某班某课程钉死在指定节次 | class_id, course_id, day, period_start(=period_end) |
| teacher_max_per_day | 老师每天最多 N 节课 | teacher_id, value |
| teachers_same_slot | 同堂：scope 内占用格集合相等 | payload.teacher_ids（≥2）+ 可选 scope；scope 内周课时合计须相同 |
| teachers_mutex | 互斥：scope 内任意两人不得同格 | payload.teacher_ids（≥2）+ 可选 scope |
| plan_block | 连堂：至少 K 次、每次连续 value 格 | class_id, course_id, value(=size), payload.min_blocks（默认 1） |
| plan_day_bound | 某班某课每天至少/至多 N 节 | class_id, course_id, value 或 payload.max 为上限；payload.min 为下限；可选 day+节次窗 |
| plan_isolated | 某班某课同日禁相邻节 | class_id, course_id |

公共字段：`day` NULL 表示"每天"；`payload` JSON（同堂/互斥/连堂次数等）；
`hard` 1=硬约束（不可违反）/0=软约束（只参与打分）；
`locked` 0=草案/1=生效；`source` manual/chat。

**同堂/互斥 scope**（均可选，全空=整周该老师全部课）：
- `payload.plan_ids` / `course_ids` / `class_ids`：只把匹配的授课计划课时计入关系；
- 约束行上的 `day` + `period_start`/`period_end`：只在该时段窗内计入关系。

**同堂算法语义**：对齐的是 **同等 duration 的活动**（锁步同一起点），不是「先各自贪心再比较占用集合」。
INV-14 仍检查 scope 内占用格集合相等。无解时活动进 unplaced，不得留下占用不一致的 current。

**互斥**：scope 内任意两人不得共享同一 `(day,period)`；连堂的**每一格**都计入占用。

约束经 catalog **compile** 为 IR effects；`scheduler.solve` **只吃 effects**，禁止再按 type 打补丁。

**原语闭包**：设计权威见 [`docs/PRIMITIVES.md`](PRIMITIVES.md)；机器登记
`harness/primitives_registry.py`；独立校验 `harness/verify_effects.py`（禁 import scheduler）。
新 Effect 须先改 PRIMITIVES + registry + 金标，再实现算法。`Bound` / `Isolated` / `Block` 已 active。`teacher_max_per_day` compile 为 Bound。

### 3.3 timetable / unplaced / schedule_runs（课表版本）
`timetable: id, run_id, class_id, course_id, teacher_id, plan_id, day, period`。
`unplaced: id, run_id, plan_id, missing, reason`（排不下的课时数与原因）。
`schedule_runs: run_id, created_at, placed, unplaced_count, seed, note, is_current`。

每次 `POST /api/schedule/run` 生成新 `run_id`，写入 timetable/unplaced 后
**仅当双校验通过**才标 `is_current=1`。查询 / 导出 / `verify_timetable` 只看 current。
`POST /api/schedule/revert {run_id}` 切换 current（只回退课表结果，不回退约束/计划）。
历史最多保留最近 20 个 run。INV-4 的可审计依据仍是 current 版的 unplaced。

### 3.4 settings
`key/value` JSON 存储：`days_per_week`(默认5)、`periods_per_day`(默认8)、
`morning_periods`(默认4，上午节数，用于"下午"等自然语言的节次映射)。

---

## 4. 核心流程

### 4.1 对话锁定流程
```
用户: "张建国周五下午不排课，三年级2班的体育固定在周二第5节"
  │
  ▼ POST /api/chat/parse {message, history?}
后端: 装载 实体清单 + settings → 构造 prompt
  │   history = 请求携带的先前 user/assistant 文本（无服务端 session 表）
  │   → DeepSeek → 实体名→ID 映射
  ▼
返回草案: { understood, summary, constraints, questions, actions/tool_drafts }
  │
  ▼ 调用方确认
POST /api/constraints/bulk 或 /api/tools/commit → locked=1
  │
  ▼ POST /api/schedule/run
求解 → persist_if_verified（effect + INV）→ 仅双绿标 current
```

LLM 如何把教务口语拆成积木、何时追问、何时禁止 `run_schedule`：见
[`docs/LLM.md`](LLM.md)（口径函数 `constraint_catalog.llm_orchestration_guide`，
与运行时 Skill 同源）。多轮追问靠请求里的 `history`；清空对话不删已锁定约束。

### 4.2 排课引擎流程（scheduler.solve）
1. **装载**：settings、plans、locked=1 的 constraints（只读 SQLite）。
   主数据由 **REST CRUD** 或 **Excel 导入** 写入同一张表；求解器不读 xlsx。
2. **Compile**：`constraint_catalog.compile_constraints` → IR effects。
3. **活动展开**：FixLesson 预占单节；`Block` 切出 duration=size 的连堂活动；余数单节。
   `K×size` 超过剩余周课时 → `BlockInfeasibleError`（API 422，不落库）。
4. **搜索**：回溯（MRV）+ 启发式均匀（非硬约束）。`place` 一次占连续格。
   SameSlot：锁步放置组内同等 duration 的未放活动。Mutex：按格检查占用。
5. **输出**：`placements`（展开为每格一行）+ `unplaced`。
6. **落库**：`schedule_persist.persist_if_verified`；失败不标 current。

均匀散布（尽量不同天）只是启发式，**不是**不变量。同日多节合法（连堂需要它）。

### 4.3 导出流程
GET /api/export/timetable.xlsx → openpyxl：每班一张 sheet + 教师总表 +
未排课时 sheet（若有）。**课表 xlsx 只作出品，不得回灌求解器。**

GET /api/export/master.xlsx → 与模板同构的主数据工作簿（设置/教师/班级/课程/授课计划），可再导入。
GET /api/export/master-template.xlsx → 空模板 +「说明」sheet。

### 4.3b 主数据导入与清空
POST /api/import/master.xlsx（multipart 文件）：
`dry_run` 默认 true（只校验、不写库）；`mode` 默认 `replace`。
- `replace`：事务内清空老师/班级/课程/计划，并显式删光约束、课表、unplaced、schedule_runs，再插入。
- `merge`：按自然键 upsert；Excel 未出现的旧行与约束保留。
任一单元格失败则整单不写，返回行级 `errors`。缺「教师名册/班级/课程/授课计划」四张表 → 400，提示下载模板。
自然键：班级 `name`；课程 `(name, grade)`；计划 `(班级, 课程)`；老师默认 `name`，同名须用 `note` 区分。

POST /api/meta/reset `{confirm: true}`：清空四类主数据 + 约束 + 课表历史，settings 恢复默认。缺 confirm → 400。
不把 import/reset 登记为 LLM 工具。

### 4.4 工具总线
统一形状：`{name, args} → {ok, draft|result, error}`。写操作默认 **draft**，
人确认后 `POST /api/tools/commit` 才落库。工具：
`list_entities` / `list_constraints` / `get_schedule` / `list_runs` /
`upsert_constraint` / `upsert_teacher|class|course|plan` / `delete_*` /
`run_schedule` / `revert_schedule`。

主数据字段登记在 `entity_catalog`；列表列与课表轴登记在 `view_catalog`
（`GET /api/meta/views`），供日后 UI 与 LLM Skill 同源。
运行时 LLM System = `llm_skills`（catalog 生成积木说明 + **编排口径** + 组合示例；禁止直接写 timetable）。
选型/调用规则见 [`docs/LLM.md`](LLM.md)。

---

## 5. 关键设计决策

### 5.1 为什么 SQLite 而不是服务端数据库
单机单人使用、零配置、随项目分发、备份=拷文件。数据访问集中在 `db.py`，
未来换 Postgres 只动这一层。

### 5.2 为什么自研回溯求解器而不是 OR-Tools
- 规模约 20 班时全校约 700 课时，回溯可能到分钟级；硬约束过紧会无解而非静默丢课。
- 零原生依赖。
- 行为完全可控、可测试；`scheduler.solve` 是纯函数，可整体替换为 CP-SAT。

### 5.3 内置硬规则（不属于约束表，引擎永远遵守）
- R1 同一老师同一 (day,period) 至多 1 节课。
- R2 同一班级同一 (day,period) 至多 1 节课。
- R3 每节课必须对应一条有效 plan（course/teacher 不得张冠李戴）。
- R4 每个 plan：已排节数 + 未排报告数 == weekly_count，否则非法（INV-4）。
- 已废除：同班同课程同一天至多 1 节（原 INV-10）。散布仅为启发式。

### 5.4 LLM 集成的可测试性
`llm.parse_constraints(message, context, *, history=None, transport=None)`：
`transport` 可注入；**任何测试不得依赖真实 API Key**；live 测试单独打标、默认跳过。

### 5.5 LLM 凭据来源与安全
两种来源，任一即可（`config.py` 启动时解析，显式配置优先）：
1. 显式：`server/.env` 的 `DEEPSEEK_API_KEY`（gitignore）。
2. 自动发现：本机 OpenCode 凭据。优先 Zen（`https://opencode.ai/zen/v1`，
   默认 `deepseek-v4-flash-free`）；仅有 Go 时走 `https://opencode.ai/zen/go/v1`，
   默认 `gpt-5.6-luna`（Responses API；`LLM_REASONING_EFFORT` 默认 `xhigh`）。

`gpt-5*` / `grok-*` 走 `/responses`，其余走 `/chat/completions`。
Key 只存后端；`/api/health` 只报告 provider 与模型名，不返回 Key。

---

## 6. API 契约一览（/api 前缀）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | /teachers, /classes, /courses | 列表 / 新建 |
| GET/PUT/DELETE | /teachers/{id} 等 | 单条读取 / 修改 / 删除 |
| GET/POST | /plans | 授课计划列表 / 新建 |
| GET/PUT/DELETE | /plans/{id} | 单条读取 / 修改 / 删除 |
| GET/POST | /constraints | 列表（含草案）/ 新建 |
| GET | /constraints/catalog | 约束类型 schema（与 LLM 同源） |
| POST | /constraints/bulk | 批量确认（chat 草案落库） |
| PUT/DELETE | /constraints/{id} | 锁定切换 / 删除 |
| GET/PUT | /settings | 排课时间结构 |
| GET | /meta/summary | 实体清单+设置（LLM 上下文） |
| GET | /meta/entities | 主数据 entity catalog schema |
| GET | /meta/views | 列表列 + 课表轴（view catalog） |
| POST | /chat/parse | 自然语言 → 约束草案 + actions + tool_drafts；body `{message, history?}` |
| GET | /tools | 工具清单 |
| POST | /tools/plan | 工具草案（calls 或 message→LLM） |
| POST | /tools/commit | 人确认执行写工具（约束/主数据） |
| POST | /schedule/run | 执行排课；仅双绿后标 current。硬不可行 422 |
| GET | /schedule/runs | 课表历史版本列表 |
| POST | /schedule/revert | 切换 current 课表版本（不改约束） |
| GET | /schedule?class_id=\|teacher_id= | 查询 **current** 课表 |
| GET | /export/timetable.xlsx | 导出课表 Excel（不出品主数据） |
| GET | /export/master.xlsx | 导出主数据 Excel（可回导） |
| GET | /export/master-template.xlsx | 主数据空模板 + 说明 |
| POST | /import/master.xlsx | 导入主数据；`dry_run` 默认 true；`mode=replace\|merge` |
| POST | /meta/reset | 清空主数据+约束+课表历史；body `{confirm: true}` |

错误约定：4xx 返回 `{"detail": "人类可读的中文错误"}`；实体名消歧失败不算错误，
走 `questions` 字段正常返回。
`POST /import/master.xlsx` 校验失败例外：HTTP 400 且 body 为
`{ok:false, errors:[{sheet, row, message}], ...}`（行级），不是 `detail` 字符串。

---

## 7. 调用面（本期无内置 UI）

以 OpenAPI（`/docs`）、curl、工具总线为调用面。`view_catalog` / `entity_catalog` /
`constraint_catalog` 保留 schema，供日后 UI 与 Skill 同源，不绑定某一前端框架。

---

## 8. 目录结构

```
paike-pilot/
├── docs/ARCHITECTURE.md, ACCEPTANCE.md, PRIMITIVES.md, LLM.md, DEPLOY.md
├── AGENTS.md                     # 给 AI 代理的开发守则
├── harness/                      # 防走偏设施（见 ACCEPTANCE.md）
│   ├── fixtures.py
│   ├── master_io.py                  # Excel 灌库（测试）
│   ├── realistic_school.py / realistic_scenarios.py  # 初中开学排课 e2e
│   ├── weird_scenarios.py
│   ├── verify_timetable.py
│   ├── verify_effects.py
│   └── run_acceptance.sh
├── server/
│   ├── app/{config,db,scheduler,schedule_persist,llm,exporter,master_xlsx,main}.py
│   ├── app/routers/{meta,constraints,schedule,chat,export,import_xlsx,tools}.py
│   ├── tests/
│   ├── requirements.txt, .env.example, run.py
└── docker/server/                # API 镜像（含 harness）
```

---

## 9. 演进路线（预留但不实现）
- 第一方 UI（消费本 API）。
- 调课协商：在 schedule_runs 之上增加 change_request / 局部改格审批。
- 教室维度：constraints 增加 room 类型，搜索空间加一维。
- 软约束权重化：constraints.hard=0 + weight，打分函数插件化。
- Isolated（打散/禁相邻）已实现：`plan_isolated`。软偏好 PreferTimes、教室、走班仍非目标。
