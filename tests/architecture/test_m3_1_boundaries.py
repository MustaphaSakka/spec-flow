from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
EVENT_DELIVERY = SRC / "event_delivery"
WORKFLOW = SRC / "workflow"

FORBIDDEN_IN_EVENT_DELIVERY_DOMAIN = {
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "specflow.event_delivery.adapters",
    "specflow.workflow",
    "specflow.bootstrap",
}
FORBIDDEN_IN_EVENT_DELIVERY_APPLICATION = {
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "opentelemetry",
    "specflow.event_delivery.adapters",
    "specflow.bootstrap",
}
FORBIDDEN_IN_WORKFLOW_DOMAIN = {
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "specflow.workflow.application",
    "specflow.workflow.adapters",
    "specflow.workflow.bootstrap",
    "specflow.human_approval",
    "specflow.event_delivery",
    "specflow.bootstrap",
}
FORBIDDEN_IN_WORKFLOW_APPLICATION = {
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "opentelemetry",
    "specflow.workflow.adapters",
    "specflow.workflow.bootstrap",
    "specflow.human_approval",
    "specflow.bootstrap",
    "specflow.specification",
    "specflow.github_integration",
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


def test_event_delivery_application_does_not_import_adapters_or_frameworks() -> None:
    assert _violations(_imports_in(EVENT_DELIVERY / "application"), FORBIDDEN_IN_EVENT_DELIVERY_APPLICATION) == set()


def test_workflow_domain_is_pure() -> None:
    assert _violations(_imports_in(WORKFLOW / "domain"), FORBIDDEN_IN_WORKFLOW_DOMAIN) == set()


def test_workflow_application_respects_module_boundaries() -> None:
    assert _violations(_imports_in(WORKFLOW / "application"), FORBIDDEN_IN_WORKFLOW_APPLICATION) == set()


def test_m3_1_does_not_import_human_approval_context() -> None:
    for module in (EVENT_DELIVERY, WORKFLOW):
        imports = _imports_in(module)
        assert "specflow.human_approval" not in imports
        for path in module.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert "from specflow.human_approval" not in source
            assert "import specflow.human_approval" not in source


FORBIDDEN_IN_M3_1_ADAPTERS = {
    "fastapi",
    "starlette",
    "httpx",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
    "openspec",
    "specflow.bootstrap",
    "specflow.human_approval",
    "specflow.event_delivery.bootstrap",
}


def test_m3_1_adapters_respect_boundaries() -> None:
    assert _violations(_imports_in(EVENT_DELIVERY / "adapters"), FORBIDDEN_IN_M3_1_ADAPTERS) == set()
    assert (
        _violations(
            _imports_in(WORKFLOW / "adapters"),
            FORBIDDEN_IN_M3_1_ADAPTERS | {"specflow.github_integration", "specflow.specification.adapters"},
        )
        == set()
    )


def test_m3_1_has_no_llm_or_human_approval_dependency() -> None:
    for module in (EVENT_DELIVERY, WORKFLOW):
        for path in module.rglob("*.py"):
            source = path.read_text(encoding="utf-8").lower()
            for forbidden in (
                "import openai",
                "import anthropic",
                "import langchain",
                "import langgraph",
                "import specflow.human_approval",
                "from specflow.human_approval",
            ):
                assert forbidden not in source, f"{forbidden!r} found in {path}"
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all("human_approval" not in alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert "human_approval" not in node.module


def test_event_delivery_does_not_import_workflow_or_specification() -> None:
    imports = _imports_in(EVENT_DELIVERY)
    assert (
        _violations(
            imports,
            {"specflow.workflow", "specflow.specification", "specflow.github_integration", "specflow.human_approval"},
        )
        == set()
    )


def test_m3_1_keeps_technical_observability_separate_from_langfuse_ai() -> None:
    for module in (EVENT_DELIVERY, WORKFLOW):
        for path in module.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    assert all("langfuse" not in alias.name.lower() for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert "langfuse" not in node.module.lower()
