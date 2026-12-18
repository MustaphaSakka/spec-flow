from __future__ import annotations

from enum import StrEnum


class LlmErrorCode(StrEnum):
    TIMEOUT = "LLM_TIMEOUT"
    NETWORK = "LLM_NETWORK_ERROR"
    AUTHENTICATION = "LLM_AUTHENTICATION_ERROR"
    RATE_LIMIT = "LLM_RATE_LIMIT"
    PROVIDER = "LLM_PROVIDER_ERROR"
    INVALID_RESPONSE = "LLM_INVALID_RESPONSE"
    STRUCTURED_OUTPUT_MISMATCH = "LLM_STRUCTURED_OUTPUT_MISMATCH"
    CONTEXT_TOO_LARGE = "LLM_CONTEXT_TOO_LARGE"
    BUDGET_EXCEEDED = "LLM_BUDGET_EXCEEDED"


class LlmGatewayError(Exception):
    """Erreur normalisée du port LlmGateway (aucun détail secret dans le message)."""

    code: LlmErrorCode = LlmErrorCode.PROVIDER
    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        retryable: bool | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        if retryable is not None:
            self.retryable = retryable


class LlmTimeoutError(LlmGatewayError):
    code = LlmErrorCode.TIMEOUT
    retryable = True


class LlmNetworkError(LlmGatewayError):
    code = LlmErrorCode.NETWORK
    retryable = True


class LlmAuthenticationError(LlmGatewayError):
    code = LlmErrorCode.AUTHENTICATION
    retryable = False


class LlmRateLimitError(LlmGatewayError):
    code = LlmErrorCode.RATE_LIMIT
    retryable = True


class LlmProviderError(LlmGatewayError):
    code = LlmErrorCode.PROVIDER
    retryable = False

    def __init__(self, message: str, *, retryable: bool = False, status_code: int | None = None) -> None:
        super().__init__(message, retryable=retryable, status_code=status_code)


class LlmInvalidResponseError(LlmGatewayError):
    code = LlmErrorCode.INVALID_RESPONSE
    retryable = True


class LlmStructuredOutputError(LlmGatewayError):
    code = LlmErrorCode.STRUCTURED_OUTPUT_MISMATCH
    retryable = False


class LlmContextTooLargeError(LlmGatewayError):
    code = LlmErrorCode.CONTEXT_TOO_LARGE
    retryable = False


class LlmBudgetExceededError(LlmGatewayError):
    code = LlmErrorCode.BUDGET_EXCEEDED
    retryable = False


class LlmConfigurationError(Exception):
    """Configuration LLM absente ou invalide (aucun fournisseur/modèle par défaut inventé)."""
