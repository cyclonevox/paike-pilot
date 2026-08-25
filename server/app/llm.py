"""DeepSeek 约束解析：自然语言 → 结构化约束草案（ARCHITECTURE.md §4.1）。

铁律：LLM 不排课，只产出约束草案；草案必须经人确认（locked=1）后才生效。
可测试性：transport 可注入（ACCEPTANCE.md L3），测试不依赖真实 API Key。
System prompt 来自 llm_skills（catalog 生成），与 UI/校验同源。
"""
from __future__ import annotations

import json
import re

import httpx

from . import config, constraint_catalog
from .llm_skills import load_skill


class LLMError(Exception):
    """LLM 调用或解析失败（消息为人类可读中文）。"""


# 多轮历史上限（user+assistant 各算一条）；防止 prompt 膨胀
MAX_HISTORY_TURNS = 12


def system_prompt() -> str:
    return load_skill()


def _sanitize_history(history: list | None) -> list[dict]:
    """只保留 user/assistant 文本轮次，截断过长内容。"""
    out: list[dict] = []
    for h in history or []:
        if not isinstance(h, dict):
            continue
        role = (h.get("role") or "").strip()
        content = (h.get("content") or h.get("text") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if len(content) > 2000:
            content = content[:2000] + "…"
        out.append({"role": role, "content": content})
    if len(out) > MAX_HISTORY_TURNS:
        out = out[-MAX_HISTORY_TURNS:]
    return out


def build_messages(message: str, context: dict, history: list | None = None) -> list[dict]:
    """组装 prompt：Skill + 多轮历史 +（实体名单/设置 + 本轮用户输入）。"""
    s = context["settings"]
    days, periods = int(s["days_per_week"]), int(s["periods_per_day"])
    morning = int(s.get("morning_periods", 4))
    course_labels = []
    for c in context["courses"]:
        label = c.get("label") or (
            f"{c['grade']}·{c['name']}" if c.get("grade") else c["name"])
        course_labels.append(label)
    roster = {
        "老师名单": [t["name"] for t in context["teachers"]],
        "班级名单": [c["name"] for c in context["classes"]],
        "课程名单": course_labels,
        "排课设置": {
            "每周上课天数": days, "每天节数": periods,
            "周总格数": days * periods,
            "上午节数": morning,
            "上午节次": f"1-{morning}", "下午节次": f"{morning + 1}-{periods}",
        },
    }
    plans = context.get("plans") or []
    if plans:
        roster["现有授课计划"] = plans
    user = json.dumps(roster, ensure_ascii=False) + "\n\n排课要求：" + message
    msgs = [{"role": "system", "content": system_prompt()}]
    msgs.extend(_sanitize_history(history))
    msgs.append({"role": "user", "content": user})
    return msgs


def extract_responses_text(data: dict) -> str:
    """从 OpenAI Responses API JSON 取出模型文本。"""
    if not isinstance(data, dict):
        raise LLMError("大模型返回格式异常，请重试")
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct
    chunks: list[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in ("output_text", "text"):
                    chunks.append(str(part.get("text") or ""))
        elif item.get("type") in ("output_text", "text") and item.get("text"):
            chunks.append(str(item["text"]))
    joined = "".join(chunks).strip()
    if not joined:
        raise LLMError("大模型没有返回可解析的文本，请重试")
    return joined


def parse_json_content(raw_text: str) -> dict:
    """解析模型文本为 JSON 对象；容忍 markdown 代码围栏。"""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, count=1)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, TypeError) as e:
        raise LLMError("大模型返回的内容不是有效 JSON，请重试") from e
    if not isinstance(raw, dict):
        raise LLMError("大模型返回格式异常，请重试")
    return raw


def _split_system(messages: list[dict]) -> tuple[str, list[dict]]:
    instructions = ""
    rest: list[dict] = []
    for m in messages:
        if m.get("role") == "system" and not instructions:
            instructions = str(m.get("content") or "")
        else:
            rest.append(m)
    return instructions, rest


