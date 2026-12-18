from __future__ import annotations


class CodeRepositoryError(Exception):
    """Erreur de base du bounded context Code Repository."""


class InvalidRepositoryError(CodeRepositoryError):
    """Dépôt enregistré ou paramètre de dépôt invalide."""


class RepositoryNotRegisteredError(CodeRepositoryError):
    """Dépôt non enregistré ou inactif : clonage refusé."""


class WorkspaceNotFoundError(CodeRepositoryError):
    """Workspace introuvable."""


class WorkspaceConflictError(CodeRepositoryError):
    """Conflit d'unicité de workspace ou de branche."""


class WorkspaceStateError(CodeRepositoryError):
    """Transition ou opération interdite dans l'état courant du workspace."""


class ProtectedBranchError(CodeRepositoryError):
    """Opération refusée sur une branche protégée."""


class UnsafePathError(CodeRepositoryError):
    """Chemin hors workspace, traversée, symlink ou opération interdite."""


class GitOperationError(CodeRepositoryError):
    """Échec d'une opération Git locale (sans secret ni contenu sensible)."""

    def __init__(self, message: str, *, error_code: str = "GIT_OPERATION_FAILED") -> None:
        super().__init__(message)
        self.error_code = error_code


class NoChangesToCommitError(CodeRepositoryError):
    """Aucune modification à committer et aucun commit existant."""
