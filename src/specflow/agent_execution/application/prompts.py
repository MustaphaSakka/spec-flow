from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..domain.value_objects import AgentName


class PromptNotFoundError(KeyError):
    """Aucun prompt versionné n'est enregistré pour cet agent."""


@dataclass(frozen=True, slots=True)
class PromptDefinition:
    agent_name: AgentName
    version: str
    system_prompt: str
    output_schema_name: str
    description: str = ""

    def __post_init__(self) -> None:
        if not self.version or not self.version.strip():
            raise ValueError("prompt version is required")
        if not self.system_prompt or not self.system_prompt.strip():
            raise ValueError("prompt system content is required")
        if not self.output_schema_name or not self.output_schema_name.strip():
            raise ValueError("prompt output schema name is required")

    @property
    def prompt_version(self) -> str:
        return f"{self.agent_name.value}@{self.version}"


_COGNITIVE_PROMPT_FILES: dict[AgentName, tuple[str, str, str, str]] = {
    AgentName.PRODUCT: ("v1", "product_v1.md", "product_output", "Analyse d'issue et rédaction du PRD"),
    AgentName.SPECIFICATION: (
        "v1",
        "specification_v1.md",
        "specification_output",
        "Rédaction de la spécification fonctionnelle",
    ),
    AgentName.ARCHITECTURE: (
        "v1",
        "architecture_v1.md",
        "architecture_output",
        "Décisions d'architecture et spécification technique",
    ),
    AgentName.PLANNING: ("v1", "planning_v1.md", "planning_output", "Plan d'implémentation et tâches"),
    AgentName.CODING: (
        "v1",
        "coding_v1.md",
        "coding_action_output",
        "Implémentation bornée des tâches via outils de workspace",
    ),
    AgentName.TESTING: (
        "v1",
        "testing_v1.md",
        "testing_plan_output",
        "Exécution et analyse des tests dans la sandbox",
    ),
    AgentName.REVIEW: (
        "v1",
        "review_v1.md",
        "review_report_output",
        "Revue de code en lecture seule du commit testé",
    ),
    AgentName.PR: (
        "v1",
        "pull_request_v1.md",
        "pull_request_proposal_output",
        "Préparation d'une proposition de Pull Request liée aux artefacts et preuves",
    ),
}


class PromptRegistry:
    """Registre immutable de prompts versionnés chargés depuis les ressources du dépôt."""

    def __init__(self, definitions: Mapping[AgentName, PromptDefinition]) -> None:
        if not definitions:
            raise ValueError("prompt registry must not be empty")
        self._definitions = dict(definitions)

    def get(self, agent_name: AgentName) -> PromptDefinition:
        definition = self._definitions.get(agent_name)
        if definition is None:
            raise PromptNotFoundError(f"no versioned prompt registered for {agent_name.value}")
        return definition

    def list(self) -> tuple[PromptDefinition, ...]:
        return tuple(self._definitions[name] for name in sorted(self._definitions, key=lambda item: item.value))

    def __contains__(self, agent_name: AgentName) -> bool:
        return agent_name in self._definitions

    @classmethod
    def load_builtin(cls, *, prompts_dir: Path | None = None) -> PromptRegistry:
        directory = prompts_dir if prompts_dir is not None else Path(__file__).resolve().parents[1] / "prompts"
        definitions: dict[AgentName, PromptDefinition] = {}
        for agent_name, (version, filename, schema_name, description) in _COGNITIVE_PROMPT_FILES.items():
            path = directory / filename
            if not path.is_file():
                raise FileNotFoundError(f"prompt resource missing: {path}")
            definitions[agent_name] = PromptDefinition(
                agent_name=agent_name,
                version=version,
                system_prompt=path.read_text(encoding="utf-8"),
                output_schema_name=schema_name,
                description=description,
            )
        return cls(definitions)


def default_prompt_registry() -> PromptRegistry:
    return PromptRegistry.load_builtin()
