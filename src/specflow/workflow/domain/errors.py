from __future__ import annotations


class WorkflowDomainError(Exception):
    """Erreur de base du domaine workflow."""


class InvalidValueError(WorkflowDomainError):
    """Value object ou paramètre invalide."""


class InvalidTransitionError(WorkflowDomainError):
    """Transition d'état de workflow ou d'étape interdite."""


class StepLeaseLostError(WorkflowDomainError):
    """Le worker ne détient plus le lease (propriétaire ou epoch obsolète)."""


class WorkflowNotFoundError(WorkflowDomainError):
    """Workflow, étape ou tentative introuvable."""
