from __future__ import annotations

from typing import Protocol

from ..dto import RawWebhookRequest, ReceiveWebhookResult


class ReceiveGitHubWebhook(Protocol):
    """Port entrant : traiter une requête webhook GitHub brute."""

    def execute(self, request: RawWebhookRequest) -> ReceiveWebhookResult:
        """Authentifie, valide et traite une livraison webhook GitHub."""
        ...
