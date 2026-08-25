"""L3 LLM 解析测试：全部 mock transport，不依赖真实 API Key（ACCEPTANCE.md §3）。"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from app import config, llm  # noqa: E402

from harness import fixtures  # noqa: E402

CONTEXT = {
    "teachers": [{"id": 1, "name": "王志强"}, {"id": 2, "name": "李秀兰"}],
    "classes": [{"id": 1, "name": "三年级1班"}, {"id": 2, "name": "三年级2班"}],
    "courses": [
        {"id": 1, "name": "数学", "grade": "三年级", "label": "三年级·数学"},
        {"id": 2, "name": "体育", "grade": "三年级", "label": "三年级·体育"},
    ],
    "settings": {"days_per_week": 5, "periods_per_day": 8, "morning_periods": 4},
}


def _mock_transport(reply: dict, captured: dict):
    def send(messages):
        captured["messages"] = messages
        return json.dumps(reply, ensure_ascii=False)
    return send


def test_parse_maps_entities_and_periods():
    captured = {}
    draft = llm.parse_constraints(
        fixtures.CHAT_MESSAGE, CONTEXT,
        transport=_mock_transport(fixtures.CHAT_MOCK_LLM_JSON, captured))
    assert draft["understood"] is True
    c = draft["constraints"][0]
    assert c["type"] == "teacher_unavailable"
    assert c["teacher_id"] == 1  # 王志强
    assert (c["day"], c["period_start"], c["period_end"]) == (5, 5, 8)


def test_prompt_contains_roster_and_settings():
    captured = {}
    llm.parse_constraints("测试", CONTEXT,
                          transport=_mock_transport(fixtures.CHAT_MOCK_LLM_JSON, captured))
    user_msg = captured["messages"][-1]["content"]
    assert "王志强" in user_msg and "三年级1班" in user_msg and "体育" in user_msg
    assert "5-8" in user_msg  # 下午节次映射告知 LLM
    assert captured["messages"][0]["role"] == "system"


def test_history_is_passed_to_transport():
    """多轮：history 插在 system 与本轮 user 之间，供追问/修正。"""
    captured = {}
    history = [
        {"role": "user", "content": "张建国周五下午不排课"},
        {"role": "assistant", "content": "张建国 周五第5-8节 不排课"},
    ]
    llm.parse_constraints(
        "改成周四", CONTEXT, history=history,
        transport=_mock_transport(fixtures.CHAT_MOCK_LLM_JSON, captured))
    roles = [m["role"] for m in captured["messages"]]
    assert roles[:4] == ["system", "user", "assistant", "user"]
    assert "改成周四" in captured["messages"][-1]["content"]
    assert "张建国周五下午不排课" in captured["messages"][1]["content"]


def test_chat_parse_api_accepts_history(client, seeded, monkeypatch):
    captured = {}

    def fake(messages):
        captured["messages"] = messages
        return json.dumps(fixtures.CHAT_MOCK_LLM_JSON, ensure_ascii=False)

    monkeypatch.setattr(llm, "_default_transport", fake)
    r = client.post("/api/chat/parse", json={
        "message": "改成周四",
        "history": [
            {"role": "user", "content": "王志强周五下午不排课"},
            {"role": "assistant", "content": "王志强周五第5-8节不排课"},
        ],
    })
    assert r.status_code == 200
    assert any(m["role"] == "assistant" for m in captured["messages"])
    assert "改成周四" in captured["messages"][-1]["content"]


def test_unknown_teacher_goes_to_questions():
    reply = {"understood": True, "summary": "某老师周五不排课", "questions": [],
             "constraints": [{"type": "teacher_unavailable", "teacher": "不存在的人",
                              "day": 5, "period_start": 1, "period_end": 8}]}
    draft = llm.parse_constraints("某老师周五不排课", CONTEXT,
                                  transport=_mock_transport(reply, {}))
    assert draft["understood"] is False
    assert draft["constraints"] == []
    assert draft["questions"] and "不存在的人" in draft["questions"][0]


def test_ambiguous_name_goes_to_questions():
    ctx = dict(CONTEXT, teachers=CONTEXT["teachers"] + [{"id": 3, "name": "王志刚"}])
    reply = {"understood": True, "summary": "", "questions": [],
             "constraints": [{"type": "teacher_max_per_day", "teacher": "王志", "value": 4}]}
    draft = llm.parse_constraints("王志每天最多4节课", ctx,
                                  transport=_mock_transport(reply, {}))
    assert draft["understood"] is False
    assert any("多个" in q for q in draft["questions"])


def test_ambiguous_course_grade_goes_to_questions():
    ctx = dict(
        CONTEXT,
        courses=[
            {"id": 1, "name": "数学", "grade": "七年级", "label": "七年级·数学"},
            {"id": 2, "name": "数学", "grade": "八年级", "label": "八年级·数学"},
        ],
    )
    reply = {
        "understood": True, "summary": "", "questions": [],
        "constraints": [{
            "type": "plan_fixed", "class": "三年级1班", "course": "数学",
            "day": 2, "period_start": 5, "period_end": 5,
        }],
    }
    draft = llm.parse_constraints("数学固定周二第5节", ctx,
                                  transport=_mock_transport(reply, {}))
    assert draft["understood"] is False
    assert any("多个年级" in q or "全称" in q for q in draft["questions"])


def test_course_label_resolves():
    reply = {
        "understood": True, "summary": "固定体育", "questions": [],
        "constraints": [{
            "type": "plan_fixed", "class": "三年级2班", "course": "三年级·体育",
            "day": 2, "period_start": 5, "period_end": 5,
        }],
    }
    draft = llm.parse_constraints("三年级2班体育固定周二第5节", CONTEXT,
                                  transport=_mock_transport(reply, {}))
    assert draft["understood"] is True
    assert draft["constraints"][0]["course_id"] == 2


def test_course_unavailable_maps_from_llm():
    reply = {
        "understood": True,
        "summary": "体育不上午",
        "questions": [],
        "constraints": [{
            "type": "course_unavailable", "course": "三年级·体育",
            "day": None, "period_start": 1, "period_end": 4,
        }],
    }
    draft = llm.parse_constraints("体育不要排在上午", CONTEXT,
                                  transport=_mock_transport(reply, {}))
    assert draft["understood"] is True
    c = draft["constraints"][0]
    assert c["type"] == "course_unavailable"
    assert c["course_id"] == 2
    assert c["class_id"] is None
    assert (c["period_start"], c["period_end"]) == (1, 4)


def test_course_unavailable_with_class():
    reply = {
        "understood": True, "summary": "", "questions": [],
        "constraints": [{
            "type": "course_unavailable", "course": "三年级·体育",
            "class": "三年级1班", "day": 5, "period_start": 5, "period_end": 8,
        }],
    }
    draft = llm.parse_constraints("三年级1班体育周五下午不排", CONTEXT,
                                  transport=_mock_transport(reply, {}))
    assert draft["constraints"][0]["class_id"] == 1
    assert draft["constraints"][0]["course_id"] == 2


def test_invalid_json_raises():
    with pytest.raises(llm.LLMError):
        llm.parse_constraints("随便", CONTEXT, transport=lambda m: "这不是JSON")


def test_parse_json_strips_markdown_fences():
    fenced = '```json\n{"understood": true, "summary": "x", "constraints": [], "questions": ["q"]}\n```'
    raw = llm.parse_json_content(fenced)
    assert raw["understood"] is True and raw["questions"] == ["q"]


def test_extract_responses_text_from_output_message():
    data = {
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [
                {"type": "output_text", "text": '{"ok": true}'},
            ]},
        ]
    }
    assert llm.extract_responses_text(data) == '{"ok": true}'


def test_luna_transport_posts_responses_api(monkeypatch):
    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"output_text": '{"understood":true,"summary":"ok","constraints":[],"questions":["q"]}'}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(config, "DEEPSEEK_BASE_URL", "https://opencode.ai/zen/go/v1")
    monkeypatch.setattr(config, "DEEPSEEK_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(config, "LLM_REASONING_EFFORT", "xhigh")
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 240.0)
    monkeypatch.setattr(config, "LLM_MAX_OUTPUT_TOKENS", 16000)

    text = llm._default_transport([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "user-msg"},
    ])
    assert captured["url"] == "https://opencode.ai/zen/go/v1/responses"
    body = captured["json"]
    assert body["model"] == "gpt-5.6-luna"
    assert body["instructions"] == "sys"
    assert body["input"] == [{"role": "user", "content": "user-msg\n\n请只输出 JSON 对象。"}]
    assert body["reasoning"]["effort"] == "xhigh"
    assert body["text"]["format"]["type"] == "json_object"
    assert "understood" in text


def test_chat_api_without_key_returns_503(client, monkeypatch):
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "")
    r = client.post("/api/chat/parse", json={"message": "测试"})
    assert r.status_code == 503
    assert "未配置" in r.json()["detail"]


def test_chat_parse_api_with_mock(client, seeded, monkeypatch):
    """经 API 的完整草案流程：mock LLM → parse → 草案映射出真实 id。"""
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(fixtures.CHAT_MOCK_LLM_JSON, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": fixtures.CHAT_MESSAGE})
    assert r.status_code == 200
    draft = r.json()
    assert draft["understood"] is True
    assert draft["constraints"][0]["teacher_id"] == seeded["teachers"]["王志强"]


@pytest.mark.live
def test_live_deepseek_parse():
    """可选：真实 DeepSeek 联测（pytest -m live，需 .env 配置 Key）。"""
    if not config.DEEPSEEK_API_KEY:
        pytest.skip("未配置 DEEPSEEK_API_KEY")
    draft = llm.parse_constraints("王志强老师周五下午不要排课", CONTEXT)
    assert isinstance(draft["understood"], bool)
    assert "constraints" in draft and "questions" in draft
