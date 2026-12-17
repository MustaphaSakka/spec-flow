from __future__ import annotations


class ApplicationError(Exception):
    """Erreur de base de la couche application."""


class InvalidSignatureError(ApplicationError):
    """Signature HMAC absente, malformée ou invalide (avant tout parsing)."""


class MalformedWebhookError(ApplicationError):
    """En-têtes requis ou payload d'événement invalides."""
