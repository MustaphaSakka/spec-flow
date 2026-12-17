from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
AGENTS = SRC / "agent_execution"
WORKFLOW = SRC / "workflow"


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


COMMON_FORBIDDEN = {
    "sqlalchemy",
    "alembic",
    "psycopg",
    "httpx",
    "openai",
    "anthropic",
    "langchain",
    "langgraph",
    "langfuse",
    "specflow.workflow",
    "specflow.specification",
    "specflow.github_integration",
    "specflow.event_delivery",
    "specflow.human_approval",
    "specflow.bootstrap",
}


def test_agent_execution_domain_is_pure_and_framework_free() -> None:
    forbidden = COMMON_FORBIDDEN | {
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "opentelemetry",
        "specflow.agent_execution.application",
        "specflow.agent_execution.adapters",
    }
    assert _violations(_imports_in(AGENTS / "domain"), forbidden) == set()


def test_agent_execution_application_ignores_adapters_workflow_and_persistence() -> None:
    forbidden = COMMON_FORBIDDEN | {
        "fastapi",
        "starlette",
        "opentelemetry",
        "specflow.agent_execution.adapters",
        "specflow.shared",
    }
    # shared.tracing est l'abstraction technique autorisée pour les spans agent.invocation.
    violations = _violations(_imports_in(AGENTS / "application"), forbidden) - {"specflow.shared.tracing"}
    assert violations == set()


def test_agent_execution_adapters_ignore_workflow_and_persistence() -> None:
    forbidden = COMMON_FORBIDDEN | {"opentelemetry", "specflow.agent_execution.domain"}
    # Les adaptateurs simulés peuvent utiliser les contrats/domaine du module agent_execution uniquement.
    violations = _violations(_imports_in(AGENTS / "adapters"), forbidden) - {
        "specflow.agent_execution.application.contracts",
        "specflow.agent_execution.application.ports",
        "specflow.agent_execution.domain.value_objects",
    }
    assert violations == set()


def test_agents_never_import_workflow_state_or_persistence_anywhere() -> None:
    imports = _imports_in(AGENTS)
    assert _violations(
        imports,
        {
            "specflow.workflow",
            "specflow.specification",
            "sqlalchemy",
            "alembic",
            "psycopg",
            "specflow.bootstrap",
            "specflow.human_approval",
        },
    ) == set()


def test_workflow_orchestrator_core_does_not_depend_on_agent_execution() -> None:
    assert _violations(_imports_in(WORKFLOW / "domain"), {"specflow.agent_execution"}) == set()
    assert _violations(_imports_in(WORKFLOW / "application"), {"specflow.agent_execution"}) == set()


def test_workflow_adapters_do_not_import_concrete_agent_adapters() -> None:
    assert _violations(_imports_in(WORKFLOW / "adapters"), {"specflow.agent_execution.adapters"}) == set()


def test_mvp_has_no_llm_provider_or_langfuse_dependency() -> None:
    for module in (AGENTS, WORKFLOW):
        for path in module.rglob("*.py"):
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
