from __future__ import annotations


class ApplicationError(Exception):
    """Erreur de base de la couche application Specification Management."""


class NotFoundError(ApplicationError):
    """Ressource introuvable."""


class VersionConflictError(ApplicationError):
    """Conflit de version optimiste ou de concurrence."""


class UnauthorizedActorError(ApplicationError):
    """Acteur non autorisé pour l'opération demandée."""


class UnauthorizedProducerError(ApplicationError):
    """Rôle non autorisé à produire ce type d'artefact."""


class MissingProvenanceError(ApplicationError):
    """Provenance ou identité d'acteur incomplète."""


class RuleSetUnavailableError(ApplicationError):
    """Jeu de règles, profil ou définition de type indisponible."""


class ApprovalMismatchError(ApplicationError):
    """Décision d'approbation incohérente avec la cible (hash/schema/acteur)."""


class StaleArtifactError(ApplicationError):
    """Artefact obsolète non utilisable pour la conformité."""


class ArtifactNotUsableError(ApplicationError):
    """Artefact non approuvé, non valide ou liaison d'approbation invalide."""


class IdempotencyConflictError(ApplicationError):
    """Même clé d'idempotence réutilisée avec un contenu ou une commande différente."""
