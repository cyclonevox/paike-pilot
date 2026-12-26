#!/usr/bin/env python3
"""paike-pilot 架构边界 & 倒三角信任金字塔静态门禁（纯 AST，零第三方依赖）。

强制 9 条铁律：
1. app.domain 零框架/IO/求解器依赖
2. app.verifier 独立校验红线（禁止 app.solver / ortools）
3. app.solver 纯求解核隔离
4. app.commands & app.queries 协议隔离
5. app.agent 物理防偷写库 / 防直调求解器
6. app.api 薄路由壳纪律（禁止 sqlite3 / ortools）
7. Layer-3 篇幅预算硬门禁（SYSTEM_PROMPT <= 50 行且 <= 1600 字符；AGENTS.md <= 80 行）
8. Tier-1 规则枚举成对完备性（5 类原语在 solver/verifier 均有显式分支）
9. 禁止导入已清退的旧 v1 残留模块（app.scheduler / app.constraint_ir / app.v2_proto / harness）

用法：
  python scripts/arch_lint.py             # 检查当前仓库，违规退出 1
  python scripts/arch_lint.py --self-test # 内置违规反例自检
"""
from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent

TIER1_RULE_CLASSES: dict[str, str] = {
    "AvailabilityRule": "availability",
    "PinRule": "pin",
    "CardinalityRule": "cardinality",
    "ResourceCapacityRule": "resource_capacity",
    "SequenceRule": "sequence",
}

FORBIDDEN_BY_PACKAGE: tuple[tuple[str, frozenset[str], frozenset[str], str], ...] = (
    (
        "server/app/domain/",
        frozenset({
            "fastapi", "starlette", "sqlite3", "ortools", "httpx", "openpyxl",
        }),
        frozenset({
            "app.infra", "app.solver", "app.verifier", "app.commands",
            "app.queries", "app.io", "app.agent", "app.api",
        }),
        "domain 只保留纯 Pydantic 契约；把 IO/框架/求解依赖移到 infra/solver/api 层",
    ),
    (
        "server/app/verifier/",
        frozenset({"ortools"}),
        frozenset({"app.solver"}),
        "独立校验器必须与求解器完全隔离，只依赖 app.domain 原始数据独立重算",
    ),
    (
        "server/app/solver/",
        frozenset({"sqlite3", "fastapi"}),
        frozenset({"app.infra", "app.agent", "app.api"}),
        "求解核应为纯函数，只接收 domain 对象并返回 domain 结果",
    ),
    (
        "server/app/commands/",
        frozenset({"fastapi"}),
        frozenset({"app.solver", "app.verifier"}),
        "CQRS 写侧只能依赖 SolverPort/VerifierPort 协议，禁止耦合具体实现",
    ),
    (
        "server/app/queries/",
        frozenset({"fastapi"}),
        frozenset({"app.solver", "app.verifier"}),
        "CQRS 读侧只能依赖 app.domain 与 infra，禁止耦合求解/校验实现",
    ),
    (
        "server/app/agent/",
        frozenset({"sqlite3", "fastapi"}),
        frozenset({"app.infra", "app.solver", "app.verifier"}),
        "Agent 只能通过 CommandPort/QueryPort/SolverPort/VerifierPort 访问系统",
    ),
    (
        "server/app/api/",
        frozenset({"sqlite3", "ortools"}),
        frozenset(),
        "api 只做薄路由与装配，不准手写 SQL 或直调求解器",
    ),
)

PROMPT_BUDGET_LINES = 50
PROMPT_BUDGET_CHARS = 1600
AGENTS_BUDGET_LINES = 80
LEGACY_MODULE_PREFIXES: tuple[str, ...] = (
    "app.scheduler",
    "app.constraint_ir",
    "app.v2_proto",
    "harness",
)


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    message: str
    fix: str

    def format(self) -> str:
        return (
            f"{self.path}:{self.line}: [{self.rule}] {self.message}\n"
            f"  修复：{self.fix}"
        )


