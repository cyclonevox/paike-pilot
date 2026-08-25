"""全局配置：从 server/.env 读取，提供 LLM 端点与排课默认参数。

LLM 凭据解析顺序（任一满足即可用）：
1. 显式配置 server/.env 的 DEEPSEEK_API_KEY → 走 DeepSeek 官方/自定义端点；
2. 未配置时自动发现本机 OpenCode 凭据（~/.local/share/opencode/auth.json）：
   - 优先 OpenCode Zen（provider=`opencode`）→ https://opencode.ai/zen/v1，
     默认模型 deepseek-v4-flash-free；
   - 否则 OpenCode Go（provider=`opencode-go`）→ https://opencode.ai/zen/go/v1，
     默认模型 gpt-5.6-luna（Responses API，思考强度默认 xhigh）。
"""
import json
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # server/
load_dotenv(BASE_DIR / ".env")

# 容器可把 SQLite 挂到 /data；开发默认 server/data/
_data = os.getenv("PAIKE_DATA_DIR", "").strip()
DATA_DIR = Path(_data) if _data else (BASE_DIR / "data")
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "paike.db"

# 排课时间结构默认值（可在 settings 表中覆盖）
DEFAULT_DAYS_PER_WEEK = 5
DEFAULT_PERIODS_PER_DAY = 8
DEFAULT_MORNING_PERIODS = 4  # 上午节数，用于“下午”等自然语言的节次映射

OPENCODE_ZEN_BASE_URL = "https://opencode.ai/zen/v1"
OPENCODE_ZEN_DEFAULT_MODEL = "deepseek-v4-flash-free"
OPENCODE_GO_BASE_URL = "https://opencode.ai/zen/go/v1"
OPENCODE_GO_DEFAULT_MODEL = "gpt-5.6-luna"
OPENCODE_AUTH = Path.home() / ".local/share/opencode/auth.json"

# 这些模型在 OpenCode Go/Zen 上走 Responses API，不是 /chat/completions
RESPONSES_API_MODELS = frozenset({
    "gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-terra",
    "gpt-5.5", "gpt-5.5-pro",
    "grok-4.5", "muse-spark-1.2-contributor",
})


def uses_responses_api(model: str | None = None) -> bool:
    name = (model or DEEPSEEK_MODEL or "").strip()
    if name in RESPONSES_API_MODELS:
        return True
    return name.startswith("gpt-5") or name.startswith("grok-")


def _opencode_api_key(provider: str) -> str:
    """从本机 OpenCode auth.json 读取指定 provider 的 API Key（找不到返回空串）。"""
    try:
        data = json.loads(OPENCODE_AUTH.read_text(encoding="utf-8"))
        entry = data.get(provider, {})
        return entry.get("key", "") if entry.get("type") == "api" else ""
    except (OSError, json.JSONDecodeError):
        return ""


def _discover_opencode() -> tuple[str, str, str, str]:
    """返回 (provider_label, api_key, base_url, default_model)。优先 Zen，其次 Go。"""
    zen = _opencode_api_key("opencode")
    if zen:
        return "opencode-zen", zen, OPENCODE_ZEN_BASE_URL, OPENCODE_ZEN_DEFAULT_MODEL
    go = _opencode_api_key("opencode-go")
    if go:
        return "opencode-go", go, OPENCODE_GO_BASE_URL, OPENCODE_GO_DEFAULT_MODEL
    return "none", "", OPENCODE_ZEN_BASE_URL, OPENCODE_ZEN_DEFAULT_MODEL


_env_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
_env_url = os.getenv("DEEPSEEK_BASE_URL", "").strip()
_env_model = os.getenv("DEEPSEEK_MODEL", "").strip()
if _env_key:
    LLM_PROVIDER = "deepseek"
    DEEPSEEK_API_KEY = _env_key
    DEEPSEEK_BASE_URL = _env_url or "https://api.deepseek.com"
    DEEPSEEK_MODEL = _env_model or "deepseek-chat"
else:
    LLM_PROVIDER, DEEPSEEK_API_KEY, _disc_url, _disc_model = _discover_opencode()
    DEEPSEEK_BASE_URL = _env_url or _disc_url
    DEEPSEEK_MODEL = _env_model or _disc_model

if not DEEPSEEK_API_KEY:
    LLM_PROVIDER = "none"

_effort = os.getenv("LLM_REASONING_EFFORT", "").strip()
if _effort:
    LLM_REASONING_EFFORT = _effort
elif uses_responses_api(DEEPSEEK_MODEL):
    LLM_REASONING_EFFORT = "xhigh"
else:
    LLM_REASONING_EFFORT = ""

try:
    LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "").strip() or 0)
except ValueError:
    LLM_TIMEOUT_SECONDS = 0.0
if LLM_TIMEOUT_SECONDS <= 0:
    LLM_TIMEOUT_SECONDS = 240.0 if LLM_REASONING_EFFORT else 60.0

try:
    LLM_MAX_OUTPUT_TOKENS = int(os.getenv("LLM_MAX_OUTPUT_TOKENS", "").strip() or 0)
except ValueError:
    LLM_MAX_OUTPUT_TOKENS = 0
if LLM_MAX_OUTPUT_TOKENS <= 0:
    LLM_MAX_OUTPUT_TOKENS = 16000 if uses_responses_api(DEEPSEEK_MODEL) else 4096
