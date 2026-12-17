from __future__ import annotations


class SpecificationError(Exception):
    """Erreur de base du domaine Specification Management."""


class InvalidValueError(SpecificationError):
    """Valeur invalide pour un value object ou une configuration."""


class CanonicalizationError(InvalidValueError):
    """Contenu non conforme à SPEC-CANON-JSON v1."""


class InvariantViolationError(SpecificationError):
    """Invariant métier violé."""


class InvalidTransitionError(SpecificationError):
    """Transition de cycle de vie ou de liaison d'approbation interdite."""


class ContentIntegrityError(SpecificationError):
    """Contenu manquant, corrompu ou hash divergent."""


class InvalidTraceLinkError(SpecificationError):
    """Lien de traçabilité invalide (scope, type, cycle, existence)."""