def _post_llm(url: str, payload: dict) -> dict:
    try:
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"},
            json=payload,
            timeout=config.LLM_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
    except httpx.HTTPStatusError as e:
        detail = ""
        try:
            detail = (e.response.text or "")[:300]
        except Exception:
            detail = ""
        suffix = f"：{detail}" if detail else ""
        raise LLMError(
            f"大模型接口返回错误：HTTP {e.response.status_code}{suffix}") from e
    except httpx.HTTPError as e:
        raise LLMError(f"无法连接大模型接口：{e}") from e
    data = resp.json()
    if not isinstance(data, dict):
        raise LLMError("大模型返回格式异常，请重试")
    return data


def _default_transport(messages: list[dict]) -> str:
    """生产传输：OpenAI 兼容 chat/completions，或 gpt-5/Luna 的 Responses API。"""
    if not config.DEEPSEEK_API_KEY:
        raise LLMError(
            "未配置大模型凭据：请在 server/.env 填写 DEEPSEEK_API_KEY，"
            "或在本机安装并登录 OpenCode Zen/Go（将自动复用其 Key）")
    base = (config.DEEPSEEK_BASE_URL or "").rstrip("/")
    if config.uses_responses_api():
        instructions, rest = _split_system(messages)
        rest = [dict(m) for m in rest]
        # OpenAI json_object：input 里必须出现单词 json（instructions 不算）
        if rest:
            last = dict(rest[-1])
            content = str(last.get("content") or "")
            if "json" not in content.lower():
                last["content"] = content + "\n\n请只输出 JSON 对象。"
                rest[-1] = last
        else:
            rest = [{"role": "user", "content": "请只输出 JSON 对象。"}]
        payload: dict = {
            "model": config.DEEPSEEK_MODEL,
            "input": rest,
            "stream": False,
            "max_output_tokens": config.LLM_MAX_OUTPUT_TOKENS,
            "text": {"format": {"type": "json_object"}},
        }
        if instructions:
            payload["instructions"] = instructions
        if config.LLM_REASONING_EFFORT:
            payload["reasoning"] = {"effort": config.LLM_REASONING_EFFORT}
        data = _post_llm(f"{base}/responses", payload)
        return extract_responses_text(data)
    payload = {
        "model": config.DEEPSEEK_MODEL,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "temperature": 0.1,
        "stream": False,
    }
    data = _post_llm(f"{base}/chat/completions", payload)
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError("大模型返回格式异常，请重试") from e


def _find_id(names_to_id: dict[str, int], name: str) -> int | None | str:
    """名字 → id：精确匹配 → 唯一包含匹配；多义返回 'ambiguous'，无匹配返回 None。"""
    name = (name or "").strip()
    if name in names_to_id:
        return names_to_id[name]
    hits = [i for n, i in names_to_id.items() if name and (name in n or n in name)]
    if len(hits) == 1:
        return hits[0]
    return "ambiguous" if len(hits) > 1 else None


def _course_name_map(courses: list[dict]) -> dict[str, int]:
    """课程消歧映射：label、短名、年级+短名 均可命中。"""
    m: dict[str, int] = {}
    for c in courses:
        cid = c["id"]
        name = (c.get("name") or "").strip()
        grade = (c.get("grade") or "").strip()
        label = (c.get("label") or "").strip() or (
            f"{grade}·{name}" if grade and name else name)
        for key in (label, name, f"{grade}{name}", f"{grade}·{name}"):
            if key:
                m.setdefault(key, cid)
                if key == name:
                    conflicts = [x for x in courses if x.get("name") == name]
                    if len(conflicts) > 1:
                        m.pop(name, None)
    return m