def _module_name_for_path(path: str) -> str:
    clean = path
    if clean.startswith("server/"):
        clean = clean[len("server/") :]
    if clean.endswith(".py"):
        clean = clean[: -len(".py")]
    return clean.replace("/", ".")


def _package_for_path(path: str) -> str:
    module = _module_name_for_path(path)
    return module.rsplit(".", 1)[0] if "." in module else module


def _resolve_relative(path: str, level: int, module: str | None) -> str:
    if level <= 0:
        return module or ""
    package_parts = _package_for_path(path).split(".")
    climb = min(level - 1, len(package_parts))
    base_parts = package_parts[: len(package_parts) - climb]
    if module:
        base_parts.append(module)
    return ".".join(part for part in base_parts if part)


def iter_imports(path: str, tree: ast.AST) -> list[tuple[int, str]]:
    """Return (lineno, module_or_target) pairs, resolving relative imports."""
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_relative(path, node.level, node.module)
            if base:
                imports.append((node.lineno, base))
            for alias in node.names:
                if alias.name == "*":
                    continue
                candidate = f"{base}.{alias.name}" if base else alias.name
                imports.append((node.lineno, candidate))
    return imports


def _check_import_boundaries(path: str, tree: ast.AST) -> list[Violation]:
    violations: list[Violation] = []
    for prefix, banned_top, banned_apps, fix in FORBIDDEN_BY_PACKAGE:
        if not path.startswith(prefix):
            continue
        for lineno, imported in iter_imports(path, tree):
            root_name = imported.split(".", 1)[0]
            top_hit = imported if imported in banned_top else (
                root_name if root_name in banned_top else None
            )
            app_hit = next(
                (
                    banned
                    for banned in banned_apps
                    if imported == banned or imported.startswith(banned + ".")
                ),
                None,
            )
            if top_hit is None and app_hit is None:
                continue
            forbidden = top_hit or app_hit
            package_label = prefix.rstrip("/")
            violations.append(
                Violation(
                    rule=f"L{_layer_for_prefix(prefix)}-boundary",
                    path=path,
                    line=lineno,
                    message=f"{package_label} 禁止导入 {forbidden}",
                    fix=fix,
                )
            )
    return violations


def _layer_for_prefix(prefix: str) -> str:
    if prefix.startswith("server/app/domain"):
        return "1-domain"
    if prefix.startswith("server/app/verifier"):
        return "2-verifier"
    if prefix.startswith("server/app/solver"):
        return "3-solver"
    if prefix.startswith("server/app/commands") or prefix.startswith("server/app/queries"):
        return "4-cqrs"
    if prefix.startswith("server/app/agent"):
        return "5-agent"
    return "6-api"


def _check_legacy_imports(path: str, tree: ast.AST) -> list[Violation]:
    violations: list[Violation] = []
    for lineno, imported in iter_imports(path, tree):
        for legacy in LEGACY_MODULE_PREFIXES:
            if imported == legacy or imported.startswith(legacy + "."):
                violations.append(
                    Violation(
                        rule="L9-legacy-v1",
                        path=path,
                        line=lineno,
                        message=f"禁止导入已清退的旧 v1 残留模块 {legacy}（实际导入 {imported}）",
                        fix="改用 v2 的 app.domain / app.api / evals 模块，旧 v1 代码已全部清退",
                    )
                )
                break
    return violations


def _extract_system_prompt(source: str) -> tuple[int, str] | None:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "SYSTEM_PROMPT" for t in targets):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return node.lineno, value.value
            return node.lineno, ""
    return None


