from __future__ import annotations

from typing import Protocol

from ..domain.value_objects import AgentName
from .contracts import AgentContext, AgentResult
from .llm_contracts import LlmRequest, LlmResponse


class AgentPort(Protocol):
    """Contrat d'un agent spécialisé : contexte borné en entrée, résultat structuré en sortie."""

    def invoke(self, context: AgentContext) -> AgentResult: ...


class AgentRegistryPort(Protocol):
    def get(self, agent_name: AgentName) -> AgentPort: ...


class LlmGateway(Protocol):
    """Port applicatif d'appel aux modèles LLM (aucun SDK fournisseur dans le domaine)."""

    @property
    def provider(self) -> str: ...

    @property
    def model(self) -> str: ...

    def complete(self, request: LlmRequest) -> LlmResponse: ...
