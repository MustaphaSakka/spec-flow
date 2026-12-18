from __future__ import annotations


class WorkflowApplicationError(Exception):
    """Erreur applicative du module workflow."""


class WorkflowNotFoundError(WorkflowApplicationError):
    """Workflow introuvable."""


class WorkflowConflictError(WorkflowApplicationError):
    """Conflit de version, d'idempotence ou d'unicité (workflow actif, event, clé)."""


class UnauthorizedWorkflowActorError(WorkflowApplicationError):
    """Acteur non autorisé pour la commande demandée."""


class IdempotencyConflictError(WorkflowApplicationError):
    """Même clé d'idempotence réutilisée avec un autre type de commande ou payload."""


class SddUnavailableError(WorkflowApplicationError):
    """Erreur transitoire du port applicatif SDD."""


class SddReferenceNotFoundError(WorkflowApplicationError):
    """Référence SDD définitivement introuvable."""


class SddOperationError(Exception):
    """Opération SDD refusée définitivement (validation, conflit ou règle métier)."""


class ApprovalPortUnavailableError(WorkflowApplicationError):
    """Port d'approbation humaine temporairement indisponible."""


class ApprovalPortRejectedError(WorkflowApplicationError):
    """Port d'approbation humaine a refusé la demande (erreur définitive)."""