def _check_layer3_budgets(files: Mapping[str, str]) -> list[Violation]:
    violations: list[Violation] = []
    prompts_path = "server/app/agent/prompts.py"
    if prompts_path in files:
        extracted = _extract_system_prompt(files[prompts_path])
        if extracted is None:
            violations.append(
                Violation(
                    rule="L7-prompt-budget",
                    path=prompts_path,
                    line=1,
                    message="未找到字符串常量 SYSTEM_PROMPT",
                    fix="在 prompts.py 中定义 SYSTEM_PROMPT = \"...\"",
                )
            )
        else:
            lineno, prompt = extracted
            line_count = len(prompt.splitlines())
            char_count = len(prompt)
            if line_count > PROMPT_BUDGET_LINES or char_count > PROMPT_BUDGET_CHARS:
                violations.append(
                    Violation(
                        rule="L7-prompt-budget",
                        path=prompts_path,
                        line=lineno,
                        message=(
                            f"SYSTEM_PROMPT 超出预算：{line_count} 行 / {char_count} 字符"
                            f"（上限 {PROMPT_BUDGET_LINES} 行 / {PROMPT_BUDGET_CHARS} 字符）"
                        ),
                        fix="把教训下沉为 guardrails/强类型/arch_lint，不要往 prompt 堆文字",
                    )
                )
    agents_path = "AGENTS.md"
    if agents_path in files:
        line_count = len(files[agents_path].splitlines())
        if line_count > AGENTS_BUDGET_LINES:
            violations.append(
                Violation(
                    rule="L7-agents-budget",
                    path=agents_path,
                    line=line_count,
                    message=(
                        f"AGENTS.md 超出预算：{line_count} 行"
                        f"（上限 {AGENTS_BUDGET_LINES} 行）"
                    ),
                    fix="把新规则编码进 scripts/arch_lint.py / mypy / 强类型不变量 / 单测",
                )
            )
    return violations


def _extract_rule_classes(source: str) -> dict[str, str]:
    tree = ast.parse(source)
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            target_name: str | None = None
            literal_value: str | None = None
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                target_name = stmt.target.id
            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                if isinstance(stmt.targets[0], ast.Name):
                    target_name = stmt.targets[0].id
            if target_name != "kind":
                continue
            value = stmt.value
            if isinstance(value, ast.Subscript):
                value = value.slice
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                literal_value = value.value
            if literal_value is not None and literal_value != "custom":
                found[node.name] = literal_value
                break
    return found


def _handled_classes(tree: ast.AST) -> set[str]:
    handled: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (isinstance(node.func, ast.Name) and node.func.id == "isinstance"):
            continue
        for arg in node.args[1:]:
            if isinstance(arg, ast.Name):
                handled.add(arg.id)
            elif isinstance(arg, ast.Tuple):
                for elt in arg.elts:
                    if isinstance(elt, ast.Name):
                        handled.add(elt.id)
    return handled


def _handled_kind_strings(tree: ast.AST, tier1_kinds: set[str]) -> set[str]:
    handled: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        for operand in operands:
            if isinstance(operand, ast.Constant) and operand.value in tier1_kinds:
                handled.add(str(operand.value))
    return handled


def _check_rule_parity(files: Mapping[str, str]) -> list[Violation]:
    rules_path = "server/app/domain/rules.py"
    if rules_path not in files:
        return []
    classes = _extract_rule_classes(files[rules_path])
    if not classes:
        return [
            Violation(
                rule="L8-rule-parity",
                path=rules_path,
                line=1,
                message="未从 rules.py 提取到 Tier-1 规则 kind 定义",
                fix="为每个 Tier-1 规则类声明 Literal kind 字段",
            )
        ]
    tier1_kinds = set(classes.values())
    violations: list[Violation] = []
    targets = (
        "server/app/solver/cpsat.py",
        "server/app/verifier/checker.py",
    )
    for target in targets:
        if target not in files:
            violations.append(
                Violation(
                    rule="L8-rule-parity",
                    path=target,
                    line=1,
                    message="缺少 Tier-1 规则处理文件",
                    fix="每个 Tier-1 原语都必须在 solver 与 verifier 成对实现",
                )
            )
            continue
        try:
            tree = ast.parse(files[target])
        except SyntaxError as exc:
            violations.append(
                Violation(
                    rule="L8-rule-parity",
                    path=target,
                    line=exc.lineno or 1,
                    message=f"无法解析：{exc.msg}",
                    fix="修复语法错误",
                )
            )
            continue
        handled_names = _handled_classes(tree)
        handled_kinds = _handled_kind_strings(tree, tier1_kinds)
        for class_name, kind in classes.items():
            if class_name in handled_names or kind in handled_kinds:
                continue
            violations.append(
                Violation(
                    rule="L8-rule-parity",
                    path=target,
                    line=1,
                    message=f"缺少 Tier-1 规则 {kind}（{class_name}）的显式分支处理",
                    fix=f"在 {target} 中补充 isinstance(rule, {class_name}) 或 kind == '{kind}' 分支",
                )
            )
    return violations


