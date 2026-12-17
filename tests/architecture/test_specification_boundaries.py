from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
SPECIFICATION = SRC / "specification"
DOMAIN = SPECIFICATION / "domain"
APPLICATION = SPECIFICATION / "application"
ADAPTERS = SPECIFICATION / "adapters"

FORBIDDEN_IN_DOMAIN = {
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "jsonschema",
    "github",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
    "openspec",
    "specflow.specification.application",
    "specflow.specification.adapters",
    "specflow.specification.bootstrap",
    "specflow.github_integration",
    "specflow.bootstrap",
}

FORBIDDEN_IN_APPLICATION = {
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "jsonschema",
    "github",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
    "openspec",
    "specflow.specification.adapters",
    "specflow.specification.bootstrap",
    "specflow.github_integration",
    "specflow.bootstrap",
}

FORBIDDEN_IN_ADAPTERS = {
    "specflow.specification.bootstrap",
    "specflow.github_integration",
    "specflow.bootstrap",
    "fastapi",
    "httpx",
    "openspec",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
}


def _imports_in(directory: Path) -> set[str]:
    modules: set[str] = set()
    for path in directory.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                modules.add(node.module)
                if node.level > 0:
                    package_parts = path.relative_to(ROOT / "src").with_suffix("").parts[: -node.level]
                    if package_parts:
                        modules.add(".".join((*package_parts, node.module)))
    return modules


def _violations(imports: set[str], forbidden: set[str]) -> set[str]:
    violations: set[str] = set()
    for imported in imports:
        for entry in forbidden:
            if imported == entry or imported.startswith(f"{entry}."):
                violations.add(imported)
    return violations


def test_specification_domain_has_no_framework_or_outward_imports() -> None:
    assert _violations(_imports_in(DOMAIN), FORBIDDEN_IN_DOMAIN) == set()


def test_specification_application_does_not_import_adapters_or_frameworks() -> None:
    assert _violations(_imports_in(APPLICATION), FORBIDDEN_IN_APPLICATION) == set()


def test_specification_adapters_respect_boundaries() -> None:
    assert _violations(_imports_in(ADAPTERS), FORBIDDEN_IN_ADAPTERS) == set()


def test_no_openspec_or_llm_dependency_in_domain_source_text() -> None:
    for path in DOMAIN.rglob("*.py"):
        source = path.read_text(encoding="utf-8").lower()
        for forbidden in ("import openspec", "from openspec", "openai", "anthropic", "langchain", "langgraph"):
            assert forbidden not in source, f"{forbidden!r} found in {path}"


def test_specification_module_is_independent_from_github_integration() -> None:
    for path in SPECIFICATION.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "github_integration" not in source, f"unexpected M1 dependency in {path}"
