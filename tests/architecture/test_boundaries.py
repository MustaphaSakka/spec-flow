from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
DOMAIN = SRC / "github_integration" / "domain"
APPLICATION = SRC / "github_integration" / "application"
ADAPTERS = SRC / "github_integration" / "adapters"

FORBIDDEN_IN_DOMAIN = {
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "github",
    "specflow.github_integration.application",
    "specflow.github_integration.adapters",
    "specflow.bootstrap",
}

FORBIDDEN_IN_APPLICATION = {
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "github",
    "specflow.github_integration.adapters",
    "specflow.bootstrap",
}

FORBIDDEN_IN_ADAPTERS = {"specflow.bootstrap"}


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


def test_domain_has_no_framework_or_outward_imports() -> None:
    assert _violations(_imports_in(DOMAIN), FORBIDDEN_IN_DOMAIN) == set()


def test_application_does_not_import_adapters_or_frameworks() -> None:
    assert _violations(_imports_in(APPLICATION), FORBIDDEN_IN_APPLICATION) == set()


def test_adapters_do_not_import_bootstrap() -> None:
    assert _violations(_imports_in(ADAPTERS), FORBIDDEN_IN_ADAPTERS) == set()


def test_domain_files_do_not_import_pydantic_or_fastapi_textually() -> None:
    for path in DOMAIN.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in ("import fastapi", "from fastapi", "import pydantic", "from pydantic", "sqlalchemy"):
            assert forbidden not in source, f"{forbidden!r} found in {path}"