def lint_files(files: Mapping[str, str]) -> list[Violation]:
    """Lint an in-memory repo snapshot (repo-relative path -> source text)."""
    violations: list[Violation] = []
    for path, source in files.items():
        if not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            violations.append(
                Violation(
                    rule="parse",
                    path=path,
                    line=exc.lineno or 1,
                    message=f"Python 语法错误：{exc.msg}",
                    fix="修复语法错误",
                )
            )
            continue
        violations.extend(_check_import_boundaries(path, tree))
        violations.extend(_check_legacy_imports(path, tree))
    violations.extend(_check_layer3_budgets(files))
    violations.extend(_check_rule_parity(files))
    return violations


def collect_repo_files(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for base in (root / "server" / "app", root / "evals"):
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            files[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    for extra in ("AGENTS.md",):
        candidate = root / extra
        if candidate.exists():
            files[extra] = candidate.read_text(encoding="utf-8")
    return files


def lint_repo(root: Path) -> list[Violation]:
    return lint_files(collect_repo_files(root))


def _self_test() -> int:
    base_clean = {
        "server/app/domain/models.py": "from pydantic import BaseModel\n",
        "server/app/domain/rules.py": (
            "from typing import Literal\n"
            "class _BaseRule: pass\n"
            "class AvailabilityRule(_BaseRule):\n"
            "    kind: Literal['availability'] = 'availability'\n"
            "class PinRule(_BaseRule):\n"
            "    kind: Literal['pin'] = 'pin'\n"
            "class CardinalityRule(_BaseRule):\n"
            "    kind: Literal['cardinality'] = 'cardinality'\n"
            "class ResourceCapacityRule(_BaseRule):\n"
            "    kind: Literal['resource_capacity'] = 'resource_capacity'\n"
            "class SequenceRule(_BaseRule):\n"
            "    kind: Literal['sequence'] = 'sequence'\n"
            "class CustomRule(_BaseRule):\n"
            "    kind: Literal['custom'] = 'custom'\n"
        ),
        "server/app/solver/cpsat.py": (
            "def f(rule):\n"
            "    if isinstance(rule, AvailabilityRule): pass\n"
            "    elif isinstance(rule, PinRule): pass\n"
            "    elif isinstance(rule, CardinalityRule): pass\n"
            "    elif isinstance(rule, ResourceCapacityRule): pass\n"
            "    elif isinstance(rule, SequenceRule): pass\n"
        ),
        "server/app/verifier/checker.py": (
            "def verify(rule):\n"
            "    if isinstance(rule, AvailabilityRule): pass\n"
            "    elif isinstance(rule, PinRule): pass\n"
            "    elif isinstance(rule, CardinalityRule): pass\n"
            "    elif isinstance(rule, ResourceCapacityRule): pass\n"
            "    elif isinstance(rule, SequenceRule): pass\n"
        ),
        "server/app/agent/prompts.py": 'SYSTEM_PROMPT = "短提示词"\n',
        "AGENTS.md": "短宪法\n",
    }
    cases: list[tuple[str, dict[str, str], str]] = []

    def with_patch(path: str, source: str) -> dict[str, str]:
        files = dict(base_clean)
        files[path] = source
        return files

    cases.append((
        "L1 domain forbidden fastapi",
        with_patch("server/app/domain/bad.py", "import fastapi\n"),
        "L1-domain-boundary",
    ))
    cases.append((
        "L1 domain relative infa import",
        with_patch("server/app/domain/bad2.py", "from .. import infra\n"),
        "L1-domain-boundary",
    ))
    cases.append((
        "L2 verifier imports solver/ortools",
        with_patch("server/app/verifier/bad.py", "from app.solver.cpsat import CPSATSolver\n"),
        "L2-verifier-boundary",
    ))
    cases.append((
        "L3 solver imports infra/sqlite",
        with_patch("server/app/solver/bad.py", "import sqlite3\nfrom app.infra import db\n"),
        "L3-solver-boundary",
    ))
    cases.append((
        "L4 commands imports solver",
        with_patch("server/app/commands/bad.py", "from app.solver import CPSATSolver\n"),
        "L4-cqrs-boundary",
    ))
    cases.append((
        "L4 queries imports fastapi",
        with_patch("server/app/queries/bad.py", "import fastapi\n"),
        "L4-cqrs-boundary",
    ))
    cases.append((
        "L5 agent imports sqlite3/infra",
        with_patch("server/app/agent/bad.py", "import sqlite3\nfrom app.infra import db\n"),
        "L5-agent-boundary",
    ))
    cases.append((
        "L6 api imports ortools",
        with_patch("server/app/api/bad.py", "from ortools.sat.python import cp_model\n"),
        "L6-api-boundary",
    ))
    long_prompt = "line\n" * 60
    cases.append((
        "L7 prompt line/char budget",
        with_patch(
            "server/app/agent/prompts.py",
            f"SYSTEM_PROMPT = {long_prompt!r}\n",
        ),
        "L7-prompt-budget",
    ))
    cases.append((
        "L7 AGENTS.md line budget",
        with_patch("AGENTS.md", "line\n" * 81),
        "L7-agents-budget",
    ))
    missing_branch = base_clean["server/app/verifier/checker.py"].replace(
        "    elif isinstance(rule, SequenceRule): pass\n", ""
    )
    cases.append((
        "L8 verifier missing Tier-1 branch",
        with_patch("server/app/verifier/checker.py", missing_branch),
        "L8-rule-parity",
    ))
    cases.append((
        "L9 legacy app.scheduler import",
        with_patch(
            "server/app/domain/bad_legacy.py",
            "from app.scheduler import solve\n",
        ),
        "L9-legacy-v1",
    ))
    cases.append((
        "L9 legacy harness import",
        with_patch("evals/bad_legacy.py", "import harness\n"),
        "L9-legacy-v1",
    ))

    failures: list[str] = []
    clean_violations = lint_files(base_clean)
    if clean_violations:
        failures.append(
            "clean fixture 应 0 违规，实际："
            + "; ".join(v.format() for v in clean_violations)
        )
    else:
        print("[OK] clean_fixture: 0 violations")
    for name, files, expected_rule in cases:
        found = lint_files(files)
        matched = [v for v in found if v.rule == expected_rule]
        if not matched:
            failures.append(
                f"{name}: 未捕获 {expected_rule}（实际 {[v.rule for v in found]}）"
            )
        else:
            print(f"[OK] {name}: caught {expected_rule} at {matched[0].path}:{matched[0].line}")

    if failures:
        print("arch_lint self-test FAILED:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    print(f"arch_lint self-test: {len(cases)}/{len(cases)} violation cases caught")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="paike-pilot architecture lint")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    violations = lint_repo(args.root)
    if not violations:
        print("arch_lint: 0 violations")
        return 0
    for violation in violations:
        print(violation.format(), file=sys.stderr)
    print(f"arch_lint: {len(violations)} violation(s)", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