def _normalize(raw: dict, context: dict) -> dict:
    """把 LLM 输出的名字映射为 id，校验字段，产出草案（映射失败进 questions）。"""
    out = {"understood": False, "summary": str(raw.get("summary", "")),
           "constraints": [], "questions": list(raw.get("questions") or [])}
    t_map = {t["name"]: t["id"] for t in context["teachers"]}
    c_map = {c["name"]: c["id"] for c in context["classes"]}
    k_map = _course_name_map(context["courses"])
    short_hits: dict[str, list[int]] = {}
    for c in context["courses"]:
        short_hits.setdefault(c["name"], []).append(c["id"])
    periods = int(context["settings"]["periods_per_day"])
    allowed = set(constraint_catalog.type_names())
    ok = True

    for i, c in enumerate(raw.get("constraints") or [], 1):
        item = {"type": c.get("type"), "teacher_id": None, "class_id": None,
                "course_id": None, "day": None, "period_start": None,
                "period_end": None, "value": None, "payload": {},
                "note": str(c.get("note", "")), "display_names": {}}
        problems = []

        def resolve(field: str, mapping: dict, label: str):
            if field not in c:
                return
            raw_name = c.get(field)
            if field == "course" and raw_name:
                hits = short_hits.get((raw_name or "").strip(), [])
                if len(hits) > 1 and raw_name.strip() not in mapping:
                    problems.append(
                        f"第{i}条：课程「{raw_name}」对应多个年级，请写全称（如「三年级·{raw_name}」）")
                    return
            rid = _find_id(mapping, raw_name)
            key = f"{field}_id"
            if rid is None:
                problems.append(f"第{i}条：找不到{label}「{c.get(field)}」")
            elif rid == "ambiguous":
                problems.append(f"第{i}条：{label}「{c.get(field)}」匹配到多个，请说全名")
            else:
                item[key] = rid
                item["display_names"][key] = c.get(field)

        resolve("teacher", t_map, "老师")
        resolve("class", c_map, "班级")
        resolve("course", k_map, "课程")

        if item["type"] not in allowed:
            problems.append(f"第{i}条：未知约束类型「{item['type']}」")
            ok = False
            out["questions"].extend(problems)
            continue

        # 同堂 / 互斥：teachers 名字列表 → payload.teacher_ids；可选 scope
        if item["type"] in ("teachers_same_slot", "teachers_mutex"):
            names = c.get("teachers") or c.get("teacher_names") or []
            if not isinstance(names, list):
                problems.append(f"第{i}条：teachers 须为名字数组")
            else:
                ids = []
                disp = []
                for nm in names:
                    rid = _find_id(t_map, str(nm))
                    if rid is None:
                        problems.append(f"第{i}条：找不到老师「{nm}」")
                    elif rid == "ambiguous":
                        problems.append(f"第{i}条：老师「{nm}」匹配到多个，请说全名")
                    else:
                        ids.append(rid)
                        disp.append(str(nm))
                payload: dict = {"teacher_ids": ids}
                # 可选 scope：courses / classes / plan_ids
                course_names = c.get("courses") or c.get("course_names") or []
                if course_names:
                    if not isinstance(course_names, list):
                        problems.append(f"第{i}条：courses 须为名字数组")
                    else:
                        cids = []
                        for nm in course_names:
                            rid = _find_id(k_map, str(nm))
                            if rid is None:
                                problems.append(f"第{i}条：找不到课程「{nm}」")
                            elif rid == "ambiguous":
                                problems.append(f"第{i}条：课程「{nm}」多义，请写全称")
                            else:
                                cids.append(rid)
                        payload["course_ids"] = cids
                class_names = c.get("classes") or c.get("class_names") or []
                if class_names:
                    if not isinstance(class_names, list):
                        problems.append(f"第{i}条：classes 须为名字数组")
                    else:
                        cids = []
                        for nm in class_names:
                            rid = _find_id(c_map, str(nm))
                            if rid is None:
                                problems.append(f"第{i}条：找不到班级「{nm}」")
                            elif rid == "ambiguous":
                                problems.append(f"第{i}条：班级「{nm}」多义")
                            else:
                                cids.append(rid)
                        payload["class_ids"] = cids
                if c.get("plan_ids") is not None:
                    try:
                        payload["plan_ids"] = [int(x) for x in c["plan_ids"]]
                    except (TypeError, ValueError):
                        problems.append(f"第{i}条：plan_ids 须为整数数组")
                item["payload"] = payload
                item["display_names"]["teachers"] = disp
                item["teacher_names"] = disp

        for f in ("day", "period_start", "period_end", "value"):
            v = c.get(f)
            if v is not None:
                try:
                    item[f] = int(v)
                except (TypeError, ValueError):
                    problems.append(f"第{i}条：{f} 不是数字")
        if item["day"] is not None and not (1 <= item["day"] <= 7):
            problems.append(f"第{i}条：day 超出范围")
        if item["period_start"] is not None and item["period_end"] is None:
            item["period_end"] = item["period_start"]
        if item["period_start"] is not None and item["period_end"] is not None:
            if not (1 <= item["period_start"] <= item["period_end"] <= max(periods, 24)):
                problems.append(f"第{i}条：节次范围异常")

        need_map = {
            "teacher_unavailable": ["teacher_id", "period_start"],
            "class_unavailable": ["class_id", "period_start"],
            "plan_fixed": ["class_id", "course_id", "day", "period_start"],
            "teacher_max_per_day": ["teacher_id", "value"],
            "course_unavailable": ["course_id", "period_start"],
            "teachers_same_slot": [],
            "teachers_mutex": [],
            "plan_block": ["class_id", "course_id", "value"],
            "plan_day_bound": ["class_id", "course_id"],
            "plan_isolated": ["class_id", "course_id"],
        }
        for f in need_map.get(item["type"], []):
            if item[f] is None:
                problems.append(f"第{i}条：缺少 {f}")
        if item["type"] in ("teachers_same_slot", "teachers_mutex"):
            if len((item.get("payload") or {}).get("teacher_ids") or []) < 2:
                problems.append(f"第{i}条：至少需要 2 位老师")
        if item["type"] == "plan_block":
            payload = dict(item.get("payload") or {})
            mb = c.get("min_blocks")
            if mb is None and isinstance(c.get("payload"), dict):
                mb = c["payload"].get("min_blocks")
            payload["min_blocks"] = int(mb) if mb is not None else 1
            item["payload"] = payload
        if item["type"] == "plan_day_bound":
            payload = dict(item.get("payload") or {})
            src = c.get("payload") if isinstance(c.get("payload"), dict) else {}
            for key in ("min", "max"):
                raw_v = c.get(key)
                if raw_v is None:
                    raw_v = src.get(key)
                if raw_v is not None:
                    try:
                        payload[key] = int(raw_v)
                    except (TypeError, ValueError):
                        problems.append(f"第{i}条：{key} 不是数字")
            item["payload"] = payload
            if payload.get("min") is None and payload.get("max") is None \
                    and item.get("value") is None:
                problems.append(f"第{i}条：plan_day_bound 须指定 min 或 max（或 value）")

        if problems:
            out["questions"].extend(problems)
            ok = False
        else:
            out["constraints"].append(item)

    # ---- actions / tool_calls → 规范化 tool drafts ----
    out["actions"] = []
    action_drafts, action_ok = _normalize_actions(raw, context, out)
    if not action_ok:
        ok = False
    out["actions"] = action_drafts

    has_work = bool(out["constraints"] or out["actions"])
    out["understood"] = bool(ok and not out["questions"] and
                             (has_work or raw.get("understood")))
    if not has_work and not out["questions"]:
        out["questions"].append("没有识别到有效的排课要求，请换个说法试试")
    return out


