"""Atomic compare-and-swap persistence for agent proposal approval completion.

``claim_and_apply_proposal`` clears the approved proposal before the optional
auto re-schedule runs. Another runtime instance may create a newer pending
proposal in that window; this helper refuses to clear or overwrite that newer
state when persisting the approval completion summary.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .domain import Proposal, SessionId
from .infra import connect_v2, fetch_one


def finalize_proposal_approval(
    db_path: Path | str | None,
    session_id: SessionId,
    *,
    approved_proposal_id: str,
    messages: list[dict[str, Any]],
    guardrail_cursor: int,
    updated_at: str,
) -> bool:
    """Persist approval completion only if no newer pending proposal replaced it."""
    with connect_v2(db_path, immediate=True) as conn:
        row = fetch_one(
            conn,
            "SELECT status, pending_proposal_json FROM agent_sessions "
            "WHERE session_id = ?",
            (session_id,),
        )
        if row is None or row["status"] != "idle":
            return False
        pending_raw = row["pending_proposal_json"]
        if pending_raw:
            try:
                pending = Proposal.model_validate_json(pending_raw)
            except ValueError:
                return False
            if pending.proposal_id != approved_proposal_id:
                return False
        conn.execute(
            "UPDATE agent_sessions SET status = 'idle', messages_json = ?, "
            "pending_proposal_json = NULL, guardrail_cursor = ?, updated_at = ? "
            "WHERE session_id = ?",
            (
                json.dumps(
                    [dict(message) for message in messages],
                    ensure_ascii=False,
                ),
                int(guardrail_cursor),
                updated_at,
                session_id,
            ),
        )
        return True
