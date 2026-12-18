from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
CODE = SRC / "code_repository"
QUALITY = SRC / "quality_review"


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
    "specflow.human_approval",
    "specflow.bootstrap",
}
PROVIDERS = {"openai", "anthropic", "langchain", "langgraph", "langfuse", "litellm"}


def test_code_repository_domain_is_pure() -> None:
    forbidden = OTHER_CONTEXTS | PROVIDERS | {
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "subprocess",
        "opentelemetry",
        "specflow.code_repository.application",
        "specflow.code_repository.adapters",
    }
    assert _violations(_imports_in(CODE / "domain"), forbidden) == set()


def test_code_repository_application_ignores_adapters_and_frameworks() -> None:
    forbidden = OTHER_CONTEXTS | PROVIDERS | {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "subprocess",
        "opentelemetry",
        "specflow.code_repository.adapters",
    }
    assert _violations(_imports_in(CODE / "application"), forbidden) == set()


def test_code_repository_adapters_ignore_bootstrap_and_other_contexts() -> None:
    forbidden = OTHER_CONTEXTS | PROVIDERS | {"opentelemetry"}
    assert _violations(_imports_in(CODE / "adapters"), forbidden) == set()


def test_quality_review_domain_is_pure() -> None:
    forbidden = OTHER_CONTEXTS | PROVIDERS | {
        "fastapi",
        "starlette",
        "pydantic",
        "pydantic_settings",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "subprocess",
        "opentelemetry",
        "specflow.quality_review.application",
        "specflow.quality_review.adapters",
    }
    assert _violations(_imports_in(QUALITY / "domain"), forbidden) == set()


def test_quality_review_application_ignores_adapters_and_sandbox_infrastructure() -> None:
    forbidden = OTHER_CONTEXTS | PROVIDERS | {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "subprocess",
        "opentelemetry",
        "specflow.quality_review.adapters",
    }
    assert _violations(_imports_in(QUALITY / "application"), forbidden) == set()


def test_quality_review_adapters_ignore_bootstrap_and_other_contexts() -> None:
    forbidden = OTHER_CONTEXTS | PROVIDERS | {"opentelemetry"}
    assert _violations(_imports_in(QUALITY / "adapters"), forbidden) == set()


def test_workflow_and_agent_execution_do_not_import_execution_contexts_directly() -> None:
    forbidden = {"specflow.code_repository", "specflow.quality_review"}
    assert _violations(_imports_in(SRC / "workflow"), forbidden) == set()
    assert _violations(_imports_in(SRC / "agent_execution"), forbidden) == set()


def test_sandbox_adapters_are_the_only_location_for_docker_execution() -> None:
    for module in (SRC / "workflow", SRC / "agent_execution", SRC / "specification"):
        for path in module.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert "docker" not in source.lower() or path.name == "test_mvp_x.py"
            assert "no-new-privileges" not in source
