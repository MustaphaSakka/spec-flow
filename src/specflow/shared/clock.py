from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """Port d'horloge injectable pour des tests déterministes."""

    def now(self) -> datetime:
        """Retourne la date/heure courante en UTC, timezone-aware."""
        ...


class SystemClock:
    """Implémentation système de l'horloge."""

    def now(self) -> datetime:
        return datetime.now(tz=UTC)
