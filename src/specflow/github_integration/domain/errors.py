from __future__ import annotations


class DomainError(Exception):
    """Erreur de base du domaine github_integration."""


class InvalidValueError(DomainError):
    """Valeur invalide pour un value object ou un agrégat."""


class InvalidDomainStateError(DomainError):
    """Invariant métier violé."""
