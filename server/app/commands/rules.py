"""Rule write helpers: strict parse_rule validation, toggles, and L0 presets."""
from __future__ import annotations

import sqlite3
from typing import Any

from ..domain.models import DomainError, RuleId, Settings
from ..domain.presets import build_default_school_presets
from ..domain.rules import Rule, dump_rule, dump_rule_json, parse_rule
from ..domain.semantics import parse_strict_bool, validate_pin_bounds
from ..infra import fetch_all, fetch_one, get_settings
from ..queries.views import rule_from_row


def _ensure_write_lock(conn: sqlite3.Connection) -> None:
    """Take SQLite's write lock before reading settings for pin-bound checks.

    Serializes rule writes with ``merge_settings``/``update_settings`` so a
    concurrent settings shrink cannot race between the pin validation read and
    the rule write (write skew).
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _coerce_rule(rule: Rule | dict[str, Any] | str) -> Rule:
    if isinstance(rule, (dict, str)):
        return parse_rule(rule)
    return parse_rule(dump_rule(rule))


def upsert_rule(conn: sqlite3.Connection, rule: Rule | dict[str, Any] | str) -> Rule:
    _ensure_write_lock(conn)
    parsed = _coerce_rule(rule)
    validate_pin_bounds(parsed, get_settings(conn))
    conn.execute(
        "INSERT INTO rules(id, kind, spec_json, hard, weight, enabled, source, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, spec_json = excluded.spec_json, "
        "hard = excluded.hard, weight = excluded.weight, enabled = excluded.enabled, "
        "source = excluded.source, note = excluded.note",
        (
            parsed.id,
            parsed.kind,
            dump_rule_json(parsed),
            1 if parsed.hard else 0,
            parsed.weight,
            1 if parsed.enabled else 0,
            parsed.source,
            parsed.note,
        ),
    )
    row = fetch_one(conn, "SELECT * FROM rules WHERE id = ?", (parsed.id,))
    assert row is not None
    return rule_from_row(row)


def get_rule(conn: sqlite3.Connection, rule_id: RuleId) -> Rule:
    row = fetch_one(conn, "SELECT * FROM rules WHERE id = ?", (rule_id,))
    if row is None:
        raise DomainError("RULE_NOT_FOUND", f"规则不存在：{rule_id}", {"id": rule_id})
    return rule_from_row(row)


def delete_rule(conn: sqlite3.Connection, rule_id: RuleId) -> None:
    get_rule(conn, rule_id)
    conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))


def toggle_rule(conn: sqlite3.Connection, rule_id: RuleId, *, enabled: bool) -> Rule:
    _ensure_write_lock(conn)
    rule = get_rule(conn, rule_id)
    enabled_value = parse_strict_bool({"enabled": enabled}, "enabled", required=True)
    updated = rule.model_copy(update={"enabled": enabled_value})
    if updated.enabled:
        validate_pin_bounds(updated, get_settings(conn))
    conn.execute(
        "UPDATE rules SET enabled = ?, spec_json = ? WHERE id = ?",
        (1 if updated.enabled else 0, dump_rule_json(updated), rule_id),
    )
    return get_rule(conn, rule_id)


def apply_default_presets(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    overwrite_existing: bool = False,
) -> list[Rule]:
    _ensure_write_lock(conn)
    existing_all = {r["id"] for r in fetch_all(conn, "SELECT id FROM rules")}
    written: list[Rule] = []
    for preset in build_default_school_presets(settings):
        if preset.id in existing_all and not overwrite_existing:
            continue
        written.append(upsert_rule(conn, preset))
        existing_all.add(preset.id)
    return written
