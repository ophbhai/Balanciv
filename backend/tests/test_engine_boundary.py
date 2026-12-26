"""Boundary tests for ``balanciv.engine``.

The engine is the only place financial numbers are computed, so it must stay
pure and deterministic: no LLM SDK, no web framework, no persistence, no
network/random modules, and no environment-variable reads. These tests parse
source files with ``ast`` and never import the code under test.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PACKAGE_DIR = BACKEND_DIR / "balanciv"
ENGINE_DIR = PACKAGE_DIR / "engine"
AI_DIR = PACKAGE_DIR / "ai"

FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "anthropic",
        "fastapi",
        "sqlite3",
        "starlette",
        "httpx",
        "requests",
        "urllib",
        "socket",
        "subprocess",
        "random",
    }
)

# Sibling packages the engine must never reach into.
FORBIDDEN_PACKAGE_PREFIXES: tuple[str, ...] = (
    "balanciv.ai",
    "balanciv.api",
    "balanciv.store",
    "balanciv.exports",
)

FORBIDDEN_OS_ATTRS: frozenset[str] = frozenset({"environ", "getenv", "putenv"})


def _iter_python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _module_name_for(path: Path) -> str:
    """Map ``backend/balanciv/engine/money.py`` -> ``balanciv.engine.money``."""
    rel = path.relative_to(BACKEND_DIR).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def find_import_violations(
    source: str,
    module_name: str,
    *,
    is_package: bool = False,
    forbidden_modules: frozenset[str] = FORBIDDEN_MODULES,
    forbidden_prefixes: tuple[str, ...] = (),
) -> list[str]:
    """Return human-readable violations for forbidden imports in ``source``."""
    tree = ast.parse(source, filename=module_name)
    module_parts = module_name.split(".")
    package_parts = module_parts if is_package else module_parts[:-1]
    violations: list[str] = []

    def check(target: str, lineno: int) -> None:
        top = target.split(".")[0]
        if top in forbidden_modules:
            violations.append(f"line {lineno}: forbidden import '{target}'")
        elif forbidden_prefixes and target.startswith(forbidden_prefixes):
            violations.append(f"line {lineno}: forbidden cross-layer import '{target}'")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                check(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                keep = len(package_parts) - (node.level - 1)
                base = package_parts[:keep]
                resolved = ".".join(base + ([node.module] if node.module else []))
            else:
                resolved = node.module or ""
            check(resolved, node.lineno)
    return violations


def find_env_violations(source: str, module_name: str) -> list[str]:
    """Return violations for reading environment variables (``os.environ`` etc.)."""
    tree = ast.parse(source, filename=module_name)
    violations: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
            and node.attr in FORBIDDEN_OS_ATTRS
        ):
            violations.append(f"line {node.lineno}: forbidden os.{node.attr} access")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module == "os"
            and any(alias.name in FORBIDDEN_OS_ATTRS for alias in node.names)
        ):
            violations.append(f"line {node.lineno}: forbidden 'from os import ...' env access")
    return violations


# ---------------------------------------------------------------------------
# Tests against the real engine package
# ---------------------------------------------------------------------------


def test_engine_package_exists_with_python_files() -> None:
    assert ENGINE_DIR.is_dir(), "balanciv/engine package directory is missing"
    assert _iter_python_files(ENGINE_DIR), "balanciv/engine has no Python files"


def test_engine_never_imports_forbidden_modules() -> None:
    violations: list[str] = []
    for path in _iter_python_files(ENGINE_DIR):
        module_name = _module_name_for(path)
        source = path.read_text(encoding="utf-8")
        is_package = path.name == "__init__.py"
        violations += [
            f"{path.relative_to(BACKEND_DIR)}: {v}"
            for v in find_import_violations(
                source,
                module_name,
                is_package=is_package,
                forbidden_prefixes=FORBIDDEN_PACKAGE_PREFIXES,
            )
        ]
        violations += [
            f"{path.relative_to(BACKEND_DIR)}: {v}"
            for v in find_env_violations(source, module_name)
        ]
    assert violations == [], "Engine boundary violated:\n" + "\n".join(violations)


def test_only_ai_package_imports_anthropic() -> None:
    violations: list[str] = []
    for path in _iter_python_files(PACKAGE_DIR):
        if AI_DIR in path.parents:
            continue
        module_name = _module_name_for(path)
        source = path.read_text(encoding="utf-8")
        violations += [
            f"{path.relative_to(BACKEND_DIR)}: {v}"
            for v in find_import_violations(
                source,
                module_name,
                is_package=path.name == "__init__.py",
                forbidden_modules=frozenset({"anthropic"}),
            )
        ]
    assert violations == [], "Only balanciv.ai may import anthropic:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# Tests proving the checker itself catches violations
# ---------------------------------------------------------------------------


def test_checker_flags_absolute_forbidden_import() -> None:
    violations = find_import_violations("import anthropic\n", "balanciv.engine.money")
    assert len(violations) == 1
    assert "anthropic" in violations[0]


def test_checker_flags_from_import() -> None:
    violations = find_import_violations(
        "from fastapi import APIRouter\n", "balanciv.engine.money"
    )
    assert len(violations) == 1
    assert "fastapi" in violations[0]


def test_checker_flags_sqlite3_import() -> None:
    violations = find_import_violations("import sqlite3\n", "balanciv.engine.money")
    assert len(violations) == 1
    assert "sqlite3" in violations[0]


def test_checker_flags_relative_import_into_ai_layer() -> None:
    violations = find_import_violations(
        "from ..ai.client import get_client\n",
        "balanciv.engine.money",
        forbidden_prefixes=FORBIDDEN_PACKAGE_PREFIXES,
    )
    assert len(violations) == 1
    assert "balanciv.ai" in violations[0]


def test_checker_flags_os_environ_access() -> None:
    source = "import os\n\nKEY = os.environ['ANTHROPIC_API_KEY']\n"
    violations = find_env_violations(source, "balanciv.engine.money")
    assert len(violations) == 1
    assert "os.environ" in violations[0]


def test_checker_allows_internal_and_stdlib_imports() -> None:
    source = (
        "from __future__ import annotations\n"
        "from decimal import Decimal\n"
        "from .money import Money\n"
        "from balanciv.engine import model\n"
    )
    assert (
        find_import_violations(
            source,
            "balanciv.engine.money",
            forbidden_prefixes=FORBIDDEN_PACKAGE_PREFIXES,
        )
        == []
    )
    assert find_env_violations(source, "balanciv.engine.money") == []
