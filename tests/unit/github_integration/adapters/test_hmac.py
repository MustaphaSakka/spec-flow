from __future__ import annotations

import hashlib
import hmac

import pytest

from specflow.github_integration.adapters.outbound.security.hmac import HmacSignatureVerifier
from support import DEFAULT_SECRET, sign_body

BODY = b'{"action":"labeled","issue":{"number":42}}'


def _independent_signature(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_valid_signature_is_accepted() -> None:
    verifier = HmacSignatureVerifier(DEFAULT_SECRET)
    assert verifier.verify(_independent_signature(DEFAULT_SECRET, BODY), BODY) is True


@pytest.mark.parametrize(
    "signature",
    [
        None,
        "",
        "sha256=",
        "sha256=deadbeef",
        "sha1=" + "0" * 40,
        "sha256=" + "A" * 64,
        "sha256=" + "z" * 64,
        "invalid",
    ],
)
def test_missing_or_malformed_signature_is_rejected(signature: str | None) -> None:
    verifier = HmacSignatureVerifier(DEFAULT_SECRET)
    assert verifier.verify(signature, BODY) is False


def test_wrong_signature_is_rejected() -> None:
    verifier = HmacSignatureVerifier(DEFAULT_SECRET)
    other = _independent_signature("another-secret", BODY)
    assert verifier.verify(other, BODY) is False


def test_signature_computed_on_different_body_is_rejected() -> None:
    verifier = HmacSignatureVerifier(DEFAULT_SECRET)
    signature = sign_body(DEFAULT_SECRET, BODY)
    assert verifier.verify(signature, BODY + b" ") is False


def test_previous_secret_is_accepted_during_rotation() -> None:
    verifier = HmacSignatureVerifier("new-secret", "old-secret")
    assert verifier.verify(_independent_signature("new-secret", BODY), BODY) is True
    assert verifier.verify(_independent_signature("old-secret", BODY), BODY) is True
    assert verifier.verify(_independent_signature("other-secret", BODY), BODY) is False


def test_empty_secrets_are_rejected() -> None:
    with pytest.raises(ValueError):
        HmacSignatureVerifier("")
    with pytest.raises(ValueError):
        HmacSignatureVerifier("secret", "")
