from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "specflow"
AGENTS = SRC / "agent_execution"
PROMPTS = AGENTS / "prompts"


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


PROVIDER_SDKS = {"openai", "anthropic", "langchain", "langgraph", "langfuse", "litellm", "mistralai"}


def test_llm_port_and_cognitive_agents_keep_domain_and_application_provider_free() -> None:
    forbidden_domain = PROVIDER_SDKS | {"httpx", "jsonschema", "sqlalchemy", "opentelemetry", "pydantic"}
    assert _violations(_imports_in(AGENTS / "domain"), forbidden_domain) == set()
    forbidden_application = PROVIDER_SDKS | {"httpx", "jsonschema", "sqlalchemy", "opentelemetry"}
    assert _violations(_imports_in(AGENTS / "application"), forbidden_application) == set()


def test_only_llm_adapters_use_http_and_schema_validation_without_provider_sdk() -> None:
    adapters_imports = _imports_in(AGENTS / "adapters")
    assert _violations(adapters_imports, PROVIDER_SDKS) == set()
    assert "httpx" in adapters_imports
    assert "jsonschema" in adapters_imports
    application_imports = _imports_in(AGENTS / "application")
    assert "httpx" not in application_imports
    assert "jsonschema" not in application_imports


def test_agent_execution_does_not_read_environment_variables_directly() -> None:
    imports = _imports_in(AGENTS)
    assert "os" not in imports
    assert "os.environ" not in {path.read_text(encoding="utf-8") for path in AGENTS.rglob("*.py")}


def test_versioned_prompt_resources_exist_for_the_four_cognitive_agents() -> None:
    files = sorted(path.name for path in PROMPTS.glob("*.md"))
    assert files == [
        "architecture_v1.md",
        "coding_v1.md",
        "planning_v1.md",
        "product_v1.md",
        "pull_request_v1.md",
        "review_v1.md",
        "specification_v1.md",
        "testing_v1.md",
    ]
    for filename in files:
        content = (PROMPTS / filename).read_text(encoding="utf-8")
        assert len(content) > 500
        assert "<untrusted_context>" in content
        assert "secret" in content.lower()


def test_cognitive_agents_have_no_tools_git_or_workspace_access() -> None:
    imports = _imports_in(AGENTS)
    forbidden = {"subprocess", "shutil", "git"}
    assert _violations(imports, forbidden) == set()
