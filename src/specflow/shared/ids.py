from __future__ import annotations

from typing import Protocol
from uuid import UUID, uuid4


class IdGenerator(Protocol):
    """Port de génération d'identifiants injectable."""

    def new_uuid(self) -> UUID:
        """Génère un UUID unique."""
        ...


class Uuid4Generator:
    """Implémentation système basée sur UUIDv4."""

    def new_uuid(self) -> UUID:
        return uuid4()
