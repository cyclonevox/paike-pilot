# AGENTS.md — 给 AI 代理的开发守则

## 项目是什么
paike-pilot：AI 辅助排课**工具**（FastAPI + SQLite + 确定性求解器）。本期无内置 UI。
LLM（DeepSeek）只把自然语言翻译成结构化约束 / 工具草案，**排课由确定性算法完成**。
扩能力 = 扩 `constraint_catalog` / `entity_catalog`（+ INV + 必要时 IR 原语）+ 工具登记；
**禁止**只在 `scheduler` 里按 type 打补丁。

## 必读文档（按顺序）
1. `docs/ARCHITECTURE.md` — 架构与数据模型的唯一权威来源
2. `docs/ACCEPTANCE.md` — 验收标准、不变量清单、测试规则
3. `docs/PRIMITIVES.md` — IR 原语闭包考究（改 Effect 先改此文）
4. `docs/LLM.md` — LLM 选型/调用口径（与运行时 Skill 同源；改口径先改 catalog 函数）

## 铁律（违反即返工）
1. **改完必跑验收**：`harness/run_acceptance.sh`，全绿才算完成。
2. **不许削弱测试**：不得为了让测试通过而修改/删除断言、校验器或不变量；
   发现测试错了，先与用户确认再改。
3. **校验器独立**：`harness/verify_timetable.py` 与 `harness/verify_effects.py`
   均禁止 import `app.scheduler`。
4. **新硬约束先登记**：新增约束类型/硬规则 → 先在 ACCEPTANCE.md §2 登记 INV，
   在 verify_timetable.py 实现校验，然后才写功能代码。
4b. **新/改 IR Effect**：先更新 `docs/PRIMITIVES.md` 与 `harness/primitives_registry.py`，
   补 `verify_effects` + 金标（`harness/test_primitives.py`），再写 scheduler/catalog；
   不得只改 scheduler。
5. **LLM 不排课**：不得让大模型直接生成/修改 timetable 行；LLM 只产出约束/工具草案，
   且草案必须 locked=1（人确认 / tools/commit）后才参与排课。
5b. **落库双校验门禁**：`run_schedule` / `POST /schedule/run` 落库前必须
   `verify_effects` + `verify_timetable` 双绿；失败不得将新 run 标为 `is_current`。
   `partial`（有 unplaced 但硬约束满足）允许 current；`hard_infeasible` 禁止。
6. **CI / `make test` 不依赖真实 API Key**：LLM 用 mock；`@pytest.mark.live` 在这两处不跑。
   **本地 `make acceptance` 必须跑现实学校 live e2e**（数据 + 教务口语 → Luna 拆原语 → 求解器）。
   无 OpenCode Go 凭据则失败，不得 skip。古怪场景 live 仍可选。
7. **工具链不外溢**：python 依赖只装在项目 `server/.venv/` 内，不安装到系统目录。
8. **文档同步**：改数据模型/API/约束类型 → 同 commit 更新 ARCHITECTURE.md；
   改原语闭包 → 同 commit 更新 PRIMITIVES.md；
   改 LLM 选型/调用规则 → 改 `constraint_catalog.llm_orchestration_guide` 并
   `write_skill_file()`（刷新 Skill 与 `docs/LLM.md`）。
9. **新流程接到排课**：每增加一条使用路径（CRUD / Excel 导入 / 合并 / 清空后再灌等），
   必须有从该路径走到 `POST /schedule/run` + `verify_timetable` 的测试
  （需要课表出品时再加导出）。不得只测中间层。改完跑全量验收。

## 常用命令
```bash
make setup                                 # 依赖（含 ruff）
make lint && make test                     # 与 CI 对齐的本地门禁（不含 live）
make acceptance                            # 一键验收（本机含 Luna e2e）
make docker-up                             # API :8000
server/.venv/bin/python server/run.py      # 起后端 :8000
```

详见 `docs/DEPLOY.md`（Docker / Actions）。
