"""全局配置：从 server/.env 读取，提供 LLM 端点与排课默认参数。

LLM 凭据解析顺序（任一满足即可用）：
1. 显式配置 server/.env 的 DEEPSEEK_API_KEY → 走 DeepSeek 官方/自定义端点；
2. 未配置时自动发现本机 OpenCode 凭据（~/.local/share/opencode/auth.json）：
   - 优先 OpenCode Zen（provider=`opencode`）→ https://opencode.ai/zen/v1，
     默认模型 deepseek-v4-flash-free；
   - 否则 OpenCode Go（provider=`opencode-go`）同样走 Zen 端点 + flash-free
     （若 Go Key 不被 Zen 接受，请在 OpenCode 里 /connect OpenCode Zen）。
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
OPENCODE_AUTH = Path.home() / ".local/share/opencode/auth.json"


def _opencode_api_key(provider: str) -> str:
    """从本机 OpenCode auth.json 读取指定 provider 的 API Key（找不到返回空串）。"""
    try:
        data = json.loads(OPENCODE_AUTH.read_text(encoding="utf-8"))
        entry = data.get(provider, {})
        return entry.get("key", "") if entry.get("type") == "api" else ""
    except (OSError, json.JSONDecodeError):
        return ""


def _discover_opencode() -> tuple[str, str]:
    """返回 (provider_label, api_key)。优先 Zen，其次 Go。"""
    zen = _opencode_api_key("opencode")
    if zen:
        return "opencode-zen", zen
    go = _opencode_api_key("opencode-go")
    if go:
        # 本机只有 Go 登录时，仍默认打 Zen free 模型（用户可改 .env）
        return "opencode-zen", go
    return "none", ""


_env_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
if _env_key:
    LLM_PROVIDER = "deepseek"
    DEEPSEEK_API_KEY = _env_key
    DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
else:
    LLM_PROVIDER, DEEPSEEK_API_KEY = _discover_opencode()
    DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", OPENCODE_ZEN_BASE_URL)
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", OPENCODE_ZEN_DEFAULT_MODEL)

if not DEEPSEEK_API_KEY:
    LLM_PROVIDER = "none"

# 可选 API 鉴权：未配置则保持开放（局域网试点请自行设置）
API_TOKEN = os.getenv("API_TOKEN", "").strip()
# CORS：逗号分隔；空则 "*"
_cors = os.getenv("CORS_ORIGINS", "").strip()
CORS_ORIGINS = [o.strip() for o in _cors.split(",") if o.strip()] or ["*"]
