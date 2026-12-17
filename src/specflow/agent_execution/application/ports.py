from __future__ import annotations

from typing import Protocol

from ..domain.value_objects import AgentName
from .contracts import AgentContext, AgentResult


class AgentPort(Protocol):
    """Contrat d'un agent spécialisé : contexte borné en entrée, résultat structuré en sortie."""

    def invoke(self, context: AgentContext) -> AgentResult: ...


class AgentRegistryPort(Protocol):
    def get(self, agent_name: AgentName) -> AgentPort: ...
