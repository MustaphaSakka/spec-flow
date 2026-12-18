from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
GITHUB = SRC / "github_integration"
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
    return {
        imported for imported in imports for entry in forbidden if imported == entry or imported.startswith(f"{entry}.")
    }


OTHER_CONTEXTS = {
    "specflow.workflow",
    "specflow.specification",
    "specflow.event_delivery",
    "specflow.agent_execution",
    "specflow.human_approval",
    "specflow.code_repository",
    "specflow.quality_review",
    "specflow.bootstrap",
}


def test_github_outbound_domain_remains_pure() -> None:
    forbidden = OTHER_CONTEXTS | {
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
        "cryptography",
        "specflow.github_integration.application",
        "specflow.github_integration.adapters",
    }
    assert _violations(_imports_in(GITHUB / "domain"), forbidden) == set()


def test_github_outbound_application_ignores_adapters_frameworks_and_other_contexts() -> None:
    forbidden = (OTHER_CONTEXTS - {"specflow.human_approval"}) | {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "alembic",
        "psycopg",
        "httpx",
        "subprocess",
        "opentelemetry",
        "cryptography",
        "specflow.github_integration.adapters",
    }
    forbidden |= {"specflow.human_approval"}
    assert _violations(_imports_in(GITHUB / "application"), forbidden) == set()


def test_github_outbound_adapters_ignore_bootstrap_and_other_contexts() -> None:
    forbidden = OTHER_CONTEXTS | {
        "fastapi",
        "starlette",
        "alembic",
        "psycopg",
        "opentelemetry",
        "cryptography",
        "openai",
        "anthropic",
    }
    imports = _imports_in(GITHUB / "adapters" / "outbound")
    # httpx, sqlalchemy et subprocess sont strictement confinés aux adaptateurs sortants.
    assert _violations(imports, forbidden - {"sqlalchemy", "psycopg", "httpx", "subprocess"}) == set()
    assert "httpx" in imports
    assert "subprocess" in imports


def test_review_and_pr_agents_are_read_only_without_network_or_git_access() -> None:
    imports = _imports_in(AGENTS / "application") | _imports_in(AGENTS / "domain")
    forbidden = {
        "httpx",
        "requests",
        "subprocess",
        "shutil",
        "git",
        "sqlalchemy",
        "psycopg",
        "alembic",
        "openai",
        "anthropic",
        "langchain",
        "langgraph",
        "langfuse",
        "github",
        "specflow.github_integration",
        "specflow.code_repository",
        "specflow.quality_review",
        "specflow.human_approval",
        "specflow.workflow",
        "specflow.bootstrap",
    }
    assert _violations(imports, forbidden) == set()
    source = (AGENTS / "application" / "mvp5_agents.py").read_text(encoding="utf-8")
    assert "toolbox" not in source.lower()
    assert "subprocess" not in source
    assert "httpx" not in source


def test_github_delivery_has_no_merge_operation_or_token_persistence() -> None:
    for path in GITHUB.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "/merge" not in source
        assert "merge_pull_request" not in source
        assert "PUT" not in source
    tables = (GITHUB / "adapters" / "outbound" / "persistence" / "tables.py").read_text(encoding="utf-8")
    migration = (ROOT / "migrations" / "versions" / "0008_mvp_5_review_pr_github.py").read_text(encoding="utf-8")
    for text_value in (tables, migration):
        lowered = text_value.lower()
        assert "token_value" not in lowered
        assert "private_key" not in lowered
        assert "access_token" not in lowered
    approval_tables = (SRC / "human_approval" / "adapters" / "outbound" / "persistence" / "tables.py").read_text(
        encoding="utf-8"
    )
    assert "proposal_hash" in approval_tables
    assert "token" not in approval_tables.lower()


def test_workflow_application_remains_ignorant_of_github_integration() -> None:
    assert "specflow.github_integration" not in _imports_in(WORKFLOW / "application")
    assert "specflow.github_integration" not in _imports_in(WORKFLOW / "adapters")
