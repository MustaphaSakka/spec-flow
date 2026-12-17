from __future__ import annotations

import os
from collections.abc import Mapping


class EnvironmentSecretProvider:
    """Implémente SecretProvider en lisant l'environnement (ou un mapping injecté en test)."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ: Mapping[str, str] = os.environ if environ is None else environ

    def get(self, name: str) -> str | None:
        value = self._environ.get(name)
        return value if value else None