ALLOWED_ACTION_TOOLS = frozenset({
    "upsert_teacher", "upsert_class", "upsert_course", "upsert_plan",
    "delete_teacher", "delete_class", "delete_course", "delete_plan",
    "delete_constraint",
    "run_schedule", "revert_schedule", "upsert_constraint",
})


def _normalize_actions(raw: dict, context: dict, out: dict) -> tuple[list[dict], bool]:
    """把 LLM actions 映射为 {name, args} 草案；失败写入 questions。"""
    t_map = {t["name"]: t["id"] for t in context["teachers"]}
    c_map = {c["name"]: c["id"] for c in context["classes"]}
    k_map = _course_name_map(context["courses"])
    drafts: list[dict] = []
    ok = True
    items = raw.get("actions") or raw.get("tool_calls") or []
    if not isinstance(items, list):
        out["questions"].append("actions 必须是数组")
        return [], False

    for i, a in enumerate(items, 1):
        if not isinstance(a, dict):
            out["questions"].append(f"第{i}个 action 格式无效")
            ok = False
            continue
        tool = (a.get("tool") or a.get("name") or "").strip()
        args = dict(a.get("args") or {})
        problems: list[str] = []
        if tool not in ALLOWED_ACTION_TOOLS:
            problems.append(f"第{i}个 action：未知工具「{tool}」")
            out["questions"].extend(problems)
            ok = False
            continue

        # 名字 → id（计划 / 删除）
        if tool == "upsert_plan":
            if "class_id" not in args and args.get("class"):
                rid = _find_id(c_map, args.pop("class"))
                if rid is None or rid == "ambiguous":
                    problems.append(f"第{i}个 action：班级无法匹配")
                else:
                    args["class_id"] = rid
            if "course_id" not in args and args.get("course"):
                rid = _find_id(k_map, args.pop("course"))
                if rid is None or rid == "ambiguous":
                    problems.append(f"第{i}个 action：课程无法匹配")
                else:
                    args["course_id"] = rid
            if "teacher_id" not in args and args.get("teacher"):
                rid = _find_id(t_map, args.pop("teacher"))
                if rid is None or rid == "ambiguous":
                    problems.append(f"第{i}个 action：老师无法匹配")
                else:
                    args["teacher_id"] = rid
            for f in ("class_id", "course_id", "teacher_id", "weekly_count"):
                if args.get(f) is None:
                    problems.append(f"第{i}个 action：缺少 {f}")

        if tool.startswith("delete_") and args.get("id") is None:
            # 允许按 name 删老师/班级；课程用 name+grade；计划用 class+course
            kind = tool.replace("delete_", "")
            if kind == "teacher" and args.get("name"):
                rid = _find_id(t_map, args["name"])
                if isinstance(rid, int):
                    args = {"id": rid}
                else:
                    problems.append(f"第{i}个 action：找不到老师「{args.get('name')}」")
            elif kind == "class" and args.get("name"):
                rid = _find_id(c_map, args["name"])
                if isinstance(rid, int):
                    args = {"id": rid}
                else:
                    problems.append(f"第{i}个 action：找不到班级「{args.get('name')}」")
            elif kind == "course" and (args.get("course") or args.get("name")):
                rid = _find_id(k_map, args.get("course") or args.get("name"))
                if isinstance(rid, int):
                    args = {"id": rid}
                else:
                    problems.append(f"第{i}个 action：找不到课程")
            elif kind == "plan":
                problems.append(f"第{i}个 action：删除计划须指定 id")
            else:
                problems.append(f"第{i}个 action：删除须指定 id")

        if tool in ("upsert_teacher", "upsert_class") and not (args.get("name") or "").strip():
            if args.get("id") is None:
                problems.append(f"第{i}个 action：缺少 name")
        if tool == "upsert_course":
            if not (args.get("name") or "").strip() or not (args.get("grade") or "").strip():
                if args.get("id") is None:
                    problems.append(f"第{i}个 action：课程须有 name 与 grade")

        if problems:
            out["questions"].extend(problems)
            ok = False
        else:
            drafts.append({"name": tool, "args": args})

    return drafts, ok


def parse_constraints(
    message: str,
    context: dict,
    *,
    history: list | None = None,
    transport=None,
) -> dict:
    """主入口：自然语言 → 约束草案 + actions。失败抛 LLMError（router 转 503）。"""
    message = (message or "").strip()
    if not message:
        raise LLMError("消息不能为空")
    send = transport or _default_transport
    raw_text = send(build_messages(message, context, history=history))
    raw = parse_json_content(raw_text)
    return _normalize(raw, context)


# 动态 Skill 文本（与 catalog 同源）；保留名字供旧测试/文档引用
SYSTEM_PROMPT = load_skill()
