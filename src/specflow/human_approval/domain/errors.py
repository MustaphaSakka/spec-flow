from __future__ import annotations


class HumanApprovalError(Exception):
    """Erreur de base du bounded context Human Approval."""


class InvalidApprovalRequestError(HumanApprovalError):
    """Demande d'approbation invalide."""


class InvalidDecisionError(HumanApprovalError):
    """Décision humaine invalide."""


class ApprovalRequestNotFoundError(HumanApprovalError):
    """Demande d'approbation introuvable."""


class ApprovalRequestAlreadyDecidedError(HumanApprovalError):
    """La demande a déjà une décision et reste immuable."""


class UnauthorizedOperatorError(HumanApprovalError):
    """Identité absente, inconnue ou non autorisée."""


class OperatorNotFoundError(UnauthorizedOperatorError):
    """Identité d'opérateur inconnue du fournisseur d'identité local."""


class IdentityProviderUnavailableError(HumanApprovalError):
    """Le fournisseur d'identité est indisponible (fail-closed)."""


class StaleArtifactError(HumanApprovalError):
    """La cible artefact n'est plus courante, valide ou approuvable."""


class ArtifactStatusUnavailableError(HumanApprovalError):
    """L'état de l'artefact n'a pas pu être vérifié (fail-closed)."""


class ApprovalIdempotencyConflictError(HumanApprovalError):
    """Clé d'idempotence réutilisée avec un contenu ou une commande différente."""
