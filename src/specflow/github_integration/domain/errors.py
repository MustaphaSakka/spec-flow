from __future__ import annotations


class DomainError(Exception):
    """Erreur de base du domaine github_integration."""


class InvalidValueError(DomainError):
    """Valeur invalide pour un value object ou un agrégat."""


class InvalidDomainStateError(DomainError):
    """Invariant métier violé."""


class GitHubOutboundError(DomainError):
    """Erreur normalisée d'une opération GitHub sortante contrôlée."""

    permanent: bool = True

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class GitHubOutboundConfigurationError(GitHubOutboundError):
    permanent = True


class GitHubAuthError(GitHubOutboundError):
    permanent = True


class GitHubPermissionError(GitHubOutboundError):
    permanent = True


class GitHubValidationError(GitHubOutboundError):
    permanent = True


class GitHubNotFoundError(GitHubOutboundError):
    permanent = True


class GitHubRepositoryNotAllowedError(GitHubOutboundError):
    permanent = True


class GitHubPullRequestAlreadyExistsError(GitHubOutboundError):
    permanent = False


class GitHubBranchError(GitHubOutboundError):
    permanent = True


class GitHubTransientError(GitHubOutboundError):
    permanent = False
