from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
APPROVAL = SRC / "human_approval"
WORKFLOW = SRC / "workflow"
SPECIFICATION = SRC / "specification"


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


OTHER_CONTEXTS = {
    "specflow.workflow",
    "specflow.specification",
    "specflow.github_integration",
    "specflow.event_delivery",
    "specflow.agent_execution",
    "specflow.bootstrap",
}


def test_human_approval_domain_is_pure() -> None:
    forbidden = OTHER_CONTEXTS | {
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "opentelemetry",
        "openai",
        "anthropic",
        "langchain",
        "langgraph",
        "langfuse",
        "specflow.human_approval.application",
        "specflow.human_approval.adapters",
    }
    assert _violations(_imports_in(APPROVAL / "domain"), forbidden) == set()


def test_human_approval_application_ignores_adapters_and_contexts() -> None:
    forbidden = OTHER_CONTEXTS | {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "opentelemetry",
        "openai",
        "anthropic",
        "langchain",
        "langgraph",
        "langfuse",
        "specflow.human_approval.adapters",
    }
    assert _violations(_imports_in(APPROVAL / "application"), forbidden) == set()


def test_human_approval_never_imports_workflow_or_specification_anywhere() -> None:
    imports = _imports_in(APPROVAL)
    assert (
        _violations(
            imports,
            {
                "specflow.workflow",
                "specflow.specification",
                "specflow.github_integration",
                "specflow.event_delivery",
                "specflow.agent_execution",
                "specflow.bootstrap",
            },
        )
        == set()
    )


def test_workflow_and_specification_never_import_human_approval_directly() -> None:
    assert _violations(_imports_in(WORKFLOW), {"specflow.human_approval"}) == set()
    assert _violations(_imports_in(SPECIFICATION), {"specflow.human_approval"}) == set()


def test_event_delivery_does_not_import_human_approval_directly() -> None:
    assert _violations(_imports_in(SRC / "event_delivery"), {"specflow.human_approval"}) == set()


def test_human_approval_has_no_llm_or_langfuse_dependency() -> None:
    for path in APPROVAL.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name.lower() for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.lower()]
            for name in names:
                for forbidden in ("openai", "anthropic", "langchain", "langgraph", "langfuse"):
                    assert not name.startswith(forbidden), f"{forbidden} imported in {path}"
