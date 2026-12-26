"""paike-pilot v2 Agent package: ReAct runtime, atomic tools, prompts, LLM clients."""
from .guardrails import (
    GUARDRAIL_FUZZY_HARD_RULE,
    audit_proposal_warnings,
    forced_dry_run_required,
    fuzzy_preference_guardrail,
    verifier_failure_feedback,
)
from .llm_client import (
    LLMClientError,
    LLMConfig,
    OpenAICompatibleTransport,
    ScriptedLLMTransport,
    resolve_llm_config,
)
from .prompts import SYSTEM_PROMPT, system_prompt
from .runtime import AgentRuntime
from .tools import (
    ASK_USER_TOOL,
    DRY_RUN_SOLVE_TOOL,
    PROPOSE_CHANGES_TOOL,
    QUERY_ROSTER_TOOL,
    QUERY_RULES_TOOL,
    QUERY_SCHEDULE_TOOL,
    TOOL_DEFINITIONS,
    TOOLS,
    ProposalRequest,
    SandboxState,
    ToolExecutor,
    apply_mutations_to_snapshot,
    mutation_fingerprint,
    normalize_mutations,
)

__all__ = [
    "ASK_USER_TOOL",
    "GUARDRAIL_FUZZY_HARD_RULE",
    "DRY_RUN_SOLVE_TOOL",
    "LLMClientError",
    "LLMConfig",
    "OpenAICompatibleTransport",
    "PROPOSE_CHANGES_TOOL",
    "ProposalRequest",
    "QUERY_ROSTER_TOOL",
    "QUERY_RULES_TOOL",
    "QUERY_SCHEDULE_TOOL",
    "SYSTEM_PROMPT",
    "SandboxState",
    "ScriptedLLMTransport",
    "TOOL_DEFINITIONS",
    "TOOLS",
    "ToolExecutor",
    "AgentRuntime",
    "apply_mutations_to_snapshot",
    "audit_proposal_warnings",
    "forced_dry_run_required",
    "fuzzy_preference_guardrail",
    "mutation_fingerprint",
    "normalize_mutations",
    "resolve_llm_config",
    "system_prompt",
    "verifier_failure_feedback",
]
