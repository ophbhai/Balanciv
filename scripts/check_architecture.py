"""F1 Architecture fitness checker & dependency graph generator (v2 V1.3 rules)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
ALLOWED_EDGES_PATH = REPO_ROOT / "docs" / "architecture" / "allowed_edges.yaml"

_NON_K_MONEY_REGEX = re.compile(r"\\d\{1,3\}\(,?\\d\{2,3\}\)\+")
_MONEY_NAME_RE = re.compile(
    r"(amount|balance|total|debit|credit|price|cost|revenue|profit|loss|tax)"
)


def _extract_balanciv_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(("balanciv.", "balanciv_ocr")):
                    imports.add(alias.name)
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith(("balanciv.", "balanciv_ocr"))
        ):
            imports.add(node.module)
    return imports


def _short_target(mod: str) -> str:
    if mod.startswith("balanciv_ocr"):
        return "balanciv_ocr"
    parts = mod.split(".")
    if len(parts) >= 3 and parts[1] == "db" and parts[2] == "audit":
        return "db.audit"
    if len(parts) >= 2:
        return parts[1]
    return mod


def collect_dependency_graph(
    *,
    backend_dir: Path = BACKEND_DIR,
) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for root_pkg in (backend_dir / "balanciv", backend_dir / "balanciv_ocr"):
        if not root_pkg.exists():
            continue
        for py in sorted(root_pkg.rglob("*.py")):
            rel = py.relative_to(backend_dir)
            if rel.parts[0] == "balanciv_ocr":
                src = "balanciv_ocr"
            elif len(rel.parts) >= 3:
                src = rel.parts[1]
            else:
                continue
            graph.setdefault(src, set())
            for mod in _extract_balanciv_imports(py):
                tgt = _short_target(mod)
                if tgt != src:
                    graph[src].add(tgt)
    return graph


def check_architecture(
    *,
    backend_dir: Path = BACKEND_DIR,
    allowed_edges_path: Path = ALLOWED_EDGES_PATH,
) -> list[str]:
    """Return list of architecture fitness violations (empty == PASS)."""
    spec: dict[str, Any] = yaml.safe_load(
        allowed_edges_path.read_text(encoding="utf-8")
    )
    rules: dict[str, dict[str, Any]] = spec.get("packages", {})
    graph = collect_dependency_graph(backend_dir=backend_dir)
    violations: list[str] = []

    for pkg, cfg in rules.items():
        allowed = set(cfg.get("allowed", ()))
        actual = graph.get(pkg, set())
        for target in sorted(actual):
            if target not in allowed:
                violations.append(
                    f"DISALLOWED_EDGE: {pkg} -> {target} (allowed: {sorted(allowed)})"
                )

    # Specific rule checks: B7 (verify) has zero AI imports; connectors never write postings.
    verify_dir = backend_dir / "balanciv" / "verify"
    if verify_dir.exists():
        for py in verify_dir.rglob("*.py"):
            imps = _extract_balanciv_imports(py)
            if any(m.startswith("balanciv.ai") for m in imps):
                violations.append(f"B7_AI_IMPORT: {py.relative_to(backend_dir)}")

    conn_dir = backend_dir / "balanciv" / "connectors"
    if conn_dir.exists():
        for py in conn_dir.rglob("*.py"):
            imps = _extract_balanciv_imports(py)
            if any(
                "posting" in m or m.startswith("balanciv.engine.statements")
                for m in imps
            ):
                violations.append(
                    f"CONNECTOR_POSTING_IMPORT: {py.relative_to(backend_dir)}"
                )

    # AST float-on-money-field check across new v2 packages (kernel, verify, frameworks, exports_v2).
    for sub in (
        "kernel",
        "verify",
        "frameworks",
        "exports_v2",
        "schedules",
        "fpa",
        "audit_analytics",
    ):
        sdir = backend_dir / "balanciv" / sub
        if not sdir.exists():
            continue
        for py in sdir.rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.AnnAssign) and isinstance(
                    node.target, ast.Name
                ):
                    ann_src = ast.unparse(node.annotation)
                    if _MONEY_NAME_RE.search(node.target.id) and re.search(
                        r"\bfloat\b", ann_src
                    ):
                        violations.append(
                            f"FLOAT_MONEY_FIELD: {py.relative_to(backend_dir)}:{node.lineno} "
                            f"{node.target.id}: {ann_src}"
                        )
    # Non-K Indian digit-grouping regex check outside kernel/engine legacy.
    for sub in (
        "verify",
        "workspace",
        "frameworks",
        "exports_v2",
        "schedules",
        "fpa",
        "audit_analytics",
    ):
        sdir = backend_dir / "balanciv" / sub
        if not sdir.exists():
            continue
        for py in sdir.rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            if _NON_K_MONEY_REGEX.search(text):
                violations.append(f"NON_K_NUMBER_REGEX: {py.relative_to(backend_dir)}")

    return violations


def render_dependency_mermaid(graph: dict[str, set[str]]) -> str:
    lines = ["```mermaid", "flowchart LR"]
    for src in sorted(graph):
        for tgt in sorted(graph[src]):
            s_id = src.replace(".", "_")
            t_id = tgt.replace(".", "_")
            lines.append(f'    {s_id}["{src}"] --> {t_id}["{tgt}"]')
    lines.append("```")
    return "\n".join(lines)


def main() -> int:
    violations = check_architecture()
    graph = collect_dependency_graph()
    print(f"Architecture graph packages: {len(graph)}")
    if violations:
        for v in violations:
            print(f"FAIL: {v}")
        return 1
    print("Architecture fitness: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
